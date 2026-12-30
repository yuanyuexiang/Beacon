import time
import uuid
from datetime import timedelta

import pytest
from sqlalchemy import select

from app.modules.gmail import client as gmail_client
from app.modules.gmail import service
from app.modules.gmail.models import EmailDelivery
from app.modules.sales.models import ChannelEligibility, Event, ManualTask
from tests.test_channel_conditions import review
from tests.test_sales import _elig, _ready


@pytest.fixture
def setup(client, db, monkeypatch):
    lead_id, _, content = _ready(client, db)
    elig = _elig(client, lead_id).json()
    task = client.post(
        f"/api/leads/{lead_id}/tasks", json={"eligibility_id": elig["id"], "content_id": content["id"]}
    ).json()
    calls = []
    policy = {"sending_enabled": True, "queue_enabled": True, "daily_limit": 0}

    def fake_call(method, path, body=None):
        calls.append((method, path, body))
        if path == "/policy":
            return policy.copy()
        if path == "/preview":
            return {**body, "approval_token": "fake-preview-token", "expires_at": int(time.time()) + 1800}
        if path == "/send":
            return {"status": "sent", "id": "qa-message", "threadId": "qa-thread", "sent_at": int(time.time())}
        if path.startswith("/requests/"):
            return {"status": "unknown"}
        if path == "/replies":
            return {
                "results": [
                    {
                        "sent_message_id": "qa-message",
                        "threadId": "qa-thread",
                        "replies": [{"id": "qa-reply", "from": "customer@example.com", "subject": "Reply"}],
                    }
                ]
            }
        raise AssertionError(path)

    monkeypatch.setattr(gmail_client, "call", fake_call)
    return task, calls, policy


def preview(client, task):
    response = client.post("/api/gmail/preview", json={"task_ids": [task["id"]], "subject": "Personal menu idea"})
    assert response.status_code == 200, response.text
    return response.json()[0]


def approve(client, delivery, queued=False):
    return client.post(
        "/api/gmail/approve",
        json={
            "delivery_ids": [delivery["id"]],
            "preview_keys": {delivery["id"]: delivery["preview_key"]},
            "confirmed": True,
            "queued": queued,
        },
    )


def test_preview_requires_confirmation_and_worker_sends_once(client, db, setup):
    task, calls, _ = setup
    delivery = preview(client, task)
    assert delivery["payload"]["to"] == ["info@example.com"]
    assert "approval_token" not in delivery
    assert not any(path == "/send" for _, path, _ in calls)
    denied = client.post("/api/gmail/approve", json={"delivery_ids": [delivery["id"]], "confirmed": False})
    assert denied.status_code == 400
    assert approve(client, delivery).status_code == 200
    assert client.post(f"/api/tasks/{task['id']}/open").status_code == 409
    service.tick(db)
    assert db.get(ManualTask, uuid.UUID(task["id"])).status.value == "sent_email"
    assert client.get("/api/gmail/deliveries").json()[0]["gmail_message_id"] == "qa-message"
    service.tick(db)
    assert sum(path == "/send" for _, path, _ in calls) == 1
    assert client.post(f"/api/tasks/{task['id']}/cancel", json={"reason": "x"}).status_code == 409


@pytest.mark.parametrize("stage", ["unknown_before_preview", "expired_before_preview", "expired_after_approval"])
def test_legacy_gmail_ignores_stale_contact_review(client, db, setup, stage):
    task, calls, _ = setup
    url = f"/api/leads/{task['lead_id']}/contacts/{task['eligibility_id']}/conditions"
    record = {"decision": "unknown", "note": "Awaiting review"} if stage.startswith("unknown") else review("email")
    assert client.post(url, json=record).status_code == 200

    def expire_review():
        row = db.get(ChannelEligibility, uuid.UUID(task["eligibility_id"]))
        row.review_due_at = service.now() - timedelta(days=1)
        evidence = {
            **row.conditions["evidence"][0],
            "checked_at": (row.review_due_at - timedelta(days=7)).isoformat(),
            "expires_at": row.review_due_at.isoformat(),
        }
        row.conditions = {**row.conditions, "evidence": [evidence]}
        db.commit()

    if stage == "expired_before_preview":
        expire_review()
    delivery = preview(client, task)
    assert delivery["payload"]["to"] == ["info@example.com"]
    assert approve(client, delivery, queued=True).status_code == 200
    if stage == "expired_after_approval":
        expire_review()
    assert not any(path == "/send" for _, path, _ in calls)
    service.tick(db)
    assert db.get(EmailDelivery, uuid.UUID(delivery["id"])).status == "sent"
    assert sum(path == "/send" for _, path, _ in calls) == 1
    assert client.get(url).json()["status"] == "unknown"


@pytest.mark.parametrize("event", ["reply", "reject", "unsubscribe", "bounce"])
def test_queue_rechecks_events_before_send(client, db, setup, event):
    task, calls, _ = setup
    delivery = preview(client, task)
    assert approve(client, delivery, queued=True).status_code == 200
    client.post(
        f"/api/leads/{task['lead_id']}/events", json={"event_key": "qa-block", "kind": event, "channel": "email"}
    )
    service.tick(db)
    assert not any(path == "/send" for _, path, _ in calls)
    assert db.get(EmailDelivery, uuid.UUID(delivery["id"])).status == "blocked"


def test_queue_paused_expiry_cancel_and_recipient_change(client, db, setup):
    task, calls, policy = setup
    delivery = preview(client, task)
    approve(client, delivery, queued=True)
    assert client.post(f"/api/gmail/deliveries/{delivery['id']}/pause").status_code == 200
    service.tick(db)
    assert not any(path == "/send" for _, path, _ in calls)
    assert client.post(f"/api/gmail/deliveries/{delivery['id']}/cancel").status_code == 200
    delivery = preview(client, task)
    row = db.get(EmailDelivery, uuid.UUID(delivery["id"]))
    row.expires_at = service.now() - timedelta(seconds=1)
    db.commit()
    assert approve(client, delivery).status_code == 409
    delivery = preview(client, task)
    elig = db.get(ChannelEligibility, uuid.UUID(task["eligibility_id"]))
    elig.contact_ref = "new@example.com"
    db.commit()
    assert approve(client, delivery).status_code == 409


def test_network_unknown_not_retried_and_can_reconcile(client, db, setup, monkeypatch):
    task, calls, _ = setup
    delivery = preview(client, task)
    approve(client, delivery)
    old = gmail_client.call

    def interrupted(method, path, body=None):
        if path == "/send":
            raise gmail_client.GmailServiceError("timeout")
        return old(method, path, body)

    monkeypatch.setattr(gmail_client, "call", interrupted)
    service.tick(db)
    row = db.get(EmailDelivery, uuid.UUID(delivery["id"]))
    assert row.status == "unknown"
    assert client.post("/api/gmail/preview", json={"task_ids": [task["id"]], "subject": "Retry"}).status_code == 409
    service.tick(db)

    def recovered(method, path, body=None):
        if path.startswith("/requests/"):
            return {"status": "sent", "id": "late-id", "threadId": "late-thread", "sent_at": int(time.time())}
        return old(method, path, body)

    monkeypatch.setattr(gmail_client, "call", recovered)
    result = client.post(f"/api/gmail/deliveries/{delivery['id']}/reconcile")
    assert result.json()["gmail_message_id"] == "late-id"


def test_reply_sync_is_idempotent_and_pauses_followup(client, db, setup):
    task, _, _ = setup
    delivery = preview(client, task)
    approve(client, delivery)
    service.tick(db)
    # 复用已审批内容创建后续任务，模拟收到回复时已有待处理跟进。
    followup = client.post(
        f"/api/leads/{task['lead_id']}/tasks",
        json={"eligibility_id": task["eligibility_id"], "content_id": task["content_id"]},
    ).json()
    assert client.post("/api/gmail/sync-replies").json()["replies"] == 1
    assert client.post("/api/gmail/sync-replies").json()["replies"] == 0
    assert db.get(ManualTask, uuid.UUID(followup["id"])).status.value == "paused"
    events = list(db.scalars(select(Event)))
    assert len(events) == 1 and events[0].event_key == "gmail:qa-reply"


def test_no_login_cannot_manage_gmail(client, db, setup):
    client.cookies.clear()
    assert client.get("/api/gmail/status").status_code == 401
    assert client.post("/api/gmail/credentials", json={"credentials": {}}).status_code == 401


def test_old_preview_cannot_confirm_replaced_content(client, db, setup):
    task, calls, _ = setup
    original = preview(client, task)
    replacement = client.post(
        "/api/gmail/preview", json={"task_ids": [task["id"]], "subject": "Changed subject"}
    ).json()[0]
    assert replacement["id"] == original["id"] and replacement["preview_key"] != original["preview_key"]
    assert approve(client, original).status_code == 409
    assert approve(client, replacement).status_code == 200
    service.tick(db)
    assert next(body for _, path, body in calls if path == "/send")["subject"] == "Changed subject"


def test_preview_reuses_confirmed_message_subject_and_rejects_override(client, db, setup):
    task, calls, _ = setup
    piece = client.get(f"/api/leads/{task['lead_id']}/content").json()[-1]
    revised = client.post(
        f"/api/content/{piece['id']}/revise",
        json={
            "body_text": piece["body_text"],
            "subject": "Menu design collaboration",
        },
    )
    assert revised.status_code == 201, revised.text
    content = revised.json()
    client.post(f"/api/content/{content['id']}/approve", json={"decision": "approved"})
    new_task = client.post(
        f"/api/leads/{task['lead_id']}/tasks",
        json={
            "eligibility_id": task["eligibility_id"],
            "content_id": content["id"],
        },
    ).json()
    response = client.post("/api/gmail/preview", json={"task_ids": [new_task["id"]]})
    assert response.status_code == 200, response.text
    assert response.json()[0]["payload"]["subject"] == "Menu design collaboration"
    override = client.post("/api/gmail/preview", json={"task_ids": [new_task["id"]], "subject": "Another subject"})
    assert override.status_code == 409
    assert not any(path == "/send" for _, path, _ in calls)


def test_batch_confirmation_is_atomic_and_queue_can_pause(client, db, setup):
    task, calls, policy = setup
    elig = _elig(client, task["lead_id"], contact_ref="second@example.com").json()
    other = client.post(
        f"/api/leads/{task['lead_id']}/tasks", json={"eligibility_id": elig["id"], "content_id": task["content_id"]}
    ).json()
    response = client.post(
        "/api/gmail/preview", json={"task_ids": [task["id"], other["id"]], "subject": "Batch preview"}
    )
    assert response.status_code == 200
    deliveries = response.json()
    assert len(deliveries) == 2 and deliveries[0]["batch_key"] == deliveries[1]["batch_key"]
    keys = {row["id"]: row["preview_key"] for row in deliveries}
    keys[deliveries[0]["id"]] = "old-preview"
    response = client.post(
        "/api/gmail/approve",
        json={
            "delivery_ids": [row["id"] for row in deliveries],
            "preview_keys": keys,
            "confirmed": True,
            "queued": True,
        },
    )
    assert response.status_code == 409
    assert all(row.status == "preview" for row in db.scalars(select(EmailDelivery)))
    keys = {row["id"]: row["preview_key"] for row in deliveries}
    response = client.post(
        "/api/gmail/approve",
        json={
            "delivery_ids": [row["id"] for row in deliveries],
            "preview_keys": keys,
            "confirmed": True,
            "queued": True,
        },
    )
    assert response.status_code == 200
    policy["sending_enabled"] = False
    policy["queue_enabled"] = False
    service.tick(db)
    service.tick(db)
    assert sum(path == "/send" for _, path, _ in calls) == 2
    assert all(len(body["to"]) == 1 for _, path, body in calls if path == "/send")


def test_oauth_callback_log_does_not_include_authorization_code():
    import logging

    from app.main import OAuthAccessFilter

    record = logging.LogRecord(
        "uvicorn.access",
        logging.INFO,
        "",
        0,
        '%s - "%s %s HTTP/%s" %d',
        ("127.0.0.1", "GET", "/api/gmail/oauth/callback?code=private-code&state=private-state", "1.1", 303),
        None,
    )
    OAuthAccessFilter().filter(record)
    assert "private-code" not in record.getMessage() and "private-state" not in record.getMessage()


@pytest.mark.parametrize("change", ["disabled", "viewer", "password_reset"])
def test_queue_rechecks_operator_permission_before_submission(client, db, setup, change):
    from app.core.models import Operator

    task, calls, _ = setup
    delivery = preview(client, task)
    assert approve(client, delivery, queued=True).status_code == 200
    op = db.scalar(select(Operator).where(Operator.username == "tester"))
    if change == "disabled":
        op.is_active = False
    elif change == "viewer":
        op.role = "viewer"
    else:
        op.must_change_password = True
    db.commit()
    service.tick(db)
    row = db.get(EmailDelivery, uuid.UUID(delivery["id"]))
    assert row.status == "blocked" and "发送权限" in row.last_error
    assert not any(path == "/send" for _, path, _ in calls)


def test_reconnect_expires_unsent_preview_and_preserves_task(client, db, setup, monkeypatch):
    task, calls, _ = setup
    delivery = preview(client, task)

    def oauth_call(method, path, body=None):
        if path == "/auth/start":
            return {"url": "https://accounts.google.com/mock"}
        assert path == "/auth/callback"
        return {"connected": True}

    monkeypatch.setattr(gmail_client, "call", oauth_call)
    client.post("/api/gmail/connect", json={"purpose": "send"})
    callback = client.get("/api/gmail/oauth/callback?state=mock&code=mock", follow_redirects=False)
    assert callback.headers["location"] == "/settings?gmail=connected"
    rows = client.get("/api/gmail/deliveries").json()
    assert next(r for r in rows if r["id"] == delivery["id"])["status"] == "expired"
    assert db.get(ManualTask, uuid.UUID(task["id"])).status.value == "pending"
    assert not any(path == "/send" for _, path, _ in calls)


def test_explicit_pause_resume_and_legacy_switches(client, db, setup):
    task, calls, policy = setup
    policy.update(sending_enabled=False, queue_enabled=False)
    delivery = preview(client, task)
    assert approve(client, delivery, queued=True).status_code == 200
    assert client.post(f"/api/gmail/deliveries/{delivery['id']}/pause").status_code == 200
    service.tick(db)
    assert not any(path == "/send" for _, path, _ in calls)
    assert client.post(f"/api/gmail/deliveries/{delivery['id']}/resume").status_code == 200
    service.tick(db)
    assert sum(path == "/send" for _, path, _ in calls) == 1
    assert client.post(f"/api/gmail/deliveries/{delivery['id']}/resume").status_code == 409


def test_legacy_ready_does_not_send_on_upgrade(client, db, setup):
    task, calls, policy = setup
    delivery = preview(client, task)
    approve(client, delivery)
    row = db.get(EmailDelivery, uuid.UUID(delivery["id"]))
    row.payload = {k: v for k, v in row.payload.items() if k != "_dispatch_v2"}
    db.commit()
    service.tick(db)
    db.refresh(row)
    assert row.status == "queued_paused"
    assert not any(path == "/send" for _, path, _ in calls)


def test_unresolved_mail_blocks_batch_delete(client, db, setup):
    task, _, _ = setup
    delivery = preview(client, task)
    row = db.get(EmailDelivery, delivery["id"])
    for state in ["sending", "unknown"]:
        row.status = state
        db.commit()
        assert client.get("/api/batches/b1/delete-preview").json()["unresolved_deliveries"] == 1
        assert client.delete("/api/batches/b1?confirm=b1").status_code == 409
    db.refresh(row)
    assert row.status == "unknown"


def test_failed_thread_moves_to_back_of_rotation(client, db, setup, monkeypatch):
    task, _, _ = setup
    delivery = preview(client, task)
    approve(client, delivery)
    service.tick(db)
    monkeypatch.setattr(gmail_client, "call", lambda *args: {"results": [], "failed_message_ids": ["qa-message"]})
    assert service.sync_replies(db) == {"checked": 0, "failed": 1, "replies": 0}
    row = db.get(EmailDelivery, delivery["id"])
    assert row.checked_at and row.last_error and row.status == "sent"
