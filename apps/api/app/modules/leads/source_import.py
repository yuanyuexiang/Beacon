"""把当前门店已有的来源资料写入联系方式，不发起网络请求或创建官网查找记录。"""

from collections.abc import Sequence

from sqlalchemy import or_, select
from sqlalchemy.orm import Session

from app.core import audit
from app.modules.leads.models import Lead
from app.modules.sales import contacts

VERSION = 1
CHUNK = 100


def save(db: Session, lead: Lead, *, overture_only: bool = False) -> dict[str, int]:
    """调用方已锁定并重读门店。把版本、冲突号码与新增联系值一起提交，防止重复补录。"""
    result = contacts.materialize(db, lead, locked=True, overture_only=overture_only)
    held = result["unconfirmed_phones"]
    raw = lead.raw or {}
    # 记录真实同步时间，不能把后台补录时间当作最近一次访问来源的时间。
    sources = (
        (("overture", "checked_at"),) if overture_only else (("overture", "checked_at"), ("source_sync", "fetched_at"))
    )
    times = [raw[key].get(field) for key, field in sources if isinstance(raw.get(key), dict)]
    snapshot = {
        "version": VERSION,
        "signature": contacts.source_signature(lead),
        "unconfirmed_phones": held,
        "has_website": bool(contacts.crawl_sources(lead)),
        "at": max((t for t in times if isinstance(t, str)), default=None),
    }
    if (lead.raw or {}).get("source_contacts") != snapshot:
        lead.raw = {**(lead.raw or {}), "source_contacts": snapshot}
    return {"source_contacts_created": result["created"], "source_phones_held": len(held)}


def count(state: dict, result: dict[str, int]) -> None:
    for key, value in result.items():
        state[key] = state.get(key, 0) + value


def saved_sources(
    db: Session, leads: Sequence[Lead], *, historical: bool = False, overture_only: bool = False
) -> dict[str, int]:
    """按门店而非名单补录。先读本机缓存，再按主键顺序加锁、复查，分块提交。"""
    from app.modules.leads import overture_cache

    totals = {"source_contacts_created": 0, "source_phones_held": 0}
    if not leads:
        return totals
    emails = overture_cache.cached_emails(db, leads)
    ids = sorted({lead.id for lead in leads})
    for start in range(0, len(ids), CHUNK):
        query = select(Lead).where(Lead.id.in_(ids[start : start + CHUNK])).order_by(Lead.id)
        if historical:
            query = query.where(_outstanding())
        locked = db.scalars(
            query.with_for_update(skip_locked=historical).execution_options(populate_existing=True)
        ).all()
        chunk = {"source_contacts_created": 0, "source_phones_held": 0}
        restored = 0
        for lead in locked:
            if overture_cache.apply_cached_emails(lead, emails):
                restored += 1
            count(chunk, save(db, lead, overture_only=overture_only))
        if historical and locked:
            audit.record(
                db,
                None,
                "backfill_source_contacts",
                "source_contacts",
                f"v{VERSION}",
                after={**chunk, "leads": len(locked), "restored_email_stores": restored, "version": VERSION},
            )
        db.commit()
        count(totals, chunk)
    return totals


def _outstanding():
    return or_(Lead.raw.has_key("source_sync"), Lead.raw.has_key("overture")) & (
        Lead.raw["source_contacts"]["version"].as_string().is_distinct_from(str(VERSION))
    )


def backfill_next(db: Session) -> bool:
    """已有名单按门店去重，取少量历史资料。中断后从未提交的门店继续。"""
    rows = db.execute(select(Lead.id, Lead.raw["overture"]).where(_outstanding()).order_by(Lead.id).limit(500)).all()
    if not rows:
        return False
    saved_sources(db, [Lead(id=key, raw={"overture": ov}) for key, ov in rows], historical=True)
    return True
