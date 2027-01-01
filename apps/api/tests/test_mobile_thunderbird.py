"""Thunderbird protocol 8 uses a simulated device and the isolated database, never an email account."""

from datetime import UTC, datetime, timedelta

import pytest
from sqlalchemy import select

from app.modules.gmail.models import EmailDelivery
from app.modules.leads.models import Lead
from app.modules.mobile.mail import duplicate
from app.modules.mobile.models import Execution, GmailBinding
from app.modules.sales import service
from app.modules.sales.models import ManualTask, Suppression, SuppressionScope
from tests.test_assignment import person
from tests.test_communication import prepare
from tests.test_mobile_gmail import (
    APP,
    APP_SENT,
    COMPOSE,
    CURRENT,
    DEVICE,
    HEARTBEAT,
    NOT_CLICKED,
    OPENED,
    SENDER,
    bind,
    claim_social_behind_gmail,
    mark_gmail_unsupported,
    phone,
    ready,
    verify,
)
from tests.test_mobile_navigation import page
from tests.test_sendflow import setup
from tests.test_users import session

THUNDERBIRD = {**APP, "protocol": 8, "app_version": "1.0.11", "installed": ["thunderbird", "whatsapp"]}
LIGHTWEIGHT = {**THUNDERBIRD, "app_version": "1.0.13"}
NO_APP = {**THUNDERBIRD, "installed": ["gmail", "whatsapp"]}
SENT = {"status": "sent", "reason_code": "thunderbird_sent_confirmed"}
FOLDER_SENT = {"status": "sent", "reason_code": "thunderbird_sent_folder_confirmed"}
SUBMITTED = {"status": "submitted", "reason_code": "thunderbird_submitted"}
FAILED = {"status": "failed", "reason_code": "thunderbird_send_failed"}
COMPOSE_OPEN = {"status": "unknown", "reason_code": "thunderbird_compose_open"}
INTERRUPTED = {"status": "unknown", "reason_code": "thunderbird_interrupted"}
RESULTS = (SUBMITTED, FAILED, COMPOSE_OPEN, INTERRUPTED)
NO_CLICK = {"status": "needs_action", "reason_code": "thunderbird_not_clicked"}
UNKNOWN = {"status": "unknown", "reason_code": "send_unconfirmed"}


def heartbeat(client, headers, caps=THUNDERBIRD):
    response = client.post(DEVICE + "/heartbeat", headers=headers, json=caps)
    assert response.status_code == 200, response.text
    return response.json()


def confirm(client, path, choice):
    view = client.post(path + "/preview", json=choice).json()
    assert not view["issues"], view
    args = {**choice, "confirmed": True, "preview_hash": view["preview_hash"]}
    response = client.post(path + "/confirm", json=args)
    assert response.status_code == 200, response.text
    assert response.json()["status"] == "mobile_queued"
    assert client.post(path + "/confirm", json=args).json()["status"] == "existing"
    job = client.get("/api/mobile/tasks/" + response.json()["task_id"]).json()
    assert job["snapshot"] == view["payload"]["mobile_context"]["payload"]
    if job["snapshot"]["protocol"] == 8:
        assert "Thunderbird 自动发送" in response.json()["message"]
        assert view["payload"]["from"] == "Thunderbird 当前账号"
    return job


def claim(client, headers, queued):
    job = client.post(DEVICE + "/claim", headers=headers).json()["job"]
    assert job and job["id"] == queued["id"] and job["snapshot"] == queued["snapshot"]
    return DEVICE + "/jobs/" + job["id"], {"attempt": job["attempt"], "lease": job["lease"]}


def draft_and_phone(client, db, monkeypatch):
    draft, calls = setup(client, db, monkeypatch, "mobile")
    h, device = phone(client)
    heartbeat(client, h)
    return f"/api/communication/drafts/{draft['id']}", h, {"device_id": device, "action": "send_email"}, calls


@pytest.mark.parametrize("outcome", RESULTS)
def test_thunderbird_submission_receipt_is_scoped_terminal_and_idempotent(client, db, monkeypatch, outcome):
    path, h, choice, calls = draft_and_phone(client, db, monkeypatch)
    heartbeat(client, h, LIGHTWEIGHT)
    job = confirm(client, path, choice)
    url, attempt = claim(client, h, job)
    task_url = "/api/mobile/tasks/" + job["task_id"]
    lead = job["snapshot"]["lead_id"]

    def report(receipt):
        return client.post(url + "/result", headers=h, json={**attempt, **receipt, "detail": "private"})

    assert report(outcome).status_code == 409
    assert client.post(url + "/start", headers=h, json=attempt).status_code == 200
    for invalid in (
        {"status": "submitted"},
        {**outcome, "status": "sent"},
        {**outcome, "status": "submitted" if outcome != SUBMITTED else "unknown"},
        {**outcome, "screenshot": "abc"},
    ):
        assert report(invalid).status_code == 422
    assert report({**outcome, "attempt": 2}).status_code == 409
    for _ in range(2):
        result = report(outcome)
        assert result.status_code == 200 and "private" not in result.text
        assert result.json()["status"] == outcome["status"]
        assert result.json()["reason_code"] == outcome["reason_code"]
    assert report(SENT).status_code == 409
    assert not client.post(DEVICE + "/claim", headers=h).json()["job"]
    assert client.post(url + "/start", headers=h, json=attempt).status_code == 409
    assert not calls
    db.expire_all()
    task = db.scalar(select(ManualTask))
    assert not task.sent_at and not task.sent_recorded_at and not task.sent_by
    conversation = client.get("/api/communication/conversations/" + lead).json()
    [message] = [m for c in conversation["items"] for m in c["messages"] if m["id"] == "task:" + job["task_id"]]
    assert message["status"] == outcome["status"] and message["mobile_reason_code"] == outcome["reason_code"]
    assert message["deliveries"][0]["status"] == outcome["status"]
    state = client.post(DEVICE + "/state", headers=h).json()
    today = client.get("/api/communication/today").json()
    progress = client.get("/api/communication/leads/" + lead).json()["progress"]
    resolve = {"sent": False, "reason": "本人已核对未发出"}
    if outcome["status"] == "unknown":
        [review] = state["reviews"]
        assert review["reason_code"] == outcome["reason_code"] and review["wait_seconds"] == 0
        assert result.json()["hold"]["wait_seconds"] == 0 and today["unknown"] == 1
        assert duplicate(db, job["snapshot"]["target"], job["snapshot"]["body"])
        assert client.post(task_url + "/resolve", json=resolve).json()["status"] == "failed"
        assert report(outcome).json()["manually_resolved"] is True
        return
    assert not state["reviews"] and not state["hold"] and not result.json()["hold"]
    assert client.post(task_url + "/resolve", json=resolve).status_code == 409
    if outcome == FAILED:
        assert today["failed"] == 1 and today["waiting"] == 0 and progress["status"] == "send_failed"
        return
    assert task.status.value == "completed" and "已提交发送" in task.status_reason
    assert progress["status"] == "waiting_reply" and progress["task_id"] == job["task_id"]
    assert today["waiting"] == 1 and today["pending"] == 0 and today["unknown"] == 0
    [row] = client.get("/api/communication/overview?focus=waiting").json()["items"]
    assert datetime.fromisoformat(row["last_at"]) == datetime.fromisoformat(message["at"])
    assert datetime.fromisoformat(progress["last_contact_at"]) == datetime.fromisoformat(message["at"])
    blocked = client.post(f"/api/tasks/{task.id}/cancel", json={"reason": "不可重复触达"})
    assert blocked.status_code == 409 and "邮件已提交发送" in blocked.text
    assert prepare(client, lead)["existing_task"]["id"] == job["task_id"]
    assert prepare(client, lead, purpose="followup")["draft"]


@pytest.mark.parametrize("outcome", [SUBMITTED, FAILED])
def test_team_last_communication_counts_submissions_but_not_failures(client, db, monkeypatch, outcome):
    path, h, choice, _ = draft_and_phone(client, db, monkeypatch)
    job = confirm(client, path, choice)
    url, attempt = claim(client, h, job)
    assert client.post(url + "/start", headers=h, json=attempt).status_code == 200
    assert client.post(url + "/result", headers=h, json={**attempt, **outcome}).status_code == 200
    person(db, "alice", "member")
    db.get(Lead, job["snapshot"]["lead_id"]).assigned_to = "alice"
    db.commit()
    [member] = client.get("/api/assignment/members").json()
    if outcome == SUBMITTED:
        assert datetime.fromisoformat(member["last_communication_at"]) == db.get(Execution, job["id"]).finished_at
    else:
        assert member["last_communication_at"] is None


@pytest.mark.parametrize("legacy", [False, True])
@pytest.mark.parametrize("source", [SENT, FOLDER_SENT])
def test_thunderbird_requires_explicit_matching_receipt_without_gmail_binding(client, db, monkeypatch, legacy, source):
    path, h, choice, calls = draft_and_phone(client, db, monkeypatch)
    if legacy:
        heartbeat(client, h, HEARTBEAT)
        assert bind(client, h).status_code == 200
        mark_gmail_unsupported(db, choice["device_id"])
        assert heartbeat(client, h, APP)["gmail_auto_send"] is False
    state = heartbeat(client, h)
    assert state["gmail"] is None and "gmail_auto_send" not in state
    assert bind(client, h).status_code == 409
    job = confirm(client, path, choice)
    snap = job["snapshot"]
    assert snap["channel"] == "thunderbird" and snap["engine"] == "thunderbird-app-v1" and snap["protocol"] == 8
    assert snap["action"] == "send_email" and snap["sender_mode"] == "current_app"
    assert snap["sender"] == "Thunderbird 当前账号" and "binding_revision" not in snap
    assert snap["target"] == "info@example.com" and snap["subject"] == "Menu enquiry" and snap["body"]
    assert duplicate(db, "INFO@example.com", snap["body"])
    url, attempt = claim(client, h, job)
    assert verify(client, h, url, attempt).status_code == 409
    for report in (source, NO_CLICK):
        assert client.post(url + "/result", headers=h, json={**attempt, **report}).status_code == 409
    assert client.post(url + "/start", headers=h, json=attempt).status_code == 200
    assert client.post(url + "/start", headers=h, json=attempt).status_code == 409
    for invalid in (
        APP_SENT,
        NOT_CLICKED,
        OPENED,
        {**source, "status": "unknown"},
        {**source, "status": "needs_action"},
        {**NO_CLICK, "status": "sent"},
        {"status": "sent"},
        {"status": "sent", "reason_code": "sent"},
        {**UNKNOWN, "status": "sent"},
        {**source, "screenshot": "abc"},
        {**source, "folder_content": "private"},
    ):
        assert client.post(url + "/result", headers=h, json={**attempt, **invalid}).status_code == 422
    for invalid in ({"attempt": attempt["attempt"] + 1}, {"lease": "wrong-lease" * 3}):
        assert client.post(url + "/result", headers=h, json={**attempt, **source, **invalid}).status_code == 409
    assert not db.scalar(select(ManualTask.sent_at))
    if source == FOLDER_SENT:
        # 模拟普通手机助手多花 25 秒只读核对，期间不能重复领取。
        later = service.now() + timedelta(seconds=25)
        monkeypatch.setattr(service, "now", lambda: later)
        assert client.post(DEVICE + "/claim", headers=h).json()["hold"]["status"] == "sending"
    for _ in range(2):
        receipt = client.post(url + "/result", headers=h, json={**attempt, **source, "detail": "private"})
        assert receipt.status_code == 200 and receipt.json()["status"] == "sent"
        assert receipt.json()["verified_sender"] is None and "private" not in receipt.text
        assert receipt.json()["reason_code"] == source["reason_code"] and receipt.json()["manually_resolved"] is False
    saved = client.get("/api/mobile/tasks/" + job["task_id"]).json()
    assert saved["reason_code"] == source["reason_code"]
    assert ("「已发送」" in saved["error"]) == (source == FOLDER_SENT)
    wrong = SENT if source == FOLDER_SENT else FOLDER_SENT
    assert client.post(url + "/result", headers=h, json={**attempt, **wrong}).status_code == 409
    assert client.post(url + "/result", headers=h, json={**attempt, **UNKNOWN}).status_code == 409
    assert not client.post(DEVICE + "/claim", headers=h).json()["job"]
    db.expire_all()
    task = db.scalar(select(ManualTask))
    assert (
        task.channel.value == "email" and task.execution_mode == "mobile" and task.sent_by == "tester" and task.sent_at
    )
    assert db.scalar(select(GmailBinding.address)) == (SENDER if legacy else None)
    assert not calls and not db.scalar(select(EmailDelivery.id))
    conversation = client.get("/api/communication/conversations/" + snap["lead_id"]).json()
    [message] = [m for c in conversation["items"] for m in c["messages"] if m["id"] == "task:" + job["task_id"]]
    assert message["status"] == "sent" and message["mobile_sender"] is None
    assert message["mobile_engine"] == snap["engine"] and message["mobile_reason_code"] == source["reason_code"]
    assert message["mobile_manually_resolved"] is False
    assert client.get("/api/mobile/reply-targets").json() == []
    if legacy:
        assert heartbeat(client, h, APP)["gmail_auto_send"] is False


def test_thunderbird_no_stable_compose_activity_or_unauthorized_phone(client, db, monkeypatch):
    path, h, choice, calls = draft_and_phone(client, db, monkeypatch)
    stranger = session(person(db, "stranger", "member"))
    foreign, device = phone(stranger)
    heartbeat(stranger, foreign)
    for invalid in ({"device_id": device}, {"action": "direct_message"}):
        assert client.post(path + "/preview", json={**choice, **invalid}).json()["issues"]
    view = client.post(path + "/preview", json=choice).json()
    for caps in [{**THUNDERBIRD, "ready": False}, {**THUNDERBIRD, "accessibility": False}, NO_APP]:
        heartbeat(client, h, caps)
        issues = client.post(path + "/preview", json=choice).json()["issues"]
        assert issues and "Thunderbird" in issues[0]
        args = {**choice, "confirmed": True, "preview_hash": view["preview_hash"]}
        assert client.post(path + "/confirm", json=args).status_code == 409
    assert not calls and not db.scalar(select(ManualTask.id)) and not db.scalar(select(Execution.id))


def test_thunderbird_removed_skips_only_mail_and_rejects_mail_receipts_on_whatsapp(client, db, monkeypatch):
    path, h, choice, calls = draft_and_phone(client, db, monkeypatch)
    job = confirm(client, path, choice)
    heartbeat(client, h, NO_APP)
    body = "Could you share a link to the menu?\n\n" + "\n\n".join(job["snapshot"]["body"].split("\n\n")[-2:])
    social = claim_social_behind_gmail(client, h, job, {"content_id": None, "subject": "Question", "body_text": body})
    cancelled = client.get("/api/mobile/tasks/" + job["task_id"]).json()
    assert cancelled["status"] == "cancelled" and "Thunderbird" in cancelled["error"]
    url = DEVICE + "/jobs/" + social["id"]
    attempt = {"attempt": social["attempt"], "lease": social["lease"]}
    assert client.post(url + "/start", headers=h, json=attempt).status_code == 200
    assert client.post(url + "/result", headers=h, json={**attempt, **SENT}).status_code == 422
    assert client.post(url + "/result", headers=h, json={**attempt, **FOLDER_SENT}).status_code == 422
    for outcome in (*RESULTS, {"status": "submitted"}):
        assert client.post(url + "/result", headers=h, json={**attempt, **outcome}).status_code == 422
    assert client.post(url + "/result", headers=h, json={**attempt, "status": "sent"}).status_code == 200
    assert not calls


@pytest.mark.parametrize("reason", ["missing", "lock", "reassign", "suppression", "cancel"])
def test_recheck_before_send(client, db, monkeypatch, reason):
    path, h, choice, calls = draft_and_phone(client, db, monkeypatch)
    job = confirm(client, path, choice)
    url, attempt = claim(client, h, job)
    if reason == "missing":
        heartbeat(client, h, NO_APP)
    elif reason == "lock":
        heartbeat(client, h, {**THUNDERBIRD, "unlocked": False})
    elif reason == "reassign":
        person(db, "other", "member")
        db.scalar(select(Lead)).assigned_to = "other"
        db.commit()
    elif reason == "suppression":
        db.add(
            Suppression(
                lead_id=job["snapshot"]["lead_id"],
                scope=SuppressionScope.lead,
                reason="stop",
                created_at=datetime.now(UTC),
            )
        )
        db.commit()
    else:
        assert client.post("/api/mobile/tasks/" + job["task_id"] + "/cancel").json()["status"] == "cancelled"
    assert client.post(url + "/start", headers=h, json=attempt).status_code == 409
    assert client.post(url + "/result", headers=h, json={**attempt, **SENT}).status_code == 409
    result = client.post(
        url + "/result", headers=h, json={**attempt, "status": "needs_action", "reason_code": "execution_error"}
    )
    assert result.json()["status"] == ("cancelled" if reason == "cancel" else "needs_action")
    assert not db.scalar(select(Execution.started_at)) and not db.scalar(select(ManualTask.sent_at)) and not calls


def test_private_mail_no_navigation_observation_or_notification_ingest(client, db, monkeypatch):
    path, h, choice, _ = draft_and_phone(client, db, monkeypatch)
    job = confirm(client, path, choice)
    url, attempt = claim(client, h, job)
    for endpoint in ("/agent", "/navigation"):
        assert (
            client.post(url + endpoint, headers=h, json={**attempt, "screen": page().model_dump()}).status_code == 409
        )
    for extra in ({"detail": "private"}, {"navigation_history": ["private"]}):
        assert (
            client.post(url + "/progress", headers=h, json={**attempt, "stage": "opening", **extra}).status_code == 422
        )
    for stage in ("opening", "verifying_send"):
        assert (
            "Thunderbird"
            in client.post(url + "/progress", headers=h, json={**attempt, "stage": stage}).json()["progress"]
        )
    assert (
        client.post(url + "/inbound", headers=h, json={"body": "reply", "confirmed_incoming": True}).status_code == 409
    )
    notice = {
        "channel": "thunderbird",
        "event_key": "a" * 64,
        "title": "test",
        "body": "reply",
        "occurred_at": datetime.now(UTC).isoformat(),
    }
    assert client.post(DEVICE + "/notifications", headers=h, json=notice).status_code == 422
    assert client.post(url + "/start", headers=h, json=attempt).status_code == 200
    assert client.post(url + "/result", headers=h, json={**attempt, **UNKNOWN, "screenshot": "abc"}).status_code == 422
    for status in ("needs_action", "failed"):
        assert client.post(url + "/result", headers=h, json={**attempt, "status": status}).status_code == 409
    for _ in range(2):
        response = client.post(url + "/result", headers=h, json={**attempt, **NO_CLICK})
        assert response.json()["status"] == "needs_action"
    assert not db.scalar(select(ManualTask.sent_at)) and not client.post(DEVICE + "/claim", headers=h).json()["job"]


@pytest.mark.parametrize("gmail", [HEARTBEAT, CURRENT, COMPOSE, APP])
@pytest.mark.parametrize("upgrade", [True, False])
def test_protocol_change_invalidates_preview_and_unstarted_authorization(client, db, monkeypatch, gmail, upgrade):
    path, h, choice, calls = ready(client, db, monkeypatch)
    before, after = (gmail, THUNDERBIRD) if upgrade else (THUNDERBIRD, gmail)
    heartbeat(client, h, before)
    stale = client.post(path + "/preview", json=choice).json()
    assert not stale["issues"]
    heartbeat(client, h, after)
    args = {**choice, "confirmed": True, "preview_hash": stale["preview_hash"]}
    assert client.post(path + "/confirm", json=args).status_code == 409
    heartbeat(client, h, before)
    job = confirm(client, path, choice)
    claimed = gmail["protocol"] >= 6
    if claimed:
        url, attempt = claim(client, h, job)
    heartbeat(client, h, after)
    if claimed:
        assert client.post(url + "/start", headers=h, json=attempt).status_code == 409
        assert client.post(url + "/result", headers=h, json={**attempt, **UNKNOWN}).json()["status"] == "cancelled"
    saved = client.get("/api/mobile/tasks/" + job["task_id"]).json()
    assert saved["status"] == "cancelled" and "重新预览" in saved["error"]
    assert saved["snapshot"] == job["snapshot"] and not calls
    assert not client.post(DEVICE + "/claim", headers=h).json()["job"]


@pytest.mark.parametrize("legacy", [HEARTBEAT, CURRENT, COMPOSE, APP])
def test_gmail_legacy_receipt_cannot_use_thunderbird_folder_after_upgrade(client, db, monkeypatch, legacy):
    path, h, choice, _ = ready(client, db, monkeypatch)
    heartbeat(client, h, legacy)
    job = confirm(client, path, choice)
    url, attempt = claim(client, h, job)
    if legacy == CURRENT:
        assert verify(client, h, url, attempt).status_code == 200
    assert client.post(url + "/start", headers=h, json=attempt).status_code == 200
    heartbeat(client, h)
    assert client.post(url + "/result", headers=h, json={**attempt, **FOLDER_SENT}).status_code == 422
    for outcome in RESULTS:
        assert client.post(url + "/result", headers=h, json={**attempt, **outcome}).status_code == 422
    assert not db.scalar(select(ManualTask.sent_at))


@pytest.mark.parametrize(
    ("before", "after", "expected", "wrong"),
    [
        (APP, THUNDERBIRD, APP_SENT, SENT),
        (THUNDERBIRD, APP, SENT, APP_SENT),
        (APP, THUNDERBIRD, APP_SENT, FOLDER_SENT),
        (THUNDERBIRD, APP, FOLDER_SENT, APP_SENT),
    ],
)
def test_expired_and_late_receipts_obey_original_app(client, db, monkeypatch, before, after, expected, wrong):
    path, h, choice, _ = draft_and_phone(client, db, monkeypatch)
    heartbeat(client, h, before)
    job = confirm(client, path, choice)
    url, attempt = claim(client, h, job)
    assert client.post(url + "/start", headers=h, json=attempt).status_code == 200
    db.get(Execution, job["id"]).lease_until = datetime.now(UTC) - timedelta(seconds=1)
    db.commit()
    heartbeat(client, h, after)
    assert not client.post(DEVICE + "/claim", headers=h).json()["job"]
    [web] = client.get("/api/mobile/devices").json()[0]["reviews"]
    assert web["channel"] == job["snapshot"]["channel"] and web["engine"] == job["snapshot"]["engine"]
    assert client.post(url + "/result", headers=h, json={**attempt, **wrong}).status_code == 422
    for _ in range(2):
        result = client.post(url + "/result", headers=h, json={**attempt, **expected}).json()
        assert result["status"] == "sent" and result["reason_code"] == expected["reason_code"]
    assert not client.post(DEVICE + "/state", headers=h).json()["reviews"]


@pytest.mark.parametrize("before", [HEARTBEAT, THUNDERBIRD])
def test_interrupted_before_start_keeps_mail_identity_without_exposing_content(client, db, monkeypatch, before):
    path, h, choice, _ = ready(client, db, monkeypatch)
    heartbeat(client, h, before)
    job = confirm(client, path, choice)
    url, attempt = claim(client, h, job)
    execution = db.get(Execution, job["id"])
    execution.lease_until = datetime.now(UTC) - timedelta(seconds=1)
    execution.result = {"screenshot": "YWJj"}  # 模拟历史异常数据，邮件不能提供截图链接或下载。
    db.commit()
    assert not client.post(DEVICE + "/claim", headers=h).json()["job"]
    [review] = heartbeat(client, h)["reviews"]
    assert review["channel"] == job["snapshot"]["channel"] and review["engine"] == job["snapshot"]["engine"]
    assert "target" not in review and "body" not in review
    task = "/api/mobile/tasks/" + job["task_id"]
    assert not client.get(task).json()["screenshot_url"] and client.get(task + "/screenshot").status_code == 404
    assert client.post(url + "/start", headers=h, json=attempt).status_code == 409
    assert client.post(url + "/result", headers=h, json={**attempt, **SENT}).status_code != 200
    assert not db.scalar(select(ManualTask.sent_at))


@pytest.mark.parametrize(
    ("sent", "late"), [(True, NO_CLICK), (False, FOLDER_SENT), (False, SUBMITTED), (True, SUBMITTED)]
)
def test_manual_resolution_keeps_operator_and_reopens_only_conflicting_receipt(client, db, monkeypatch, sent, late):
    path, h, choice, _ = draft_and_phone(client, db, monkeypatch)
    job = confirm(client, path, choice)
    url, attempt = claim(client, h, job)
    assert client.post(url + "/start", headers=h, json=attempt).status_code == 200
    db.get(Execution, job["id"]).lease_until = datetime.now(UTC) - timedelta(seconds=1)
    db.commit()
    reviewer = session(person(db, "reviewer", "director"))
    result = reviewer.post(
        "/api/mobile/tasks/" + job["task_id"] + "/resolve", json={"sent": sent, "reason": "本人已核对发送结果"}
    )
    assert result.json()["status"] == ("sent" if sent else "failed")
    assert db.scalar(select(ManualTask.sent_by)) == ("tester" if sent else None)
    assert result.json()["manually_resolved"] is True and "reviewer" not in result.text
    conversation = client.get("/api/communication/conversations/" + job["snapshot"]["lead_id"]).json()
    [message] = [m for c in conversation["items"] for m in c["messages"] if m["id"] == "task:" + job["task_id"]]
    assert message["mobile_manually_resolved"] is True and message["mobile_reason_code"] is None
    consistent = sent and late == SUBMITTED
    for _ in range(2):
        receipt = client.post(url + "/result", headers=h, json={**attempt, **late}).json()
        assert receipt["status"] == ("sent" if consistent else "unknown")
        assert receipt["manually_resolved"] is consistent
    db.expire_all()
    task = db.scalar(select(ManualTask))
    if consistent:
        assert task.sent_at and task.sent_by == "tester"
    else:
        assert not task.sent_at and not task.sent_by
        if sent:
            assert task.status.value == "paused"
    archived = db.scalar(select(Execution)).result
    assert archived["resolution"]["by"] == "reviewer" and archived["late_result"]["reason_code"] == late["reason_code"]
    assert not client.post(DEVICE + "/claim", headers=h).json()["job"]


@pytest.mark.parametrize(
    ("before", "after", "report"),
    [
        (COMPOSE, THUNDERBIRD, OPENED),
        (APP, THUNDERBIRD, UNKNOWN),
        (THUNDERBIRD, APP, UNKNOWN),
        (THUNDERBIRD, THUNDERBIRD, UNKNOWN),
    ],
)
def test_unknown_prevents_duplicate_across_apps_and_public_api_but_allows_new_mail(
    client, db, monkeypatch, before, after, report
):
    path, h, choice, calls = draft_and_phone(client, db, monkeypatch)
    heartbeat(client, h, before)
    initial = client.post(path + "/preview", json=choice).json()["payload"]
    body = "Could you share a link to the menu?\n\n" + "\n\n".join(initial["body"].split("\n\n")[-2:])
    edit = {"content_id": initial["content_id"], "subject": "Menu enquiry", "body_text": body}
    assert client.put(path + "/message", json=edit).status_code == 200
    job = confirm(client, path, choice)
    url, attempt = claim(client, h, job)
    assert client.post(url + "/start", headers=h, json=attempt).status_code == 200
    assert client.post(url + "/result", headers=h, json={**attempt, **report}).json()["status"] == "unknown"
    [review] = client.post(DEVICE + "/state", headers=h).json()["reviews"]
    assert review["reason_code"] == report["reason_code"] and review["channel"] == job["snapshot"]["channel"]
    assert "target" not in review and "body" not in review and "lead_name" not in review
    if before == THUNDERBIRD:
        assert review["engine"] == job["snapshot"]["engine"]
        assert review["wait_seconds"] > 0
        # 已回传的未知结果不能被随后核对历史邮件的操作自动改写。
        assert client.post(url + "/result", headers=h, json={**attempt, **FOLDER_SENT}).status_code == 409
    heartbeat(client, h, after)
    assert not client.post(DEVICE + "/claim", headers=h).json()["job"]
    assert not db.scalar(select(ManualTask.sent_at)) and not calls
    draft = prepare(client, job["snapshot"]["lead_id"], purpose="message", execution_mode="mobile")["draft"]
    other = f"/api/communication/drafts/{draft['id']}"
    revised = client.put(other + "/message", json={**edit, "content_id": None, "subject": "Question"})
    assert revised.status_code == 200, revised.text
    for mode in ("gmail", "manual", "mobile"):
        assert client.patch(other, json={"execution_mode": mode}).status_code == 200
        res = client.post(other + "/preview", json=choice if mode == "mobile" else {})
        assert "在途或待核对" in res.text
    assert not db.scalar(select(EmailDelivery.id))
    edit.update(content_id=revised.json()["content_id"], body_text="Hi there!\n\n" + body)
    assert client.put(other + "/message", json=edit).status_code == 200
    new = confirm(client, other, choice)
    assert new["snapshot"]["protocol"] == after["protocol"]
    url, attempt = claim(client, h, new)
    assert client.post(url + "/start", headers=h, json=attempt).status_code == 200
    assert client.get("/api/mobile/tasks/" + job["task_id"]).json()["status"] == "unknown"


def test_queued_api_delivery_blocks_thunderbird(client, db, monkeypatch):
    draft, _ = setup(client, db, monkeypatch, "gmail")
    path = f"/api/communication/drafts/{draft['id']}"
    initial = client.post(path + "/preview").json()["payload"]
    body = "Could you share a link to the menu?\n\n" + "\n\n".join(initial["body"].split("\n\n")[-2:])
    edit = {"content_id": initial["content_id"], "subject": "Menu enquiry", "body_text": body}
    assert client.put(path + "/message", json=edit).status_code == 200
    p = client.post(path + "/preview").json()
    assert (
        client.post(path + "/confirm", json={"confirmed": True, "preview_hash": p["preview_hash"]}).status_code == 200
    )
    assert db.scalar(select(EmailDelivery.id))
    h, device = phone(client)
    heartbeat(client, h)
    draft = prepare(client, str(db.scalar(select(Lead.id))), purpose="message", execution_mode="mobile")["draft"]
    other = f"/api/communication/drafts/{draft['id']}"
    assert client.put(other + "/message", json={**edit, "content_id": None}).status_code == 200
    view = client.post(other + "/preview", json={"device_id": device, "action": "send_email"})
    assert "在途或待核对" in view.text and not db.scalar(select(Execution.id))
