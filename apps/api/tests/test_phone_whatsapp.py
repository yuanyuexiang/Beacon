"""Phone conversion preserves independent channel decisions; never sends messages."""

import uuid

import pytest

from app.modules.leads.models import Lead
from app.modules.sales.models import Suppression, SuppressionScope
from app.modules.sales.service import now
from tests.test_imports import login
from tests.test_sales import _elig


def phone(client, db):
    login(client, db)
    lead = Lead(source_key="manual:phone-whatsapp", source_name="manual", name="Phone test")
    db.add(lead)
    db.commit()
    response = _elig(client, str(lead.id), channel="phone", contact_ref="+447700900123")
    assert response.status_code == 200, response.text
    row = response.json()
    return lead, row, f"/api/leads/{lead.id}/eligibility/{row['id']}/whatsapp"


def test_conversion_deduplicates_and_keeps_channel_decisions(client, db):
    lead, source, path = phone(client, db)
    converted = client.post(path, json={"contact_ref": "0044 (7700) 900-123"})
    assert converted.status_code == 200, converted.text
    row = converted.json()
    assert row["contact_ref"] == "+447700900123"
    assert row["contact_usable"] == "unknown" and row["eligibility"] == "unknown"
    assert str(source["id"]) in row["contact_source"]
    approved = _elig(client, str(lead.id), channel="whatsapp", contact_ref=row["contact_ref"]).json()
    duplicate = client.post(path, json={"contact_ref": row["contact_ref"]}).json()
    assert duplicate["id"] == approved["id"] and duplicate["eligibility"] == "allowed"
    original = next(r for r in client.get(f"/api/leads/{lead.id}/eligibility").json() if r["id"] == source["id"])
    assert original["channel"] == "phone" and original["eligibility"] == "allowed"


def test_conversion_rejects_invalid_target_and_suppression(client, db):
    lead, _, path = phone(client, db)
    assert client.post(path, json={"contact_ref": "07700900123"}).status_code == 400
    wrong = f"/api/leads/{lead.id}/eligibility/{uuid.uuid4()}/whatsapp"
    assert client.post(wrong, json={"contact_ref": "+447700900123"}).status_code == 404
    db.add(Suppression(scope=SuppressionScope.contact, contact_ref="+447700900123", reason="manual", created_at=now()))
    db.commit()
    assert client.post(path, json={"contact_ref": "+447700900123"}).status_code == 409


@pytest.mark.parametrize("change", [None, "expired", "blocked", "invalid", "suppressed", "changed"])
def test_phone_to_whatsapp_preview_confirm_claim_and_start(client, db, change):
    from datetime import timedelta

    from app.modules.sales.models import ChannelEligibility, ContactUsable, Eligibility, ManualTask
    from tests.test_communication import prepare

    lead, _, path = phone(client, db)
    number = "+447700900123"
    ref = client.post(path, json={"contact_ref": number}).json()
    code = client.post("/api/mobile/pairing").json()["code"]
    device = client.post("/api/mobile/device/pair", json={"code": code, "label": "Test"}).json()
    headers = {"Authorization": "Bearer " + device["token"]}
    beat = {"protocol": 2, "installed": ["whatsapp"], "ready": True, "accessibility": True, "app_version": "test"}
    assert client.post("/api/mobile/device/heartbeat", headers=headers, json=beat).status_code == 200
    draft = prepare(client, str(lead.id), channel="whatsapp", execution_mode="mobile", eligibility_id=ref["id"])[
        "draft"
    ]
    url = f"/api/communication/drafts/{draft['id']}"
    saved = client.put(url + "/message", json={"body_text": "Hello, who handles your menu?"})
    assert saved.status_code == 200 and not saved.json()["blockers"], saved.text
    args = {"device_id": device["device_id"]}
    preview = client.post(url + "/preview", json=args).json()
    assert not preview["issues"] and preview["payload"]["to"] == number
    assert not db.query(ManualTask).count()
    confirm = {**args, "preview_hash": preview["preview_hash"], "confirmed": True}
    assert client.post(url + "/confirm", json={**confirm, "confirmed": False}).status_code == 403
    response = client.post(url + "/confirm", json=confirm)
    assert response.status_code == 200 and response.json()["status"] == "mobile_queued", response.text
    assert client.post(url + "/confirm", json=confirm).json()["status"] == "existing"
    job = client.post("/api/mobile/device/claim", headers=headers).json()["job"]
    assert job["snapshot"]["target"] == number and job["snapshot"]["channel"] == "whatsapp"
    row = db.get(ChannelEligibility, uuid.UUID(ref["id"]))
    assert row.eligibility == Eligibility.unknown and not row.conditions and not row.evidence
    if change == "expired":
        row.review_due_at = now() - timedelta(days=1)
        row.conditions = {"version": "legacy", "decision": "unknown"}
    elif change == "blocked":
        row.eligibility = Eligibility.blocked
    elif change == "invalid":
        row.contact_usable = ContactUsable.invalid
    elif change == "suppressed":
        db.add(Suppression(scope=SuppressionScope.contact, contact_ref=number, reason="reject", created_at=now()))
    elif change == "changed":
        row.contact_ref = "+447700900345"
    db.commit()
    attempt = {"lease": job["lease"], "attempt": job["attempt"]}
    start = client.post(f"/api/mobile/device/jobs/{response.json()['job_id']}/start", headers=headers, json=attempt)
    assert start.status_code == (200 if change in (None, "expired") else 409), start.text
    assert db.query(ManualTask).one().sent_at is None
