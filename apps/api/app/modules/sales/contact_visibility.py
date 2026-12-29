"""从历史记录投影当前可选联系方式，不迁移或重绑会话、审批、证据。"""

from collections.abc import Iterable
from datetime import datetime
from uuid import UUID

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.integrations.social_profiles import classify_profile, identity, is_platform_link, is_social_url
from app.modules.sales.models import Channel, ChannelEligibility, ContactUsable, Eligibility

AI_ACTOR = "AI+规则引擎"
PROFILE_REQUIRED = "该链接不是可联系的社媒账号主页，请填写门店主页链接"
SOCIAL = {Channel.facebook, Channel.instagram, Channel.tiktok, Channel.linkedin, Channel.other_social}


def invalid_profile(channel: str, value: str | None) -> bool:
    """只收紧已知平台地址，不据此删除手填账号或其他平台资料。"""
    if channel not in SOCIAL or not value or not is_social_url(value):
        return False
    profile = classify_profile(value)
    return not profile or channel not in {profile[0], Channel.other_social}


def _priority(row: ChannelEligibility) -> tuple[bool, bool, bool, datetime, UUID]:
    return (
        row.eligibility != Eligibility.blocked and row.contact_usable != ContactUsable.invalid,
        not row.reviewed_by or row.reviewed_by == AI_ACTOR,
        row.eligibility == Eligibility.unknown and row.contact_usable == ContactUsable.unknown,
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
