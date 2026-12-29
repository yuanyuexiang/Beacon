"""客户沟通工作台：仅准备和定位，不触发外部发送。"""

import uuid
from typing import Literal
from urllib.parse import quote, urlsplit

from fastapi import APIRouter, Depends, HTTPException
from pydantic import AwareDatetime, BaseModel, ConfigDict, Field
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core import audit
from app.core.auth import current_operator
from app.core.db import get_db
from app.core.models import Operator
from app.integrations.fetcher import FetchBlocked, check_url
from app.integrations.social_profiles import identity as profile_identity
from app.modules.content import service as content_service
from app.modules.content.models import ContentKind, ContentPiece
from app.modules.leads.models import Batch, BatchLead, Lead
from app.modules.menus.models import MenuAnalysis, MenuAsset
from app.modules.mobile import mail
from app.modules.sales import channel_conditions, service
from app.modules.sales.activity import progress as progress
from app.modules.sales.activity import task_public, tasks_for, timeline
from app.modules.sales.contact_visibility import SOCIAL, invalid_profile, target_issue, visible_contacts
from app.modules.sales.models import SENT as SENT
from app.modules.sales.models import (
    Channel,
    ChannelEligibility,
    ContactUsable,
    Eligibility,
    ManualTask,
)
from app.modules.sales.overview import router as overview_router
from app.modules.sales.preparation import Preparation

router = APIRouter(prefix="/communication", tags=["communication"])
Mode = Literal["manual", "gmail", "social", "mobile"]
router.include_router(overview_router)


def message_matches(piece: ContentPiece, channel: str, recipient: uuid.UUID | None) -> bool:
    spec = piece.spec or {}
    return (not spec.get("channel") or spec["channel"] == channel) and (
        not spec.get("recipient_id") or spec["recipient_id"] == str(recipient)
    )


class PrepareIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    lead_ids: list[uuid.UUID] = Field(min_length=1, max_length=100)
    channel: Channel = Channel.email
    execution_mode: Mode = "manual"
    batch_key: str | None = Field(default=None, max_length=64)
    assigned_to: str | None = Field(default=None, max_length=64)
    purpose: Literal["initial", "followup", "message"] = "initial"
    eligibility_id: uuid.UUID | None = None


class DraftPatch(BaseModel):
    model_config = ConfigDict(extra="forbid")
    queued: bool | None = None
    eligibility_id: uuid.UUID | None = None
    content_id: uuid.UUID | None = None
    assigned_to: str | None = Field(default=None, max_length=64)
    execution_mode: Mode | None = None
    follow_up_at: AwareDatetime | None = None
    notes: str | None = Field(default=None, max_length=1500)


class ActivateIn(BaseModel):
    draft_ids: list[uuid.UUID] = Field(min_length=1, max_length=100)
    group_id: uuid.UUID = Field(default_factory=uuid.uuid4)


class TaskPatch(BaseModel):
    assigned_to: str | None = Field(default=None, max_length=64)
    execution_mode: Mode | None = None
    follow_up_at: AwareDatetime | None = None


def lead_or_404(db: Session, identity: uuid.UUID, lock: bool = False) -> Lead:
    q = select(Lead).where(Lead.id == identity)
    lead = db.scalar(q.with_for_update().execution_options(populate_existing=True) if lock else q)
    if lead is None:
        raise HTTPException(404, "客户不存在")
    return lead


def owner(db: Session, username: str | None) -> None:
    if db.info.get("member_scope") and username and username != db.info["member_scope"]:
        raise HTTPException(403, "业务成员不能将任务分配给其他人")
    if username and not db.scalar(
        select(Operator.id).where(
            Operator.username == username,
            Operator.is_active.is_(True),
            Operator.role.in_(["admin", "director", "member"]),
        )
    ):
        raise HTTPException(422, "负责人必须为有效管理员、销售总监或业务成员")


META_RETIRED = "Meta API 已停用，请改为手机执行或人工执行"


def check_mode(channel: str, mode: str) -> None:
    if mode == "social":
        raise HTTPException(422, META_RETIRED)
    if mode == "mobile" and channel not in {
        "email",
        "whatsapp",
        "facebook",
        "instagram",
        "linkedin",
        "tiktok",
        "other_social",
    }:
        raise HTTPException(422, "该渠道不支持手机执行")
    if mode == "gmail" and channel != "email":
        raise HTTPException(422, "该渠道不支持所选接口执行方式，请选择人工执行")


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


def context(db: Session, lead: Lead, selected_content: uuid.UUID | None = None) -> dict:
    from app.modules.sales import admission, contact_ranking

    contacts = visible_contacts(
        db.scalars(
            select(ChannelEligibility)
            .where(ChannelEligibility.lead_id == lead.id)
            .order_by(ChannelEligibility.created_at)
        )
    )
    pieces = list(
        db.scalars(
            select(ContentPiece)
            .where(ContentPiece.lead_id == lead.id, ContentPiece.kind == ContentKind.message_short)
            .order_by(ContentPiece.version.desc())
            .limit(10)
        )
    )
    if selected_content and all(p.id != selected_content for p in pieces):
        selected_piece = db.get(ContentPiece, selected_content)
        if selected_piece and selected_piece.lead_id == lead.id:
            pieces.insert(0, selected_piece)
    analyses = list(
        db.scalars(
            select(MenuAnalysis)
            .join(MenuAsset, MenuAnalysis.asset_id == MenuAsset.id)
            .where(MenuAsset.lead_id == lead.id)
            .order_by(MenuAnalysis.created_at.desc())
        )
    )
    source_assets = {a.id: a for a in db.scalars(select(MenuAsset).where(MenuAsset.lead_id == lead.id))}
    seen: set[uuid.UUID] = set()
    verified = []
    for a in analyses:
        if a.asset_id in seen:
            continue
        seen.add(a.asset_id)
        facts = [i.get("fact", "") for i in (a.issues or []) if i.get("confirmed") is True and not i.get("deleted")]
        if a.review_state == "reviewed":
            asset = source_assets.get(a.asset_id)
            verified.append(
                {
                    "id": str(a.id),
                    "version": a.version,
                    "facts": facts,
                    "label": (asset.original_filename or asset.source_url or "菜单") if asset else "菜单",
                }
            )
    return {
        "lead": {
            "id": str(lead.id),
            "name": lead.name,
            "website": lead.website,
            "address": lead.address,
            "postcode": lead.postcode,
        },
        "contacts": [
            {
                "id": str(e.id),
                "channel": e.channel.value,
                "contact_ref": e.contact_ref,
                "recommendation": contact_ranking.stored(lead, e.channel.value, e.contact_ref),
                "auto_admission": admission.public(db, lead, e),
                "contact_conditions": channel_conditions.public(e),
                "contact_source": e.contact_source,
                "contact_usable": e.contact_usable.value,
                "eligibility": e.eligibility.value,
                "rule_version": e.rule_version,
                "evidence": e.evidence,
                "review_due_at": e.review_due_at,
                "suppressed": bool(service.is_suppressed(db, lead.id, e.contact_ref)),
            }
            for e in contacts
        ],
        "contents": [
            {
                "id": str(p.id),
                "version": p.version,
                "body_text": p.body_text,
                "channel": (p.spec or {}).get("channel"),
                "recipient_id": (p.spec or {}).get("recipient_id"),
                "mode": (p.spec or {}).get("mode", "menu_analysis"),
                "subject": (p.spec or {}).get("subject", ""),
                "rationale": (p.spec or {}).get("rationale"),
                "missing": (p.spec or {}).get("missing", []),
                "sources": (p.spec or {}).get("sources", []),
                "engine": p.engine,
                "analysis_id": str(p.analysis_id) if p.analysis_id else None,
                "approved": approved,
                "reason": reason,
            }
            for p in pieces
            for approved, reason in [content_service.approval_valid(db, p)]
        ],
        "analyses": verified,
        "tasks": [task_public(t) for t in tasks_for(db, lead.id)],
        "progress": progress(db, [lead.id])[lead.id],
    }


def _review_issues(
    db: Session, elig: ChannelEligibility, piece: ContentPiece | None, *, relaxed_recipient: bool
) -> list[str]:
    from app.modules.sales import admission

    phone = elig.channel == Channel.phone
    gaps: list[str] = []
    if not relaxed_recipient and channel_conditions.requires_record(elig.channel.value, elig.conditions):
        gaps = channel_conditions.missing(elig.channel.value, elig.conditions)
        if phone and not elig.conditions:
            gaps = ["尚未记录本渠道的联系依据，请分别记录 TPS 和 CTPS 的筛查结果，或针对本方的有效来电同意"]
        if piece:
            gaps.extend(channel_conditions.content_missing(elig.conditions, str(piece.id), piece.content_hash))

    issues = []
    if elig.eligibility != Eligibility.allowed and (not relaxed_recipient or elig.eligibility == Eligibility.blocked):
        lead = db.get(Lead, elig.lead_id)
        auto = (admission.public(db, lead, elig) if lead else None) or {}
        reason = auto.get("reason")
        if phone:
            # 人工条件已列出缺项时，不重复提示运行 AI。过期和归属等独立核验原因仍需展示。
            if not auto.get("needs_refresh") and (
                auto.get("method") == "manual" or reason == admission.PHONE_SCREENING
            ):
                reason = None
            if elig.eligibility == Eligibility.blocked:
                issues.append("该电话号码已禁止联系")
            if reason:
                issues.append(reason)
            elif not gaps and not issues:
                issues.append("电话渠道准入尚未允许，请核对并确认本次联系依据")
        else:
            issues.append(reason or "渠道准入尚未允许，请运行 AI 自动准入或补充证据")
    issues.extend(gaps)
    # 自动审核和人工依据都可写入复核期限。保留具体过期原因，只有独立到期时才补通用提示。
    explained = phone and (
        admission.EXPIRED_EVIDENCE in issues
        or admission.EXPIRED_REVIEW in issues
        or any(gap.endswith("日期无效或已过期") for gap in gaps)
    )
    if not relaxed_recipient and elig.review_due_at and elig.review_due_at < service.now() and not explained:
        issues.append("渠道准入复核已到期")
    return issues


def assess(
    db: Session, draft: Preparation, *, require_approval: bool = True, confirm_recipient: bool = False
) -> list[str]:
    blockers = []
    try:
        service.check_member_owner(db, draft.lead_id, draft.assigned_to)
    except service.SalesError as exc:
        blockers.append(str(exc))
    if draft.assigned_to and not db.scalar(
        select(Operator.id).where(
            Operator.username == draft.assigned_to,
            Operator.is_active.is_(True),
            Operator.role.in_(["admin", "director", "member"]),
        )
    ):
        blockers.append("负责人已停用或无业务权限，请重新分配")
    elig = db.get(ChannelEligibility, draft.eligibility_id) if draft.eligibility_id else None
    piece = db.get(ContentPiece, draft.content_id) if draft.content_id else None
    if service.is_suppressed(db, draft.lead_id, elig.contact_ref if elig else None):
        blockers.append("客户或联系方式已被抑制，不能触达")
    relaxed_recipient = bool(
        elig and confirm_recipient and elig.channel.value not in channel_conditions.STRICT_CHANNELS
    )
    if not elig:
        blockers.append("尚未选择联系方式")
    else:
        if issue := target_issue(db, elig):
            blockers.append(issue)
        if elig.lead_id != draft.lead_id or elig.channel.value != draft.channel:
            blockers.append("联系方式与客户或渠道不一致")
        blockers.extend(_review_issues(db, elig, piece, relaxed_recipient=relaxed_recipient))
        if elig.contact_usable == ContactUsable.invalid:
            blockers.append("联系方式无效")
        if (
            not issue
            and draft.execution_mode in {"manual", "mobile"}
            and not manual_target(draft.channel, elig.contact_ref)
        ):
            blockers.append("缺少有效邮箱、电话或该平台的 HTTPS 主页链接")
    needs_script = draft.channel == "phone" and (not piece or not (piece.body_text or "").strip())
    if needs_script:
        blockers.append("请先填写拨打话术")
    if not piece:
        if not needs_script:
            blockers.append("尚未确认触达消息")
    elif piece.lead_id != draft.lead_id or piece.kind != ContentKind.message_short:
        blockers.append("文案与客户不一致或不是短文案")
    else:
        if not message_matches(piece, draft.channel, draft.eligibility_id):
            blockers.append("消息面向其他渠道或联系人，请为当前收件人重新起草")
        valid, why = (
            content_service.approval_valid(db, piece)
            if require_approval
            else content_service.source_still_valid(db, piece)
        )
        if not valid and not (needs_script and why == "文案不能为空"):
            blockers.append("文案审批无效：" + (why or "待审批"))
    if (
        elig
        and piece
        and elig.eligibility == Eligibility.allowed
        and not relaxed_recipient
        and (elig.rule_version or "").startswith("ai-admission:")
    ):
        try:
            service.check_can_contact(db, elig, piece, require_approval=require_approval)
        except service.SalesError as exc:
            if str(exc) not in blockers:
                blockers.append(str(exc))
    if draft.execution_mode == "social":
        blockers.append(META_RETIRED)
    return list(dict.fromkeys(blockers))


def draft_public(db: Session, d: Preparation) -> dict:
    lead = lead_or_404(db, d.lead_id)
    return {
        "id": str(d.id),
        "lead_id": str(d.lead_id),
        "channel": d.channel,
        "execution_mode": d.execution_mode,
        "eligibility_id": str(d.eligibility_id) if d.eligibility_id else None,
        "content_id": str(d.content_id) if d.content_id else None,
        "assigned_to": d.assigned_to,
        "follow_up_at": d.follow_up_at,
        "purpose": d.purpose,
        "notes": d.notes,
        "status": d.status,
        "queued": d.queued,
        "task_id": str(d.task_id) if d.task_id else None,
        "blockers": assess(db, d) if d.status == "draft" else [],
        "context": context(db, lead, d.content_id),
    }


@router.get("/assignees")
def assignees(db: Session = Depends(get_db)):
    return [
        {"username": o.username, "display_name": o.display_name}
        for o in db.scalars(
            select(Operator)
            .where(Operator.is_active.is_(True), Operator.role.in_(["admin", "director", "member"]))
            .where(
                Operator.username == db.info["member_scope"]
                if db.info.get("member_scope")
                else Operator.is_active.is_(True)
            )
            .order_by(Operator.username)
        )
    ]


@router.get("/leads/{lead_id}")
def lead_context(lead_id: uuid.UUID, db: Session = Depends(get_db)):
    lead = lead_or_404(db, lead_id)
    data = context(db, lead)
    data["drafts"] = [
        draft_public(db, d)
        for d in db.scalars(select(Preparation).where(Preparation.lead_id == lead.id, Preparation.status == "draft"))
    ]
    return data


def same_recipient(db: Session, task: ManualTask, eligibility_id: uuid.UUID | None) -> bool:
    if eligibility_id is None and task.channel not in SOCIAL:
        return True
    left = db.get(ChannelEligibility, task.eligibility_id)
    if not left or invalid_profile(left.channel, left.contact_ref):
        # 旧任务仍保留供查看，但功能页不应占用这家店的整个社媒渠道。
        return False
    if eligibility_id is None:
        return True
    right = db.get(ChannelEligibility, eligibility_id)
    if not right or left.channel != right.channel:
        return False
    a, b = (left.contact_ref or "").strip(), (right.contact_ref or "").strip()
    if left.channel in SOCIAL:
        return profile_identity(left.channel, a) == profile_identity(right.channel, b)
    return a.casefold() == b.casefold()


@router.post("/prepare")
def prepare(body: PrepareIn, db: Session = Depends(get_db), op: Operator = Depends(current_operator)):
    owner(db, body.assigned_to)
    check_mode(body.channel.value, body.execution_mode)
    if body.channel.value == "email" and body.execution_mode == "gmail" and mail.binding(db, op.username):
        body.execution_mode = "mobile"
    batch = db.scalar(select(Batch).where(Batch.batch_key == body.batch_key)) if body.batch_key else None
    if body.batch_key and not batch:
        raise HTTPException(404, "名单不存在")
    output = []
    for identity in dict.fromkeys(body.lead_ids):
        try:
            with db.begin_nested():
                lead = lead_or_404(db, identity, lock=True)
                if batch and not db.scalar(
                    select(BatchLead.lead_id).where(BatchLead.batch_id == batch.id, BatchLead.lead_id == identity)
                ):
                    raise HTTPException(422, "客户不属于来源名单")
                if service.is_suppressed(db, identity, None):
                    raise HTTPException(409, "客户已被抑制，不能准备触达")
                if body.eligibility_id:
                    chosen = db.get(ChannelEligibility, body.eligibility_id)
                    if not chosen or chosen.lead_id != identity or chosen.channel != body.channel:
                        raise HTTPException(422, "所选联系方式不属于当前门店或渠道")
                    if issue := target_issue(db, chosen):
                        raise HTTPException(422, issue)
                prior = next(
                    (
                        t
                        for t in tasks_for(db, identity)
                        if body.purpose != "message"
                        and t.channel == body.channel
                        and same_recipient(db, t, body.eligibility_id)
                        and (t.status in service.OPEN_STATUSES or (body.purpose == "initial" and t.status in SENT))
                    ),
                    None,
                )
                if prior:
                    output.append(
                        {
                            "lead_id": str(identity),
                            "name": lead.name,
                            "existing_task": task_public(prior),
                            "draft": None,
                        }
                    )
                    continue
                target = body.eligibility_id
                if target is None:
                    contacts = visible_contacts(
                        db.scalars(
                            select(ChannelEligibility).where(
                                ChannelEligibility.lead_id == identity, ChannelEligibility.channel == body.channel
                            )
                        )
                    )
                    from app.modules.sales import contact_ranking

                    suitable = [
                        e
                        for e in contacts
                        if not service.is_suppressed(db, identity, e.contact_ref)
                        and (contact_ranking.stored(lead, e.channel.value, e.contact_ref) or {}).get(
                            "recommendation", "recommended"
                        )
                        == "recommended"
                    ]
                    if len(suitable) == 1:
                        target = suitable[0].id
                d = db.scalar(
                    select(Preparation).where(
                        Preparation.lead_id == identity,
                        Preparation.channel == body.channel.value,
                        Preparation.status == "draft",
                        Preparation.eligibility_id == target,
                    )
                )
                if d is not None and body.eligibility_id:
                    d.eligibility_id = body.eligibility_id
                    d.purpose = body.purpose
                    previous = db.get(ContentPiece, d.content_id) if d.content_id else None
                    if previous and not message_matches(previous, d.channel, d.eligibility_id):
                        d.content_id = None
                if d is None:
                    content = db.scalar(
                        select(ContentPiece)
                        .where(ContentPiece.lead_id == identity, ContentPiece.kind == ContentKind.message_short)
                        .order_by(ContentPiece.version.desc())
                        .limit(1)
                    )
                    d = Preparation(
                        lead_id=identity,
                        source_batch_id=batch.id if batch else None,
                        channel=body.channel.value,
                        execution_mode=body.execution_mode,
                        eligibility_id=target,
                        content_id=content.id if content and body.purpose != "message" else None,
                        assigned_to=body.assigned_to or lead.assigned_to or op.username,
                        purpose=body.purpose,
                        status="draft",
                        created_by=op.username,
                    )
                    if content and not message_matches(content, d.channel, d.eligibility_id):
                        d.content_id = None
                    db.add(d)
                    db.flush()
                    audit.record(
                        db,
                        op,
                        "prepare_communication",
                        "communication_draft",
                        d.id,
                        after={"channel": d.channel, "batch_id": str(batch.id) if batch else None},
                    )
                output.append(
                    {"lead_id": str(identity), "name": lead.name, "draft": draft_public(db, d), "existing_task": None}
                )
            db.commit()
        except HTTPException as exc:
            output.append({"lead_id": str(identity), "error": str(exc.detail), "draft": None})
    return {"items": output}


@router.get("/drafts/{draft_id}")
def read_draft(draft_id: uuid.UUID, db: Session = Depends(get_db)):
    d = db.get(Preparation, draft_id)
    if not d:
        raise HTTPException(404, "准备草稿不存在")
    lead_or_404(db, d.lead_id)
    return draft_public(db, d)


@router.patch("/drafts/{draft_id}")
def patch_draft(
    draft_id: uuid.UUID, body: DraftPatch, db: Session = Depends(get_db), op: Operator = Depends(current_operator)
):
    d = db.get(Preparation, draft_id)
    if not d:
        raise HTTPException(404, "准备草稿不存在")
    lead_or_404(db, d.lead_id, lock=True)
    db.refresh(d)
    if d.status != "draft":
        raise HTTPException(409, "该草稿已转换任务或结束，请查看现有任务")
    changes = body.model_dump(exclude_unset=True)
    if "assigned_to" in changes:
        if db.info.get("member_scope") and body.assigned_to != db.info["member_scope"]:
            raise HTTPException(403, "业务成员不能转交或收回任务")
        owner(db, body.assigned_to)
    if changes.get("execution_mode") is None and "execution_mode" in changes:
        raise HTTPException(422, "执行方式不能为空")
    if "queued" in changes and changes["queued"] is None:
        raise HTTPException(422, "待办状态不能为空")
    check_mode(d.channel, body.execution_mode or d.execution_mode)
    if changes.get("eligibility_id"):
        eligibility = db.get(ChannelEligibility, changes["eligibility_id"])
        if eligibility is None or eligibility.lead_id != d.lead_id or eligibility.channel.value != d.channel:
            raise HTTPException(422, "联系方式不属于该客户或渠道")
        if issue := target_issue(db, eligibility):
            raise HTTPException(422, issue)
    if "eligibility_id" in changes and changes["eligibility_id"] != d.eligibility_id:
        duplicate = db.scalar(
            select(Preparation.id).where(
                Preparation.lead_id == d.lead_id,
                Preparation.channel == d.channel,
                Preparation.status == "draft",
                Preparation.id != d.id,
                Preparation.eligibility_id == changes["eligibility_id"],
            )
        )
        if duplicate:
            raise HTTPException(409, "这个联系方式已有独立草稿，请切换到对应会话继续；当前草稿已保留")
    if changes.get("content_id"):
        content = db.get(ContentPiece, changes["content_id"])
        if content is None or content.lead_id != d.lead_id or content.kind != ContentKind.message_short:
            raise HTTPException(422, "所选短文案不属于该客户")
    if "eligibility_id" in changes and "content_id" not in changes and d.content_id:
        previous = db.get(ContentPiece, d.content_id)
        if previous and not message_matches(previous, d.channel, changes["eligibility_id"]):
            changes["content_id"] = None
    for key, value in changes.items():
        setattr(d, key, value)
    audit.record(
        db,
        op,
        "update_communication_draft",
        "communication_draft",
        d.id,
        after={k: str(v) if v is not None else None for k, v in changes.items()},
    )
    db.commit()
    return draft_public(db, d)


@router.post("/activate")
def activate(body: ActivateIn, db: Session = Depends(get_db), op: Operator = Depends(current_operator)):
    output = []
    for identity in dict.fromkeys(body.draft_ids):
        try:
            with db.begin_nested():
                d = db.get(Preparation, identity)
                if d is None:
                    raise HTTPException(404, "准备草稿不存在")
                lead_or_404(db, d.lead_id, lock=True)
                db.refresh(d)
                if d.status == "cancelled":
                    raise HTTPException(409, "准备草稿已结束")
                if d.task_id:
                    output.append({"draft_id": str(d.id), "task_id": str(d.task_id), "reused": True})
                    continue
                existing = next(
                    (
                        t
                        for t in tasks_for(db, d.lead_id)
                        if t.channel.value == d.channel
                        and same_recipient(db, t, d.eligibility_id)
                        and (t.status in service.OPEN_STATUSES or (d.purpose == "initial" and t.status in SENT))
                    ),
                    None,
                )
                if existing:
                    d.task_id, d.status = existing.id, "converted"
                    output.append({"draft_id": str(d.id), "task_id": str(existing.id), "reused": True})
                else:
                    blockers = assess(db, d)
                    if blockers:
                        raise HTTPException(409, "；".join(blockers))
                    assert d.eligibility_id and d.content_id
                    t = service.create_task(db, d.lead_id, d.eligibility_id, d.content_id, op.username, commit=False)
                    t.preparation_group_id = body.group_id
                    t.source_batch_id, t.assigned_to, t.execution_mode, t.follow_up_at = (
                        d.source_batch_id,
                        d.assigned_to,
                        d.execution_mode,
                        d.follow_up_at,
                    )
                    d.task_id, d.status = t.id, "converted"
                    audit.record(
                        db,
                        op,
                        "activate_communication",
                        "manual_task",
                        t.id,
                        after={"draft_id": str(d.id), "mode": t.execution_mode},
                    )
                    output.append({"draft_id": str(d.id), "task_id": str(t.id), "reused": False})
            db.commit()
        except (HTTPException, service.SalesError) as exc:
            output.append(
                {"draft_id": str(identity), "error": str(exc.detail) if isinstance(exc, HTTPException) else str(exc)}
            )
    return {"items": output}


@router.patch("/tasks/{task_id}")
def patch_task(
    task_id: uuid.UUID, body: TaskPatch, db: Session = Depends(get_db), op: Operator = Depends(current_operator)
):
    t = db.get(ManualTask, task_id)
    if not t:
        raise HTTPException(404, "任务不存在")
    lead_or_404(db, t.lead_id, lock=True)
    db.refresh(t, with_for_update=True)
    try:
        service.check_gmail_in_flight(db, t)
    except service.SalesError as exc:
        raise HTTPException(409, str(exc)) from exc
    if t.status not in service.OPEN_STATUSES:
        raise HTTPException(409, "已完成任务不能调整")
    changes = body.model_dump(exclude_unset=True)
    if "assigned_to" in changes:
        if db.info.get("member_scope") and body.assigned_to != db.info["member_scope"]:
            raise HTTPException(403, "业务成员不能转交或收回任务")
        owner(db, body.assigned_to)
    if "execution_mode" in changes:
        if t.execution_mode == "mobile" and body.execution_mode != "mobile":
            from app.modules.mobile.models import Execution

            state = db.scalar(select(Execution.status).where(Execution.task_id == t.id))
            if state and state not in {"failed", "needs_action", "cancelled"}:
                raise HTTPException(409, "请先核对手机执行状态，当前不能切换执行方式")
        check_mode(t.channel.value, body.execution_mode or "")
        if body.execution_mode is None:
            raise HTTPException(422, "执行方式不能为空")
    for key, value in changes.items():
        setattr(t, key, value)
    try:
        service.check_task_owner(db, t)
    except service.SalesError as exc:
        db.rollback()
        raise HTTPException(409, str(exc)) from exc
    audit.record(
        db,
        op,
        "assign_communication_task",
        "manual_task",
        t.id,
        after={k: str(v) if v is not None else None for k, v in changes.items()},
    )
    db.commit()
    return task_public(t)


@router.post("/tasks/{task_id}/manual-open")
def manual_open(task_id: uuid.UUID, db: Session = Depends(get_db), op: Operator = Depends(current_operator)):
    t = db.get(ManualTask, task_id)
    if not t:
        raise HTTPException(404, "任务不存在")
    lead_or_404(db, t.lead_id, lock=True)
    db.refresh(t)
    if t.execution_mode != "manual":
        raise HTTPException(409, "请使用所选接口完整预览发送，或先明确改为人工执行")
    elig = db.get(ChannelEligibility, t.eligibility_id)
    target = manual_target(t.channel.value, elig.contact_ref if elig else None)
    if not target:
        raise HTTPException(409, "没有有效的平台主页或联系入口，请先核对联系方式")
    try:
        service.open_task(db, t, op.username)
    except service.SalesError as exc:
        raise HTTPException(409, str(exc)) from exc
    piece = db.get(ContentPiece, t.content_id)
    return {
        "task_id": str(t.id),
        "url": None if t.channel == Channel.post else target,
        "address": elig.contact_ref if elig and t.channel == Channel.post else None,
        "text": piece.body_text if piece else None,
        "channel": t.channel.value,
    }


@router.get("/activity/{lead_id}")
def activity(lead_id: uuid.UUID, db: Session = Depends(get_db)):
    lead_or_404(db, lead_id)
    return timeline(db, lead_id)
