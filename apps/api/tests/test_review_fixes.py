"""2026-12-02 代码审查修复：文件隔离、限速、权限路径、审批标记、渠道条件、Gmail 未收到请求、历史社媒结案。"""

import importlib.util
import uuid
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
from sqlalchemy import select

from app.modules.content.models import ContentPiece
from app.modules.gmail import client as gmail_client
from app.modules.gmail.models import EmailDelivery
from app.modules.menus.models import MenuAsset
from app.modules.outreach.models import ChannelAccount, Conversation, OutreachDelivery
from app.modules.sales.models import Channel, ChannelEligibility, Eligibility, ManualTask, TaskStatus
from app.modules.sales.preparation import Preparation
from tests.test_auth import make_operator
from tests.test_imports import upload
from tests.test_sales import _elig, _ready
from tests.test_sendflow import setup
from tests.test_users import session


def _write(rel: str, data: bytes) -> None:
    from app.core.files import data_dir

    path = Path(data_dir()) / rel
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(data)


def test_html_evidence_is_sandboxed_and_private_folders_are_hidden(client, db):
    make_operator(db)
    client.post("/api/auth/login", json={"username": "tester", "password": "pw-tester-123"})
    _write("evidence/x/menu.html", b"<script>fetch('/api/users')</script>")
    _write("evidence/x/menu.pdf", b"%PDF-1.4")
    _write("page-cache/x/page.html", b"<p>cached</p>")
    _write("ai-calls/x.json", b"{}")
    html = client.get("/api/files/evidence/x/menu.html")
    assert html.status_code == 200
    assert html.headers["content-security-policy"].startswith("sandbox")
    assert html.headers["x-content-type-options"] == "nosniff"
    pdf = client.get("/api/files/evidence/x/menu.pdf")
    assert pdf.status_code == 200 and "content-security-policy" not in pdf.headers
    for path in ("page-cache/x/page.html", "ai-calls/x.json", "AI/encryption.key", "Mobile-Apps/x.apk", "evidence"):
        assert client.get(f"/api/files/{path}").status_code == 404, path


def test_login_failures_are_throttled_without_blocking_other_accounts(client, db):
    make_operator(db)
    make_operator(db, username="other")
    for _ in range(10):
        assert client.post("/api/auth/login", json={"username": "tester", "password": "wrong"}).status_code == 401
    blocked = client.post("/api/auth/login", json={"username": "tester", "password": "pw-tester-123"})
    assert blocked.status_code == 429
    assert client.post("/api/auth/login", json={"username": "other", "password": "pw-tester-123"}).status_code == 200
    # 不存在的用户名同样计入失败，并且同样返回 401。
    assert client.post("/api/auth/login", json={"username": "nobody", "password": "x"}).status_code == 401


def test_pairing_code_guessing_is_throttled(client, db):
    for _ in range(20):
        r = client.post("/api/mobile/device/pair", json={"code": "000000", "label": "guess"})
        assert r.status_code == 409
    assert client.post("/api/mobile/device/pair", json={"code": "000000", "label": "guess"}).status_code == 429


def test_permissions_use_routed_path_not_host_header(client, db):
    op = make_operator(db)
    op.role = "member"
    db.commit()
    c = session(op)
    response = c.put("/api/lead-policy", json={}, headers={"host": "x#"})
    assert response.status_code == 403


def test_bootstrap_admin_must_change_password(db, monkeypatch):
    from app.core import config as cfg
    from app.core.auth import bootstrap_operator

    monkeypatch.setenv("BEACON_BOOTSTRAP_OPERATOR", "admin")
    monkeypatch.setenv("BEACON_BOOTSTRAP_PASSWORD", "admin-pass-123456")
    cfg.get_settings.cache_clear()
    try:
        op = bootstrap_operator(db)
        assert op is not None and op.must_change_password is True
    finally:
        cfg.get_settings.cache_clear()


def test_ordinary_approval_cannot_forge_recipient_confirmation(client, db):
    lead_id, _, c = _ready(client, db)
    revised = client.post(f"/api/content/{c['id']}/revise", json={"body_text": c["body_text"] + " "}).json()
    contact = _elig(client, lead_id, eligibility="unknown", evidence=None, rule_version=None).json()
    forged = client.post(
        f"/api/content/{revised['id']}/approve",
        json={"decision": "approved", "note": f"recipient-confirmed:{contact['id']}:{contact['contact_ref']}"},
    )
    assert forged.status_code == 409
    task = client.post(f"/api/leads/{lead_id}/tasks", json={"eligibility_id": contact["id"], "content_id": c["id"]})
    assert task.status_code == 409


def test_content_cannot_cite_another_stores_analysis(client, db):
    from tests.test_content import IDENT, OPTOUT

    _, analysis, _ = _ready(client, db)
    upload(client, "b1", "fhrsid,name\n998,Second Store\n")
    other = next(r["id"] for r in client.get("/api/leads").json() if r["name"] == "Second Store")
    response = client.post(
        f"/api/leads/{other}/content",
        json={"kind": "message_short", "analysis_id": analysis["id"], "sender_identity": IDENT, "opt_out_text": OPTOUT},
    )
    assert response.status_code == 409 and "不属于当前门店" in response.json()["detail"]


def test_refetched_menu_invalidates_existing_content(client, db):
    from app.modules.content import service as content_service

    _, analysis, c = _ready(client, db)
    piece = db.get(ContentPiece, c["id"])
    assert content_service.source_still_valid(db, piece)[0]
    asset = db.get(MenuAsset, analysis["asset_id"])
    asset.sha256 = "0" * 64
    db.commit()
    ok, why = content_service.source_still_valid(db, piece)
    assert not ok and "重新获取" in (why or "")


@pytest.mark.parametrize("channel", ["whatsapp", "phone"])
@pytest.mark.parametrize("conditions", [None, {}])
def test_legacy_number_without_channel_evidence_uses_recipient_confirmation(
    client, db, monkeypatch, channel, conditions
):
    draft, _ = setup(client, db, monkeypatch, mode="manual")
    contact = db.get(ChannelEligibility, draft["eligibility_id"])
    contact.channel = Channel(channel)
    contact.contact_ref = "+447700900123"
    contact.eligibility = Eligibility.allowed
    contact.conditions = conditions
    db.get(Preparation, draft["id"]).channel = channel
    db.commit()
    base = f"/api/communication/drafts/{draft['id']}"
    preview = client.post(base + "/preview").json()
    assert preview["issues"] == []
    assert client.get(base).json()["blockers"] == []
    result = client.post(base + "/confirm", json={"preview_hash": preview["preview_hash"], "confirmed": True})
    assert result.status_code == 200, result.text
    task_id = result.json()["task_id"]
    client.patch(f"/api/leads/{draft['lead_id']}", json={"screening_class": "candidate"})
    assert client.get("/api/batches/b1/summary").json()["counts"]["E"] == 1
    db.refresh(contact)
    assert contact.conditions == conditions
    # 即使旧审核是 allowed，最终确认也不能被拿来联系另一个号码。
    contact.contact_ref = "+447700900321"
    db.commit()
    opened = client.post(f"/api/communication/tasks/{task_id}/manual-open")
    assert opened.status_code == 409 and "收件人" in opened.text


@pytest.mark.parametrize(
    "status,usable,address,expected",
    [
        ("unknown", "unknown", "info@example.org", 1),
        ("allowed", "valid", "info@example.org", 1),
        ("blocked", "valid", "info@example.org", 0),
        ("allowed", "invalid", "info@example.org", 0),
        ("unknown", "unknown", "broken", 0),
    ],
)
def test_batch_contactability_uses_current_target_even_after_review_expires(
    client, db, status, usable, address, expected
):
    lead, _, _ = _ready(client, db)
    client.patch(f"/api/leads/{lead}", json={"screening_class": "candidate"})
    response = _elig(
        client,
        lead,
        contact_ref=address,
        eligibility=status,
        contact_usable=usable,
        review_due_at=(datetime.now(UTC) - timedelta(days=1)).isoformat(),
    )
    assert response.status_code == 200
    assert client.get("/api/batches/b1/summary").json()["counts"]["E"] == expected


def test_new_batch_does_not_inherit_previous_outreach(client, db):
    from tests.test_imports import create_batch

    lead, _, c = _ready(client, db)
    contact = _elig(client, lead).json()
    task = client.post(f"/api/leads/{lead}/tasks", json={"eligibility_id": contact["id"], "content_id": c["id"]})
    client.post(f"/api/tasks/{task.json()['id']}/open")
    sent = client.post(f"/api/tasks/{task.json()['id']}/sent", json={"sent_at": datetime.now(UTC).isoformat()})
    assert sent.status_code == 200
    assert client.get("/api/batches/b1/summary").json()["counts"]["S"] == 1
    create_batch(client, "later")
    upload(client, "later", "fhrsid,name\n1,Test Restaurant\n")
    for key, payload in [
        ("linked", {"task_id": task.json()["id"], "intent": "positive"}),
        ("by-contact", {"eligibility_id": contact["id"], "intent": "quote"}),
    ]:
        reply = client.post(
            f"/api/leads/{lead}/events",
            json={"event_key": key, "kind": "reply", "channel": "email", "payload": payload},
        )
        assert reply.status_code == 200, reply.text
    for batch, expected in [("b1", 1), ("later", 0)]:
        counts = client.get(f"/api/batches/{batch}/summary").json()["counts"]
        assert [counts[key] for key in "SRPQ"] == [expected] * 4


def test_gmail_request_never_received_is_settled_as_unsent(client, db, monkeypatch):
    from app.modules.gmail import service as gmail_service

    draft, _ = setup(client, db, monkeypatch)
    base = f"/api/communication/drafts/{draft['id']}"
    preview = client.post(base + "/preview").json()
    confirmed = client.post(base + "/confirm", json={"preview_hash": preview["preview_hash"], "confirmed": True})
    assert confirmed.status_code == 200, confirmed.text
    delivery = db.scalar(select(EmailDelivery))
    delivery.status, delivery.claimed_at = "unknown", datetime.now(UTC) - timedelta(minutes=2)
    db.commit()
    monkeypatch.setattr(gmail_client, "call", lambda method, path, payload=None: {"status": "not_found"})
    assert gmail_service.reconcile(db, delivery)["status"] == "unknown"
    delivery.claimed_at = datetime.now(UTC) - timedelta(minutes=20)
    db.commit()
    assert gmail_service.reconcile(db, delivery)["status"] == "failed"


def _legacy_delivery(client, db, monkeypatch, status="unknown", facebook=False):
    draft, _ = setup(client, db, monkeypatch, mode="manual")
    base = f"/api/communication/drafts/{draft['id']}"
    preview = client.post(base + "/preview").json()
    task_id = client.post(base + "/confirm", json={"preview_hash": preview["preview_hash"], "confirmed": True}).json()[
        "task_id"
    ]
    account = ChannelAccount(platform="facebook", label="Page", auth_mode="page", sender_id="1", connected=True)
    db.add(account)
    db.flush()
    conversation = Conversation(
        account_id=account.id,
        recipient_id="r1",
        lead_id=draft["lead_id"],
        mapping_version="m",
        last_inbound_at=datetime.now(UTC),
    )
    db.add(conversation)
    db.flush()
    delivery = OutreachDelivery(
        task_id=task_id,
        account_id=account.id,
        conversation_id=conversation.id,
        status=status,
        payload={"text": "hello"},
        request_key=f"legacy-{status}",
        auth_version="a",
        mapping_version="m",
        expires_at=datetime.now(UTC),
    )
    db.add(delivery)
    task = db.get(ManualTask, task_id)
    task.execution_mode = "social"
    if facebook:
        contact = db.get(ChannelEligibility, task.eligibility_id)
        task.channel = contact.channel = Channel.facebook
        contact.contact_ref = "https://www.facebook.com/example"
    db.commit()
    return delivery, task


def test_legacy_social_unknown_is_settled_only_by_admin_with_evidence(client, db, monkeypatch):
    delivery, task = _legacy_delivery(client, db, monkeypatch)
    url = f"/api/outreach/legacy/deliveries/{delivery.id}/resolve"
    assert client.get("/api/outreach/legacy/deliveries").json()[0]["id"] == str(delivery.id)
    short = client.post(url, json={"status": "not_sent", "reason": "short", "confirmed": True})
    assert short.status_code == 422
    body = {"status": "not_sent", "reason": "已在 Facebook 收件箱核对，没有这条消息", "confirmed": True}
    assert client.post(url, json=body).json()["status"] == "failed"
    assert client.post(url, json=body).status_code == 409
    db.refresh(task)
    assert task.status in (TaskStatus.pending, TaskStatus.opened)
    assert task.execution_mode == "manual"
    assert client.post(f"/api/communication/tasks/{task.id}/manual-open").status_code == 200


def test_legacy_social_unsent_can_continue_on_phone_without_losing_history(client, db, monkeypatch):
    delivery, task = _legacy_delivery(client, db, monkeypatch, facebook=True)
    url = f"/api/outreach/legacy/deliveries/{delivery.id}/resolve"
    body = {"status": "not_sent", "reason": "已在 Facebook 收件箱核对，没有这条消息", "confirmed": True}
    assert client.patch(f"/api/communication/tasks/{task.id}", json={"execution_mode": "mobile"}).status_code == 409
    response = client.post(url, json={**body, "next_mode": "mobile"})
    assert response.status_code == 200, response.text
    db.refresh(task)
    assert task.execution_mode == "mobile" and task.status == TaskStatus.pending
    data = client.get(f"/api/communication/conversations/{task.lead_id}").json()
    message = next(
        message
        for conversation in data["items"]
        for message in conversation["messages"]
        if message.get("task_id") == str(task.id)
    )
    assert message["status"] == "pending" and message["source"] == "mobile"
    assert message["deliveries"][0]["status"] == "failed"


def test_meta_execution_mode_is_rejected_and_migration_retires_unsent_deliveries(client, db, monkeypatch):
    delivery, task = _legacy_delivery(client, db, monkeypatch, status="ready")
    draft = db.scalar(select(Preparation))
    draft.execution_mode, draft.status, draft.task_id = "social", "draft", None
    db.commit()
    path = Path(__file__).parents[1] / "migrations/versions/d185a0010001_retire_meta_api.py"
    spec = importlib.util.spec_from_file_location("retire_meta", path)
    assert spec and spec.loader
    migration = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(migration)
    monkeypatch.setattr(migration.op, "get_bind", db.connection)
    migration.upgrade()
    db.commit()
    for row in (delivery, task, draft):
        db.refresh(row)
    assert delivery.status == "cancelled" and delivery.approval_token is None
    assert task.execution_mode == "manual" and draft.execution_mode == "manual"
    assert db.scalar(select(ChannelAccount)).connected is False
    response = client.patch(f"/api/communication/drafts/{draft.id}", json={"execution_mode": "social"})
    assert response.status_code == 422


def test_automatic_sync_keeps_first_event_when_same_reply_appears_twice(client, db):
    from app.modules.sales import service

    lead_id, _, _ = _ready(client, db)
    lead = uuid.UUID(lead_id)
    first, created = service.record_event(
        db, lead, {"event_key": "gmail:r1", "kind": "reply", "channel": "email", "payload": {"task_id": "a"}}, "sync"
    )
    again, created_again = service.record_event(
        db, lead, {"event_key": "gmail:r1", "kind": "reply", "channel": "email", "payload": {"task_id": "b"}}, "sync"
    )
    assert created and not created_again and again.id == first.id
