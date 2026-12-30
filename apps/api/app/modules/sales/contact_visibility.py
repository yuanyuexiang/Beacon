"""从历史记录投影当前可选联系方式，不迁移或重绑会话、审批、证据。"""

import json
from collections.abc import Iterable
from datetime import datetime
from urllib.parse import quote, urlsplit
from uuid import UUID

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.integrations.fetcher import FetchBlocked, check_url
from app.integrations.social_profiles import classify_profile, identity, is_platform_link, is_social_url
from app.modules.sales.models import Channel, ChannelEligibility, ContactUsable, Eligibility

AI_ACTOR = "AI+规则引擎"
LEGACY_UNSUITABLE = "联系方式属于无关门店或不适合本次销售用途"
PROFILE_REQUIRED = "该链接不是可联系的社媒账号主页，请填写门店主页链接"
SOCIAL = {Channel.facebook, Channel.instagram, Channel.tiktok, Channel.linkedin, Channel.other_social}


def invalid_profile(channel: str, value: str | None) -> bool:
    """只收紧已知平台地址，不据此删除手填账号或其他平台资料。"""
    if channel not in SOCIAL or not value or not is_social_url(value):
        return False
    profile = classify_profile(value)
    return not profile or channel not in {profile[0], Channel.other_social}


def manual_target(channel: str, value: str | None) -> str | None:
    import re

    value = (value or "").strip()
    if channel == "post":
        return (
            "#postal-address"
            if len(value) >= 8 and not value.lower().startswith(("http:", "https:", "javascript:"))
            else None
        )
    if channel == "email":
        return (
            "mailto:" + quote(value, safe="@.+") if re.fullmatch(r"[^\s@?&#]+@[^\s@?&#]+\.[^\s@?&#]+", value) else None
        )
    if channel in {"phone", "whatsapp"}:
        number = re.sub(r"[\s()-]", "", value)
        if not re.fullmatch(r"\+?[0-9]{8,16}", number):
            return None
        return "tel:" + number if channel == "phone" else "https://wa.me/" + number.lstrip("+")
    try:
        u = urlsplit(value)
        if u.scheme != "https" or not u.hostname or u.username or u.password or u.port not in (None, 443):
            return None
        domains = {
            "facebook": ("facebook.com", "fb.com", "fb.me"),
            "instagram": ("instagram.com",),
            "tiktok": ("tiktok.com",),
            "linkedin": ("linkedin.com",),
        }
        if channel in domains and not any(
            u.hostname.lower() == d or u.hostname.lower().endswith("." + d) for d in domains[channel]
        ):
            return None
        if invalid_profile(channel, value):
            return None
        check_url(value, resolve=False)
        return value
    except (ValueError, FetchBlocked):
        return None


def purpose_only_recommendation(assessment: object) -> bool:
    """只识别 contact_ranking 按用途降级且有本店原文引用的 AI 结果。"""
    if not isinstance(assessment, dict):
        return False
    owner, citations = assessment.get("owner"), assessment.get("citations")
    return (
        assessment.get("method") == "ai"
        and assessment.get("affiliation") == "target"
        and assessment.get("recommendation") == "not_recommended"
        and assessment.get("purpose") in ("media", "recruitment", "complaints", "support")
        and isinstance(owner, str)
        and bool(owner.strip())
        and isinstance(citations, list)
        and any(
            isinstance(c, dict)
            and isinstance(c.get("quote"), str)
            and c["quote"].strip()
            and isinstance(c.get("url"), str)
            and c["url"].startswith(("https://", "http://"))
            for c in citations
        )
    )


def effective_eligibility(row: ChannelEligibility) -> Eligibility:
    """历史自动审核把他店与用途不匹配合并为一个原因。仅投影可确认的后者，不改审核记录。"""
    if (
        row.eligibility != Eligibility.blocked
        or row.reviewed_by != AI_ACTOR
        or row.rule_version not in {"ai-admission:uk-v1", "ai-admission:uk-v2", "ai-admission:uk-v3"}
        or row.conditions is not None
        or row.contact_usable == ContactUsable.invalid
        or not row.evidence
    ):
        return row.eligibility
    try:
        evidence = json.loads(row.evidence)
    except (TypeError, ValueError, RecursionError):
        return row.eligibility
    if (
        isinstance(evidence, dict)
        and evidence.get("reason") == LEGACY_UNSUITABLE
        and purpose_only_recommendation(evidence.get("contact_evidence"))
    ):
        return Eligibility.unknown
    return row.eligibility


def contact_issue(row: ChannelEligibility) -> str | None:
    """当前目标能否供逐条确认。门店、同账号历史别名和拒收另按上下文检查。"""
    if row.contact_usable == ContactUsable.invalid:
        return "联系方式已标记无效"
    if effective_eligibility(row) == Eligibility.blocked:
        return "该联系方式已禁止联系"
    if not manual_target(row.channel.value, row.contact_ref):
        return "缺少有效邮箱、电话、地址或该平台的 HTTPS 主页链接"
    return None


def _priority(row: ChannelEligibility) -> tuple[bool, bool, bool, datetime, UUID]:
    status = effective_eligibility(row)
    return (
        status != Eligibility.blocked and row.contact_usable != ContactUsable.invalid,
        not row.reviewed_by or row.reviewed_by == AI_ACTOR,
        status == Eligibility.unknown and row.contact_usable == ContactUsable.unknown,
        row.created_at,
        row.id,
    )


def visible_contacts(rows: Iterable[ChannelEligibility]) -> list[ChannelEligibility]:
    """只折叠同店同渠道、确认为同一账号的别名，优先保留限制和人工结果。"""
    selected: dict[UUID | tuple[UUID, Channel, str], ChannelEligibility] = {}
    for row in rows:
        value = row.contact_ref or ""
        if is_platform_link(row.channel, value):
            continue
        if row.channel not in SOCIAL or not classify_profile(value):
            selected[row.id] = row
            continue
        key = (row.lead_id, row.channel, identity(row.channel, value))
        if key not in selected or _priority(row) < _priority(selected[key]):
            selected[key] = row
    return list(selected.values())


def existing_contact(db: Session, lead_id: UUID, channel: Channel, value: str | None) -> ChannelEligibility | None:
    query = select(ChannelEligibility).where(
        ChannelEligibility.lead_id == lead_id, ChannelEligibility.channel == channel
    )
    if channel not in SOCIAL or not value or not classify_profile(value):
        return db.scalar(query.where(ChannelEligibility.contact_ref == value))
    key = identity(channel, value)
    return next(
        (r for r in visible_contacts(db.scalars(query)) if identity(channel, r.contact_ref or "") == key),
        None,
    )


def target_issue(db: Session, row: ChannelEligibility) -> str | None:
    """历史任务和草稿仍引用原 ID，不允许沿旧别名绕过当前的核验结果。"""
    if row.channel in SOCIAL and row.contact_ref and is_social_url(row.contact_ref):
        if invalid_profile(row.channel, row.contact_ref):
            return PROFILE_REQUIRED
        current = existing_contact(db, row.lead_id, row.channel, row.contact_ref)
        if current and current.id != row.id:
            return "同一社媒账号已有其他核验记录，请重新选择当前联系方式"
    return None
