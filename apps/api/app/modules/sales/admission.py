"""AI 提取事实，版本化规则决定准入；实际发送仍需审批、身份／退出说明和抑制复核。"""

import hashlib
import json
import re
import uuid
from datetime import UTC, datetime, timedelta
from urllib.parse import urlsplit

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core import audit
from app.integrations import ai_runtime, research_judge, website_contacts, website_entity
from app.integrations.social_profiles import is_social_url
from app.modules.leads import entity, policy
from app.modules.leads.models import Lead
from app.modules.sales import contact_ranking
from app.modules.sales.contact_visibility import (
    AI_ACTOR,
    effective_eligibility,
    purpose_only_recommendation,
    visible_contacts,
)
from app.modules.sales.models import ChannelEligibility, ContactUsable, Eligibility

VERSION = "ai-admission:uk-v3"
SOURCE = "https://ico.org.uk/for-organisations/direct-marketing-and-privacy-and-electronic-communications/business-to-business-marketing/"
SUBSCRIBER_VERSION = "subscriber-v1"
EXPIRED_EVIDENCE = "自动准入证据已过期，请重新核验"
EXPIRED_REVIEW = "自动准入已到期，请重新核验"
PHONE_SCREENING = "请在联系条件中记录 TPS 和 CTPS 筛查来源、时间及结果"
PURPOSE_ADVISORY = "本店联系方式用途与销售不匹配，仅作推荐参考"


def policy_stamp(p: policy.Policy) -> dict:
    return {
        "enabled": p.auto_admission_enabled,
        "corporate_email": p.corporate_email_auto,
        "days": p.admission_valid_days,
    }


def uk_scope(db: Session, lead: Lead) -> bool:
    from app.modules.leads.models import Batch, BatchLead

    countries = list(
        db.scalars(
            select(Batch.country).join(BatchLead, BatchLead.batch_id == Batch.id).where(BatchLead.lead_id == lead.id)
        )
    )
    return bool(countries) and all(country.upper() in {"UK", "GB"} for country in countries)


def role_mailbox(value: str) -> bool:
    local, _, domain = value.lower().partition("@")
    roles = {
        "info",
        "hello",
        "hi",
        "contact",
        "enquiries",
        "enquiry",
        "inquiries",
        "office",
        "restaurant",
        "manager",
        "gm",
        "generalmanager",
        "management",
        "business",
        "procurement",
        "purchasing",
        "secretary",
        "reception",
        "team",
        "sales",
        "marketing",
    }
    return domain not in website_contacts.FREE_MAIL_DOMAINS and re.sub(r"[0-9]+$", "", local) in roles


def fingerprint(lead: Lead, row: ChannelEligibility, p: policy.Policy) -> str:
    data = {
        "website": lead.website,
        "name": lead.name,
        "address": lead.address,
        "postcode": lead.postcode,
        "channel": row.channel.value,
        "contact": row.contact_ref,
        "usable": row.contact_usable.value,
        "contact_evidence": contact_ranking.stored(lead, row.channel.value, row.contact_ref),
        "subscriber": (lead.raw or {}).get("subscriber_review"),
        "policy": policy_stamp(p),
    }
    return hashlib.sha256(json.dumps(data, ensure_ascii=False, sort_keys=True, default=str).encode()).hexdigest()


def prepare(lead: Lead, found: dict, p: policy.Policy) -> dict:
    """无数据库写操作；只读取固定数量官网页，绝不向联系人发送探测消息。"""
    result: dict = {
        "version": SUBSCRIBER_VERSION,
        "website": lead.website,
        "checked_at": datetime.now(UTC).isoformat(),
        "status": "insufficient",
        "subscriber_type": "unknown",
        "reason": "尚无公司主体原文证据",
        "citations": [],
    }
    if not p.auto_admission_enabled or not p.corporate_email_auto:
        return {**result, "reason": "自动公司邮箱准入已关闭"}
    if not any(c["kind"] == "email" for c in found["candidates"]):
        return {**result, "reason": "当前没有邮箱，无需识别邮件订户类型"}
    if not lead.website or is_social_url(lead.website):
        return {**result, "reason": "缺少官网，不能核验公司主体"}
    if not ai_runtime.available():
        return {**result, "status": "retry", "reason": "真实 AI 未配置，暂不能自动识别公司订户"}
    docs = list((found.get("website") or {}).get("identity_documents") or [])
    try:
        judge = research_judge.ResearchJudge()
        _, legal = website_entity.crawl(lead.website, entity.site_fetch())
        for i, d in enumerate(legal):
            docs.append({"id": f"legal{i}", "url": d["url"], "text": d["text"][:16000]})
        verdict = judge.subscriber({"name": lead.name, "address": lead.address, "postcode": lead.postcode}, docs)
        host = (urlsplit(lead.website).hostname or "").removeprefix("www.")
        pages = {d["id"]: d for d in docs if (urlsplit(d["url"]).hostname or "").removeprefix("www.") == host}
        valid = bool(verdict.citations) and all(
            c.kind == "identity"
            and c.document_id in pages
            and c.quote.strip()
            and c.quote in pages[c.document_id]["text"]
            for c in verdict.citations
        )

        def normalized(text: str) -> str:
            return re.sub(r"[^a-z0-9]", "", text.lower())

        name = normalized(verdict.legal_name)
        relationship = re.compile(r"operated\s+by|owned\s+by|trading\s+(?:name|as)|operator\s+(?:is|of)", re.I)
        operator_quote = any(
            name and name in normalized(c.quote) and relationship.search(c.quote) for c in verdict.citations
        )
        if verdict.operator_relationship:
            operator_quote = operator_quote or any(
                name
                and name in normalized(c.quote)
                and verdict.operator_relationship.strip() in c.quote
                and not re.search(r"website (?:designed|developed)|web designer|payment processor", c.quote, re.I)
                for c in verdict.citations
            )
        form = any(
            name
            and name in normalized(c.quote)
            and re.search(
                r"\b(?:limited|ltd\.?|plc|llp|CIO|SCIO|Scottish partnership|charitable incorporated organisation)\b",
                c.quote,
                re.I,
            )
            for c in verdict.citations
        )
        number = not verdict.company_number or any(
            normalized(verdict.company_number) in normalized(c.quote) for c in verdict.citations
        )
        verified = (
            valid
            and verdict.is_operator
            and operator_quote
            and form
            and number
            and verdict.subscriber_type == "corporate"
        )
        return {
            **result,
            **verdict.model_dump(),
            "status": "verified" if verified else "insufficient",
            "subscriber_type": "corporate" if verified else "unknown",
            "provider": getattr(getattr(judge, "provider", None), "name", "deepseek"),
            "model": judge.model,
            "citations": [
                {**c.model_dump(), "url": pages[c.document_id]["url"]}
                for c in verdict.citations
                if c.document_id in pages
            ],
            "reason": verdict.reason if verified else "缺少可验证的公司法律形式及门店运营关系；" + verdict.reason,
            "usage": judge.usage,
        }
    except Exception:
        return {**result, "status": "retry", "reason": "公司主体 AI 核验或官网读取未完成，可重试"}


def _record(lead: Lead, row: ChannelEligibility) -> dict | None:
    return ((lead.raw or {}).get("admission_reviews") or {}).get(str(row.id))


def stale_reason(db: Session, lead: Lead, row: ChannelEligibility) -> str | None:
    if not (row.rule_version or "").startswith("ai-admission:"):
        return None
    record = _record(lead, row)
    if not record or row.rule_version not in {VERSION, "ai-admission:uk-v2"}:
        return "自动准入规则已更新，请重新核验"
    if row.reviewed_by != AI_ACTOR or record.get("status") != row.eligibility.value:
        return "自动准入记录与当前审核结果不一致，请重新核验"
    try:
        age = datetime.now(UTC) - datetime.fromisoformat(record["checked_at"])
        if age > timedelta(days=policy.current(db).admission_valid_days):
            return EXPIRED_EVIDENCE
    except (KeyError, ValueError, TypeError):
        return "自动准入缺少有效核验时间，请重新核验"
    if not row.review_due_at or row.review_due_at <= datetime.now(UTC):
        return EXPIRED_REVIEW
    if row.channel.value == "email" and not uk_scope(db, lead):
        return "当前名单地区不再符合英国准入规则，请重新审核"
    current = policy.current(db)
    if not current.auto_admission_enabled:
        return "自动准入已关闭，请人工审核或重新核验"
    if record.get("fingerprint") != fingerprint(lead, row, current):
        return "官网、联系方式证据或准入策略已变化，请重新核验"
    return None


def public(db: Session, lead: Lead, row: ChannelEligibility) -> dict | None:
    record = _record(lead, row)
    if not record:
        return None
    if not (row.rule_version or "").startswith("ai-admission:"):
        return {"status": row.eligibility.value, "method": "manual", "reason": "以当前人工准入结果为准", "missing": []}
    if effective_eligibility(row) != row.eligibility:
        return {**record, "status": "unknown", "reason": PURPOSE_ADVISORY, "missing": []}
    stale = stale_reason(db, lead, row)
    return {
        **record,
        **({"status": "unknown", "reason": stale, "missing": [stale], "needs_refresh": True} if stale else {}),
    }


def apply(
    db: Session,
    lead: Lead,
    prepared: dict | None = None,
    expected_policy: dict | None = None,
    *,
    contact_id: uuid.UUID | None = None,
) -> dict:
    """在已有门店锁内调用，短事务内写实际 ChannelEligibility，保留人工审核。"""
    from app.modules.sales import service

    selected = policy.current(db)
    if prepared is not None:
        lead.raw = {**(lead.raw or {}), "subscriber_review": prepared}
    subscriber = (lead.raw or {}).get("subscriber_review") or {}
    in_uk = uk_scope(db, lead)
    query = select(ChannelEligibility).where(ChannelEligibility.lead_id == lead.id)
    if contact_id is not None:
        query = query.where(ChannelEligibility.id == contact_id)
    rows = visible_contacts(db.scalars(query.with_for_update().execution_options(populate_existing=True)))
    records = dict((lead.raw or {}).get("admission_reviews") or {})
    totals = {"allowed": 0, "blocked": 0, "unknown": 0, "manual_preserved": 0}
    for row in rows:
        auto = (row.rule_version or "").startswith("ai-admission:")
        protected = bool(row.conditions) or (not auto and row.eligibility != Eligibility.unknown)
        suppression = service.is_suppressed(db, lead.id, row.contact_ref)
        missing = []
        decision, reason = "unknown", ""
        assessment = contact_ranking.stored(lead, row.channel.value, row.contact_ref) or {}
        if row.eligibility == Eligibility.blocked and (protected or row.reviewed_by != AI_ACTOR):
            # 不将人工禁联改写成自动审核，即使当前另有拒收或无效标记。
            totals["manual_preserved"] += 1
            continue
        if suppression or row.contact_usable == ContactUsable.invalid:
            decision, reason = "blocked", "已在抑制名单" if suppression else "联系方式已标记无效"
        elif protected:
            totals["manual_preserved"] += 1
            records[str(row.id)] = {
                "status": row.eligibility.value,
                "reason": "保留人工准入审核结果",
                "method": "manual",
                "missing": [],
            }
            continue
        elif not selected.auto_admission_enabled:
            missing.append("自动准入策略已关闭")
        elif expected_policy is not None and expected_policy != policy_stamp(selected):
            missing.append("核验期间准入策略已变化，请重新运行")
        elif not row.contact_ref:
            missing.append("缺少联系方式")
        elif purpose_only_recommendation(assessment):
            if effective_eligibility(row) == Eligibility.blocked:
                # 本次用途建议不能覆盖此前其他原因的禁联。
                totals["blocked"] += 1
                continue
            reason = PURPOSE_ADVISORY
        elif assessment.get("recommendation") == "not_recommended" or assessment.get("affiliation") == "other":
            decision, reason = "blocked", "联系方式属于其他门店或无法确认仅因用途不推荐"
        elif (
            assessment.get("recommendation") not in {"recommended", "backup"}
            or assessment.get("affiliation") != "target"
            or not assessment.get("citations")
        ):
            missing.append("缺少该联系方式属于目标门店的原文证据")
        elif row.channel.value == "email":
            if not in_uk:
                missing.append("缺少明确的英国业务范围，当前规则不适用")
            try:
                contact_at = assessment.get("confirmed_at") or ((lead.raw or {}).get("contact_review") or {}).get(
                    "checked_at"
                )
                contact_fresh = datetime.now(UTC) - datetime.fromisoformat(contact_at or "") < timedelta(
                    days=selected.admission_valid_days
                )
            except (ValueError, TypeError):
                contact_fresh = False
            if not contact_fresh:
                missing.append("联系方式归属证据已过期或缺少核验时间")
            if not selected.corporate_email_auto:
                missing.append("公司邮箱自动准入未启用")
            if assessment.get("mailbox_type") == "named_person" or (
                assessment.get("mailbox_type") != "role" and not role_mailbox(row.contact_ref)
            ):
                missing.append("尚缺职务／通用邮箱的原文说明；可 AI 补查或记录个人业务联系的适用依据")
            if assessment.get("purpose") not in {"business", "general"}:
                missing.append("邮箱不是已核实的通用业务或商务联系用途")
            try:
                fresh = datetime.now(UTC) - datetime.fromisoformat(subscriber["checked_at"]) < timedelta(
                    days=selected.admission_valid_days
                )
            except (KeyError, ValueError, TypeError):
                fresh = False
            if (
                subscriber.get("status") != "verified"
                or subscriber.get("subscriber_type") != "corporate"
                or not subscriber.get("provider")
                or subscriber.get("provider") == "fake"
                or subscriber.get("website") != lead.website
                or subscriber.get("version") != SUBSCRIBER_VERSION
                or not fresh
            ):
                missing.append("缺少明确的公司订户及官网运营主体证据")
            if not missing:
                decision, reason = "allowed", "AI 已核实官网运营公司与通用业务邮箱，符合英国公司 B2B 邮件准入规则"
        elif row.channel.value == "phone":
            missing.append(PHONE_SCREENING)
        elif row.channel.value == "whatsapp":
            missing.append("缺少该收件人针对发送方与用途的 opt-in 授权证据")
        elif row.channel.value in {"facebook", "instagram", "tiktok", "linkedin", "other_social"}:
            missing.append("请在联系条件中记录本次消息依据；平台 API 连接和会话窗口在执行时单独检查")
        elif row.channel.value == "contact_form":
            missing.append("请核对表单是否接受商务／供应商咨询，并记录本次提交依据")
        elif row.channel.value == "post":
            missing.append("请核对业务邮寄地址、处理依据及拒收记录")
        else:
            missing.append("当前渠道尚无自动审核规则，请补充适用依据")
        reason = reason or "；".join(missing)
        before = {"eligibility": row.eligibility.value, "rule_version": row.rule_version}
        now = datetime.now(UTC)
        row.eligibility = Eligibility(decision)
        row.rule_version, row.reviewed_by, row.reviewed_at = VERSION, AI_ACTOR, now
        row.review_due_at = now + timedelta(days=selected.admission_valid_days)
        row.evidence = json.dumps(
            {
                "reason": reason,
                "contact_evidence": assessment,
                "subscriber_evidence": subscriber if row.channel.value == "email" else None,
                "rule_source": SOURCE,
            },
            ensure_ascii=False,
        )
        record = {
            "status": decision,
            "reason": reason,
            "missing": missing,
            "checked_at": now.isoformat(),
            "method": "ai_rules",
            "rule_version": VERSION,
            "rule_source": SOURCE,
            "contact_evidence": assessment,
            "subscriber_evidence": subscriber if row.channel.value == "email" else None,
            "fingerprint": fingerprint(lead, row, selected),
        }
        records[str(row.id)] = record
        totals[decision] += 1
        audit.record(db, None, "auto_admission", "channel_eligibility", row.id, before=before, after=record)
    lead.raw = {**(lead.raw or {}), "admission_reviews": records}
    return totals
