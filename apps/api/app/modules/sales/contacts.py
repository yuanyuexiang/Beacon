"""从已保存来源直接记录联系方式，也可显式读取官网补查。
记录只表示“找到了这个联系方式及其来源”：新记录的可用性与准入保持 unknown，可逐条预览确认。原审核结果保留。"""

import hashlib
import json
import threading
import uuid
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta
from typing import Any
from urllib.parse import urlparse

import httpx
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.integrations import website_contacts as wc
from app.integrations.overture import normalized_emails
from app.integrations.social_profiles import identity, is_social_url
from app.modules.leads.entity import site_fetch
from app.modules.leads.models import Lead
from app.modules.sales import contact_ranking, service
from app.modules.sales.contact_visibility import effective_eligibility, invalid_profile, manual_target, visible_contacts
from app.modules.sales.models import Channel, ChannelEligibility, ContactUsable, Eligibility

KIND_CHANNEL = {
    "email": Channel.email,
    "phone": Channel.phone,
    "whatsapp": Channel.whatsapp,
    "instagram": Channel.instagram,
    "facebook": Channel.facebook,
    "tiktok": Channel.tiktok,
    "x": Channel.other_social,
    "linkedin": Channel.linkedin,
    "youtube": Channel.other_social,
    "contact_form": Channel.contact_form,
}
KIND_ORDER = list(KIND_CHANNEL)
NOTICE = (
    "AI 推荐依据官网原文判断归属与用途，不代表联系方式有效或已获准触达。"
    "默认展示全部候选，证据不足的邮箱也会保留。请核对所属门店后再选择。"
)


SCAN_WORKERS = 8  # 批量时同时读多少个站点
SOURCE_SCAN_VERSION = 3  # 旧网页缓存不含扩展的邮箱提取结果。
SOURCE_PREFIX = "来源同步 · "


def scan_website(website: str, web_transport: httpx.BaseTransport | None = None) -> dict[str, Any]:
    """读一个官网并提取联系方式。只有网络访问，不接触数据库，可在线程里调用。"""
    if is_social_url(website):
        return {"url": website, "pages": [], "contacts": [], "identity_documents": []}
    return wc.scan(website, site_fetch(web_transport))


def scan_websites(urls: list[str]) -> dict[str, dict[str, Any] | Exception]:
    """并行读多个官网：不同站点同时进行；同一主机的多个地址排队，不对单个站点并发加压；相同地址只读一次。
    单个站点出错不影响其余，错误作为该地址的结果返回。"""
    unique = list(dict.fromkeys(url for url in urls if not is_social_url(url)))
    if not unique:
        return {}
    locks = {(urlparse(u).hostname or u).lower(): threading.Lock() for u in unique}

    def one(url: str) -> dict[str, Any] | Exception:
        with locks[(urlparse(url).hostname or url).lower()]:
            try:
                return scan_website(url)
            except Exception as e:
                return e

    with ThreadPoolExecutor(max_workers=min(SCAN_WORKERS, len(unique))) as pool:
        return dict(zip(unique, pool.map(one, unique), strict=True))


def _places(lead: Lead) -> list[dict]:
    record = (lead.raw or {}).get("source_sync")
    rows = record.get("candidates") if isinstance(record, dict) else None
    return [p for p in rows if isinstance(p, dict)] if isinstance(rows, list) else []


def _overture(lead: Lead) -> dict:
    ov = (lead.raw or {}).get("overture")
    return ov if isinstance(ov, dict) and ov.get("matched") is True else {}


def _strings(values: list | None) -> list[str]:
    if not isinstance(values, list):
        return []
    return [v.strip() for v in values if isinstance(v, str) and v.strip()]


def _google_current(lead: Lead) -> bool:
    """旧记录没有指纹时沿用历史规则。门店身份已变时不自动采用旧 Google 联系值。"""
    from app.modules.leads.google_places import _fingerprint

    raw = lead.raw or {}
    if not isinstance(raw.get("google_places_link") or {}, dict):
        return False
    record = raw.get("source_sync")
    fingerprint = record.get("fingerprint") if isinstance(record, dict) else None
    return not fingerprint or (isinstance(raw.get("manual_entry", {}), dict) and fingerprint == _fingerprint(lead))


def _linked_place_id(lead: Lead) -> str | None:
    link = (lead.raw or {}).get("google_places_link")
    return link.get("place_id") if isinstance(link, dict) else None


def website_sources(lead: Lead, *, include_stale: bool = False) -> list[str]:
    """Current/manual website first, then distinct source websites; never rewrite the lead."""
    urls = [lead.website]
    google = [c.get("website") for c in _places(lead)]
    if include_stale or _google_current(lead):
        urls += google
    elif lead.website_source == "Google Places 来源同步" or (not lead.website_source and lead.website in google):
        urls.clear()
    urls += _strings(_overture(lead).get("websites"))
    unique: dict[str, str] = {}
    for url in urls:
        if not isinstance(url, str):
            continue
        try:
            parsed = urlparse(url)
        except ValueError:
            continue
        if parsed.scheme not in {"http", "https"} or not parsed.hostname or parsed.username is not None:
            continue
        key = parsed.netloc.lower() + parsed.path.rstrip("/") + ("?" + parsed.query if parsed.query else "")
        unique.setdefault(key, url)
    return list(unique.values())


def crawl_sources(lead: Lead) -> list[str]:
    """社媒主页作为直接联系值保留，不占用四个官网回退名额。"""
    return [url for url in website_sources(lead) if not is_social_url(url)][:4]


def source_signature(lead: Lead) -> str | None:
    """批量和单店共享可查来源。首选官网不变时也要识别新增的备选官网、电话或社媒。"""
    ov = _overture(lead)
    places = _places(lead)
    urls = [url for url in website_sources(lead, include_stale=True) if not is_social_url(url) or wc.classify_link(url)]
    phones = _strings([c.get("phone") for c in places])
    phones.extend(_strings(ov.get("phones")))
    socials = [url for url in _strings(ov.get("socials")) if wc.classify_link(url)]
    emails = normalized_emails(ov.get("emails"))
    if not (urls or phones or socials or emails):
        return None
    data = [
        urls,
        phones,
        socials,
        [(c.get("place_id"), c.get("postcode_match"), c.get("phone")) for c in places],
        _linked_place_id(lead),
    ]
    if emails:  # 无有效来源邮箱时保留旧签名，避免让已查过的官网集体过期。
        data.append(emails)
    return hashlib.sha256(json.dumps(data, ensure_ascii=False).encode()).hexdigest()


def _source_phone(value: object) -> str | None:
    if not isinstance(value, str):
        return None
    number = service.uk_phone_ref(value) or value.strip()
    return number if len(number) <= 256 and manual_target("phone", number) else None


def _place_phones(lead: Lead) -> list[tuple[str, str, bool]]:
    """保留各地点的候选。号码冲突时，仅自动采用明确关联或唯一邮编匹配的地点。"""
    if not _google_current(lead):
        return []
    linked = _linked_place_id(lead)
    numbers = []
    for place in _places(lead):
        if number := _source_phone(place.get("phone")):
            numbers.append((place, number))
    matched = {phone for place, phone in numbers if place.get("postcode_match")}
    conflict = len({phone for _, phone in numbers}) > 1
    approved = {
        phone
        for place, phone in numbers
        if (place.get("place_id") == linked if linked else not conflict or matched == {phone})
    }
    return [
        (
            phone,
            f"Google Places:{place['place_id']}" if place.get("place_id") else "Google Places",
            phone not in approved,
        )
        for place, phone in numbers
    ]


def cached_scan(lead: Lead, url: str) -> dict[str, Any] | None:
    saved = ((lead.raw or {}).get("contact_source_scans") or {}).get(url) or {}
    if is_social_url(url) or saved.get("version") != SOURCE_SCAN_VERSION:
        return None
    try:
        if service.now() - datetime.fromisoformat(saved["at"]) > timedelta(hours=1):
            return None
        scan = saved["scan"]
        if scan.get("pages") and all(p.get("ok") for p in scan["pages"]):
            return dict(scan)
    except (KeyError, ValueError, TypeError):
        pass
    return None


def scan_sources(
    lead: Lead,
    primary: dict[str, Any] | None = None,
    *,
    refresh: bool = False,
    email_usable: Callable[[str], bool] | None = None,
) -> tuple[dict[str, Any] | None, dict]:
    scans: dict[str, Any] = {}
    combined: dict[str, Any] = {"url": lead.website, "pages": [], "contacts": [], "identity_documents": []}
    complete = False
    email_found = False
    sources = crawl_sources(lead)
    for index, url in enumerate(sources):
        scan = None if refresh else cached_scan(lead, url)
        if complete and email_found and scan is None:
            continue
        saved = ((lead.raw or {}).get("contact_source_scans") or {}).get(url) or {}
        cached_at = saved.get("at") if scan else None
        # 先前主站失败时读全的备用站点，主站恢复后仍保留其已缓存的联系方式。
        email_only = complete and (scan is None or saved.get("email_only", False))
        if scan is None:
            try:
                scan = dict(primary) if url == lead.website and primary is not None else scan_website(url)
            except Exception as exc:
                scan = {
                    "url": url,
                    "pages": [{"url": url, "ok": False, "error": str(exc)[:300]}],
                    "contacts": [],
                    "identity_documents": [],
                }
        # 预读结果也先过滤，避免只含平台导航的页面阻止回退到其他官网。
        scan["contacts"] = [
            c
            for c in scan.get("contacts") or []
            if not invalid_profile(KIND_CHANNEL[c["kind"]], c["value"]) and not is_social_url(c["page_url"])
        ]
        scan["identity_documents"] = [d for d in scan.get("identity_documents") or [] if not is_social_url(d["url"])]
        scans[url] = {"version": SOURCE_SCAN_VERSION, "at": cached_at or service.now().isoformat(), "scan": scan}
        emails = [c for c in scan["contacts"] if c["kind"] == "email"]
        if email_only:
            scans[url]["email_only"] = True
            # 主站已有联系方式，新增的补查来源只补邮箱，不引入其它号码、社媒主页或公司主体。
            combined["contacts"].extend(emails)
            combined["pages"].extend({k: v for k, v in p.items() if k != "social_profile"} for p in scan["pages"])
        else:
            combined["contacts"].extend(scan["contacts"])
            combined["pages"].extend(scan["pages"])
            combined["identity_documents"].extend(
                {**doc, "id": f"source{index}_{doc['id']}"} for doc in scan["identity_documents"]
            )
        if not email_found and index + 1 < len(sources):
            email_found = any(email_usable is None or email_usable(c["value"]) for c in emails)
        if scan["contacts"] and scan["pages"] and all(p.get("ok") for p in scan["pages"]):
            complete = True
    return (combined if scans else None), scans


def contact_key(channel: str, value: str) -> tuple[str, str]:
    """按渠道匹配同一联系值，保留原始格式和既有审核。"""
    if channel in ("phone", "whatsapp"):
        value = service.uk_phone_ref(value) or value.strip()
    return channel, identity(channel, value)


def suppression_key(value: str) -> str:
    """批量投影按与单条拒收检查相同的方式合并邮箱、电话及社媒别名。"""
    value = value.strip()
    if "@" in value and "://" not in value:
        return value.lower()
    return service.uk_phone_ref(value) or identity("other_social", value)


def _recorded(db: Session, lead_id: uuid.UUID) -> dict[tuple[str, str], ChannelEligibility]:
    rows = db.scalars(select(ChannelEligibility).where(ChannelEligibility.lead_id == lead_id)).all()
    return {contact_key(row.channel.value, row.contact_ref): row for row in visible_contacts(rows) if row.contact_ref}


def _merged_candidates(
    lead: Lead, website: dict[str, Any] | None, *, overture_only: bool = False
) -> list[dict[str, Any]]:
    """来源同步和官网查找共用解析、归并与冲突规则，保留每一份独立来源。"""
    found: dict[tuple[str, str], dict[str, Any]] = {}

    def add(kind: str, value: str, source_type: str, ref: str) -> dict[str, Any]:
        cur = found.setdefault(
            contact_key(kind, value),
            {
                "id": contact_ranking.candidate_id(kind, value),
                "kind": kind,
                "channel": KIND_CHANNEL[kind].value,
                "value": value,
                "sources": [],
                "evidence": [],
            },
        )
        if not any(s["type"] == source_type and s["ref"] == ref for s in cur["sources"]):
            cur["sources"].append({"type": source_type, "ref": ref})
        return cur

    # A source website may itself be a social profile, not an HTML contact page.
    if not overture_only:
        for url in website_sources(lead):
            if hit := wc.classify_link(url):
                add(*hit, "website", url)

    if website:
        for page in website["pages"]:
            if page.get("social_profile") and (hit := wc.classify_link(page["social_profile"])):
                add(*hit, "website", page["url"])
        for c in website["contacts"]:
            cur = add(c["kind"], c["value"], "website", c["page_url"])
            for evidence in c.get("evidence") or []:
                if evidence not in cur["evidence"]:
                    cur["evidence"].append(evidence)
                    add(c["kind"], c["value"], "website", evidence["page_url"])

    ov = _overture(lead)
    if ov:
        ref = f"overture:{ov['place_id']}" if ov.get("place_id") else "Overture"
        if ov.get("similarity") is not None and ov.get("distance_m") is not None:
            ref += f"（名称相似度 {ov['similarity']}，距离 {ov['distance_m']} 米）"
        for email in normalized_emails(ov.get("emails")):
            add("email", email, "overture", ref)
        for phone in _strings(ov.get("phones")):
            if number := _source_phone(phone):
                add("phone", number, "overture", ref)
        profiles = _strings(ov.get("socials"))
        profiles.extend(url for url in _strings(ov.get("websites")) if is_social_url(url))
        for url in profiles:
            hit = wc.classify_link(url)
            if hit:
                add(*hit, "overture", ref)

    if not overture_only:
        for phone, source, ambiguous in _place_phones(lead):
            candidate = add("phone", phone, "google_places", source)
            if ambiguous and all(s["type"] == "google_places" for s in candidate["sources"]):
                candidate["requires_source_review"] = True

    return sorted(found.values(), key=lambda c: KIND_ORDER.index(c["kind"]))


def source_candidates(lead: Lead, *, overture_only: bool = False) -> list[dict[str, Any]]:
    """只解析本店已有来源字段，不访问网页、模型或数据库，不改写来源。"""
    return _merged_candidates(lead, None, overture_only=overture_only)


def find_contacts(db: Session, lead: Lead, website_scan: dict[str, Any] | None = None) -> dict[str, Any]:
    """只读：不写库。官网抓取失败只记录在 website.pages。website_scan 为已读好的官网结果（批量并行时传入）。"""
    recorded = _recorded(db, lead.id)

    def usable_email(address: str) -> bool:
        row = recorded.get(contact_key("email", address))
        if row and (effective_eligibility(row) == Eligibility.blocked or row.contact_usable == ContactUsable.invalid):
            return False
        return service.is_suppressed(db, lead.id, address) is None

    website, source_scans = scan_sources(lead, website_scan, email_usable=usable_email)
    out = _merged_candidates(lead, website)
    if website:
        del website["contacts"]
    for c in out:
        row = recorded.get(contact_key(c["channel"], c["value"]))
        if row and row.contact_ref:
            # 等价主页沿用已记录的原值，人工核对、渠道准入和历史引用继续精确绑定。
            c["value"] = row.contact_ref
            c["id"] = contact_ranking.candidate_id(c["kind"], row.contact_ref)
        c["assessment"] = contact_ranking.stored(lead, c["channel"], c["value"]) or contact_ranking.pending()
        c["personal"] = c["kind"] == "email" and wc.is_personal_email(c["value"])
        c["mobile"] = c["kind"] in ("phone", "whatsapp") and c["value"].startswith("+447")
        c["recorded"] = row is not None
        c["eligibility"] = effective_eligibility(row).value if row else None
        c["contact_usable"] = row.contact_usable.value if row else None
        c["suppressed"] = service.is_suppressed(db, lead.id, c["value"]) is not None
    return {
        "checked_at": service.now().isoformat(),
        "website": website,
        "candidates": out,
        "notice": NOTICE,
        "source_scans": source_scans,
    }


def _source_note(candidate: dict) -> str:
    return "；".join(f"官网 {s['ref']}" if s["type"] == "website" else s["ref"] for s in candidate["sources"])


def _new_contact(lead_id: uuid.UUID, channel: Channel, value: str, source: str | None) -> ChannelEligibility:
    return ChannelEligibility(
        lead_id=lead_id,
        channel=channel,
        contact_ref=value,
        contact_source=(source or "")[:256] or None,
        contact_collected_at=service.now(),
        contact_usable=ContactUsable.unknown,
        eligibility=Eligibility.unknown,
    )


def materialize(db: Session, lead: Lead, *, locked: bool = False, overture_only: bool = False) -> dict[str, Any]:
    """只新增本店已存来源中的有效联系值。调用方提交事务，不写官网查找或 AI 记录。

    locked=True 仅供已在当前事务内锁定并读取最新门店的批量调用方使用。
    """
    if not locked:
        current = db.scalar(
            select(Lead).where(Lead.id == lead.id).with_for_update().execution_options(populate_existing=True)
        )
        if current is None:
            raise ValueError("门店已不存在，请刷新后重试")
        lead = current
    candidates = source_candidates(lead, overture_only=overture_only)
    created = 0
    unconfirmed: list[str] = []
    if candidates and not lead.screening_class.value.startswith("excluded"):
        existing = set(_recorded(db, lead.id))
        pending = []
        for c in candidates:
            channel, value = c["channel"], c["value"]
            key = contact_key(channel, value)
            if key in existing or len(value) > 256 or not manual_target(channel, value):
                continue
            if service.is_suppressed(db, lead.id, value):
                continue
            if c.get("requires_source_review"):
                unconfirmed.append(value)
                continue
            pending.append(_new_contact(lead.id, Channel(channel), value, SOURCE_PREFIX + _source_note(c)))
            existing.add(key)
        if pending:
            db.add_all(pending)
            db.flush()
            created = len(pending)
    return {
        "found": len(candidates),
        "created": created,
        "skipped": len(candidates) - created,
        "unconfirmed_phones": unconfirmed,
    }


def record_contacts(db: Session, lead_id: uuid.UUID, items: list[dict[str, Any]]) -> dict[str, int]:
    """把人工勾选的联系方式记为渠道准入行：只新增，已存在的（含已审核过的）一律跳过，不改其状态。"""
    created = skipped = 0
    db.scalar(select(Lead.id).where(Lead.id == lead_id).with_for_update())
    existing = set(_recorded(db, lead_id))
    for item in items:
        channel, ref = Channel(item["channel"]), item["contact_ref"].strip()
        key = contact_key(channel.value, ref)
        if (
            not ref
            or key in existing
            or invalid_profile(channel.value, ref)
            or (channel in (Channel.email, Channel.phone, Channel.whatsapp) and service.is_suppressed(db, lead_id, ref))
        ):
            skipped += 1
            continue
        db.add(_new_contact(lead_id, channel, ref, item.get("contact_source")))
        db.flush()
        existing.add(key)
        created += 1
    return {"created": created, "skipped": skipped}


def preserve_partial_review(lead: Lead, found: dict, meta: dict) -> None:
    """A failed read is not evidence that a previously verified contact disappeared."""
    pages = (found.get("website") or {}).get("pages") or []
    prior = (lead.raw or {}).get("contact_review") or {}
    if not any(not page.get("ok") for page in pages) or prior.get("website") != lead.website:
        return
    current = {contact_key(c["channel"], c["value"]): c for c in found["candidates"]}
    for old in prior.get("candidates", []):
        channel, value = old["channel"], old["value"]
        if invalid_profile(channel, value):
            continue
        # 社媒页面的正文及页脚不能作为门店证据。来源主页已在本轮直接识别。
        if any(is_social_url(e.get("page_url", "")) for e in old.get("evidence") or []):
            continue
        sources = [
            s for s in old.get("sources") or [] if s.get("type") != "website" or not is_social_url(s.get("ref", ""))
        ]
        if not sources:
            continue
        key = contact_key(channel, value)
        new = current.get(key)
        if new and (new.get("evidence") or new["value"] != value):
            continue
        saved = {
            **old,
            **(new or {}),
            "sources": sources,
            "evidence": old.get("evidence") or [],
            "assessment": {**old["assessment"]},
        }
        saved["assessment"]["confirmed_at"] = saved["assessment"].get("confirmed_at") or prior.get("checked_at")
        saved["refresh_warning"] = "本次官网读取不完整，保留上次证据及核验时间"
        if new:
            sources.extend(s for s in new["sources"] if s not in sources)
            found["candidates"].remove(new)
        found["candidates"].append(saved)
        current[key] = saved
    meta["read_warning"] = "本次官网读取不完整，既有证据保留；未找到新证据不代表联系方式失效"


def review_contacts(db: Session, lead: Lead, website_scan: dict[str, Any] | None = None) -> dict[str, Any]:
    """显式 AI 操作，保存推荐证据，网络期间发生门店修改则不落档。"""
    from app.modules.leads import website_review
    from app.modules.leads.google_places import _lead

    original = website_review.snapshot(lead), source_signature(lead)
    found = find_contacts(db, lead, website_scan)
    meta = contact_ranking.rank(lead, found)
    from app.modules.leads import policy
    from app.modules.sales import admission

    selected = policy.current(db)
    prepared = admission.prepare(lead, found, selected)
    locked = _lead(db, lead.id, lock=True)
    if (website_review.snapshot(locked), source_signature(locked)) != original:
        raise ValueError("查找期间门店或官网发生变化，已保留最新资料，请重新查找")
    preserve_partial_review(locked, found, meta)
    found["ai"] = meta
    for c in found["candidates"]:
        manual = contact_ranking.manual_assessment(locked, c["channel"], c["value"])
        if manual:
            c["assessment"] = manual
    found["candidates"].sort(key=lambda c: contact_ranking.RANK[c["assessment"]["recommendation"]])
    locked.raw = {
        **(locked.raw or {}),
        "contact_review": {**meta, "website": locked.website, "candidates": found["candidates"]},
        "contact_source_scans": found.get("source_scans") or {},
    }
    found["admission"] = admission.apply(db, locked, prepared, admission.policy_stamp(selected))
    return found


def collect(db: Session, lead: Lead, website_scan: dict[str, Any] | None = None) -> dict[str, Any]:
    """保存未拒收的来源联系方式。冲突地点电话待人工核对，AI 只排序，不决定是否展示。"""
    found = review_contacts(db, lead, website_scan)
    items, held, unconfirmed = [], 0, []
    for c in found["candidates"]:
        if c["recorded"] or c["suppressed"] or service.is_suppressed(db, lead.id, c["value"]):
            continue
        if c.get("requires_source_review"):
            unconfirmed.append(c["value"])
            continue
        if c["assessment"]["recommendation"] != "recommended":
            held += 1
        items.append({"channel": c["channel"], "contact_ref": c["value"], "contact_source": _source_note(c)})
    result = record_contacts(db, lead.id, items) if items else {"created": 0, "skipped": 0}
    from app.modules.sales import admission

    auto = admission.apply(db, lead)
    pages = (found["website"] or {}).get("pages") or []
    scan = {
        "at": found["checked_at"],
        "found": len(found["candidates"]),
        "with_email": any(c["kind"] == "email" for c in found["candidates"]),
        "with_phone": any(c["kind"] == "phone" for c in found["candidates"]),
        "with_social": any(
            c["kind"] in {"facebook", "instagram", "linkedin", "tiktok", "youtube", "x", "whatsapp"}
            for c in found["candidates"]
        ),
        "recorded": result["created"],
        "held_for_review": held,
        "unconfirmed_phones": unconfirmed,
        "source_signature": source_signature(lead),
        "pages_ok": sum(1 for p in pages if p["ok"]),
        "pages_failed": sum(1 for p in pages if not p["ok"]),
        "website": lead.website,
        "ai_status": found["ai"]["status"],
        "ai_reason": found["ai"]["reason"],
        "auto_admission": auto,
        "ranking_version": contact_ranking.VERSION,
        "recommended": sum(c["assessment"]["recommendation"] == "recommended" for c in found["candidates"]),
        "page_errors": [{"url": p["url"], "error": p.get("error") or "页面读取失败"} for p in pages if not p["ok"]],
    }
    lead.raw = {**(lead.raw or {}), "contacts_scan": scan}
    return scan


def recheck_number(db: Session, lead: Lead, contact_id: uuid.UUID) -> dict:
    """按需更新指定号码的归属，不修改同意或筛查记录。"""
    from app.integrations import ai_runtime
    from app.modules.leads import policy, website_review
    from app.modules.leads.google_places import _lead
    from app.modules.sales import admission

    def pending(reason: str) -> dict:
        return {"ai": {"status": "needs_review", "reason": reason}, "admission": None}

    def eligible(row: ChannelEligibility) -> bool:
        return (
            row.channel in {Channel.phone, Channel.whatsapp}
            and bool(row.contact_ref)
            and row.eligibility == Eligibility.unknown
            and row.contact_usable != ContactUsable.invalid
            and not row.conditions
            and not contact_ranking.manual_assessment(lead, row.channel, row.contact_ref)
            and policy.current(db).auto_admission_enabled
            and not service.is_suppressed(db, lead.id, row.contact_ref)
            and admission.stale_reason(db, lead, row) in {admission.EXPIRED_EVIDENCE, admission.EXPIRED_REVIEW}
        )

    query = select(ChannelEligibility).where(ChannelEligibility.lead_id == lead.id, ChannelEligibility.id == contact_id)
    row = db.scalar(query)
    if not row:
        raise ValueError("联系方式已变化，请重新选择")
    if not eligible(row):
        return pending("该号码无需自动更新或需要人工核对")
    if not ai_runtime.available() or not crawl_sources(lead):
        return pending("缺少可核验的官网或 AI 服务暂不可用")
    original = (website_review.snapshot(lead), row.updated_at, lead.updated_at, policy.current(db).admission_valid_days)
    found = find_contacts(db, lead)
    selected = [c for c in found["candidates"] if c["channel"] == row.channel and c["value"] == row.contact_ref]
    if not selected or not selected[0]["evidence"]:
        return pending("官网未提供该号码的可核对原文")
    found["candidates"] = selected
    meta = contact_ranking.rank(lead, found)
    candidate = selected[0]
    assessment = candidate["assessment"]
    if meta["status"] != "completed" or not assessment.get("citations") or assessment["recommendation"] == "review":
        return pending("本次未能确认号码归属，已保留上次核验记录")

    # 读官网和模型期间不持有行锁，写入前复查并发编辑、人工确认和拒收。
    lead = _lead(db, lead.id, lock=True)
    current = db.scalar(query.with_for_update().execution_options(populate_existing=True))
    if (
        not current
        or original
        != (website_review.snapshot(lead), current.updated_at, lead.updated_at, policy.current(db).admission_valid_days)
        or not eligible(current)
    ):
        return pending("核验期间门店或联系方式已变化，请重新检查")
    prior = (lead.raw or {}).get("contact_review") or {}
    if prior and (
        prior.get("website") != lead.website
        or prior.get("version") not in {contact_ranking.VERSION, "contact-ranking-1"}
    ):
        return pending("官网或核验版本已变化，请在门店资料中重新查找联系方式")
    # 保留其他候选的证据及整家核验时间，不能由一个号码刷新整家准入。
    others = [
        c for c in prior.get("candidates", []) if (c["channel"], c["value"]) != (current.channel, current.contact_ref)
    ]
    review = prior or {**meta, "website": lead.website}
    lead.raw = {**(lead.raw or {}), "contact_review": {**review, "candidates": [*others, candidate]}}
    return {"ai": meta, "admission": admission.apply(db, lead, contact_id=contact_id)}
