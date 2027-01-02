"""触达筛选应与已有联系方式独立，并与分页、统计和门店权限使用同一范围。"""

from datetime import UTC, datetime, timedelta

from app.modules.leads.models import BatchLead
from app.modules.sales.models import Channel, Event, EventKind
from tests.test_assignment import assign, person
from tests.test_imports import create_batch, login
from tests.test_sales_workspace import LIST, SELECTED, record, store
from tests.test_touch_progress import task
from tests.test_users import session


def names(client, query):
    response = client.get(LIST + "&" + query)
    assert response.status_code == 200, response.text
    return [item["name"] for item in response.json()["items"]]


def test_touch_channels_are_history_not_available_contacts(client, db):
    login(client, db)
    now = datetime.now(UTC)
    both = store(db, "Both")
    task(db, both, Channel.email, now - timedelta(days=5), "submitted")
    task(db, both, Channel.whatsapp, now - timedelta(days=2))
    email = store(db, "Email")
    task(db, email, Channel.email, now - timedelta(days=4))
    task(db, email, Channel.email, now - timedelta(days=3), mode="gmail")
    record(db, email, Channel.whatsapp, "+447700900123")
    record(db, store(db, "New"), Channel.email, "new@example.org")
    pending = store(db, "Unknown")
    task(db, pending, Channel.email, now - timedelta(days=3), "unknown")
    task(db, pending, Channel.email, now - timedelta(hours=1), "failed")
    task(db, store(db, "Failed"), Channel.email, now, "failed")
    db.commit()
    assert set(names(client, "touch_channel=email")) == {"Both", "Email"}
    assert set(names(client, "touch_state=contacted")) == {"Both", "Email"}
    assert names(client, "touch_state=multiple") == ["Both"]
    assert set(names(client, "touch_state=untouched")) == {"New", "Failed"}
    assert set(names(client, "untouched_channel=email")) == {"New", "Failed"}
    assert names(client, "channel=whatsapp&touch_channel=email&untouched_channel=whatsapp") == ["Email"]
    assert names(client, "touch_channel=email&untouched_channel=email") == []
    assert names(client, "touch_channel=whatsapp&follow_up=send_failed") == []
    assert client.get(LIST + "&touch_channel=thunderbird").status_code == 422
    assert client.get(LIST + "&untouched_channel=social").status_code == 422
    assert client.get(LIST + "&touch_state=unsupported").status_code == 422


def test_touch_states_do_not_confuse_no_reply_with_no_history_or_reminder(client, db):
    login(client, db)
    now = datetime.now(UTC)
    old = now - timedelta(days=4)
    task(db, store(db, "A recent"), Channel.email, now - timedelta(minutes=1))
    task(db, store(db, "Later"), Channel.email, old, follow_up_at=now + timedelta(days=1))
    task(db, store(db, "Z due"), Channel.email, old, follow_up_at=now - timedelta(hours=1))
    reply = store(db, "Reply")
    again = store(db, "Again")
    task(db, again, Channel.phone, old - timedelta(hours=2))
    for lead in [reply, again]:
        db.add(
            Event(
                lead_id=lead.id,
                channel=Channel.phone,
                kind=EventKind.reply,
                event_key=lead.name,
                occurred_at=old,
                recorded_at=now,
            )
        )
    task(db, again, Channel.email, now - timedelta(hours=1))
    db.commit()
    assert names(client, "touch_state=untouched") == []
    assert set(names(client, "touch_state=replied")) == {"Again", "Reply"}
    assert names(client, "touch_state=replied&touch_channel=email") == ["Again"]
    assert set(names(client, "touch_state=unanswered")) == {"A recent", "Again", "Z due", "Later"}
    assert set(names(client, "touch_state=overdue")) == {"Z due", "Later"}
    assert names(client, "touch_state=overdue&follow_up=waiting_reply") == ["Later"]
    assert names(client, "follow_up=follow_due") == ["Z due"]
    assert "Z due" in names(client, "follow_up=needs_attention")
    assert names(client, "sort=follow_up&descending=false&touch_state=unanswered")[0] == "Z due"


def test_filtered_scope_before_pagination_and_after_transfer(client, db):
    login(client, db)
    alice = session(person(db, "alice", "member"))
    bob = session(person(db, "bob", "member"))
    batch = create_batch(client)
    leads = [store(db, name) for name in ("A", "B", "C", "D", "E")]
    for lead in leads:
        lead.assigned_to = "alice" if lead.name != "D" else "bob"
        if lead.name != "E":
            db.add(BatchLead(batch_id=batch["id"], lead_id=lead.id))
        if lead.name != "A":
            task(db, lead, Channel.email, datetime.now(UTC))
    db.commit()
    ids = [str(lead.id) for lead in leads]
    params = {"batch_key": "b1", "touch_channel": "email", "limit": 1, "sort": "name", "descending": False}
    paged = {**params, "paged": True}
    result = alice.get("/api/leads", params=paged).json()
    assert result["touch_filters_supported"]
    assert set(result["all_ids"]) == set(ids[:3])
    assert result["matching_ids"] == ids[1:3]
    assert result["contact_stats"]["total"] == result["contact_stats"]["recorded"] == 2
    assert [row["id"] for row in result["items"]] == ids[1:2]
    assert alice.get("/api/leads", params={**paged, "offset": 1}).json()["items"][0]["id"] == ids[2]
    assert [row["id"] for row in alice.get("/api/leads", params=params).json()] == ids[1:2]
    assert alice.get("/api/leads", params={**params, "offset": 2}).json() == []
    selected = {"lead_ids": [ids[0], ids[1], ids[1], ids[3], ids[4]]}
    subset = alice.post(SELECTED, params=params, json=selected).json()
    assert subset["touch_filters_supported"] and subset["matching_ids"] == ids[1:2]
    assert subset["contact_stats"]["total"] == 1
    assert assign(client, ids[1], "bob", "alice").json()["items"][0]["changed"]
    after = alice.post(SELECTED, params=params, json=selected).json()
    assert after["all_ids"] == ids[:1] and after["matching_ids"] == after["items"] == []
    assert after["contact_stats"]["total"] == 0
    assert bob.get("/api/leads", params=paged).json()["matching_ids"] == [ids[1], ids[3]]
    assert client.get("/api/leads", params=paged).json()["matching_ids"] == ids[1:4]
