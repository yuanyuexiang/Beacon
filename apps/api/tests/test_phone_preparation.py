"""电话预览不执行拨号。草稿与最终确认不依赖联系依据，也不改写已有核验。"""

import uuid
from datetime import UTC, datetime, timedelta

import pytest
from sqlalchemy import select

from app.modules.content.models import Approval, ContentPiece
from app.modules.leads import policy
from app.modules.leads.models import Lead
from app.modules.sales import admission
from app.modules.sales.models import (
    Channel,
    ChannelEligibility,
    ContactUsable,
    Eligibility,
    ManualTask,
    Suppression,
    SuppressionScope,
)
from tests.test_assets import setup_lead
from tests.test_channel_conditions import review
from tests.test_communication import prepare

SCRIPT = "Hello, may I ask who handles your menu printing?"
NEED_SCRIPT = "请先填写拨打话术"


@pytest.fixture
def phone(client, db):
    lead_id = setup_lead(client, db)
    row = ChannelEligibility(lead_id=uuid.UUID(lead_id), channel=Channel.phone, contact_ref="+447700900123")
    db.add(row)
    db.commit()
    draft = prepare(client, lead_id, channel="phone", execution_mode="manual", eligibility_id=str(row.id))["draft"]
    return row, f"/api/communication/drafts/{draft['id']}"


def save_script(client, base):
    response = client.put(base + "/message", json={"body_text": SCRIPT})
    assert response.status_code == 200, response.text
    return response.json()["content_id"]


def allow(client, row, *, reply_to=None):
    body = review("phone")
    if reply_to:
        body.update(
            purpose="requested_reply",
            content_id=reply_to,
            evidence=[{**body["evidence"][0], "key": "inbound_request", "result": "verified"}],
        )
    response = client.post(f"/api/leads/{row.lead_id}/contacts/{row.id}/conditions", json=body)
    assert response.status_code == 200, response.text


def test_callback_only_accepts_script_for_the_selected_number(client, db, phone):
    row, base = phone
    script_id = save_script(client, base)
    other = ChannelEligibility(lead_id=row.lead_id, channel=Channel.phone, contact_ref="+447700900321")
    db.add(other)
    db.commit()
    piece = next(m for m in client.get(base).json()["context"]["contents"] if m["id"] == script_id)
    assert piece["recipient_id"] == str(row.id) and piece["channel"] == "phone"
    body = review("phone")
    body.update(
        purpose="requested_reply",
        content_id=script_id,
        evidence=[{**body["evidence"][0], "key": "inbound_request", "result": "verified"}],
    )
    response = client.post(f"/api/leads/{row.lead_id}/contacts/{other.id}/conditions", json=body)
    assert response.status_code == 422 and "其他联系方式" in response.json()["detail"]
    db.refresh(other)
    assert other.conditions is None


def blocked_preview(client, db, base):
    preview = client.post(base + "/preview").json()
    assert preview["issues"]
    confirm = client.post(base + "/confirm", json={"preview_hash": preview["preview_hash"], "confirmed": True})
    assert confirm.status_code == 409, confirm.text
    assert not db.scalar(select(ManualTask.id))
    assert not db.scalar(select(Approval.id))
    return preview["issues"]


@pytest.mark.parametrize("age", [100, 2])
def test_expired_automatic_review_only_requires_script(client, db, phone, age):
    row, base = phone
    lead = db.get(Lead, row.lead_id)
    checked = datetime.now(UTC) - timedelta(days=age)
    row.rule_version = admission.VERSION
    row.reviewed_by = admission.AI_ACTOR
    row.review_due_at = datetime.now(UTC) - timedelta(days=1)
    record = {"status": "unknown", "method": "ai_rules", "checked_at": checked.isoformat()}
    lead.raw = {**(lead.raw or {}), "admission_reviews": {str(row.id): record}}
    db.commit()

    issues = blocked_preview(client, db, base)
    assert issues == client.get(base).json()["blockers"]
    assert issues == [NEED_SCRIPT]
    db.refresh(lead)
    assert lead.raw["admission_reviews"][str(row.id)] == record
    assert not db.scalar(select(ContentPiece.id))


def test_phone_confirmation_needs_no_basis_and_does_not_grant_consent(client, db, phone):
    row, base = phone
    save_script(client, base)
    assert client.get(base).json()["blockers"] == []
    assert client.post(base + "/preview").json()["issues"] == []

    lead = db.get(Lead, row.lead_id)
    row.rule_version = admission.VERSION
    row.reviewed_by = admission.AI_ACTOR
    row.review_due_at = datetime.now(UTC) + timedelta(days=7)
    record = {
        "status": "unknown",
        "method": "ai_rules",
        "checked_at": datetime.now(UTC).isoformat(),
        "reason": admission.PHONE_SCREENING,
        "fingerprint": admission.fingerprint(lead, row, policy.current(db)),
    }
    lead.raw = {**(lead.raw or {}), "admission_reviews": {str(row.id): record}}
    db.commit()
    preview = client.post(base + "/preview").json()
    assert preview["issues"] == []
    response = client.post(base + "/confirm", json={"preview_hash": preview["preview_hash"], "confirmed": True})
    assert response.status_code == 200, response.text
    opened = client.post(f"/api/communication/tasks/{response.json()['task_id']}/manual-open")
    assert opened.status_code == 200 and opened.json()["url"] == "tel:+447700900123"
    db.refresh(row)
    assert row.eligibility == Eligibility.unknown and row.conditions is None
    assert db.scalar(select(ManualTask)).sent_at is None


def test_phone_missing_and_blank_script_have_same_action(client, db, phone):
    row, base = phone
    allow(client, row)
    assert blocked_preview(client, db, base) == [NEED_SCRIPT]
    piece = db.get(ContentPiece, uuid.UUID(save_script(client, base)))
    piece.body_text = "   "
    db.commit()
    assert blocked_preview(client, db, base) == [NEED_SCRIPT]


@pytest.mark.parametrize("reply", [False, True])
def test_phone_expired_evidence_does_not_block_or_change_purpose(client, db, phone, reply):
    row, base = phone
    content_id = save_script(client, base)
    allow(client, row, reply_to=content_id if reply else None)
    assert not client.post(base + "/preview").json()["issues"]
    db.refresh(row)
    now = datetime.now(UTC)
    expired = now - timedelta(days=1)
    row.review_due_at = expired
    row.conditions = {
        **row.conditions,
        "evidence": [
            {**e, "checked_at": (now - timedelta(days=2)).isoformat(), "expires_at": expired.isoformat()}
            for e in row.conditions["evidence"]
        ],
    }
    db.commit()
    old_review = row.conditions
    preview = client.post(base + "/preview").json()
    assert preview["issues"] == [] and client.get(base).json()["blockers"] == []
    response = client.post(base + "/confirm", json={"preview_hash": preview["preview_hash"], "confirmed": True})
    assert response.status_code == 200, response.text
    db.refresh(row)
    assert row.conditions == old_review and row.review_due_at == expired


@pytest.mark.parametrize("change", [None, "expired", "suppressed", "invalid", "blocked", "unknown"])
def test_phone_confirmation_rechecks_after_valid_preview(client, db, phone, change):
    row, base = phone
    allow(client, row)
    save_script(client, base)
    preview = client.post(base + "/preview").json()
    assert not preview["issues"] and preview["payload"]["body"] == SCRIPT
    assert not db.scalar(select(Approval.id)) and not db.scalar(select(ManualTask.id))
    db.refresh(row)
    if change == "suppressed":
        db.add(
            Suppression(
                scope=SuppressionScope.contact,
                contact_ref=row.contact_ref,
                reason="reject",
                created_at=datetime.now(UTC),
            )
        )
    elif change == "expired":
        row.review_due_at = datetime.now(UTC) - timedelta(days=1)
    elif change == "invalid":
        row.contact_usable = ContactUsable.invalid
    elif change:
        row.eligibility = Eligibility(change)
    db.commit()
    result = client.post(base + "/confirm", json={"preview_hash": preview["preview_hash"], "confirmed": True})
    if change in {"suppressed", "invalid", "blocked"}:
        assert result.status_code == 409, result.text
        assert not db.scalar(select(ManualTask.id)) and not db.scalar(select(Approval.id))
    else:
        assert result.status_code == 200, result.text
        assert result.json()["status"] == "manual"
        assert db.scalar(select(ManualTask.channel)) == Channel.phone


@pytest.fixture
def expired_number(db, phone, monkeypatch):
    from app.integrations import ai_runtime
    from app.modules.sales import contact_ranking, contacts

    row, base = phone
    lead = db.get(Lead, row.lead_id)
    lead.website = "https://restaurant.example"
    other = ChannelEligibility(lead_id=lead.id, channel=Channel.phone, contact_ref="+447700900321")
    db.add(other)
    db.flush()
    at = datetime.now(UTC) - timedelta(days=60)
    for r in (row, other):
        r.rule_version, r.reviewed_by = admission.VERSION, admission.AI_ACTOR
        r.review_due_at = at + timedelta(days=30)
    lead.raw = {
        **(lead.raw or {}),
        "admission_reviews": {
            str(r.id): {"status": "unknown", "method": "ai_rules", "checked_at": at.isoformat()} for r in (row, other)
        },
        "contact_review": {
            "website": lead.website,
            "version": contact_ranking.VERSION,
            "checked_at": at.isoformat(),
            "candidates": [{"channel": "phone", "value": other.contact_ref, "assessment": {"owner": "Other"}}],
        },
    }
    db.commit()
    calls = []

    def scan(url):
        calls.append(url)
        return {
            "url": url,
            "pages": [{"url": url, "ok": True}],
            "contacts": [
                {
                    "kind": "phone",
                    "value": r.contact_ref,
                    "page_url": url,
                    "evidence": [{"page_url": url, "text": f"Restaurant {r.contact_ref}"}],
                }
                for r in (row, other)
            ],
        }

    monkeypatch.setattr(ai_runtime, "available", lambda: True)
    monkeypatch.setattr(contacts, "scan_website", scan)
    return lead, row, other, base, calls, f"/api/leads/{lead.id}/auto-admission?refresh=true&contact_id={row.id}"


def test_automatic_refresh_only_updates_selected_number_and_never_grants_permission(
    client, db, expired_number, monkeypatch
):
    from app.integrations import research_judge as rj

    lead, row, other, base, calls, url = expired_number
    original = lead.raw

    class Judge:
        model = "test"
        usage: list[dict] = []

        def select_contacts(self, task, docs):
            (candidate,) = task["candidates"]
            assert candidate["value"] == row.contact_ref
            return rj.ContactJudgment(
                decisions=[
                    rj.ContactDecision(
                        candidate_id=candidate["candidate_id"],
                        recommendation="recommended",
                        affiliation="target",
                        owner="Restaurant",
                        purpose="general",
                        reason="官网有直接引用",
                        citations=[rj.Citation(document_id=docs[0]["id"], quote=docs[0]["text"], kind="identity")],
                    )
                ]
            )

    monkeypatch.setattr(rj, "ResearchJudge", Judge)
    assert client.post(base + "/preview").json()["issues"] == [NEED_SCRIPT] and not calls
    result = client.post(url)
    assert result.status_code == 200 and result.json()["ai"]["status"] == "completed", result.text
    db.expire_all()
    reviews = lead.raw["admission_reviews"]
    assert reviews[str(other.id)] == original["admission_reviews"][str(other.id)]
    assert lead.raw["contact_review"]["checked_at"] == original["contact_review"]["checked_at"]
    assert lead.raw["contact_review"]["candidates"][0] == original["contact_review"]["candidates"][0]
    assert reviews[str(row.id)]["contact_evidence"]["owner"] == "Restaurant"
    assert row.eligibility == Eligibility.unknown and not row.conditions
    issues = blocked_preview(client, db, base)
    assert issues == [NEED_SCRIPT]
    assert client.post(url).json()["ai"]["status"] == "needs_review"
    assert calls == [lead.website]


@pytest.mark.parametrize("reason", ["offline", "manual", "suppressed", "no_citations", "changed"])
def test_recheck_preserves_old_evidence_and_human_choices(client, db, expired_number, monkeypatch, reason):
    from app.integrations import ai_runtime
    from app.modules.sales import contact_ranking

    lead, row, other, base, calls, url = expired_number
    if reason == "offline":
        monkeypatch.setattr(ai_runtime, "available", lambda: False)
    if reason == "manual":
        allow(client, row)
        db.expire_all()
    if reason == "suppressed":
        db.add(
            Suppression(
                scope=SuppressionScope.contact,
                contact_ref=row.contact_ref,
                reason="reject",
                created_at=datetime.now(UTC),
            )
        )
        db.commit()

    def rank(_lead, found):
        if reason == "changed":
            allow(client, row)
        candidate = found["candidates"][0]
        candidate["assessment"] = {
            "recommendation": "recommended",
            "citations": [{"quote": "test"}] if reason == "changed" else [],
        }
        return {"status": "completed"}

    monkeypatch.setattr(contact_ranking, "rank", rank)
    before = lead.raw["admission_reviews"][str(row.id)]
    due = row.review_due_at
    response = client.post(url)
    assert response.status_code == 200 and response.json()["ai"]["status"] == "needs_review", response.text
    db.expire_all()
    assert lead.raw["admission_reviews"][str(row.id)] == before
    assert bool(calls) == (reason in {"no_citations", "changed"})
    if reason in {"changed", "manual"}:
        assert row.eligibility == Eligibility.allowed and row.conditions["confirmed"]
    else:
        assert row.review_due_at == due and row.eligibility == Eligibility.unknown
    assert not db.scalar(select(ManualTask.id))
