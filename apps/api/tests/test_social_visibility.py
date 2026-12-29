"""社媒历史数据不能制造可联系目标，也不能在修正时丢失消息和拒收记录。"""

import uuid

import pytest
from sqlalchemy import select

from app.modules.leads import policy
from app.modules.leads.models import Lead
from app.modules.mobile.channels import destination
from app.modules.sales import admission, service, workbench
from app.modules.sales.contact_visibility import PROFILE_REQUIRED
from app.modules.sales.models import Channel, ChannelEligibility, Eligibility, ManualTask, Suppression, SuppressionScope
from tests.test_assets import setup_lead
from tests.test_communication import prepare
from tests.test_mobile_channels import social_task
from tests.test_sales import _elig, _ready

BASE = "https://www.facebook.com/"
FUNCTIONS = [
    "recover",
    "reg",
    "l.php",
    "lite",
    "about",
    "ad_campaign",
    "careers",
    "sideload",
    "settings",
    "allactivity",
]
PROFILE = BASE + "profile.php?id=61559899926443"
ALIAS = "https://m.facebook.com/61559899926443/?ref=share"
OTHER = BASE + "303588722844592"


@pytest.mark.parametrize("path", FUNCTIONS + ["recover?next=/shop", "LITE/", "profile.php", "shop/posts/1"])
def test_manual_and_phone_targets_require_profiles(path):
    for channel in ("facebook", "other_social"):
        assert not workbench.manual_target(channel, BASE + path)
        with pytest.raises(ValueError):
            destination(channel, BASE + path)
    assert workbench.manual_target("facebook", PROFILE) == PROFILE
    assert destination("facebook", PROFILE)[1].endswith("/profile.php?id=61559899926443")
    assert destination("facebook", BASE + "PROFILE.PHP?id=123&ref=test")[1].endswith("/profile.php?id=123")


def test_thistle_historical_contacts_are_filtered_without_deletion(client, db):
    lead = setup_lead(client, db)
    valid = {PROFILE, OTHER, "+441307463366"}
    for ref in [*sorted(valid), *(BASE + path for path in FUNCTIONS)]:
        db.add(
            ChannelEligibility(
                lead_id=lead,
                channel=Channel.phone if ref.startswith("+") else Channel.facebook,
                contact_ref=ref,
                contact_source="original",
            )
        )
    db.commit()
    for items in (
        client.get(f"/api/leads/{lead}/eligibility").json(),
        client.get(f"/api/communication/leads/{lead}").json()["contacts"],
        client.get(f"/api/communication/conversations/{lead}").json()["items"],
    ):
        assert len(items) == 3 and {r["contact_ref"] for r in items} == valid
    rows = db.scalars(select(ChannelEligibility).where(ChannelEligibility.lead_id == lead)).all()
    assert len(rows) == 13 and all(r.contact_source == "original" for r in rows)
    assert prepare(client, lead, channel="facebook")["draft"]["eligibility_id"] is None


def test_legacy_task_still_has_history_but_cannot_be_opened_or_reconfirmed(client, db):
    lead, _, content = _ready(client, db)
    ref = BASE + "settings"
    bad = {"channel": "facebook", "contact_ref": ref}
    assert client.post(f"/api/leads/{lead}/contacts", json={"items": [bad]}).status_code == 422
    assert _elig(client, lead, **bad).status_code == 400
    contact = _elig(client, lead, channel="facebook", contact_ref=PROFILE).json()
    task = client.post(f"/api/leads/{lead}/tasks", json={"eligibility_id": contact["id"], "content_id": content["id"]})
    assert task.status_code == 201, task.text
    row = db.get(ChannelEligibility, contact["id"])
    row.contact_ref = ref
    db.commit()
    task_id = task.json()["id"]
    result = client.post(f"/api/tasks/{task_id}/open")
    assert result.status_code == 409 and PROFILE_REQUIRED in result.text
    assert prepare(client, lead, channel="facebook", eligibility_id=contact["id"])["error"] == PROFILE_REQUIRED
    (thread,) = client.get(f"/api/communication/conversations/{lead}").json()["items"]
    assert thread["id"] == contact["id"] and thread["messages"][0]["task_id"] == task_id
    assert db.get(ManualTask, task_id).sent_at is None
    current = _elig(client, lead, channel="facebook", contact_ref=OTHER).json()
    next_step = prepare(client, lead, channel="facebook")
    assert next_step["existing_task"] is None and next_step["draft"]["eligibility_id"] == current["id"]


def test_social_alias_respects_legacy_denial_and_global_unsubscribe(client, db):
    lead, _, content = _ready(client, db)
    original = _elig(client, lead, channel="facebook", contact_ref=PROFILE).json()
    assert _elig(client, lead, channel="facebook", contact_ref=ALIAS).status_code == 400
    block = ChannelEligibility(
        lead_id=lead, channel=Channel.facebook, contact_ref=ALIAS, eligibility=Eligibility.blocked
    )
    db.add(block)
    db.add(
        Suppression(scope=SuppressionScope.contact, contact_ref=ALIAS, reason="unsubscribe", created_at=service.now())
    )
    db.commit()
    rows = client.get(f"/api/leads/{lead}/eligibility").json()
    assert [r["id"] for r in rows] == [str(block.id)]
    assert service.is_suppressed(db, uuid.uuid4(), PROFILE)
    assert service.is_suppressed(db, uuid.uuid4(), BASE + "people/Old-Name/61559899926443")
    assert not service.is_suppressed(db, uuid.UUID(lead), OTHER)
    response = client.post(
        f"/api/leads/{lead}/tasks", json={"eligibility_id": original["id"], "content_id": content["id"]}
    )
    assert response.status_code == 409 and "核验记录" in response.text


def test_old_phone_queue_cannot_claim_platform_page(client, db):
    tid, device, headers, heartbeat = social_task(client, db)
    lead = str(db.get(ManualTask, tid).lead_id)
    contact = _elig(client, lead, channel="facebook", contact_ref=PROFILE).json()
    draft = prepare(client, lead, channel="facebook", execution_mode="mobile", eligibility_id=contact["id"])["draft"]
    heartbeat["installed"].append("facebook")
    assert client.post("/api/mobile/device/heartbeat", headers=headers, json=heartbeat).status_code == 200
    url = f"/api/communication/drafts/{draft['id']}"
    args = {"device_id": device["device_id"], "action": "direct_message"}
    view = client.post(url + "/preview", json=args).json()
    response = client.post(url + "/confirm", json={**args, "preview_hash": view["preview_hash"], "confirmed": True})
    assert response.json()["status"] == "mobile_queued", response.text
    db.get(ChannelEligibility, contact["id"]).contact_ref = BASE + "lite"
    db.commit()
    assert client.post("/api/mobile/device/claim", headers=headers).json()["job"] is None
    assert db.get(ManualTask, response.json()["task_id"]).sent_at is None


def test_social_website_never_used_for_automatic_email_admission(monkeypatch):
    monkeypatch.setattr(admission.ai_runtime, "available", lambda: True)
    monkeypatch.setattr(admission.entity, "site_fetch", lambda: pytest.fail("不应启动官网读取"))
    review = admission.prepare(Lead(website=PROFILE), {"candidates": [{"kind": "email"}]}, policy.Policy())
    assert review["status"] == "insufficient" and not review["citations"]


def test_manual_lead_cannot_use_platform_links_or_content_pages(client, db):
    setup_lead(client, db)
    for kind, ref in [("facebook", BASE + "recover"), ("tiktok", "https://www.tiktok.com/@store/video/123")]:
        body = {
            "request_id": str(uuid.uuid4()),
            "name": "Example",
            "contacts": [{"channel": kind, "contact_ref": ref}],
        }
        assert client.post("/api/leads/manual", json=body).status_code == 422
