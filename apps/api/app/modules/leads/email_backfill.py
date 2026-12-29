"""显式补查官网邮箱。只新增待核对地址，不运行 AI、重评准入或覆盖整店联系方式快照。"""

import uuid
from collections.abc import Callable, Iterable, Iterator
from typing import Any

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.modules.leads.models import BatchLead, Lead
from app.modules.sales import contacts, service
from app.modules.sales.models import Channel, ChannelEligibility, Suppression, SuppressionScope

PHASE = "email_backfill"


def missing_email():
    """缺邮箱按是否保存了非空地址判断，不因被禁用、拒收或未核验而改为缺失。"""
    return (
        ~select(ChannelEligibility.id)
        .where(
            ChannelEligibility.lead_id == Lead.id,
            ChannelEligibility.channel == Channel.email,
            func.trim(ChannelEligibility.contact_ref) != "",
        )
        .exists()
    )


def eligible(db: Session, batch_id: uuid.UUID, ids: Iterable[uuid.UUID]) -> Iterator[Lead]:
    """仅在冻结的名单范围内安排缺少邮箱且有独立官网来源的门店。"""
    stopped = select(Suppression.id).where(Suppression.lead_id == Lead.id, Suppression.scope == SuppressionScope.lead)
    query = (
        select(Lead)
        .join(BatchLead, Lead.id == BatchLead.lead_id)
        .where(BatchLead.batch_id == batch_id, Lead.id.in_(ids), missing_email(), ~stopped.exists())
        .execution_options(populate_existing=True, yield_per=100)
    )
    for lead in db.scalars(query):
        if not lead.screening_class.value.startswith("excluded") and contacts.crawl_sources(lead):
            yield lead


def _source(lead: Lead) -> tuple:
    return lead.name, lead.address, lead.postcode, lead.website, tuple(contacts.crawl_sources(lead))


def collect(
    db: Session,
    batch_id: uuid.UUID,
    lead_id: uuid.UUID,
    previous: dict | None = None,
    should_stop: Callable[[], bool] | None = None,
) -> dict[str, Any]:
    def skip() -> dict[str, Any]:
        # 部分页面失败但已补到邮箱，重试时保留该任务原先的新增数与读取记录。
        if previous and previous.get("recorded"):
            return {**previous, "skipped": True}
        return {"skipped": True, "found": 0, "recorded": 0, "with_email": False}

    lead = next(eligible(db, batch_id, [lead_id]), None)
    if not lead:
        return skip()
    original = _source(lead)
    website, _ = contacts.scan_sources(
        lead, refresh=True, email_usable=lambda address: service.is_suppressed(db, lead_id, address) is None
    )
    if not website:
        return skip()
    pages = website["pages"]
    emails = {c["value"]: c["page_url"] for c in website["contacts"] if c["kind"] == "email"}
    # 网络读取不持有写锁。写入前先取得门店锁，再重新读取准入行、批次归属和抑制状态。
    db.scalar(select(Lead.id).where(Lead.id == lead_id).with_for_update())
    current = next(eligible(db, batch_id, [lead_id]), None)
    if not current or _source(current) != original or (should_stop and should_stop()):
        return skip()
    items = [
        {"channel": "email", "contact_ref": address, "contact_source": f"官网 {url}"} for address, url in emails.items()
    ]
    # record_contacts 在门店锁内统一复查每个邮箱的拒收状态和重复记录。
    recorded = contacts.record_contacts(db, lead_id, items)["created"] if items else 0
    return {
        "found": len(emails),
        "with_email": bool(emails),
        "recorded": recorded,
        "skipped": False,
        "pages_ok": sum(bool(p["ok"]) for p in pages),
        "pages_failed": sum(not p["ok"] for p in pages),
        "page_errors": [{"url": p["url"], "error": p.get("error") or "页面读取失败"} for p in pages if not p["ok"]],
    }
