"""No network or real mail. Exercise device, sender and message guards together."""

from datetime import UTC, datetime, timedelta

import pytest
from fastapi import HTTPException
from sqlalchemy import select

from app.modules.gmail.models import EmailDelivery
from app.modules.leads.models import Lead
from app.modules.mobile.mail import address
from app.modules.mobile.models import Device, Execution, GmailBinding
from app.modules.sales.models import ManualTask
from tests.test_assignment import assign, person
from tests.test_sendflow import setup
from tests.test_users import session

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
    reviewer = session(person(db, "reviewer", "director"))
    resolution = reviewer.post(
        f"/api/mobile/tasks/{result['task_id']}/resolve", json={"sent": True, "reason": "已与发件人核对记录"}
    )
    assert resolution.status_code == 200, resolution.text
    db.expire_all()
    assert db.scalar(select(ManualTask)).sent_by == "tester"
    assert db.scalar(select(Execution)).status == "sent"
    assert db.scalar(select(Execution)).result["resolution"]["by"] == "reviewer"


def test_mail_requires_specific_phone_and_revalidation(client, db, monkeypatch):
    path, h, choice, calls = ready(client, db, monkeypatch)
    assert client.post(path + "/preview").json()["issues"] == ["请为手机 Gmail 选择本人绑定的设备"]
    for wrong in ({**choice, "action": "direct_message"}, {**choice, "device_id": phone(client)[1]}):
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


def test_mobile_mail_sender_mismatch_preserves_binding(client, db, monkeypatch):
    path, h, choice, calls = ready(client, db, monkeypatch)
    mismatch = client.post(
        "/api/mobile/device/gmail", headers=h, json={"address": SENDER, "verified_from": "wrong@example.org"}
    )
    assert mismatch.status_code == 409
    assert db.scalar(select(GmailBinding)).address == SENDER
    assert not client.post(path + "/preview", json=choice).json()["issues"]
    assert not calls


@pytest.mark.parametrize("actor", ["tester", "director"])
@pytest.mark.parametrize("owner", [None, "sales"])
def test_mobile_gmail_uses_existing_store_access(client, db, monkeypatch, actor, owner):
    draft, calls = setup(client, db, monkeypatch, "mobile")
    path = f"/api/communication/drafts/{draft['id']}"
    identity = str(db.scalar(select(Lead.id)))
    sales = session(person(db, "sales", "member"))
    assert assign(client, identity, "sales").json()["items"][0]["changed"]
    if owner is None:
        # Returning a store also clears the existing draft's assignee.
        assert assign(client, identity, None, "sales").json()["items"][0]["changed"]
        assert sales.post(path + "/preview").status_code in (403, 404)
    manager = client if actor == "tester" else session(person(db, actor, "director"))
    h, device = phone(manager)
    connect_current(manager, h)
    choice = {"device_id": device, "action": "send_email"}
    p = manager.post(path + "/preview", json=choice).json()
    assert not p["issues"], p
    response = manager.post(path + "/confirm", json={**choice, "preview_hash": p["preview_hash"], "confirmed": True})
    assert response.status_code == 200, response.text
    job = manager.post(DEVICE + "/claim", headers=h).json()["job"]
    assert job and job["id"] == response.json()["job_id"]
    assert job["snapshot"]["owner"] == actor
    assert job["snapshot"]["task_owner"] == (owner or actor)
    url = DEVICE + "/jobs/" + job["id"]
    attempt = {"attempt": job["attempt"], "lease": job["lease"]}
    assert verify(manager, h, url, attempt).status_code == 200
    assert manager.post(url + "/start", headers=h, json=attempt).status_code == 200
    assert db.scalar(select(Lead.assigned_to)) == owner
    assert db.scalar(select(ManualTask.assigned_to)) == owner
    assert db.scalar(select(Execution.confirmed_by)) == actor
    assert not calls


@pytest.mark.parametrize(
    "bad", ["a@b", "a@foo.com,b@bar.com", "a@xyz.com?bcc=a@b.com", "a@x.com\n", "<a@b.org>", "a..a@b.org"]
)
def test_reject_multiple_mailboxes_or_header_injection(bad):
    with pytest.raises(HTTPException):
        address(bad)


def test_only_one_owner_can_bind_address_and_see_own_devices(client, db, monkeypatch):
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


def test_shared_recipient_does_not_block_member_or_reveal_other_lead(client, db, monkeypatch):
    from app.modules.sales.models import Channel, ChannelEligibility

    draft, calls = setup(client, db, monkeypatch, "mobile")
    path = f"/api/communication/drafts/{draft['id']}"
    sales = session(person(db, "first-sales", "member"))
    assert assign(client, str(db.scalar(select(Lead.id))), "first-sales").json()["items"][0]["changed"]
    person(db, "second-sales", "member")
    other = Lead(name="Private branch", source_key="test:second", source_name="test", assigned_to="second-sales")
    db.add(other)
    db.flush()
    db.add(ChannelEligibility(lead_id=other.id, channel=Channel.email, contact_ref="INFO@example.com"))
    db.commit()
    h, device = phone(sales)
    assert bind(sales, h).status_code == 200
    choice = {"device_id": device, "action": "send_email"}
    result = sales.post(path + "/preview", json=choice)
    assert not result.json()["issues"], result.text
    assert "Private branch" not in result.text and "second-sales" not in result.text
    queued = queue(sales, path, choice)
    assert sales.post(DEVICE + "/claim", headers=h).json()["job"]["id"] == queued["job_id"]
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


CURRENT = {**HEARTBEAT, "protocol": 5, "app_version": "1.0.7"}
DEVICE = "/api/mobile/device"


def connect_current(client, headers):
    response = client.post(DEVICE + "/heartbeat", headers=headers, json=CURRENT)
    assert response.status_code == 200, response.text
    return response.json()


def current_job(client, db, monkeypatch, *, existing=False):
    draft, calls = setup(client, db, monkeypatch, "mobile")
    lead = db.scalar(select(Lead))
    lead.assigned_to = "tester"
    db.commit()
    path = f"/api/communication/drafts/{draft['id']}"
    h, device = phone(client)
    if existing:
        assert bind(client, h).status_code == 200
    state = connect_current(client, h)
    assert bool(state["gmail"]) == existing
    choice = {"device_id": device, "action": "send_email"}
    preview = client.post(path + "/preview", json=choice).json()
    assert not preview["issues"], preview
    assert preview["payload"]["from"] == (SENDER if existing else "Gmail 当前登录账号")
    args = {**choice, "preview_hash": preview["preview_hash"], "confirmed": True}
    response = client.post(path + "/confirm", json=args)
    assert response.status_code == 200, response.text
    assert client.post(path + "/confirm", json=args).json()["status"] == "existing"
    job = client.post(DEVICE + "/claim", headers=h).json()["job"]
    assert job and job["id"] == response.json()["job_id"]
    p = job["snapshot"]
    assert p["sender_mode"] == "current_app" and p["protocol"] == 5 and p["engine"] == "gmail-compose-v2"
    assert ("binding_revision" in p) == existing
    assert not calls and not db.scalar(select(EmailDelivery.id))
    return h, DEVICE + "/jobs/" + job["id"], {"attempt": job["attempt"], "lease": job["lease"]}, job


def verify(client, h, url, attempt, sender=SENDER):
    return client.post(url + "/gmail-sender", headers=h, json={**attempt, "sender": sender})


@pytest.mark.parametrize("existing", [False, True])
def test_current_gmail_without_setup_checks_actual_sender_before_start(client, db, monkeypatch, existing):
    h, url, attempt, job = current_job(client, db, monkeypatch, existing=existing)
    assert client.post(url + "/start", headers=h, json=attempt).status_code == 409
    assert bind(client, h, "fake@example.org").status_code == 409
    assert verify(client, h, url, {**attempt, "attempt": 3}).status_code == 409
    assert verify(client, h, url, attempt, "multi@example.org,other@example.org").status_code == 422
    if not existing:
        assert not db.scalar(select(GmailBinding))
    for _ in range(2):
        check = verify(client, h, url, attempt, SENDER.upper())
        assert check.status_code == 200, check.text
        assert check.json() == {"sender": SENDER}
    assert connect_current(client, h)["gmail"]["address"] == SENDER
    assert db.scalar(select(GmailBinding)).address == SENDER
    assert client.post(url + "/start", headers=h, json=attempt).status_code == 200
    assert client.post(url + "/start", headers=h, json=attempt).status_code == 409
    assert verify(client, h, url, attempt).status_code == 409
    assert client.post(url + "/result", headers=h, json={**attempt, "status": "sent"}).status_code == 422
    assert client.post(url + "/result", headers=h, json={**attempt, "status": "unknown"}).status_code == 200
    task = client.get("/api/mobile/tasks/" + job["task_id"]).json()
    assert task["snapshot"] == job["snapshot"] and task["verified_sender"] == SENDER
    conversation = client.get("/api/communication/conversations/" + job["snapshot"]["lead_id"]).json()
    assert any(m.get("mobile_sender") == SENDER for c in conversation["items"] for m in c["messages"])
    assert not db.scalar(select(EmailDelivery.id))


def test_current_gmail_rejects_shared_address_without_exposing_owner(client, db, monkeypatch):
    h, url, attempt, _ = current_job(client, db, monkeypatch)
    other = session(person(db, "another-sales", "member"))
    h2, _ = phone(other)
    assert bind(other, h2).status_code == 200
    assert verify(other, h2, url, attempt).status_code == 409
    result = verify(client, h, url, attempt)
    assert result.status_code == 409 and "another-sales" not in result.text
    assert client.post(url + "/start", headers=h, json=attempt).status_code == 409
    assert not db.get(GmailBinding, "tester")
    assert not db.scalar(select(Execution)).started_at


def test_current_gmail_switch_requires_new_confirmation_and_revision(client, db, monkeypatch):
    h, url, attempt, _ = current_job(client, db, monkeypatch, existing=True)
    assert verify(client, h, url, attempt, "other@example.org").status_code == 409
    assert client.post(url + "/start", headers=h, json=attempt).status_code == 409
    assert client.post(DEVICE + "/gmail", headers=h, json={"address": None}).status_code == 409
    state = connect_current(client, h)
    reset = {"address": None, "expected_revision": state["gmail"]["revision"]}
    assert client.post(DEVICE + "/gmail", headers=h, json=reset).status_code == 200
    assert client.post(DEVICE + "/gmail", headers=h, json=reset).status_code == 409
    assert not db.scalar(select(GmailBinding))
    assert db.scalar(select(Execution)).status == "cancelled"
    assert verify(client, h, url, attempt).status_code == 409
    assert client.post(url + "/start", headers=h, json=attempt).status_code == 409


def test_current_gmail_owner_changed_before_sender_check(client, db, monkeypatch):
    h, url, attempt, _ = current_job(client, db, monkeypatch)
    db.scalar(select(Lead)).assigned_to = None
    db.commit()
    assert verify(client, h, url, attempt).status_code == 409
    assert not db.scalar(select(GmailBinding))


def test_existing_v4_mail_keeps_confirmed_address_after_upgrade(client, db, monkeypatch):
    path, h, choice, calls = ready(client, db, monkeypatch)
    queue(client, path, choice)
    connect_current(client, h)
    job = client.post(DEVICE + "/claim", headers=h).json()["job"]
    assert job["snapshot"]["protocol"] == 4 and job["snapshot"]["sender"] == SENDER
    url = DEVICE + "/jobs/" + job["id"]
    attempt = {"attempt": job["attempt"], "lease": job["lease"]}
    assert verify(client, h, url, attempt).status_code == 409
    assert client.post(url + "/start", headers=h, json=attempt).status_code == 200
    assert not calls


def test_current_gmail_expired_attempt_cannot_claim_address(client, db, monkeypatch):
    h, url, attempt, _ = current_job(client, db, monkeypatch)
    db.scalar(select(Execution)).lease_until = datetime.now(UTC) - timedelta(seconds=1)
    db.commit()
    assert verify(client, h, url, attempt).status_code == 409
    assert not db.scalar(select(GmailBinding))


def test_current_gmail_blank_preview_locks_the_verified_sender_for_start(client, db, monkeypatch):
    import uuid

    h, url, attempt, _ = current_job(client, db, monkeypatch)
    assert verify(client, h, url, attempt).status_code == 200
    b = db.scalar(select(GmailBinding))
    b.revision = uuid.uuid4()
    db.commit()
    assert client.post(url + "/start", headers=h, json=attempt).status_code == 409
    assert not db.scalar(select(Execution)).started_at


def test_current_gmail_reuses_old_identity_only_after_previous_device_revoked(client, db, monkeypatch):
    path, old, _, calls = ready(client, db, monkeypatch)
    h, device = phone(client)
    assert not connect_current(client, h)["gmail"]
    choice = {"device_id": device, "action": "send_email"}
    assert client.post(path + "/preview", json=choice).json()["issues"]
    assert client.post(DEVICE + "/unbind", headers=old, json={}).status_code == 200
    assert connect_current(client, h)["gmail"]["address"] == SENDER
    queue(client, path, choice)
    job = client.post(DEVICE + "/claim", headers=h).json()["job"]
    url = DEVICE + "/jobs/" + job["id"]
    attempt = {"attempt": job["attempt"], "lease": job["lease"]}
    assert verify(client, h, url, attempt, "unrelated@example.org").status_code == 409
    assert verify(client, h, url, attempt).status_code == 200
    assert str(db.scalar(select(GmailBinding)).device_id) == device
    assert client.post(url + "/start", headers=h, json=attempt).status_code == 200
    assert not calls


def test_current_gmail_queue_keeps_other_previews_but_not_changed_content(client, db, monkeypatch):
    from app.modules.mobile import mail

    h, url, attempt, job = current_job(client, db, monkeypatch)
    frozen = job["snapshot"]
    assert verify(client, h, url, attempt).status_code == 200
    live = {**frozen, "sender": SENDER, "binding_revision": str(db.scalar(select(GmailBinding)).revision)}
    assert mail.matches(frozen, live)
    for key in ["target", "body", "subject", "owner", "task_owner", "content_hash", "action", "lead_id"]:
        assert not mail.matches(frozen, {**live, key: "changed"})
    assert not mail.matches(live, {**live, "sender": "another@example.org"})
    assert not mail.matches(live, {**live, "binding_revision": "changed"})
    assert not mail.matches(live, frozen)


COMPOSE = {**CURRENT, "protocol": 6, "app_version": "1.0.9", "installed": ["gmail", "whatsapp"]}
OPENED = {"status": "unknown", "reason_code": "gmail_draft_opened"}
APP = {**COMPOSE, "protocol": 7, "app_version": "1.0.10"}
APP_SENT = {"status": "sent", "reason_code": "gmail_sent_confirmed"}
NOT_CLICKED = {"status": "needs_action", "reason_code": "gmail_not_clicked"}


def queue_compose(client, path, device, heartbeat=COMPOSE):
    choice = {"device_id": device, "action": "send_email"}
    preview = client.post(path + "/preview", json=choice).json()
    assert not preview["issues"], preview
    assert preview["payload"]["from"] == "Gmail 当前登录账号"
    p = preview["payload"]["mobile_context"]["payload"]
    automatic = heartbeat["protocol"] == 7
    assert p["protocol"] == heartbeat["protocol"]
    assert p["engine"] == ("gmail-app-v4" if automatic else "gmail-compose-v3")
    assert p["sender_mode"] == ("current_app" if automatic else "manual_confirm")
    assert p["sender"] == "Gmail 当前登录账号" and "binding_revision" not in p
    assert p["action"] == "send_email" and p["target"] == "info@example.com" and p["subject"] and p["body"]
    args = {**choice, "preview_hash": preview["preview_hash"], "confirmed": True}
    response = client.post(path + "/confirm", json=args)
    assert response.status_code == 200, response.text
    assert ("自动发送" if automatic else "手动点击发送") in response.json()["message"]
    if automatic:
        assert "手动" not in response.json()["message"]
    assert client.post(path + "/confirm", json=args).json()["status"] == "existing"
    return response.json()


def compose_job(client, db, monkeypatch, *, existing=False, heartbeat=COMPOSE):
    draft, calls = setup(client, db, monkeypatch, "mobile")
    h, device = phone(client)
    if existing:
        assert bind(client, h).status_code == 200
    assert client.post(DEVICE + "/heartbeat", headers=h, json=heartbeat).status_code == 200
    result = queue_compose(client, f"/api/communication/drafts/{draft['id']}", device, heartbeat)
    job = client.post(DEVICE + "/claim", headers=h).json()["job"]
    assert job and job["id"] == result["job_id"] and not calls
    assert job["snapshot"]["protocol"] == heartbeat["protocol"] and job["snapshot"]["subject"] == "Menu enquiry"
    return h, DEVICE + "/jobs/" + job["id"], {"attempt": job["attempt"], "lease": job["lease"]}, job


@pytest.mark.parametrize("existing", [False, True])
@pytest.mark.parametrize("sent", [True, False])
def test_compose_requires_manual_result_without_assuming_sender(client, db, monkeypatch, existing, sent):
    h, url, attempt, job = compose_job(client, db, monkeypatch, existing=existing)
    task_url = "/api/mobile/tasks/" + job["task_id"]
    opened = {**attempt, **OPENED, "detail": "不可信的发件人或发送结果"}
    assert verify(client, h, url, attempt).status_code == 409
    assert client.post(url + "/result", headers=h, json=opened).status_code == 422
    assert client.post(url + "/start", headers=h, json=attempt).status_code == 200
    assert client.post(url + "/start", headers=h, json=attempt).status_code == 409
    assert client.post(url + "/result", headers=h, json={**attempt, **APP_SENT}).status_code == 422
    for invalid in [{"status": "sent"}, {"status": "needs_action"}, {"screenshot": "abc"}, {"reason_code": "sent"}]:
        assert client.post(url + "/result", headers=h, json={**opened, **invalid}).status_code == 422
    for _ in range(2):
        response = client.post(url + "/result", headers=h, json=opened)
        assert response.status_code == 200, response.text
        assert response.json()["status"] == "unknown" and response.json()["verified_sender"] is None
    info = client.get(task_url).json()
    assert info["reason_code"] == OPENED["reason_code"] and info["hold"]["wait_seconds"] == 0
    assert "手动点击发送" in info["error"] and "不可信" not in info["error"]
    assert db.scalar(select(GmailBinding.address)) == (SENDER if existing else None)
    assert not db.scalar(select(ManualTask.sent_at)) and not db.scalar(select(EmailDelivery.id))
    assert not client.post(DEVICE + "/claim", headers=h).json()["job"]
    state = client.post(DEVICE + "/state", headers=h).json()
    assert info["hold"].pop("gmail_review_required") is True
    assert state["hold"] is None and state["reviews"] == [
        {**info["hold"], "channel": "gmail", "reason_code": "gmail_draft_opened"}
    ]
    [review] = client.get("/api/mobile/devices").json()[0]["reviews"]
    assert review["engine"] == "gmail-compose-v3" and review["reason_code"] == "gmail_draft_opened"
    conversation = client.get("/api/communication/conversations/" + job["snapshot"]["lead_id"]).json()
    [message] = [m for c in conversation["items"] for m in c["messages"] if m["id"] == "task:" + job["task_id"]]
    assert message["mobile_sender"] is None and message["mobile_engine"] == "gmail-compose-v3"
    assert message["mobile_reason_code"] == "gmail_draft_opened" and message["status"] == "unknown"
    resolution = {"sent": sent, "reason": "已在手机人工核对"}
    assert client.post(task_url + "/resolve", json=resolution).status_code == 200
    assert client.post(url + "/result", headers=h, json=opened).json()["status"] == ("sent" if sent else "failed")
    assert not client.post(DEVICE + "/state", headers=h).json()["reviews"]
    assert not client.post(DEVICE + "/claim", headers=h).json()["job"]
    db.expire_all()
    t = db.scalar(select(ManualTask))
    assert bool(t.sent_at) == sent and t.sent_at == t.sent_recorded_at
    assert not db.scalar(select(EmailDelivery.id))


def test_compose_generic_unknown_keeps_lease_and_cannot_be_relabelled(client, db, monkeypatch):
    h, url, attempt, job = compose_job(client, db, monkeypatch)
    assert client.post(url + "/start", headers=h, json=attempt).status_code == 200
    unknown = {**attempt, "status": "unknown", "reason_code": "send_unconfirmed"}
    assert client.post(url + "/result", headers=h, json=unknown).json()["hold"]["wait_seconds"] > 0
    assert client.post(url + "/result", headers=h, json={**attempt, **OPENED}).status_code == 409
    resolution = {"sent": False, "reason": "没有打开写信页"}
    assert client.post("/api/mobile/tasks/" + job["task_id"] + "/resolve", json=resolution).status_code == 409


def test_compose_ignores_other_phones_legacy_binding_but_needs_own_ready_device(client, db, monkeypatch):
    path, _, _, calls = ready(client, db, monkeypatch)
    h, device = phone(client)
    choice = {"device_id": device, "action": "send_email"}
    invalid_states: list[dict] = [{"accessibility": False}, {"installed": []}, {"ready": False}]
    for invalid in invalid_states:
        assert client.post(DEVICE + "/heartbeat", headers=h, json={**COMPOSE, **invalid}).status_code == 200
        assert client.post(path + "/preview", json=choice).json()["issues"]
    other = session(person(db, "other", "member"))
    theirs, foreign = phone(other)
    assert other.post(DEVICE + "/heartbeat", headers=theirs, json=COMPOSE).status_code == 200
    assert client.post(path + "/preview", json={**choice, "device_id": foreign}).json()["issues"]
    assert client.post(DEVICE + "/heartbeat", headers=h, json=COMPOSE).status_code == 200
    queue_compose(client, path, device)
    assert not other.post(DEVICE + "/claim", headers=theirs).json()["job"]
    assert client.post(DEVICE + "/claim", headers=h).json()["job"]["snapshot"]["sender"] == "Gmail 当前登录账号"
    assert db.scalar(select(GmailBinding.address)) == SENDER and not calls


def test_legacy_gmail_cannot_report_compose_handoff(client, db, monkeypatch):
    h, url, attempt, job = current_job(client, db, monkeypatch)
    assert verify(client, h, url, attempt).status_code == 200
    assert client.post(url + "/start", headers=h, json=attempt).status_code == 200
    assert client.post(DEVICE + "/heartbeat", headers=h, json=COMPOSE).status_code == 200
    assert client.post(url + "/result", headers=h, json={**attempt, **OPENED}).status_code == 422
    assert client.post(url + "/result", headers=h, json={**attempt, **APP_SENT}).status_code == 422
    response = client.post(url + "/result", headers=h, json={**attempt, "status": "unknown"})
    assert response.json()["hold"]["wait_seconds"] > 0 and response.json()["id"] == job["id"]


@pytest.mark.parametrize("old", [HEARTBEAT, CURRENT])
@pytest.mark.parametrize("new", [COMPOSE, APP])
def test_compose_upgrade_invalidates_old_preview_and_queue(client, db, monkeypatch, old, new):
    path, h, choice, calls = ready(client, db, monkeypatch)
    assert client.post(DEVICE + "/heartbeat", headers=h, json=old).status_code == 200
    stale = client.post(path + "/preview", json=choice).json()
    assert client.post(DEVICE + "/heartbeat", headers=h, json=new).status_code == 200
    args = {**choice, "preview_hash": stale["preview_hash"], "confirmed": True}
    assert client.post(path + "/confirm", json=args).status_code == 409
    assert client.post(DEVICE + "/heartbeat", headers=h, json=old).status_code == 200
    queue(client, path, choice)
    assert client.post(DEVICE + "/heartbeat", headers=h, json=new).status_code == 200
    assert not client.post(DEVICE + "/claim", headers=h).json()["job"]
    job = db.scalar(select(Execution))
    assert job.status == "cancelled" and "重新预览" in job.error and not calls


@pytest.mark.parametrize("reason", ["cancel", "downgrade", "reassign", "suppression"])
@pytest.mark.parametrize("heartbeat", [COMPOSE, APP])
def test_compose_rechecks_before_opening(client, db, monkeypatch, reason, heartbeat):
    from app.modules.sales import service
    from app.modules.sales.models import Suppression, SuppressionScope

    h, url, attempt, job = compose_job(client, db, monkeypatch, heartbeat=heartbeat)
    if reason == "cancel":
        assert client.post("/api/mobile/tasks/" + job["task_id"] + "/cancel").json()["status"] == "cancelled"
    elif reason == "downgrade":
        connect_current(client, h)
    elif reason == "reassign":
        person(db, "other", "member")
        db.scalar(select(Lead)).assigned_to = "other"
        db.commit()
    else:
        db.add(
            Suppression(
                lead_id=job["snapshot"]["lead_id"], scope=SuppressionScope.lead, reason="stop", created_at=service.now()
            )
        )
        db.commit()
    assert client.post(url + "/start", headers=h, json=attempt).status_code == 409
    assert not db.scalar(select(Execution.started_at))
    rejected = client.post(url + "/result", headers=h, json={**attempt, "status": "needs_action"})
    if reason in {"cancel", "downgrade"}:
        assert rejected.json()["status"] == "cancelled"
        late = client.post(url + "/result", headers=h, json={**attempt, "status": "unknown"})
        assert late.json()["status"] == "cancelled"
    else:
        assert rejected.json()["status"] == "needs_action"
    assert not client.post(DEVICE + "/state", headers=h).json()["reviews"]


def follow_up_mail(client, job, heartbeat):
    from tests.test_communication import prepare

    draft = prepare(client, job["snapshot"]["lead_id"], purpose="message", execution_mode="mobile")["draft"]
    path = f"/api/communication/drafts/{draft['id']}"
    body = "Could you share a link to the menu?\n\n" + "\n\n".join(job["snapshot"]["body"].split("\n\n")[-2:])
    edit = {"content_id": None, "subject": "Question", "body_text": body}
    revised = client.put(path + "/message", json=edit)
    assert revised.status_code == 200, revised.text
    return queue_compose(client, path, job["device_id"], heartbeat), edit


def claim_social_behind_gmail(client, h, job, edit):
    from tests.test_communication import prepare
    from tests.test_sales import _elig

    lead = job["snapshot"]["lead_id"]
    number = _elig(client, lead, channel="whatsapp", contact_ref="+447700900567").json()
    social = prepare(
        client, lead, channel="whatsapp", eligibility_id=number["id"], execution_mode="mobile", purpose="message"
    )["draft"]
    path = f"/api/communication/drafts/{social['id']}"
    assert client.put(path + "/message", json=edit).status_code == 200
    choice = {"device_id": job["device_id"], "action": "direct_message"}
    preview = client.post(path + "/preview", json=choice).json()
    assert not preview["issues"], preview
    queued = client.post(path + "/confirm", json={**choice, "preview_hash": preview["preview_hash"], "confirmed": True})
    assert queued.status_code == 200, queued.text
    claimed = client.post(DEVICE + "/claim", headers=h).json()["job"]
    assert claimed["id"] == queued.json()["job_id"] and claimed["snapshot"]["channel"] == "whatsapp"
    return claimed


@pytest.mark.parametrize("report", ["gmail_draft_opened", "send_unconfirmed", None])
def test_compose_started_defers_only_gmail_on_same_device(client, db, monkeypatch, report):
    from app.modules.mobile.mail import duplicate

    h, url, attempt, job = compose_job(client, db, monkeypatch)
    assert client.post(url + "/start", headers=h, json=attempt).status_code == 200
    assert client.post(DEVICE + "/heartbeat", headers=h, json=COMPOSE).status_code == 200
    assert client.post(url + "/result", headers=h, json={**attempt, **APP_SENT}).status_code == 422
    if report:
        result = {**attempt, "status": "unknown", "reason_code": report}
        assert client.post(url + "/result", headers=h, json=result).status_code == 200
    else:
        # 进程在 /start 后退出，写信页可能已经打开，但没有任何回执。
        db.get(Execution, job["id"]).lease_until = datetime.now(UTC) - timedelta(seconds=1)
        db.commit()
    [review] = client.post(DEVICE + "/state", headers=h).json()["reviews"]
    assert review["channel"] == "gmail" and review.get("reason_code") == report
    [web] = client.get("/api/mobile/devices").json()[0]["reviews"]
    assert web["gmail_review_required"] and web["reason_code"] == report
    task_url = "/api/mobile/tasks/" + job["task_id"]
    assert client.get(task_url).json()["hold"]["gmail_review_required"]
    assert not client.post(DEVICE + "/claim", headers=h).json()["job"]
    assert duplicate(db, "info@example.com", job["snapshot"]["body"])
    next_mail, edit = follow_up_mail(client, job, COMPOSE)
    assert "上一封 Gmail" in next_mail["message"]
    waiting = client.post(DEVICE + "/claim", headers=h).json()
    assert waiting["job"] is None and "上一封 Gmail" in waiting["waiting"]
    claimed = claim_social_behind_gmail(client, h, job, edit)
    social_attempt = {"attempt": claimed["attempt"], "lease": claimed["lease"]}
    social_job = DEVICE + "/jobs/" + claimed["id"]
    for receipt in (APP_SENT, NOT_CLICKED):
        forged = client.post(social_job + "/result", headers=h, json={**social_attempt, **receipt})
        assert forged.status_code == 422
    assert client.post("/api/mobile/tasks/" + claimed["task_id"] + "/cancel").status_code == 200
    resolution = {"sent": False, "reason": "已核实写信页未发送"}
    if report == "send_unconfirmed":
        assert client.post(task_url + "/resolve", json=resolution).status_code == 409
        db.get(Execution, job["id"]).lease_until = datetime.now(UTC) - timedelta(seconds=1)
        db.commit()
    assert client.post(task_url + "/resolve", json=resolution).status_code == 200
    assert client.post(DEVICE + "/claim", headers=h).json()["job"]["id"] == next_mail["job_id"]


@pytest.mark.parametrize("existing", [False, True])
def test_app_only_accepts_explicit_gmail_confirmation_after_start(client, db, monkeypatch, existing):
    h, url, attempt, job = compose_job(client, db, monkeypatch, existing=existing, heartbeat=APP)
    assert verify(client, h, url, attempt).status_code == 409
    assert client.post(url + "/result", headers=h, json={**attempt, **APP_SENT}).status_code == 409
    assert client.post(url + "/result", headers=h, json={**attempt, **NOT_CLICKED}).status_code == 409
    assert client.post(url + "/start", headers=h, json=attempt).status_code == 200
    assert client.post(url + "/start", headers=h, json=attempt).status_code == 409
    progress = client.post(url + "/progress", headers=h, json={**attempt, "stage": "composing"})
    assert "收件人" in progress.json()["progress"] and "发件地址" not in progress.text
    for invalid in (
        {"status": "sent"},
        {"status": "sent", "reason_code": "sent"},
        {"status": "sent", "reason_code": "send_unconfirmed"},
        {**APP_SENT, "status": "unknown"},
        {**APP_SENT, "screenshot": "abc"},
        {**NOT_CLICKED, "status": "sent"},
        OPENED,
    ):
        assert client.post(url + "/result", headers=h, json={**attempt, **invalid}).status_code == 422
    assert not db.scalar(select(ManualTask.sent_at))
    for _ in range(2):
        receipt = client.post(url + "/result", headers=h, json={**attempt, **APP_SENT})
        assert receipt.status_code == 200, receipt.text
        assert receipt.json()["status"] == "sent" and receipt.json()["verified_sender"] is None
    assert client.post(url + "/result", headers=h, json={**attempt, "status": "unknown"}).status_code == 409
    db.expire_all()
    task = db.scalar(select(ManualTask))
    assert task.sent_at and task.sent_by == "tester" and task.status.value == "sent_manual"
    assert db.scalar(select(GmailBinding.address)) == (SENDER if existing else None)
    assert not db.scalar(select(EmailDelivery.id))
    state = client.post(DEVICE + "/state", headers=h).json()
    assert not state["hold"] and not state["reviews"]
    conversation = client.get("/api/communication/conversations/" + job["snapshot"]["lead_id"]).json()
    [message] = [m for c in conversation["items"] for m in c["messages"] if m["id"] == "task:" + job["task_id"]]
    assert message["status"] == "sent" and message["mobile_sender"] is None
    assert message["mobile_engine"] == "gmail-app-v4" and message["mobile_reason_code"] == "gmail_sent_confirmed"
    next_mail, _ = follow_up_mail(client, job, APP)
    assert client.post(DEVICE + "/claim", headers=h).json()["job"]["id"] == next_mail["job_id"]


@pytest.mark.parametrize(
    ("start", "outcome"),
    [
        (False, {"status": "needs_action", "reason_code": "execution_error"}),
        (False, {"status": "failed", "reason_code": "execution_error"}),
        (True, NOT_CLICKED),
        (True, {"status": "unknown", "reason_code": "send_unconfirmed"}),
    ],
)
def test_app_never_replays_or_pauses_for_unconfirmed_send(client, db, monkeypatch, start, outcome):
    from app.modules.mobile.mail import duplicate

    h, url, attempt, job = compose_job(client, db, monkeypatch, heartbeat=APP)
    if start:
        assert client.post(url + "/start", headers=h, json=attempt).status_code == 200
        for status in ("failed", "needs_action"):
            assert client.post(url + "/result", headers=h, json={**attempt, "status": status}).status_code == 409
    for _ in range(2):
        result = client.post(url + "/result", headers=h, json={**attempt, **outcome})
        assert result.status_code == 200 and result.json()["status"] == outcome["status"]
    assert not db.scalar(select(ManualTask.sent_at))
    assert not client.post(DEVICE + "/claim", headers=h).json()["job"]
    state = client.post(DEVICE + "/state", headers=h).json()
    if outcome["status"] == "unknown":
        [review] = state["reviews"]
        assert review["channel"] == "gmail" and review["engine"] == "gmail-app-v4"
        assert review["reason_code"] == "send_unconfirmed" and review["wait_seconds"] > 0
        [web] = client.get("/api/mobile/devices").json()[0]["reviews"]
        assert not web.get("gmail_review_required") and not result.json()["hold"].get("gmail_review_required")
        assert duplicate(db, job["snapshot"]["target"], job["snapshot"]["body"])
    else:
        assert not state["reviews"]
    next_mail, _ = follow_up_mail(client, job, APP)
    assert "上一封 Gmail" not in next_mail["message"]
    assert client.post(DEVICE + "/claim", headers=h).json()["job"]["id"] == next_mail["job_id"]


@pytest.mark.parametrize(("before", "after"), [(COMPOSE, APP), (APP, COMPOSE)])
def test_app_switch_requires_fresh_confirmation_in_both_directions(client, db, monkeypatch, before, after):
    path, h, choice, _ = ready(client, db, monkeypatch)
    assert client.post(DEVICE + "/heartbeat", headers=h, json=before).status_code == 200
    stale = client.post(path + "/preview", json=choice).json()
    assert client.post(DEVICE + "/heartbeat", headers=h, json=after).status_code == 200
    args = {**choice, "preview_hash": stale["preview_hash"], "confirmed": True}
    assert client.post(path + "/confirm", json=args).status_code == 409
    queue_compose(client, path, choice["device_id"], after)
    job = client.post(DEVICE + "/claim", headers=h).json()["job"]
    assert client.post(DEVICE + "/heartbeat", headers=h, json=before).status_code == 200
    attempt = {"attempt": job["attempt"], "lease": job["lease"]}
    assert client.post(DEVICE + "/jobs/" + job["id"] + "/start", headers=h, json=attempt).status_code == 409
    assert db.scalar(select(Execution.status)) == "cancelled"
    assert not client.post(DEVICE + "/claim", headers=h).json()["job"]


def test_started_app_receipt_survives_downgrade_and_lease_expiry(client, db, monkeypatch):
    h, url, attempt, job = compose_job(client, db, monkeypatch, heartbeat=APP)
    assert client.post(url + "/start", headers=h, json=attempt).status_code == 200
    db.get(Execution, job["id"]).lease_until = datetime.now(UTC) - timedelta(seconds=1)
    db.commit()
    assert client.post(DEVICE + "/heartbeat", headers=h, json=COMPOSE).status_code == 200
    assert not client.post(DEVICE + "/claim", headers=h).json()["job"]
    [review] = client.post(DEVICE + "/state", headers=h).json()["reviews"]
    assert review["status"] == "unknown" and "channel" not in review  # 旧助手只标识需暂停的手动邮件。
    assert client.post(url + "/result", headers=h, json={**attempt, **OPENED}).status_code == 422
    assert client.post(url + "/result", headers=h, json={**attempt, **APP_SENT}).json()["status"] == "sent"
    assert db.scalar(select(ManualTask.sent_at)) and not client.post(DEVICE + "/state", headers=h).json()["reviews"]


@pytest.mark.parametrize("report", ["gmail_draft_opened", "send_unconfirmed", None])
def test_upgrade_keeps_manual_review_and_duplicate_guard_without_blocking_new_mail(client, db, monkeypatch, report):
    from tests.test_communication import prepare

    path, h, choice, calls = ready(client, db, monkeypatch)
    assert client.post(DEVICE + "/heartbeat", headers=h, json=COMPOSE).status_code == 200
    initial = client.post(path + "/preview", json=choice).json()["payload"]
    body = "Could you share a link to the menu?\n\n" + "\n\n".join(initial["body"].split("\n\n")[-2:])
    edit = {"content_id": initial["content_id"], "subject": "Menu enquiry", "body_text": body}
    assert client.put(path + "/message", json=edit).status_code == 200
    queue_compose(client, path, choice["device_id"])
    job = client.post(DEVICE + "/claim", headers=h).json()["job"]
    url = DEVICE + "/jobs/" + job["id"]
    task_url = "/api/mobile/tasks/" + job["task_id"]
    attempt = {"attempt": job["attempt"], "lease": job["lease"]}
    assert client.post(url + "/start", headers=h, json=attempt).status_code == 200
    if report:
        result = {**attempt, "status": "unknown", "reason_code": report}
        assert client.post(url + "/result", headers=h, json=result).status_code == 200
    else:
        db.get(Execution, job["id"]).lease_until = datetime.now(UTC) - timedelta(seconds=1)
        db.commit()
        assert not client.post(DEVICE + "/claim", headers=h).json()["job"]
    assert client.get(task_url).json()["hold"]["gmail_review_required"]

    upgraded = client.post(DEVICE + "/heartbeat", headers=h, json=APP).json()
    [review] = upgraded["reviews"]
    assert review["engine"] == "gmail-compose-v3" and review["status"] == "unknown"
    assert review.get("reason_code") == report
    [web] = client.get("/api/mobile/devices").json()[0]["reviews"]
    assert web["id"] == job["id"] and not web.get("gmail_review_required")
    assert not client.get(task_url).json()["hold"].get("gmail_review_required")
    assert client.post(url + "/result", headers=h, json={**attempt, **APP_SENT}).status_code == 422

    draft = prepare(client, job["snapshot"]["lead_id"], purpose="message", execution_mode="mobile")["draft"]
    next_path = f"/api/communication/drafts/{draft['id']}"
    edit.update(content_id=None, subject="Different subject")
    revised = client.put(next_path + "/message", json=edit)
    assert revised.status_code == 200, revised.text
    assert "在途或待核对" in client.post(next_path + "/preview", json=choice).text
    edit.update(content_id=revised.json()["content_id"], body_text="Hi there!\n\n" + body)
    assert client.put(next_path + "/message", json=edit).status_code == 200
    queued = queue_compose(client, next_path, choice["device_id"], APP)
    assert "上一封 Gmail" not in queued["message"]
    new = client.post(DEVICE + "/claim", headers=h).json()["job"]
    assert new["id"] == queued["job_id"] and new["snapshot"]["engine"] == "gmail-app-v4"
    start = DEVICE + "/jobs/" + new["id"] + "/start"
    assert client.post(start, headers=h, json={"attempt": new["attempt"], "lease": new["lease"]}).status_code == 200
    assert client.get(task_url).json()["status"] == "unknown"
    assert not calls


UNSUPPORTED = "这台手机不支持 Gmail 自动发送。系统保护了 Gmail 写信页，助手无法核对收件人和内容。"


def mark_gmail_unsupported(db, device):
    d = db.get(Device, device)
    d.capabilities = {**d.capabilities, "gmail_auto_send": False}
    db.commit()


def test_unsupported_flag_is_server_owned_and_only_blocks_gmail_on_one_phone(client, db, monkeypatch):
    path, h, choice, calls = ready(client, db, monkeypatch)
    state = client.post(DEVICE + "/heartbeat", headers=h, json=APP).json()
    assert "gmail_auto_send" not in state and "gmail_auto_send" not in client.post(DEVICE + "/state", headers=h).json()
    prior = client.post(path + "/preview", json=choice).json()
    assert not prior["issues"]
    mark_gmail_unsupported(db, choice["device_id"])
    for forged in (True, False, None):
        response = client.post(DEVICE + "/heartbeat", headers=h, json={**APP, "gmail_auto_send": forged})
        assert response.status_code == 422
    for beat in [APP, {**APP, "ready": False, "accessibility": False}]:
        state = client.post(DEVICE + "/heartbeat", headers=h, json=beat).json()
        assert state["gmail_auto_send"] is False
        assert client.post(DEVICE + "/state", headers=h).json()["gmail_auto_send"] is False
        [web] = client.get("/api/mobile/devices").json()
        assert web["capabilities"]["gmail_auto_send"] is False
        assert client.post(path + "/preview", json=choice).json()["issues"] == [UNSUPPORTED]
    args = {**choice, "confirmed": True, "preview_hash": prior["preview_hash"]}
    stale = client.post(path + "/confirm", json=args)
    assert stale.status_code == 409 and stale.json()["detail"] == UNSUPPORTED
    assert not db.scalar(select(ManualTask.id)) and not db.scalar(select(Execution.id))
    other, second = phone(client)
    assert "gmail_auto_send" not in client.post(DEVICE + "/heartbeat", headers=other, json=APP).json()
    assert not client.post(path + "/preview", json={**choice, "device_id": second}).json()["issues"]
    assert "gmail_auto_send" not in client.post(DEVICE + "/heartbeat", headers=h, json=COMPOSE).json()
    assert not client.post(path + "/preview", json=choice).json()["issues"]
    assert client.post(DEVICE + "/heartbeat", headers=h, json=APP).json()["gmail_auto_send"] is False
    assert not calls


@pytest.mark.parametrize("social", [False, True])
def test_unsupported_phone_cancels_queued_gmail_without_stopping_other_channels(client, db, monkeypatch, social):
    path, h, choice, calls = ready(client, db, monkeypatch)
    assert client.post(DEVICE + "/heartbeat", headers=h, json=APP).status_code == 200
    result = queue_compose(client, path, choice["device_id"], APP)
    mark_gmail_unsupported(db, choice["device_id"])
    url = "/api/mobile/tasks/" + result["task_id"]
    if social:
        job = client.get(url).json()
        body = "Could you share a link to the menu?\n\n" + "\n\n".join(job["snapshot"]["body"].split("\n\n")[-2:])
        whatsapp = claim_social_behind_gmail(
            client, h, job, {"content_id": None, "subject": "Question", "body_text": body}
        )
        attempt = {"attempt": whatsapp["attempt"], "lease": whatsapp["lease"]}
        assert client.post(DEVICE + "/jobs/" + whatsapp["id"] + "/start", headers=h, json=attempt).status_code == 200
    else:
        assert client.post(DEVICE + "/claim", headers=h).json() == {"job": None, "waiting": UNSUPPORTED}
    cancelled = client.get(url).json()
    assert cancelled["status"] == "cancelled" and cancelled["error"] == UNSUPPORTED
    assert not calls


@pytest.mark.parametrize("started", [False, True])
def test_unsupported_rechecks_start_but_accepts_prior_receipts(client, db, monkeypatch, started):
    h, url, attempt, job = compose_job(client, db, monkeypatch, heartbeat=APP)
    if started:
        assert client.post(url + "/start", headers=h, json=attempt).status_code == 200
    mark_gmail_unsupported(db, job["device_id"])
    if started:
        result = client.post(url + "/result", headers=h, json={**attempt, **APP_SENT})
        assert result.json()["status"] == "sent"
    else:
        blocked = client.post(url + "/start", headers=h, json=attempt)
        assert blocked.status_code == 409 and blocked.json()["detail"] == UNSUPPORTED
        assert not db.scalar(select(Execution.started_at))
        assert client.post(url + "/result", headers=h, json={**attempt, **APP_SENT}).status_code == 409
