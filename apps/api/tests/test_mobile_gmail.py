"""No network or real mail. Exercise device, sender and message guards together."""

from datetime import UTC, datetime, timedelta

import pytest
from fastapi import HTTPException
from sqlalchemy import select

from app.modules.gmail.models import EmailDelivery
from app.modules.leads.models import Lead
from app.modules.mobile.mail import address
from app.modules.mobile.models import Execution, GmailBinding
from app.modules.sales.models import ManualTask
from tests.test_sendflow import setup

HEARTBEAT = dict(protocol=4, installed=["gmail"], ready=True, accessibility=True, unlocked=True, app_version="1.0.6")
SENDER = "sales1@example.org"


def phone(client):
    code = client.post("/api/mobile/pairing").json()["code"]
    paired = client.post("/api/mobile/device/pair", json={"code": code, "label": "Test phone"}).json()
    headers = {"Authorization": "Bearer " + paired["token"]}
    assert client.post("/api/mobile/device/heartbeat", headers=headers, json=HEARTBEAT).status_code == 200
    return headers, paired["device_id"]


def bind(client, h, sender=SENDER):
    return client.post("/api/mobile/device/gmail", headers=h, json={"address": sender, "verified_from": sender})


def ready(client, db, monkeypatch):
    draft, calls = setup(client, db, monkeypatch, "mobile")
    lead = db.scalar(select(Lead))
    lead.assigned_to = "tester"
    db.commit()
    h, d = phone(client)
    r = bind(client, h)
    assert r.status_code == 200, r.text
    return f"/api/communication/drafts/{draft['id']}", h, dict(device_id=d, action="send_email"), calls


def queue(client, path, choice):
    p = client.post(path + "/preview", json=choice).json()
    assert not p["issues"], p
    assert p["payload"]["from"] == SENDER
    args = dict(**choice, preview_hash=p["preview_hash"], confirmed=True)
    result = client.post(path + "/confirm", json=args)
    assert result.status_code == 200, result.text
    assert client.post(path + "/confirm", json=args).json()["status"] == "existing"
    return result.json()


def test_send_mail_on_own_phone(client, db, monkeypatch):
    path, h, choice, calls = ready(client, db, monkeypatch)
    result = queue(client, path, choice)
    j = client.post("/api/mobile/device/claim", headers=h).json()["job"]
    assert j["id"] == result["job_id"]
    p = j["snapshot"]
    assert p["sender"] == SENDER and p["target"] == "info@example.com"
    assert p["subject"] == "Menu enquiry" and p["engine"] == "gmail-compose-v1"
    assert p["action"] == "send_email" and p["body"] and "sender_mode" not in p
    url = "/api/mobile/device/jobs/" + j["id"]
    attempt = {"attempt": j["attempt"], "lease": j["lease"]}
    assert client.post(url + "/start", json=attempt, headers=h).status_code == 200
    assert client.post(url + "/start", json=attempt, headers=h).status_code == 409
    assert bind(client, h, "other@example.org").status_code == 409
    # A click (or a forged "sent" response) cannot be counted as a delivered email.
    assert client.post(url + "/result", json={**attempt, "status": "sent"}, headers=h).status_code == 422
    assert (
        client.post(url + "/result", json={**attempt, "status": "unknown", "screenshot": "abc"}, headers=h).status_code
        == 422
    )
    for _ in range(2):
        r = client.post(url + "/result", json={**attempt, "status": "unknown"}, headers=h)
        assert r.status_code == 200, r.text
    assert not db.scalar(select(EmailDelivery.id)) and not calls
    assert not db.scalar(select(ManualTask)).sent_by
    assert bind(client, h, "other@example.org").status_code == 409
    execution = db.scalar(select(Execution))
    execution.lease_until = datetime.now(UTC) - timedelta(seconds=1)
    db.commit()
    resolution = client.post(
        f"/api/mobile/tasks/{result['task_id']}/resolve", json={"sent": True, "reason": "本人已核对发件记录"}
    )
    assert resolution.status_code == 200, resolution.text
    db.expire_all()
    assert db.scalar(select(ManualTask)).sent_by == "tester"
    assert db.scalar(select(Execution)).status == "sent"


def test_mail_requires_specific_phone_and_revalidation(client, db, monkeypatch):
    path, h, choice, calls = ready(client, db, monkeypatch)
    for wrong in ({}, {**choice, "action": "direct_message"}, {**choice, "device_id": phone(client)[1]}):
        assert client.post(path + "/preview", json=wrong).json()["issues"]
    p = client.post(path + "/preview", json=choice).json()
    assert bind(client, h, "other@example.org").status_code == 200
    assert (
        client.post(
            path + "/confirm", json={**choice, "preview_hash": p["preview_hash"], "confirmed": True}
        ).status_code
        == 409
    )
    assert bind(client, h).status_code == 200
    queue(client, path, choice)
    assert client.post("/api/mobile/device/heartbeat", headers=h, json={**HEARTBEAT, "protocol": 3}).status_code == 200
    assert client.post("/api/mobile/device/claim", headers=h).json().get("job") is None
    assert db.scalar(select(Execution)).status == "cancelled"
    assert not calls


def test_mobile_mail_sender_and_ownership(client, db, monkeypatch):
    path, h, choice, calls = ready(client, db, monkeypatch)
    mismatch = client.post(
        "/api/mobile/device/gmail", headers=h, json={"address": SENDER, "verified_from": "wrong@example.org"}
    )
    assert mismatch.status_code == 409
    assert db.scalar(select(GmailBinding)).address == SENDER
    db.scalar(select(Lead)).assigned_to = None
    db.commit()
    assert client.post(path + "/preview", json=choice).json()["issues"]
    assert not calls


@pytest.mark.parametrize(
    "bad", ["a@b", "a@foo.com,b@bar.com", "a@xyz.com?bcc=a@b.com", "a@x.com\n", "<a@b.org>", "a..a@b.org"]
)
def test_reject_multiple_mailboxes_or_header_injection(bad):
    with pytest.raises(HTTPException):
        address(bad)


def test_only_one_owner_can_bind_address_and_see_own_devices(client, db, monkeypatch):
    from tests.test_assignment import person
    from tests.test_users import session

    path, h, choice, calls = ready(client, db, monkeypatch)
    other = session(person(db, "other-sales", "member"))
    h2, device2 = phone(other)
    assert bind(other, h2, SENDER.upper()).status_code == 409
    assert bind(other, h2, "rep2@example.org").status_code == 200
    assert SENDER not in other.get("/api/mobile/devices").text
    assert "rep2@example.org" not in client.get("/api/mobile/devices").text
    assert other.post(path + "/preview", json=choice).status_code in (403, 404)
    assert client.post(path + "/preview", json={**choice, "device_id": device2}).json()["issues"]
    queue(client, path, choice)
    assert not other.post("/api/mobile/device/claim", headers=h2).json()["job"]
    assert bind(client, h, "new@example.org").status_code == 200
    assert db.scalar(select(Execution)).status == "cancelled"
    assert not client.post("/api/mobile/device/claim", headers=h).json()["job"]
    assert not calls


def test_personal_mail_never_falls_back_to_shared_api(client, db, monkeypatch):
    path, h, choice, calls = ready(client, db, monkeypatch)
    assert client.patch(path, json={"execution_mode": "gmail"}).status_code == 200
    assert client.post(path + "/preview").json()["issues"]
    assert not calls
    assert client.patch(path, json={"execution_mode": "mobile"}).status_code == 200
    assert client.post("/api/mobile/device/gmail", headers=h, json={"address": None}).status_code == 200
    assert client.post(path + "/preview", json=choice).json()["issues"]
    assert not db.scalar(select(GmailBinding))
    assert not calls


def test_owner_changes_after_claim_block_start(client, db, monkeypatch):
    from tests.test_assignment import person

    path, h, choice, calls = ready(client, db, monkeypatch)
    queue(client, path, choice)
    j = client.post("/api/mobile/device/claim", headers=h).json()["job"]
    person(db, "new-sales", "member")
    db.scalar(select(Lead)).assigned_to = "new-sales"
    db.commit()
    attempt = {"attempt": j["attempt"], "lease": j["lease"]}
    r = client.post(f"/api/mobile/device/jobs/{j['id']}/start", json=attempt, headers=h)
    assert r.status_code == 409
    assert not db.scalar(select(Execution)).started_at
    assert not calls


def test_recipient_claimed_by_other_rep_blocks_without_leaking_identity(client, db, monkeypatch):
    from app.modules.sales.models import Channel, ChannelEligibility
    from tests.test_assignment import person

    path, _, choice, calls = ready(client, db, monkeypatch)
    person(db, "second-sales", "member")
    other = Lead(name="Private branch", source_key="test:second", source_name="test", assigned_to="second-sales")
    db.add(other)
    db.flush()
    db.add(ChannelEligibility(lead_id=other.id, channel=Channel.email, contact_ref="INFO@example.com"))
    db.commit()
    result = client.post(path + "/preview", json=choice)
    assert "联系方式归属需核对" in result.text
    assert "Private branch" not in result.text and "second-sales" not in result.text
    assert not calls


def test_personal_default_and_duplicate_block_on_manual_path(client, db, monkeypatch):
    from tests.test_communication import prepare

    path, _, choice, calls = ready(client, db, monkeypatch)
    initial = client.post(path + "/preview", json=choice).json()["payload"]
    body = "Could you share a link to the menu?\n\n" + "\n\n".join(initial["body"].split("\n\n")[-2:])
    edit = client.put(
        path + "/message", json={"content_id": initial["content_id"], "subject": "Question", "body_text": body}
    )
    assert edit.status_code == 200, edit.text
    queue(client, path, choice)
    draft = prepare(client, str(db.scalar(select(Lead.id))), purpose="message", execution_mode="gmail")["draft"]
    assert draft["execution_mode"] == "mobile"
    new = f"/api/communication/drafts/{draft['id']}"
    body = db.scalar(select(Execution)).snapshot["body"]
    assert (
        client.put(new + "/message", json={"content_id": None, "subject": "Updated", "body_text": body}).status_code
        == 200
    )
    assert "在途或待核对" in client.post(new + "/preview", json=choice).text
    assert client.patch(new, json={"execution_mode": "manual"}).status_code == 200
    assert "在途或待核对" in client.post(new + "/preview").text
    assert not calls


def test_shared_queue_must_be_resolved_before_enabling_personal_mail(client, db, monkeypatch):
    draft, calls = setup(client, db, monkeypatch, "gmail")
    path = f"/api/communication/drafts/{draft['id']}"
    p = client.post(path + "/preview").json()
    assert not p["issues"]
    assert (
        client.post(path + "/confirm", json={"confirmed": True, "preview_hash": p["preview_hash"]}).status_code == 200
    )
    h, _ = phone(client)
    assert bind(client, h).status_code == 409
    assert not db.scalar(select(GmailBinding))
    assert "/send" not in calls
