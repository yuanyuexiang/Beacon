"""Phone tests use fake messages only; no device or external send."""

import uuid
from datetime import timedelta

import pytest
from sqlalchemy import select

from app.modules.mobile.models import Device, Execution
from app.modules.sales import service
from app.modules.sales.models import ManualTask
from tests.test_channel_conditions import review
from tests.test_sales import _elig, _ready


def setup(client, db):
    lead, _, content = _ready(client, db)
    e = _elig(client, lead, channel="whatsapp", contact_ref="+447700900123").json()
    reviewed = client.post(f"/api/leads/{lead}/contacts/{e['id']}/conditions", json=review("whatsapp"))
    assert reviewed.status_code == 200, reviewed.text
    t = client.post(f"/api/leads/{lead}/tasks", json={"eligibility_id": e["id"], "content_id": content["id"]})
    assert t.status_code == 201, t.text
    code = client.post("/api/mobile/pairing").json()["code"]
    paired = client.post("/api/mobile/device/pair", json={"code": code, "label": "Test phone"})
    assert paired.status_code == 200, paired.text
    d = paired.json()
    headers = {"Authorization": "Bearer " + d["token"]}
    r = client.post(
        "/api/mobile/device/heartbeat",
        headers=headers,
        json={"account": "+447700900001", "ready": True, "accessibility": True, "app_version": "test"},
    )
    assert r.status_code == 200, r.text
    return t.json()["id"], d, headers, code


def enqueue(client, tid, device):
    path = f"/api/mobile/tasks/{tid}"
    args = {"device_id": device["device_id"], "preview_hash": "0" * 64}
    p = client.post(path + "/preview", json=args)
    assert p.status_code == 200, p.text
    args["preview_hash"] = p.json()["preview_hash"]
    j = client.post(path + "/confirm", json=args)
    assert j.status_code == 200, j.text
    return j.json(), args


def test_pairing_once_and_credentials_not_exposed(client, db):
    _, d, headers, code = setup(client, db)
    assert len(code) == 6 and code.isdigit()
    assert client.post("/api/mobile/device/pair", json={"code": code, "label": "Again"}).status_code == 409
    devices = client.get("/api/mobile/devices").text
    assert d["token"] not in devices and "token_hash" not in devices
    assert client.post("/api/mobile/device/claim", headers={"Authorization": "Bearer wrong"}).status_code == 401
    assert client.post(f"/api/mobile/devices/{d['device_id']}/revoke").status_code == 200
    assert client.post("/api/mobile/device/claim", headers=headers).status_code == 401


def test_confirm_claim_start_result_and_duplicate(client, db):
    tid, d, headers, _ = setup(client, db)
    job, args = enqueue(client, tid, d)
    assert client.post(f"/api/mobile/tasks/{tid}/confirm", json=args).json()["id"] == job["id"]
    claimed = client.post("/api/mobile/device/claim", headers=headers).json()["job"]
    assert claimed["snapshot"]["target"] == "+447700900123"
    assert client.post("/api/mobile/device/claim", headers=headers).json()["job"] is None
    base = f"/api/mobile/device/jobs/{job['id']}"
    b = {"lease": claimed["lease"], "attempt": claimed["attempt"]}
    assert client.post(base + "/result", headers=headers, json={**b, "status": "sent"}).status_code == 409
    assert client.post(base + "/start", headers=headers, json=b).status_code == 200
    assert client.post(base + "/start", headers=headers, json=b).status_code == 409
    for _ in range(2):
        r = client.post(base + "/result", headers=headers, json={**b, "status": "sent"})
        assert r.status_code == 200, r.text
    db.expire_all()
    assert db.scalar(select(ManualTask)).status.value == "sent_manual"
    assert client.post(base + "/result", headers=headers, json={**b, "status": "failed"}).status_code == 409


def test_cancel_blocks_start_and_expired_lease_never_replays(client, db):
    tid, d, headers, _ = setup(client, db)
    job, _ = enqueue(client, tid, d)
    c = client.post("/api/mobile/device/claim", headers=headers).json()["job"]
    db.query(Execution).filter_by(id=job["id"]).update({"lease_until": service.now() - timedelta(seconds=1)})
    db.commit()
    assert client.post("/api/mobile/device/claim", headers=headers).json()["job"] is None
    assert client.get(f"/api/mobile/tasks/{tid}").json()["status"] == "unknown"
    assert (
        client.post(
            f"/api/mobile/device/jobs/{job['id']}/start",
            headers=headers,
            json={"lease": c["lease"], "attempt": c["attempt"]},
        ).status_code
        == 409
    )


def test_changed_sender_and_task_cancel_stop_execution(client, db):
    tid, d, headers, _ = setup(client, db)
    job, _ = enqueue(client, tid, d)
    c = client.post("/api/mobile/device/claim", headers=headers).json()["job"]
    assert client.post(f"/api/mobile/tasks/{tid}/cancel").json()["status"] == "cancelled"
    assert (
        client.post(
            f"/api/mobile/device/jobs/{job['id']}/start",
            headers=headers,
            json={"lease": c["lease"], "attempt": c["attempt"]},
        ).status_code
        == 409
    )


def test_device_owner_scope_and_preview_integrity(client, db):
    tid, d, _, _ = setup(client, db)
    device = db.scalar(select(Device))
    device.owner = "tester"
    db.commit()
    path = f"/api/mobile/tasks/{tid}/confirm"
    assert client.post(path, json={"device_id": d["device_id"], "preview_hash": "0" * 64}).status_code == 409
    assert not db.scalar(select(Execution))


def test_suppression_after_queue_blocks_claim(client, db):
    from app.modules.sales.models import Suppression, SuppressionScope

    tid, d, headers, _ = setup(client, db)
    enqueue(client, tid, d)
    t = db.scalar(select(ManualTask))
    db.add(Suppression(lead_id=t.lead_id, scope=SuppressionScope.lead, reason="test", created_at=service.now()))
    db.commit()
    r = client.post("/api/mobile/device/claim", headers=headers)
    assert r.json()["job"] is None
    assert client.get(f"/api/mobile/tasks/{tid}").json()["status"] == "cancelled"


def test_revoked_device_can_settle_but_cannot_execute_again(client, db):
    tid, d, headers, _ = setup(client, db)
    j, _ = enqueue(client, tid, d)
    c = client.post("/api/mobile/device/claim", headers=headers).json()["job"]
    b = {"lease": c["lease"], "attempt": c["attempt"]}
    base = f"/api/mobile/device/jobs/{j['id']}"
    assert client.post(base + "/start", headers=headers, json=b).status_code == 200
    client.post(f"/api/mobile/devices/{d['device_id']}/revoke")
    assert client.post(base + "/result", headers=headers, json={**b, "status": "sent"}).json()["status"] == "sent"
    assert client.post(base + "/start", headers=headers, json=b).status_code == 401


def test_other_user_cannot_read_device_and_expired_pairing(client, db):
    from app.modules.mobile.models import Pairing
    from tests.test_assignment import person
    from tests.test_users import session

    _, _, _, _ = setup(client, db)
    other = session(person(db, "other", "member"))
    assert other.get("/api/mobile/devices").json() == []
    code = client.post("/api/mobile/pairing").json()["code"]
    for row in db.scalars(select(Pairing)):
        row.expires_at = service.now() - timedelta(seconds=1)
    db.commit()
    assert client.post("/api/mobile/device/pair", json={"code": code, "label": "Expired"}).status_code == 409


def test_manual_path_blocked_while_mobile_queued(client, db):
    tid, d, _, _ = setup(client, db)
    enqueue(client, tid, d)
    assert client.post(f"/api/tasks/{tid}/open").status_code == 409
    assert client.post(f"/api/tasks/{tid}/cancel", json={"reason": "test"}).status_code == 409


def test_unknown_resolution_waits_for_lease_and_archives_late_result(client, db):
    tid, d, headers, _ = setup(client, db)
    j, _ = enqueue(client, tid, d)
    c = client.post("/api/mobile/device/claim", headers=headers).json()["job"]
    b = {"lease": c["lease"], "attempt": c["attempt"]}
    base = f"/api/mobile/device/jobs/{j['id']}"
    client.post(base + "/start", headers=headers, json=b)
    client.post(base + "/result", headers=headers, json={**b, "status": "unknown"})
    path = f"/api/mobile/tasks/{tid}/resolve"
    early = client.post(path, json={"sent": False, "reason": "Test reconciliation"})
    assert early.status_code == 409 and "其他任务可以继续" in early.json()["detail"]
    row = db.scalar(select(Execution))
    row.lease_until = service.now() - timedelta(seconds=1)
    db.commit()
    assert client.post(path, json={"sent": False, "reason": "No sent message found"}).json()["status"] == "failed"
    late = client.post(base + "/result", headers=headers, json={**b, "status": "sent"})
    assert late.status_code == 200 and late.json()["status"] == "unknown"
    db.expire_all()
    result = db.scalar(select(Execution)).result
    assert result["resolution"]["sent"] is False and result["late_result"]["status"] == "sent"


def test_sender_change_cancels_prepared_job(client, db):
    tid, d, headers, _ = setup(client, db)
    enqueue(client, tid, d)
    client.post(
        "/api/mobile/device/heartbeat",
        headers=headers,
        json={"account": "+447700900002", "ready": True, "accessibility": True, "app_version": "test"},
    )
    assert client.get(f"/api/mobile/tasks/{tid}").json()["status"] == "cancelled"
    assert client.post("/api/mobile/device/claim", headers=headers).json()["job"] is None


def test_device_state_restores_account_and_counts_only_pending(client, db):
    tid, device, headers, _ = setup(client, db)
    state = client.post("/api/mobile/device/state", headers=headers).json()
    assert state["account"] == "+447700900001" and state["pending_count"] == 0
    enqueue(client, tid, device)
    assert client.post("/api/mobile/device/state", headers=headers).json()["pending_count"] == 1
    client.post("/api/mobile/device/claim", headers=headers)
    assert client.post("/api/mobile/device/state", headers=headers).json()["pending_count"] == 0
    assert client.post("/api/mobile/device/state").status_code == 401


def test_pairing_refresh_expires_previous_code_and_returns_owner(client, db):
    setup(client, db)
    first = client.post("/api/mobile/pairing").json()
    second = client.post("/api/mobile/pairing").json()
    assert second["owner"] == "tester" and second["code"] != first["code"]
    assert client.post("/api/mobile/device/pair", json={"code": first["code"], "label": "old"}).status_code == 409
    paired = client.post("/api/mobile/device/pair", json={"code": second["code"], "label": "scan"})
    assert paired.status_code == 200 and paired.json()["owner"] == "tester"


def test_presence_without_execution_ready(client, db):
    _, d, headers, _ = setup(client, db)
    response = client.post(
        "/api/mobile/device/heartbeat", headers=headers, json={"ready": False, "app_version": "test", "protocol": 2}
    )
    assert response.status_code == 200
    phone = client.get("/api/mobile/devices").json()[0]
    assert phone["online"] is True and phone["status"] == "paired"


def test_remove_device_preserves_history_and_revokes_token(client, db):
    tid, d, headers, _ = setup(client, db)
    job, _ = enqueue(client, tid, d)
    assert client.delete(f"/api/mobile/devices/{d['device_id']}").status_code == 200
    assert client.get("/api/mobile/devices").json() == []
    assert (
        client.post(
            "/api/mobile/device/heartbeat", headers=headers, json={"ready": False, "app_version": "test", "protocol": 2}
        ).status_code
        == 401
    )
    db.expire_all()
    assert db.scalar(select(Device)).status == "revoked"
    assert db.scalar(select(Execution)).status == "cancelled"
    assert client.get(f"/api/mobile/tasks/{tid}").json()["id"] == job["id"]


def test_device_reports_name_without_changing_sender(client, db):
    _, d, headers, _ = setup(client, db)
    response = client.post(
        "/api/mobile/device/heartbeat",
        headers=headers,
        json={"label": "Xiaomi 测试手机", "account": "+447700900001", "app_version": "test"},
    )
    assert response.status_code == 200
    assert response.json()["label"] == "Xiaomi 测试手机"
    assert client.get("/api/mobile/devices").json()[0]["label"] == "Xiaomi 测试手机"


def test_device_disconnect_retains_pairing_and_unbind_revokes(client, db):
    _, device, headers, _ = setup(client, db)
    assert client.post("/api/mobile/device/disconnect", headers=headers).status_code == 200
    row = next(d for d in client.get("/api/mobile/devices").json() if str(d["id"]) == device["device_id"])
    assert row["online"] is False
    assert row["status"] == "paired"
    assert client.post("/api/mobile/device/state", headers=headers).status_code == 200
    assert (
        client.post(
            "/api/mobile/device/heartbeat",
            headers=headers,
            json={"account": "+447700900001", "ready": False, "accessibility": True, "app_version": "test"},
        ).status_code
        == 200
    )
    assert client.post("/api/mobile/device/unbind", headers=headers).status_code == 200
    assert client.post("/api/mobile/device/state", headers=headers).status_code == 401


def test_admin_phone_can_execute_task_assigned_to_another_authorized_member(client, db):
    from app.core.models import Operator
    from app.modules.leads.models import Lead

    tid, device, headers, _ = setup(client, db)
    task = db.get(ManualTask, tid)
    owner = db.scalar(select(Operator).where(Operator.username == "tester"))
    assert owner.role == "admin"
    member = Operator(username="phone-member", role="member", is_active=True, password_hash="unused")
    db.add(member)
    task.assigned_to = member.username
    db.get(Lead, task.lead_id).assigned_to = member.username
    db.commit()
    job, _ = enqueue(client, tid, device)
    claimed = client.post("/api/mobile/device/claim", headers=headers)
    assert claimed.json()["job"]["id"] == job["id"]
    assert db.get(ManualTask, tid).assigned_to == member.username


def test_member_phone_cannot_execute_another_members_task(client, db):
    import pytest
    from fastapi import HTTPException

    from app.core.models import Operator
    from app.modules.mobile.routes import check_device_access

    tid, _, _, _ = setup(client, db)
    device = db.scalar(select(Device))
    db.add(Operator(username="another-phone-owner", role="member", is_active=True, password_hash="unused"))
    device.owner = "another-phone-owner"
    db.commit()
    task = db.get(ManualTask, tid)
    with pytest.raises(HTTPException, match="任务负责人"):
        check_device_access(db, task.lead_id, device, task.assigned_to, "tester")


def test_mobile_readiness_reports_missing_accessibility_and_start_separately(client, db):
    tid, device, _, _ = setup(client, db)
    row = db.scalar(select(Device))
    row.status = "paired"
    row.capabilities = {**row.capabilities, "accessibility": False}
    db.commit()
    path = f"/api/mobile/tasks/{tid}/preview"
    response = client.post(path, json={"device_id": device["device_id"], "preview_hash": "0" * 64})
    assert response.status_code == 409
    assert "无障碍服务" in response.json()["detail"]
    row.capabilities = {**row.capabilities, "accessibility": True}
    db.commit()
    response = client.post(path, json={"device_id": device["device_id"], "preview_hash": "0" * 64})
    assert response.status_code == 409
    assert "任务页" in response.json()["detail"]


def test_locked_phone_stays_online_and_preserves_queue(client, db):
    tid, d, headers, _ = setup(client, db)
    job, _ = enqueue(client, tid, d)
    response = client.post(
        "/api/mobile/device/heartbeat",
        headers=headers,
        json={
            "account": "+447700900001",
            "ready": True,
            "accessibility": True,
            "unlocked": False,
            "app_version": "test",
        },
    )
    assert response.status_code == 200
    assert response.json()["status"] == "ready"
    result = client.post("/api/mobile/device/claim", headers=headers, json={}).json()
    assert result == {"job": None, "waiting": "等待手机解锁"}
    db.expire_all()
    assert db.get(Execution, uuid.UUID(job["id"])).status == "queued"
    response = client.post(
        "/api/mobile/device/heartbeat",
        headers=headers,
        json={
            "account": "+447700900001",
            "ready": True,
            "accessibility": True,
            "unlocked": True,
            "app_version": "test",
        },
    )
    assert response.status_code == 200
    assert client.post("/api/mobile/device/claim", headers=headers, json={}).json()["job"]["id"] == job["id"]


@pytest.mark.parametrize("role", ["member", "director"])
def test_nonadmin_manages_only_own_devices_without_settings_access(client, db, role):
    from tests.test_auth import make_operator
    from tests.test_users import session

    op = make_operator(db, "device-owner-" + role)
    op.role = role
    other = make_operator(db, "other-device-owner")
    db.commit()
    owner_client, other_client = session(op), session(other)
    code = owner_client.post("/api/mobile/pairing")
    assert code.status_code == 200, code.text
    assert code.json()["owner"] == op.username
    paired = client.post("/api/mobile/device/pair", json={"code": code.json()["code"], "label": "My phone"})
    assert paired.status_code == 200, paired.text
    identity = paired.json()["device_id"]
    assert [d["id"] for d in owner_client.get("/api/mobile/devices").json()] == [identity]
    assert other_client.get("/api/mobile/devices").json() == []
    assert other_client.post(f"/api/mobile/devices/{identity}/revoke").status_code == 404
    assert other_client.delete(f"/api/mobile/devices/{identity}").status_code == 404
    assert owner_client.put("/api/outreach-profile", json={}).status_code == 403
    assert owner_client.post(f"/api/mobile/devices/{identity}/revoke").status_code == 200
    assert owner_client.delete(f"/api/mobile/devices/{identity}").status_code == 200
    assert owner_client.get("/api/mobile/devices").json() == []


def test_late_failure_revokes_manual_sent_and_resolves_once(client, db):
    tid, d, headers, _ = setup(client, db)
    j, _ = enqueue(client, tid, d)
    c = client.post("/api/mobile/device/claim", headers=headers).json()["job"]
    b = {"lease": c["lease"], "attempt": c["attempt"]}
    base = f"/api/mobile/device/jobs/{j['id']}"
    client.post(base + "/start", headers=headers, json=b)
    client.post(base + "/result", headers=headers, json={**b, "status": "unknown"})
    path = f"/api/mobile/tasks/{tid}/resolve"
    row = db.scalar(select(Execution))
    row.lease_until = service.now() - timedelta(seconds=1)
    db.commit()
    assert client.post(path, json={"sent": True, "reason": "Initially appeared sent"}).json()["status"] == "sent"
    late = {**b, "status": "failed", "detail": "delivery failed"}
    assert client.post(base + "/result", headers=headers, json=late).json()["status"] == "unknown"
    db.expire_all()
    task = db.get(ManualTask, tid)
    assert task.status == "paused" and task.sent_at is None and task.sent_recorded_at is None and task.sent_by is None
    assert client.get("/api/communication/today").json()["unknown"] == 1
    assert client.patch(f"/api/communication/tasks/{tid}", json={"execution_mode": "manual"}).status_code == 409
    assert client.post(path, json={"sent": False, "reason": "Confirmed no sent message"}).json()["status"] == "failed"
    assert client.post(base + "/result", headers=headers, json=late).json()["status"] == "failed"
    assert client.get("/api/communication/today").json()["mobile"] == 1
    assert client.patch(f"/api/communication/tasks/{tid}", json={"execution_mode": "manual"}).status_code == 200
    assert client.get("/api/communication/today").json()["mobile"] == 0
    msg = client.get(f"/api/communication/conversations/{task.lead_id}").json()["items"][0]["messages"][0]
    assert msg["status"] == "paused" and msg["deliveries"][0]["status"] == "failed"


@pytest.mark.parametrize("start", [False, True])
def test_interrupted_job_visible_and_resolvable_even_without_another_claim(client, db, start):
    tid, d, headers, _ = setup(client, db)
    job, _ = enqueue(client, tid, d)
    claim = client.post("/api/mobile/device/claim", headers=headers).json()["job"]
    attempt = {"attempt": claim["attempt"], "lease": claim["lease"]}
    base = f"/api/mobile/device/jobs/{job['id']}"
    if start:
        assert client.post(base + "/start", headers=headers, json=attempt).status_code == 200
    state = client.post("/api/mobile/device/state", headers=headers).json()
    assert state["pending_count"] == 0 and state["hold"]["task_id"] == tid
    assert state["hold"]["status"] == ("sending" if start else "claimed")
    assert 0 < state["hold"]["wait_seconds"] <= 300
    assert set(state["hold"]) == {"id", "task_id", "status", "wait_seconds"}
    path = f"/api/mobile/tasks/{tid}"
    resolution = {"sent": False, "reason": "已在实际聊天核实未发出"}
    assert client.post(path + "/resolve", json=resolution).status_code == 409
    db.query(Execution).filter_by(id=job["id"]).update({"lease_until": service.now() - timedelta(seconds=1)})
    db.commit()
    device = client.get("/api/mobile/devices").json()[0]
    assert device["hold"] is None
    [hold] = device["reviews"]
    assert hold == {
        **state["hold"],
        "channel": "whatsapp",
        "lead_name": job["snapshot"]["lead_name"],
        "status": "unknown",
        "wait_seconds": 0,
    }
    assert client.get(path).json()["hold"]["status"] == "unknown"
    assert client.post(path + "/resolve", json={"sent": False, "reason": "    "}).status_code == 422
    assert client.post(path + "/resolve", json=resolution).json()["status"] == "failed"
    assert client.post("/api/mobile/device/state", headers=headers).json()["hold"] is None
    assert client.get("/api/mobile/devices").json()[0]["reviews"] == []
    assert client.post("/api/mobile/device/claim", headers=headers).json() == {"job": None}
    assert client.post(base + "/start", headers=headers, json=attempt).status_code == 409


def test_reported_unknown_is_not_a_device_hold_and_only_visible_on_own_device(client, db):
    tid, d, headers, _ = setup(client, db)
    job, _ = enqueue(client, tid, d)
    c = client.post("/api/mobile/device/claim", headers=headers).json()["job"]
    body = {"lease": c["lease"], "attempt": c["attempt"]}
    base = f"/api/mobile/device/jobs/{job['id']}"
    client.post(base + "/start", headers=headers, json=body)
    client.post(base + "/result", headers=headers, json={**body, "status": "unknown"})
    assert client.post("/api/mobile/device/claim", headers=headers).json() == {"job": None}
    state = client.post("/api/mobile/device/state", headers=headers).json()
    assert state["hold"] is None
    [review_item] = state["reviews"]
    assert review_item["status"] == "unknown" and review_item["wait_seconds"] > 0
    assert review_item["id"] == job["id"] and "snapshot" not in state and c["lease"] not in str(state)
    code = client.post("/api/mobile/pairing").json()["code"]
    second = client.post("/api/mobile/device/pair", json={"code": code, "label": "Another phone"}).json()
    other = {"Authorization": "Bearer " + second["token"]}
    assert client.post("/api/mobile/device/state", headers=other).json()["reviews"] == []
    devices = client.get("/api/mobile/devices").json()
    assert [row["id"] for row in devices if row["reviews"]] == [d["device_id"]]


def another_recipient(client, db, tid):
    task = db.get(ManualTask, tid)
    lead = str(task.lead_id)
    e = _elig(client, lead, channel="whatsapp", contact_ref="+447700900567").json()
    reviewed = client.post(f"/api/leads/{lead}/contacts/{e['id']}/conditions", json=review("whatsapp"))
    assert reviewed.status_code == 200, reviewed.text
    response = client.post(
        f"/api/leads/{lead}/tasks", json={"eligibility_id": e["id"], "content_id": str(task.content_id)}
    )
    assert response.status_code == 201, response.text
    return response.json()["id"]


@pytest.mark.parametrize("first_result", ["unknown", "expired_claim", "expired_send"])
def test_review_does_not_stop_next_recipient_or_replay_previous_attempt(client, db, first_result):
    tid, d, headers, _ = setup(client, db)
    first, args = enqueue(client, tid, d)
    next_tid = another_recipient(client, db, tid)
    second, _ = enqueue(client, next_tid, d)
    claim = "/api/mobile/device/claim"
    one = client.post(claim, headers=headers).json()["job"]
    assert one["id"] == first["id"]
    base = f"/api/mobile/device/jobs/{one['id']}"
    attempt = {"lease": one["lease"], "attempt": one["attempt"]}
    if first_result != "expired_claim":
        assert client.post(base + "/start", headers=headers, json=attempt).status_code == 200
    waiting = client.post(claim, headers=headers).json()
    assert waiting["job"] is None and "waiting" in waiting and "blocked" not in waiting
    if first_result == "unknown":
        assert client.post(base + "/result", headers=headers, json={**attempt, "status": "unknown"}).status_code == 200
    else:
        db.query(Execution).filter_by(id=one["id"]).update({"lease_until": service.now() - timedelta(seconds=1)})
        db.commit()
    two = client.post(claim, headers=headers).json()["job"]
    assert two["id"] == second["id"] and two["snapshot"]["target"] == "+447700900567"
    state = client.post("/api/mobile/device/state", headers=headers).json()
    assert state["hold"]["id"] == two["id"] and [r["id"] for r in state["reviews"]] == [one["id"]]
    assert client.post(base + "/start", headers=headers, json=attempt).status_code == 409
    assert client.post(f"/api/mobile/tasks/{tid}/confirm", json=args).json()["status"] == "unknown"
    assert client.post(f"/api/tasks/{tid}/open").status_code == 409
    assert client.post(f"/api/mobile/tasks/{tid}/preview", json=args).status_code == 409
    next_base = f"/api/mobile/device/jobs/{two['id']}"
    next_attempt = {"lease": two["lease"], "attempt": two["attempt"]}
    assert client.post(next_base + "/start", headers=headers, json=next_attempt).status_code == 200
    assert (
        client.post(next_base + "/result", headers=headers, json={**next_attempt, "status": "unknown"}).status_code
        == 200
    )
    device = client.get("/api/mobile/devices").json()[0]
    assert device["hold"] is None and [j["id"] for j in device["reviews"]] == [one["id"], two["id"]]
    assert client.post(claim, headers=headers).json() == {"job": None}
    db.query(Execution).filter_by(id=one["id"]).update({"lease_until": service.now() - timedelta(seconds=1)})
    db.commit()
    response = client.post(f"/api/mobile/tasks/{tid}/resolve", json={"sent": True, "reason": "核实第一条已发出"})
    assert response.status_code == 200
    state = client.post("/api/mobile/device/state", headers=headers).json()
    assert [r["id"] for r in state["reviews"]] == [two["id"]]
    assert client.post(claim, headers=headers).json() == {"job": None}


def test_stop_request_waits_only_for_actual_send_to_finish(client, db):
    tid, device, headers, _ = setup(client, db)
    job, _ = enqueue(client, tid, device)
    claim = "/api/mobile/device/claim"
    c = client.post(claim, headers=headers).json()["job"]
    body = {"lease": c["lease"], "attempt": c["attempt"]}
    base = f"/api/mobile/device/jobs/{job['id']}"
    assert client.post(base + "/start", headers=headers, json=body).status_code == 200
    assert client.post(f"/api/mobile/tasks/{tid}/cancel").json()["status"] == "unknown"
    assert client.post(claim, headers=headers).json()["hold"]["status"] == "sending"
    assert client.post(base + "/result", headers=headers, json={**body, "status": "unknown"}).status_code == 200
    state = client.post("/api/mobile/device/state", headers=headers).json()
    assert state["hold"] is None and state["reviews"][0]["wait_seconds"] > 0
    assert client.post(claim, headers=headers).json() == {"job": None}


def test_same_message_in_another_draft_cannot_bypass_review_or_block_next_recipient(client, db):
    tid, device, headers, _ = setup(client, db)
    first, args = enqueue(client, tid, device)
    task = db.get(ManualTask, tid)
    # Simulate another already-confirmed item in the legacy queue, with a different task ID.
    copy = ManualTask(
        lead_id=task.lead_id,
        channel=task.channel,
        eligibility_id=task.eligibility_id,
        content_id=task.content_id,
        content_hash=task.content_hash,
        created_by=task.created_by,
        assigned_to=task.assigned_to,
    )
    db.add(copy)
    db.commit()
    duplicate, _ = enqueue(client, str(copy.id), device)
    following, _ = enqueue(client, another_recipient(client, db, tid), device)
    claim = "/api/mobile/device/claim"
    c = client.post(claim, headers=headers).json()["job"]
    assert c["id"] == first["id"]
    body = {"lease": c["lease"], "attempt": c["attempt"]}
    base = f"/api/mobile/device/jobs/{first['id']}"
    client.post(base + "/start", headers=headers, json=body)
    client.post(base + "/result", headers=headers, json={**body, "status": "unknown"})
    assert client.post(f"/api/mobile/tasks/{copy.id}/preview", json=args).status_code == 409
    skipped = client.post(claim, headers=headers).json()
    assert "blocked" not in skipped and "避免重复发送" in skipped["waiting"]
    db.expire_all()
    assert db.get(Execution, duplicate["id"]).status == "cancelled"
    assert client.post(claim, headers=headers).json()["job"]["id"] == following["id"]


@pytest.mark.parametrize("stage", ["preview", "claim", "start"])
def test_legacy_whatsapp_ignores_review_expiry_but_requires_matching_preview(client, db, stage):
    from app.modules.sales.models import ChannelEligibility, Eligibility

    tid, device, headers, _ = setup(client, db)
    contact = db.get(ChannelEligibility, db.get(ManualTask, tid).eligibility_id)

    def expire():
        contact.eligibility = Eligibility.unknown
        contact.review_due_at = service.now() - timedelta(days=1)
        contact.conditions = {**contact.conditions, "confirmed": False, "decision": "unknown"}
        db.commit()

    if stage == "preview":
        expire()
    url = f"/api/mobile/tasks/{tid}"
    wrong = {"device_id": device["device_id"], "preview_hash": "0" * 64}
    preview = client.post(url + "/preview", json=wrong)
    assert preview.status_code == 200, preview.text
    assert client.post(url + "/confirm", json=wrong).status_code == 409
    assert db.scalar(select(Execution)) is None
    job, _ = enqueue(client, tid, device)
    if stage == "claim":
        expire()
    claim = client.post("/api/mobile/device/claim", headers=headers).json()
    assert claim["job"] and claim["job"]["snapshot"]["target"] == contact.contact_ref, claim
    if stage == "start":
        expire()
    attempt = {key: claim["job"][key] for key in ("lease", "attempt")}
    start = client.post(f"/api/mobile/device/jobs/{job['id']}/start", headers=headers, json=attempt)
    assert start.status_code == 200, start.text
    db.refresh(contact)
    assert contact.eligibility == Eligibility.unknown and not contact.conditions["confirmed"]
    assert db.get(ManualTask, tid).sent_at is None
