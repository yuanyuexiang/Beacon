"""来源网站直接使用；保留人工修改与来源历史，不依赖身份 AI 核验。"""

from datetime import UTC, datetime, timedelta
from typing import TYPE_CHECKING
from urllib.parse import urlparse

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.models import Operator
from app.integrations import google_places as google
from app.modules.leads import google_places, places_credentials, policy, service, source_import, website_review
from app.modules.leads.models import Batch, Lead

if TYPE_CHECKING:
    from app.modules.leads.workflows import Workflow


def overture_scope(db: Session, batch: Batch, task: "Workflow") -> list[str] | None:
    """加入时的可选查找复用近期匹配。单独发起的同步仍按原范围刷新。"""
    scope = task.scope_ids
    if task.kind != "enrich" or task.params.get("source") != "directory" or not scope:
        return scope
    from app.modules.leads.enrichment import fresh as recently_checked

    days = policy.Policy.model_validate(task.params["policy"]).stale_days
    result = db.execute(
        service.batch_members(batch.id, scope).with_only_columns(
            Lead.id, Lead.raw["overture"]["checked_at"].as_string()
        )
    )
    cached = {str(identity) for identity, at in result if recently_checked(at, days)}
    return [identity for identity in scope if identity not in cached]


def fresh(lead: Lead, days: int) -> bool:
    record = (lead.raw or {}).get("source_sync") or {}
    try:
        return (
            record.get("status") == "completed"
            and record.get("fingerprint") == google_places._fingerprint(lead)
            and datetime.now(UTC) - datetime.fromisoformat(record["fetched_at"]) < timedelta(days=days)
        )
    except (KeyError, ValueError, TypeError):
        return False


def apply_saved(lead: Lead) -> bool:
    """Adopt the source's primary website without claiming identity verification."""
    raw = dict(lead.raw or {})
    record = raw.get("source_sync") or {}
    if record.get("fingerprint") != google_places._fingerprint(lead):
        return False
    candidates = record.get("candidates") or []
    url = candidates[0].get("website") if candidates else None
    if not url or urlparse(url).scheme not in {"http", "https"} or not urlparse(url).hostname:
        return False
    if website_review.manual(lead) or (lead.website and not website_review.automatic(lead)):
        return False
    if lead.website == url:
        return False
    history = list(raw.get("website_history") or [])
    at = datetime.now(UTC).isoformat()
    if lead.website and not any(x.get("url") == lead.website for x in history):
        history.append({"url": lead.website, "source": lead.website_source, "recorded_at": at})
    raw["website_history"] = history
    raw.pop("contacts_scan", None)
    raw["website_refresh_required"] = {"menus": True, "contacts": True, "changed_at": at}
    lead.website = url
    lead.website_source = "Google Places 来源同步"
    lead.raw = raw
    return True


def sync_one(db: Session, lead: Lead, op: Operator, workflow_id: str) -> dict[str, int]:
    fingerprint = google_places._fingerprint(lead)
    client = google_places._client(db, op, lead.id, workflow_id=workflow_id)
    linked = google_places._link(lead)
    candidates = (
        [client.enrichment_details(linked["place_id"])]
        if linked
        else client.search(" ".join(x for x in [lead.name, lead.address, lead.postcode, "UK"] if x))
    )
    # 使用来源首选网站；保留其他候选，人工和导入网站不被覆盖。
    saved = []
    for candidate in candidates[:2]:
        place = candidate if linked else client.enrichment_details(candidate.id)
        saved.append(
            {
                "place_id": place.id,
                "website": place.websiteUri,
                "phone": place.internationalPhoneNumber,
                # 只保存比对结论，不保存 Google 地址。
                "postcode_match": website_review.postcode_matches(lead.postcode, place.formattedAddress),
            }
        )
    current = google_places._lead(db, lead.id, lock=True)
    if google_places._fingerprint(current) != fingerprint:
        raise google.PlacesError("门店资料已变化，请重新同步", 409)
    current.raw = {
        **(current.raw or {}),
        "source_sync": {
            "status": "completed",
            "fetched_at": datetime.now(UTC).isoformat(),
            "fingerprint": fingerprint,
            "candidates": saved,
            "review_status": "not_required",
            "source": "google_places",
        },
    }
    apply_saved(current)
    imported = source_import.save(db, current)
    db.commit()
    return imported


def advance(db: Session, batch: Batch, task: "Workflow") -> dict:
    from app.modules.leads.workflows import cancelled

    selected = policy.Policy.model_validate(task.params["policy"])
    state = dict(task.results[task.step]) if len(task.results) > task.step else {}
    if "Google 查询次数已达上限" in state.get("note", ""):
        state = {}  # 旧本地每日上限不再阻断来源同步；已完成结果由 fresh 复用。
    for key, default in {"processed": [], "synced": 0, "retry": 0}.items():
        state.setdefault(key, default)
    op = db.scalar(select(Operator).where(Operator.username == task.started_by))
    if op is None:
        raise ValueError("任务操作者不存在")
    enabled = selected.google_mode != "off" and places_credentials.configured()
    # 首次检查整个选定范围。后续检查点只读下一小组，避免每处理两家就反复加载整批来源原文。
    pending = state.pop("pending_ids", None)
    if pending is None:
        members = service.list_leads(db, batch.id, None, None, 0, lead_ids=task.scope_ids)
        for member in members:
            apply_saved(member)
        db.commit()
        processed = set(state["processed"])
        leads = [x for x in members if str(x.id) not in processed and not fresh(x, selected.stale_days)]
        pending = [str(x.id) for x in leads]
        # 首次取得的 Overture 联系方式可先入库，不必等数百家 Google 查询结束。
        # 将更新的旧 Google 候选等查询返回后统一处理，避免先采用过期号码。
        refreshing = set(pending) if enabled else set()
        reusable, awaiting_google = [], []
        for member in members:
            if str(member.id) in processed:
                continue
            raw = member.raw or {}
            if str(member.id) in refreshing:
                if raw.get("overture"):
                    awaiting_google.append(member)
            elif raw.get("overture") or raw.get("source_sync"):
                reusable.append(member)
        source_import.count(state, source_import.saved_sources(db, reusable))
        source_import.count(state, source_import.saved_sources(db, awaiting_google, overture_only=True))
    else:
        members = service.list_leads(db, batch.id, None, None, 0, lead_ids=pending[:2])
        leads = [x for x in members if not fresh(x, selected.stale_days)]
    if not enabled:
        return {**state, "done": True, "note": "Google 补充未启用或未配置；名单可以使用"}
    for index, lead in enumerate(leads[:2]):
        if cancelled(db, task.id):
            break
        try:
            imported = sync_one(db, lead, op, str(task.id))
            if imported:
                source_import.count(state, imported)
            state["synced"] += 1
        except google.PlacesError as exc:
            db.rollback()
            state["retry"] += 1
            if exc.status in (429, 503):
                return {
                    **state,
                    "done": True,
                    "remaining": len(pending) - index,
                    "note": "Google 暂停补充：" + str(exc) + "；名单可用，稍后再次同步资料将接续未完成门店",
                }
        state["processed"] = [*state["processed"], str(lead.id)]
    if len(pending) > 2:
        state["pending_ids"] = pending[2:]
    return {**state, "remaining": max(0, len(pending) - 2), "done": len(pending) <= 2}
