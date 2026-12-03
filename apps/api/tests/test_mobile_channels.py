"""Multi-channel phone contracts are simulated; these tests never open or message real accounts."""

import pytest

from app.modules.mobile.channels import destination
from app.modules.sales.models import Event, ManualTask, TaskStatus
from tests.test_channel_conditions import review
from tests.test_mobile import enqueue, setup
from tests.test_sales import _elig


@pytest.mark.parametrize(
    "channel,value,platform",
    [
        ("facebook", "http://www.facebook.com/profile.php?id=123&ref=test", "facebook"),
        ("instagram", "https://instagram.com/test.restaurant/", "instagram"),
        ("linkedin", "https://www.linkedin.com/in/test-person", "linkedin"),
        ("tiktok", "https://tiktok.com/@test.restaurant", "tiktok"),
        ("other_social", "https://youtube.com/@test.restaurant", "youtube"),
        ("other_social", "https://youtube.com/user/testrestaurant", "youtube"),
        ("other_social", "https://x.com/test_restaurant", "x"),
    ],
)
def test_canonical_platform_destinations(channel, value, platform):
    resolved, target = destination(channel, value)
    assert resolved == platform and target.startswith("https://")
    assert "ref=" not in target


@pytest.mark.parametrize("prefix", ["pages", "p", "people"])
def test_legacy_facebook_page_uses_numeric_homepage(prefix):
    assert destination("facebook", f"https://www.facebook.com/{prefix}/test-shop/123456789/?ref=share") == destination(
        "facebook", "https://facebook.com/123456789"
    )


@pytest.mark.parametrize(
    "value",
    [
        "https://instagram.com.evil.test/shop",
        "https://user:pass@instagram.com/shop",
        "https://instagram.com/p/123",
        "https://youtube.com/watch?v=123",
        "https://youtu.be/abc",
        "https://linkedin.com/posts/test",
        "https://facebook.com/pages/test-shop/123456789/posts/42",
        "https://facebook.com/pages/test-shop/missing-page-id",
        "https://facebook.com/reel/123456789",
        "https://fb.watch/abc",
        "https://facebook.com.example.org/pages/test-shop/123456789",
        "file:///tmp/a",
        "https://x.com/intent",
    ],
)
def test_non_profile_and_mismatched_destinations_rejected(value):
    with pytest.raises(ValueError):
        destination("other_social", value)
    with pytest.raises(ValueError):
        destination("email", value)


def social_task(client, db):
    tid, device, headers, _ = setup(client, db)
    original = db.get(ManualTask, tid)
    e = _elig(client, str(original.lead_id), channel="instagram", contact_ref="https://instagram.com/test_shop").json()
    made = client.post(
        f"/api/leads/{original.lead_id}/tasks", json={"eligibility_id": e["id"], "content_id": str(original.content_id)}
    )
    assert made.status_code == 201, made.text
    body = {
        "protocol": 2,
        "account": "+447700900001",
        "accounts": {"whatsapp": "+447700900001", "instagram": "@our_shop"},
        "installed": ["whatsapp", "instagram"],
        "ready": True,
        "accessibility": True,
        "app_version": "test",
    }
    assert client.post("/api/mobile/device/heartbeat", headers=headers, json=body).status_code == 200
    return made.json()["id"], device, headers, body


def test_social_action_confirmation_is_immutable_and_account_change_cancels(client, db):
    tid, device, headers, heartbeat = social_task(client, db)
    args = {"device_id": device["device_id"], "preview_hash": "0" * 64, "action": "message_request"}
    url = f"/api/mobile/tasks/{tid}"
    preview = client.post(url + "/preview", json=args)
    assert preview.status_code == 200, preview.text
    view = preview.json()
    assert view["payload"]["channel"] == "instagram" and view["payload"]["sender"] == "@our_shop"
    assert view["payload"]["action"] == "message_request"
    assert (
        client.post(
            url + "/confirm", json={**args, "preview_hash": view["preview_hash"], "action": "direct_message"}
        ).status_code
        == 409
    )
    assert client.post(url + "/confirm", json={**args, "preview_hash": view["preview_hash"]}).status_code == 200
    heartbeat["accounts"]["instagram"] = "@another_shop"
    client.post("/api/mobile/device/heartbeat", headers=headers, json=heartbeat)
    assert client.get(url).json()["status"] == "cancelled"


def test_social_needs_action_and_reply_dedup_do_not_claim_sent(client, db):
    tid, device, headers, _ = social_task(client, db)
    job, _ = enqueue(client, tid, device)
    claim = client.post("/api/mobile/device/claim", headers=headers).json()["job"]
    assert claim["id"] == job["id"]
    base = f"/api/mobile/device/jobs/{job['id']}"
    attempt = {"lease": claim["lease"], "attempt": claim["attempt"]}
    r = client.post(
        base + "/result", headers=headers, json={**attempt, "status": "needs_action", "detail": "No message entry"}
    )
    assert r.status_code == 200 and r.json()["status"] == "needs_action"
    db.expire_all()
    assert db.get(ManualTask, tid).status == TaskStatus.pending
    assert (
        client.post(
            base + "/inbound",
            headers=headers,
            json={"body": "Thanks, can you send a quote?", "confirmed_incoming": True},
        ).json()["created"]
        is True
    )
    duplicate = client.post(
        base + "/inbound", headers=headers, json={"body": "Thanks, can you send a quote?", "confirmed_incoming": True}
    )
    assert duplicate.status_code == 200 and duplicate.json()["created"] is False
    assert db.query(Event).count() == 1
    db.expire_all()
    assert db.get(ManualTask, tid).status == TaskStatus.paused


def test_missing_platform_account_or_app_is_explicit(client, db):
    tid, device, headers, heartbeat = social_task(client, db)
    heartbeat["installed"] = ["whatsapp"]
    client.post("/api/mobile/device/heartbeat", headers=headers, json=heartbeat)
    r = client.post(
        f"/api/mobile/tasks/{tid}/preview", json={"device_id": device["device_id"], "preview_hash": "0" * 64}
    )
    assert r.status_code == 409 and "安装" in r.json()["detail"]


def test_request_submission_is_not_sent_and_activity_keeps_platform(client, db):
    tid, device, headers, _ = social_task(client, db)
    args = {"device_id": device["device_id"], "preview_hash": "0" * 64, "action": "message_request"}
    url = f"/api/mobile/tasks/{tid}"
    args["preview_hash"] = client.post(url + "/preview", json=args).json()["preview_hash"]
    job = client.post(url + "/confirm", json=args).json()
    claim = client.post("/api/mobile/device/claim", headers=headers).json()["job"]
    base = f"/api/mobile/device/jobs/{job['id']}"
    attempt = {"lease": claim["lease"], "attempt": claim["attempt"]}
    assert (
        client.post(base + "/result", headers=headers, json={**attempt, "status": "request_submitted"}).status_code
        == 409
    )
    assert client.post(base + "/start", headers=headers, json=attempt).status_code == 200
    assert (
        client.post(base + "/result", headers=headers, json={**attempt, "status": "request_submitted"}).status_code
        == 200
    )
    db.expire_all()
    task = db.get(ManualTask, tid)
    assert task.status == TaskStatus.pending and task.sent_at is None
    progress = client.get(f"/api/communication/leads/{task.lead_id}").json()
    assert progress["progress"]["status"] == "waiting_acceptance"
    assert client.post(base + "/result", headers=headers, json={**attempt, "status": "sent"}).status_code == 409


def test_mobile_composer_prepares_task_without_provider_or_send(client, db):
    from tests.test_communication import prepare
    from tests.test_sales import _ready

    lead, _, _ = _ready(client, db)
    _elig(client, lead, channel="instagram", contact_ref="https://instagram.com/test_shop")
    draft = prepare(client, lead, channel="instagram", execution_mode="mobile")["draft"]
    url = f"/api/communication/drafts/{draft['id']}"
    preview = client.post(url + "/preview").json()
    assert preview["issues"] == [], preview
    response = client.post(url + "/confirm", json={"preview_hash": preview["preview_hash"], "confirmed": True})
    assert response.status_code == 200, response.text
    assert response.json()["status"] == "mobile"
    db.expire_all()
    task = db.get(ManualTask, response.json()["task_id"])
    assert task.execution_mode == "mobile" and task.sent_at is None


def test_facebook_legacy_page_preview_and_phone_claim(client, db):
    from tests.test_communication import prepare

    tid, device, headers, heartbeat = social_task(client, db)
    lead = str(db.get(ManualTask, tid).lead_id)
    source = "https://www.facebook.com/pages/test-shop/123456789"
    recipient = _elig(client, lead, channel="facebook", contact_ref=source).json()
    draft = prepare(client, lead, channel="facebook", execution_mode="mobile", eligibility_id=recipient["id"])["draft"]
    heartbeat["installed"].append("facebook")
    assert client.post("/api/mobile/device/heartbeat", headers=headers, json=heartbeat).status_code == 200
    url = f"/api/communication/drafts/{draft['id']}"
    args = {"device_id": device["device_id"], "action": "direct_message"}
    response = client.post(url + "/preview", json=args)
    assert response.status_code == 200, response.text
    preview = response.json()
    target = "https://facebook.com/123456789"
    assert preview["issues"] == [] and preview["payload"]["to"] == source
    assert preview["payload"]["mobile_context"]["payload"]["target"] == target
    response = client.post(url + "/confirm", json={**args, "preview_hash": preview["preview_hash"], "confirmed": True})
    assert response.status_code == 200 and response.json()["status"] == "mobile_queued", response.text
    claimed = client.post("/api/mobile/device/claim", headers=headers).json()["job"]
    assert claimed["snapshot"]["target"] == target and claimed["snapshot"]["action"] == "direct_message"
    assert db.get(ManualTask, response.json()["task_id"]).sent_at is None


@pytest.mark.parametrize(
    "platform,contact,label",
    [
        ("facebook", "https://facebook.com/test_shop", "Facebook"),
        ("whatsapp", "+447700900123", "WhatsApp"),
    ],
)
def test_installed_platform_uses_current_app_account_without_manual_name(client, db, platform, contact, label):
    tid, device, headers, heartbeat = social_task(client, db)
    heartbeat["accounts"] = {}
    heartbeat["account"] = ""
    heartbeat["installed"] = [platform]
    assert client.post("/api/mobile/device/heartbeat", headers=headers, json=heartbeat).status_code == 200
    t = db.get(ManualTask, tid)
    from app.modules.sales.models import Channel, ChannelEligibility

    e = db.get(ChannelEligibility, t.eligibility_id)
    e.channel = Channel(platform)
    e.contact_ref = contact
    t.channel = Channel(platform)
    db.commit()
    url = f"/api/mobile/tasks/{tid}/preview"
    request = {"device_id": device["device_id"], "preview_hash": "0" * 64}
    if platform == "whatsapp":
        blocked = client.post(url, json=request)
        assert blocked.status_code == 409 and "尚未记录本渠道的联系依据" in blocked.json()["detail"]
        reviewed = client.post(f"/api/leads/{t.lead_id}/contacts/{e.id}/conditions", json=review(platform))
        assert reviewed.status_code == 200, reviewed.text
    p = client.post(url, json=request)
    assert p.status_code == 200, p.text
    assert p.json()["payload"]["sender_mode"] == "current_app"
    assert p.json()["payload"]["sender"] == f"{label} 当前登录账号"
    heartbeat["installed"] = []
    assert client.post("/api/mobile/device/heartbeat", headers=headers, json=heartbeat).status_code == 200
    missing = client.post(url, json=request)
    assert missing.status_code == 409
    assert f"手机尚未检测到 {label}" in missing.json()["detail"]
