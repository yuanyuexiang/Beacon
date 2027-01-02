"""销售跟进汇总。只在测试库模拟历史任务、回执与回复。"""

import json
import uuid
from datetime import UTC, datetime, timedelta

import pytest
from sqlalchemy import event, select

from app.core.db import get_engine
from app.modules.content.models import ContentKind, ContentPiece
from app.modules.gmail.models import EmailDelivery
from app.modules.mobile import mail
from app.modules.mobile.models import Device, Execution
from app.modules.sales import activity, service
from app.modules.sales.models import Channel, Event, EventKind, ManualTask, TaskStatus
from app.modules.sales.preparation import Preparation
from tests.test_imports import login
from tests.test_sales_workspace import record, store


def task(
    db, lead, channel: Channel, at: datetime, outcome="sent", *, value=None, mode="manual", follow_up_at=None
) -> ManualTask:
    """先调用 login(client, db) 初始化测试用户。只插入记录，不进行真实配对或发送。"""
    if mode == "manual" and outcome in {
        "submitted",
        "failed",
        "unknown",
        "needs_action",
        "request_submitted",
        "queued",
    }:
        mode = "mobile"
    content = db.scalar(select(ContentPiece).where(ContentPiece.lead_id == lead.id))
    if not content:
        content = ContentPiece(
            lead_id=lead.id, kind=ContentKind.message_short, version=1, content_hash="f" * 64, body_text="private body"
        )
        db.add(content)
    contact = record(
        db, lead, channel, value or ("office@example.org" if channel == Channel.email else "+447700900123")
    )
    db.flush()
    sent = outcome == "sent"
    row = ManualTask(
        lead_id=lead.id,
        channel=channel,
        eligibility_id=contact.id,
        content_id=content.id,
        content_hash=content.content_hash,
        status={
            "sent": TaskStatus.sent_email if mode == "gmail" else TaskStatus.sent_manual,
            "submitted": TaskStatus.completed,
            "paused": TaskStatus.paused,
            "cancelled": TaskStatus.cancelled,
        }.get(outcome, TaskStatus.pending),
        created_at=at - timedelta(minutes=1),
        updated_at=at,
        sent_at=at if sent else None,
        sent_recorded_at=at if sent else None,
        sent_by="tester" if sent else None,
        execution_mode=mode,
        follow_up_at=follow_up_at,
    )
    db.add(row)
    db.flush()
    if mode == "mobile":
        device = Device(owner="tester", label="模拟设备", token_hash=uuid.uuid4().hex)
        db.add(device)
        db.flush()
        db.add(
            Execution(
                lead_id=lead.id,
                task_id=row.id,
                device_id=device.id,
                confirmed_by="tester",
                snapshot={
                    "engine": mail.THUNDERBIRD.engine if channel == Channel.email else "social",
                    "body": "private",
                },
                status=outcome,
                updated_at=at,
                finished_at=None if outcome == "queued" else at,
            )
        )
    if mode == "gmail":
        db.add(
            EmailDelivery(
                task_id=row.id,
                approved_by="tester",
                expires_at=at,
                payload={"body": "private"},
                status=outcome,
                request_key=uuid.uuid4().hex,
                updated_at=at,
                checked_at=at,
            )
        )
    db.flush()
    return row


def reply(db, lead, channel, at, recorded_at, **payload):
    db.add(
        Event(
            lead_id=lead.id,
            event_key=uuid.uuid4().hex,
            channel=channel,
            kind=EventKind.reply,
            occurred_at=at,
            recorded_at=recorded_at,
            recorded_by="tester",
            payload=payload,
        )
    )


def test_new_submission_supersedes_old_errors_and_late_recording(client, db):
    login(client, db)
    lead = store(db, "Submitted")
    now = datetime.now(UTC)
    task(db, lead, Channel.email, now - timedelta(days=4), "needs_action")
    task(db, lead, Channel.facebook, now - timedelta(days=3), "failed")
    sent = task(db, lead, Channel.whatsapp, now - timedelta(days=2), mode="mobile")
    sent.created_at = sent.sent_recorded_at = now
    submitted = task(db, lead, Channel.email, now - timedelta(hours=2), "submitted")
    reply(db, lead, Channel.email, now - timedelta(days=1), now, summary="private reply")
    db.commit()
    entry = activity.progress(db, [lead.id])[lead.id]
    assert entry["status"] == "waiting_reply"
    assert entry["task_id"] == str(submitted.id) and entry["contact_id"] == str(submitted.eligibility_id)
    assert entry["last_contact_at"] == entry["last_outbound_at"]
    assert datetime.fromisoformat(entry["last_outbound_at"]) == now - timedelta(hours=2)
    assert datetime.fromisoformat(entry["last_reply_at"]) == now - timedelta(days=1)
    assert entry["touched_channels"] == ["email", "whatsapp"]
    assert [(p["channel"], p["result"]) for p in entry["touchpoints"]] == [
        ("email", "submitted"),
        ("whatsapp", "sent"),
        ("facebook", "failed"),
    ]
    first = entry["touchpoints"][0]
    assert first["source"] == "手机 Thunderbird" and first["operator"] == "tester"
    assert first["contact_ref"] == "office@example.org"
    assert submitted.sent_at is None and "private" not in json.dumps(entry)


def test_reply_uses_its_own_contact_even_if_another_send_failed_later(client, db):
    login(client, db)
    lead = store(db, "Reply")
    now = datetime.now(UTC)
    wa = task(db, lead, Channel.whatsapp, now - timedelta(days=5), mode="mobile")
    task(db, lead, Channel.email, now - timedelta(days=4), mode="gmail")
    task(db, lead, Channel.whatsapp, now - timedelta(hours=1), "failed")
    reply(db, lead, Channel.whatsapp, now - timedelta(days=1), now, task_id=str(wa.id), source="mobile_notification")
    db.commit()
    entry = activity.progress(db, [lead.id])[lead.id]
    assert entry["status"] == "replied"
    assert entry["task_id"] == str(wa.id) and entry["contact_id"] == str(wa.eligibility_id)
    assert entry["last_contact_at"] == entry["last_reply_at"]
    assert datetime.fromisoformat(entry["last_reply_at"]) == now - timedelta(days=1)
    assert entry["unanswered_days"] is None and not entry["unanswered_over_3d"]
    assert entry["touched_channels"] == ["email", "whatsapp"]
    failed, email = entry["touchpoints"]
    assert failed["result"] == "failed" and email["source"] == "Gmail 接口"
    other = store(db, "Other")
    foreign = task(db, other, Channel.phone, now, value="+447700901234")
    reply(db, lead, Channel.phone, now, now, task_id=str(foreign.id), contact_ref="+447700901234")
    db.commit()
    entry = activity.progress(db, [lead.id])[lead.id]
    assert entry["status"] == "replied" and entry["task_id"] is None and entry["contact_id"] is None
    assert entry["touchpoints"][0]["contact_ref"] is None and "+447700901234" not in json.dumps(entry)
    assert "phone" not in entry["touched_channels"]


@pytest.mark.parametrize(
    ("age_hours", "plan_hours", "expected", "over_3d"),
    [
        (72, None, "waiting_reply", False),
        (73, None, "follow_due", True),
        (108, 1, "waiting_reply", True),
        (23, 0, "follow_due", False),
    ],
)
def test_follow_due_and_exact_elapsed_days(client, db, monkeypatch, age_hours, plan_hours, expected, over_3d):
    login(client, db)
    lead = store(db, "Due")
    now = datetime.now(UTC)
    monkeypatch.setattr(service, "now", lambda: now)
    plan = now + timedelta(hours=plan_hours) if plan_hours is not None else None
    task(db, lead, Channel.phone, now - timedelta(hours=age_hours), follow_up_at=plan)
    db.commit()
    entry = activity.progress(db, [lead.id])[lead.id]
    assert entry["status"] == expected and entry["unanswered_days"] == age_hours // 24
    assert entry["unanswered_over_3d"] is over_3d
    assert entry["touchpoints"][0]["source"] == "人工记录"


def test_planned_follow_up_and_newer_phone_action(client, db):
    login(client, db)
    lead = store(db, "Plan")
    now = datetime.now(UTC)
    task(db, lead, Channel.email, now - timedelta(days=7), "submitted", follow_up_at=now - timedelta(days=4))
    db.add(
        Preparation(
            lead_id=lead.id,
            channel="email",
            purpose="followup",
            created_by="tester",
            queued=True,
            follow_up_at=now + timedelta(days=1),
        )
    )
    db.commit()
    assert activity.progress(db, [lead.id])[lead.id]["status"] == "waiting_reply"
    blocked = task(db, lead, Channel.email, now, "needs_action")
    db.commit()
    entry = activity.progress(db, [lead.id])[lead.id]
    assert entry["status"] == "phone_action" and entry["task_id"] == str(blocked.id)
    assert entry["touched_channels"] == ["email"] and entry["unanswered_over_3d"]
    assert entry["touchpoints"][0]["result"] == "needs_action"


@pytest.mark.parametrize("kind", ["reject", "unsubscribe"])
def test_suppression_unknown_and_real_queued_work(client, db, kind):
    login(client, db)
    lead = store(db, "Stop")
    now = datetime.now(UTC)
    task(db, lead, Channel.email, now - timedelta(days=8))
    task(db, lead, Channel.linkedin, now - timedelta(days=7), "request_submitted")
    task(db, lead, Channel.facebook, now - timedelta(days=6), "queued")
    db.commit()
    entry = activity.progress(db, [lead.id])[lead.id]
    assert entry["status"] == "queued" and entry["touched_channels"] == ["email"]
    unknown = task(db, lead, Channel.whatsapp, now - timedelta(days=5), "unknown")
    task(db, lead, Channel.whatsapp, now - timedelta(days=4), "failed")
    db.commit()
    entry = activity.progress(db, [lead.id])[lead.id]
    assert entry["status"] == "send_unknown" and entry["task_id"] == str(unknown.id)
    assert entry["unknown_channels"] == ["whatsapp"] and entry["touched_channels"] == ["email"]
    assert entry["touchpoints"][0]["result"] == "failed"
    service.record_event(db, lead.id, {"event_key": kind, "kind": kind, "channel": "phone"}, "tester")
    entry = activity.progress(db, [lead.id])[lead.id]
    assert entry["status"] == "suppressed" and entry["unanswered_days"] is None and not entry["unanswered_over_3d"]


def test_manual_result_on_same_task_and_batched_reply_projection(client, db):
    login(client, db)
    now = datetime.now(UTC)
    ids = []
    for i in range(12):
        lead = store(db, str(i))
        ids.append(lead.id)
        row = task(db, lead, Channel.email, now, "failed")
        row.execution_mode = "manual"
        row.status = TaskStatus.sent_manual
        row.sent_at = now - timedelta(hours=2)
        row.sent_by = "tester"
        wa = record(db, lead, Channel.whatsapp, "+447700900321")
        db.flush()
        reply(db, lead, Channel.whatsapp, now, now, eligibility_id=str(wa.id), summary="private")
    db.commit()
    db.expire_all()
    statements = []

    def count(conn, cursor, statement, params, context, many):
        statements.append(statement)

    engine = get_engine()
    event.listen(engine, "before_cursor_execute", count)
    try:
        entries = activity.progress(db, ids)
    finally:
        event.remove(engine, "before_cursor_execute", count)
    assert len(statements) <= 7 and len(entries) == len(ids)
    for entry in entries.values():
        inbound, outbound = entry["touchpoints"]
        assert entry["contact_id"] == inbound["contact_id"] and entry["task_id"] is None
        assert inbound["result"] == "replied" and inbound["contact_ref"] == "+447700900321"
        assert outbound["result"] == "sent" and outbound["source"] == "人工记录"
        assert "private" not in json.dumps(entry)
