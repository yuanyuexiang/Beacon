"""名单销售视图摘要：批量读取，避免逐店请求文件和联系方式。"""

import uuid
from collections import Counter, defaultdict
from typing import Any
from urllib.parse import urlparse

from sqlalchemy import func, select
from sqlalchemy.dialects.postgresql import distinct_on
from sqlalchemy.orm import Session, load_only

from app.modules.leads.models import Lead
from app.modules.menus.models import FetchStatus, MenuAnalysis, MenuAsset
from app.modules.sales.contact_visibility import visible_contacts
from app.modules.sales.models import ChannelEligibility


def current_contacts(db: Session, identities: list[uuid.UUID]) -> list[ChannelEligibility]:
    rows = db.scalars(
        select(ChannelEligibility)
        .where(ChannelEligibility.lead_id.in_(identities))
        .options(
            load_only(
                ChannelEligibility.id,
                ChannelEligibility.lead_id,
                ChannelEligibility.channel,
                ChannelEligibility.contact_ref,
                ChannelEligibility.reviewed_by,
                ChannelEligibility.eligibility,
                ChannelEligibility.contact_usable,
                ChannelEligibility.created_at,
            )
        )
        .order_by(ChannelEligibility.channel)
    )
    return visible_contacts(rows)


def summarize(db: Session, identities: list[uuid.UUID]) -> tuple[dict[uuid.UUID, dict], Counter[uuid.UUID]]:
    result: dict[uuid.UUID, dict[str, Any]] = {
        identity: {"menu_status": "missing", "channels": []} for identity in identities
    }
    counts: Counter[uuid.UUID] = Counter()
    if not identities:
        return result, counts
    for row in current_contacts(db, identities):
        lead_id = row.lead_id
        counts[lead_id] += 1
        name = row.channel.value
        if name == "other_social":
            host = (urlparse(row.contact_ref or "").hostname or "").lower().removeprefix("www.")
            platforms = {"x.com": "X", "twitter.com": "X", "youtube.com": "YouTube", "youtu.be": "YouTube"}
            name = next((v for k, v in platforms.items() if host == k or host.endswith("." + k)), host or "平台待确认")
        if name not in result[lead_id]["channels"]:
            result[lead_id]["channels"].append(name)
    contact_updates = dict(
        db.execute(
            select(ChannelEligibility.lead_id, func.max(ChannelEligibility.updated_at))
            .where(ChannelEligibility.lead_id.in_(identities))
            .group_by(ChannelEligibility.lead_id)
        ).all()
    )
    assets = list(db.scalars(select(MenuAsset).where(MenuAsset.lead_id.in_(identities))))
    analyses = db.scalars(
        select(MenuAnalysis)
        .where(MenuAnalysis.asset_id.in_([a.id for a in assets]))
        .options(
            load_only(
                MenuAnalysis.asset_id,
                MenuAnalysis.updated_at,
                MenuAnalysis.created_at,
                MenuAnalysis.status,
                MenuAnalysis.review_state,
                MenuAnalysis.input_sha256,
            )
        )
        .ext(distinct_on(MenuAnalysis.asset_id))
        .order_by(MenuAnalysis.asset_id, MenuAnalysis.version.desc())
    )
    latest: dict[uuid.UUID, MenuAnalysis] = {}
    for item_analysis in analyses:
        latest.setdefault(item_analysis.asset_id, item_analysis)
    rank = {
        "missing": 0,
        "failed": 1,
        "fetching": 2,
        "obtained": 3,
        "analysis_failed": 3,
        "analyzing": 4,
        "needs_review": 5,
        "reviewed": 6,
    }
    grouped: dict[uuid.UUID, list[MenuAsset]] = defaultdict(list)
    for asset in assets:
        grouped[asset.lead_id].append(asset)
        state = "failed" if asset.fetch_status == FetchStatus.failed else "fetching"
        if asset.fetch_status == FetchStatus.fetched:
            state = "obtained"
            latest_analysis = latest.get(asset.id)
            if latest_analysis:
                if latest_analysis.status in {"succeeded", "needs_review"}:
                    state = "reviewed" if latest_analysis.review_state == "reviewed" else "needs_review"
                elif latest_analysis.status == "failed":
                    state = "analysis_failed"
                elif latest_analysis.status in {"pending", "running"}:
                    state = "analyzing"
        previous = result[asset.lead_id]["menu_status"]
        if rank[state] > rank[previous]:
            result[asset.lead_id]["menu_status"] = state
    for lead in db.scalars(select(Lead).where(Lead.id.in_(identities))):
        summary = result[lead.id]
        raw = lead.raw or {}
        review = raw.get("website_research") or {}
        scan = raw.get("contacts_scan") or {}
        research = raw.get("auto_research") or {}
        own = grouped[lead.id]
        fetched = [a for a in own if a.fetch_status == FetchStatus.fetched]
        current = [latest[a.id] for a in fetched if a.id in latest and latest[a.id].input_sha256 == a.sha256]
        website = "done" if lead.website else "pending"
        contact = "done" if summary["channels"] else "failed" if scan.get("pages_failed") else "pending"
        menu = (
            "done"
            if fetched
            else "failed"
            if any(a.fetch_status == FetchStatus.failed for a in own)
            else "running"
            if own
            else "pending"
        )
        if (
            not own
            and research.get("status") == "needs_review"
            and research.get("message") == "未发现菜单，需要人工补充"
        ):
            menu = "not_found"
        analysis = "pending"
        if current:
            if any(a.status in {"pending", "running"} for a in current):
                analysis = "running"
            elif any(a.status == "failed" for a in current):
                analysis = "failed"
            elif len(current) == len(fetched) and all(a.status in {"succeeded", "needs_review"} for a in current):
                analysis = "done"
        # Record updates include failed attempts; do not label them successful enrichment.
        updates = [lead.updated_at]
        if contact_updates.get(lead.id):
            updates.append(contact_updates[lead.id])
        updates.extend(a.updated_at for a in own)
        updates.extend(latest[a.id].updated_at for a in own if a.id in latest)
        summary["updated_at"] = max(updates).isoformat()
        summary["activity_times"] = {
            "website": (raw.get("source_sync") or {}).get("fetched_at") or review.get("checked_at"),
            "contacts": scan.get("at"),
            "menus": max((a.fetched_at for a in fetched if a.fetched_at), default=None),
            "analysis": max((a.created_at for a in current), default=None),
        }
        summary["activity_times"] = {
            key: value.isoformat() if hasattr(value, "isoformat") else value
            for key, value in summary["activity_times"].items()
        }
        summary["completeness"] = {"website": website, "contacts": contact, "menus": menu, "analysis": analysis}
    return result, counts
