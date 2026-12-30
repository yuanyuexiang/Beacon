"""门店销售视图，模拟来源和消息，不请求真实网站或发送消息。"""

import csv
import io
from datetime import UTC, datetime, timedelta

import pytest
from sqlalchemy import event, func, select

from app.core.db import get_engine
from app.modules.leads import runs, workflows
from app.modules.leads.models import Lead, ScreeningClass
from app.modules.sales import contact_ranking, contacts
from app.modules.sales.models import (
    Channel,
    ChannelEligibility,
    ContactUsable,
    Eligibility,
    Event,
    EventKind,
    Suppression,
    SuppressionScope,
)
from app.modules.sales.preparation import Preparation
from tests.test_assignment import assign, person
from tests.test_imports import CSV_A, CSV_B, create_batch, login, upload
from tests.test_users import session

LIST = "/api/leads?paged=true"
SELECTED = "/api/leads/selection"
EXPORT = "/api/leads/contacts.csv"


def store(db, name, website=None, **raw):
    lead = Lead(source_key=f"fixture:{name}", source_name="fixture", name=name, website=website, raw=raw)
    db.add(lead)
    db.flush()
    return lead


def record(db, lead, channel, value, **kwargs):
    row = ChannelEligibility(lead_id=lead.id, channel=channel, contact_ref=value, **kwargs)
    db.add(row)
    return row


def test_actual_values_and_filters_count_stores_not_addresses(client, db):
    login(client, db)
    cafe = store(db, "Cafe A", "https://a.example", contacts_scan={"pages_ok": 1, "pages_failed": 1})
    other = store(db, "Cafe B")
    record(db, cafe, Channel.email, "Office@cafe.example", contact_source="官网")
    record(db, cafe, Channel.email, "orders@cafe.example")
    record(db, cafe, Channel.phone, "+441632960001")
    record(db, cafe, Channel.facebook, "https://www.facebook.com/1234567")
    record(db, cafe, Channel.facebook, "https://m.facebook.com/profile.php?id=1234567")
    record(db, other, Channel.facebook, "https://www.facebook.com/reg")
    record(db, other, Channel.email, "   ")
    db.commit()
    page = client.get(LIST + "&limit=1&sort=name&descending=false").json()
    assert page["contact_stats"] == {"total": 2, "recorded": 1, "selectable": 1, "pending": 1}
    first = page["items"][0]
    assert first["contact_count"] == 4
    summary = first["list_summary"]
    assert summary["contact_state"] == "partial" and summary["needs_lookup"]
    assert {c["contact_ref"] for c in summary["contacts"] if c["channel"] == "email"} == {
        "Office@cafe.example",
        "orders@cafe.example",
    }
    assert summary == client.get(f"/api/leads/{cafe.id}").json()["list_summary"]
    assert {item["id"] for item in summary["contacts"]} == {
        row["id"] for row in client.get(f"/api/leads/{cafe.id}/eligibility").json()
    }
    for query in [
        "q=OFFICE@",
        "q=1632%20960",
        "contact_state=pending",
        "channel=social",
        "channel=email",
        "contact_state=recorded",
        "channel=phone",
        "contact_state=partial",
    ]:
        assert client.get(LIST + "&" + query).json()["matching_ids"] == [str(cafe.id)], query
    for query in ["channel=facebook&channel_missing=true", "missing=contacts", "missing=email"]:
        assert client.get(LIST + "&" + query).json()["matching_ids"] == [str(other.id)]
    assert not client.get(LIST + "&q=facebook.com/reg").json()["matching_ids"]
    assert db.scalar(select(func.count()).select_from(Preparation)) == 0


def test_blocked_addresses_still_visible_and_suppression_is_scope_aware(client, db):
    login(client, db)
    shop = store(db, "Shop")
    stop = store(db, "Stop", "https://test.example")
    record(db, shop, Channel.email, "team@shop.example")
    record(db, shop, Channel.facebook, "https://www.facebook.com/profile.php?id=1234567")
    record(db, shop, Channel.phone, "+441632960001", eligibility=Eligibility.blocked)
    record(db, shop, Channel.phone, "+441632960002", contact_usable=ContactUsable.invalid)
    record(db, shop, Channel.email, "incorrect")
    record(db, stop, Channel.email, "stop@shop.example")
    for ref in [" TEAM@SHOP.EXAMPLE ", "https://m.facebook.com/1234567", None]:
        db.add(
            Suppression(
                scope=SuppressionScope.contact if ref else SuppressionScope.lead,
                lead_id=stop.id,
                contact_ref=ref,
                reason="reject",
                created_at=datetime.now(UTC),
            )
        )
    db.commit()
    page = client.get(LIST).json()
    assert page["contact_stats"] == {"total": 2, "recorded": 2, "selectable": 0, "pending": 0}
    assert all(c["reason"] and not c["selectable"] for row in page["items"] for c in row["list_summary"]["contacts"])
    filtered = client.get(LIST + "&channel=email&contact_state=selectable").json()
    assert filtered["items"] == [] and filtered["contact_stats"]["total"] == 2
    assert client.get(LIST + "&contact_state=skipped").json()["matching_ids"] == [str(stop.id)]


def test_distinct_lookup_outcomes_and_email_only_timestamp(client, db):
    login(client, db)
    site = "https://shop.example"
    store(db, "Untouched", site)
    store(db, "Unavailable")
    store(db, "Historical", site, contacts_scan={"old": True})
    store(db, "No result", site, contacts_scan={"pages_ok": 2, "found": 0, "pages_failed": 0})
    store(db, "Error", site, contacts_scan={"pages_failed": 1})
    store(db, "Skipped", site).screening_class = ScreeningClass.excluded_chain
    now = datetime.now(UTC)
    filled = store(db, "Filled", site, contacts_scan={"at": (now - timedelta(days=1)).isoformat(), "pages_ok": 1})
    batch = create_batch(client)
    run = runs.BatchRun(batch_id=batch["id"], steps=["email_backfill"], started_at=now)
    db.add(run)
    db.flush()
    db.add(
        runs.BatchJob(
            run_id=run.id,
            lead_id=filled.id,
            step="contacts",
            status=runs.JobStatus.succeeded,
            finished_at=now,
            contact_result={"pages_ok": 3, "found": 1},
        )
    )
    db.commit()
    data = {r["name"]: r["list_summary"] for r in client.get(LIST).json()["items"]}
    assert {k: v["contact_state"] for k, v in data.items()} == {
        "Untouched": "unsearched",
        "Unavailable": "no_source",
        "Historical": "unknown",
        "No result": "empty",
        "Error": "failed",
        "Skipped": "skipped",
        "Filled": "found",
    }
    assert data["Filled"]["scan_kind"] == "email_backfill"
    assert datetime.fromisoformat(data["Filled"]["activity_times"]["contacts"]) == now
    assert not data["No result"]["needs_lookup"]


def test_same_store_two_lists_owner_selection_and_export(client, db):
    login(client, db)
    create_batch(client)
    create_batch(client, "b2")
    upload(client, "b1", CSV_A)
    upload(client, "b2", CSV_B)
    first, second, third = db.scalars(select(Lead).order_by(Lead.source_key)).all()
    assert client.get(LIST).json()["contact_stats"]["total"] == 3
    record(db, second, Channel.email, "first@demo.example", contact_source="=2+3")
    record(db, first, Channel.email, "private@elsewhere.example")
    record(db, third, Channel.email, "private@elsewhere.example")
    db.commit()
    alice = session(person(db, "alice", "member"))
    bob = session(person(db, "bob", "member"))
    viewer = session(person(db, "read", "viewer"))
    assert assign(client, str(second.id), "alice").status_code == 200
    body = {"lead_ids": [str(i.id) for i in [first, second, third, second]]}
    scoped = client.post(SELECTED + "?batch_key=b1&limit=1", json=body).json()
    assert set(scoped["all_ids"]) == {str(second.id), str(first.id)}
    assert len(scoped["items"]) == 1
    subset = {"lead_ids": [str(i.id) for i in (second, third, second)]}
    narrowed = client.post(SELECTED + "?batch_key=b1", json=subset).json()
    assert narrowed["matching_ids"] == narrowed["all_ids"] == [str(second.id)]
    assert narrowed["stats"]["total"] == narrowed["contact_stats"]["total"] == 1
    none = client.post(SELECTED + "?batch_key=b1", json={"lead_ids": [str(third.id)]}).json()
    assert none["matching_ids"] == none["all_ids"] == none["items"] == []
    assert none["stats"]["total"] == none["contact_stats"]["total"] == 0
    mine = alice.post(SELECTED + "?owner_view=mine", json=body).json()
    assert mine["matching_ids"] == mine["all_ids"] == [str(second.id)]
    assert mine["contact_stats"]["total"] == 1
    assert not alice.get(LIST + "&q=private").json()["matching_ids"]
    assert not bob.post(SELECTED, json=body).json()["matching_ids"]
    output = alice.post(EXPORT, json=body)
    assert output.status_code == 200 and "no-store" in output.headers["Cache-Control"]
    rows = list(csv.DictReader(io.StringIO(output.text)))
    assert len(rows) == 1 and rows[0]["联系方式"] == "first@demo.example" and rows[0]["来源"] == "'=2+3"
    assert "private" not in output.text
    assert viewer.post(EXPORT, json=body).status_code == 403
    assert assign(client, str(second.id), "bob", "alice").status_code == 200
    assert not alice.post(SELECTED, json=body).json()["all_ids"]
    assert "first@demo.example" not in alice.post(EXPORT, json=body).text
    for endpoint in (EXPORT, SELECTED):
        for invalid in [[], [str(first.id)] * 5001]:
            assert client.post(endpoint, json={"lead_ids": invalid}).status_code == 422


def test_reply_is_follow_up_notes_are_not_contacts(client, db):
    login(client, db)
    origin = datetime.now(UTC)
    for kind in (EventKind.reply, EventKind.note):
        lead = store(db, kind.value)
        db.add(
            Event(
                lead_id=lead.id,
                kind=kind,
                event_key=kind.value,
                recorded_at=origin,
                occurred_at=origin - timedelta(days=1),
            )
        )
    db.commit()
    (response,) = client.get(LIST + "&follow_up=needs_attention").json()["items"]
    assert response["name"] == "reply"
    assert datetime.fromisoformat(response["communication_progress"]["last_contact_at"]) == origin - timedelta(days=1)
    (draft,) = client.get(LIST + "&follow_up=uncontacted").json()["items"]
    assert draft["name"] == "note" and draft["communication_progress"]["last_contact_at"] is None


def test_batch_includes_google_phones_secondary_social_profiles_and_detects_changes(client, db, monkeypatch):
    monkeypatch.setattr(contacts, "scan_website", lambda *a: pytest.fail("no site should be opened"))
    login(client, db)
    create_batch(client)
    upload(client, "b1", CSV_A)
    a, b = db.scalars(select(Lead).order_by(Lead.name)).all()
    phone = "+441632960001"
    profile = "https://www.facebook.com/fictitiouscafe"
    a.raw = {"source_sync": {"candidates": [{"phone": phone}]}}
    b.raw = {"source_sync": {"candidates": [{}, {"website": profile}]}}
    db.commit()
    assert runs._needs_contact_scan(a) and runs._needs_contact_scan(b)
    response = client.post("/api/batches/b1/runs", json={"steps": ["contacts"]})
    assert response.status_code == 201
    assert response.json()["totals"]["succeeded"] == 2
    assert {item.contact_ref for item in db.scalars(select(ChannelEligibility))} == {phone, profile}
    db.expire_all()
    assert not runs._needs_contact_scan(a) and not runs._needs_contact_scan(b)
    a.raw = {"source_sync": {"candidates": [{"phone": "+441632960002"}]}, "contacts_scan": a.raw["contacts_scan"]}
    assert runs._needs_contact_scan(a)


def test_different_place_numbers_are_candidates_until_attribution_is_clear(client, db):
    login(client, db)
    candidates = [{"phone": "+441632960001", "place_id": "one"}, {"phone": "+441632960002", "place_id": "two"}]
    cafe = store(db, "Cafe", source_sync={"candidates": candidates})
    assert all(c["requires_source_review"] for c in contacts.find_contacts(db, cafe)["candidates"])
    first = contacts.collect(db, cafe)
    db.commit()
    assert first["recorded"] == 0 and len(first["unconfirmed_phones"]) == 2
    assert client.get(LIST).json()["items"][0]["list_summary"]["unconfirmed_sources"] == 2
    cafe.raw = {**cafe.raw, "google_places_link": {"place_id": "two"}}
    assert runs._needs_contact_scan(cafe)
    assert contacts.collect(db, cafe)["recorded"] == 1
    assert db.scalar(select(ChannelEligibility.contact_ref)) == "+441632960002"


def test_standalone_run_endpoints_cannot_expand_fixed_lookup_scope(client, db):
    login(client, db)
    batch = create_batch(client)
    upload(client, "b1", CSV_A)
    a, b = db.scalars(select(Lead).order_by(Lead.name)).all()
    b.raw = {"source_sync": {"candidates": [{"phone": "+441632960001"}]}}
    run = runs.BatchRun(batch_id=batch["id"], steps=["contacts"], started_at=datetime.now(UTC))
    db.add(run)
    db.flush()
    db.add(
        workflows.Workflow(
            batch_id=batch["id"],
            steps=["contacts"],
            status="completed",
            kind="enrich",
            params={"lead_ids": [str(a.id)]},
            contact_run_id=run.id,
            started_by="admin",
        )
    )
    db.commit()
    for action in ("resume", "continue"):
        response = client.post(f"/api/runs/{run.id}/{action}", json={})
        assert response.status_code == 409 and "固定门店范围" in response.json()["detail"]
    assert db.scalar(select(runs.BatchJob).where(runs.BatchJob.run_id == run.id)) is None


def test_incomplete_legacy_candidates_do_not_hide_manual_contacts(client, db):
    login(client, db)
    ref = "office@shop.example"
    key = contact_ranking.candidate_id("email", ref)
    assessment = {"method": "manual", "reason": "人工核对门店", "recommendation": "recommended"}
    cafe = store(
        db,
        "Legacy",
        source_sync={"candidates": [None, {"phone": "+441632960001"}]},
        overture={"matched": True, "phones": [None], "socials": [None, {}]},
        contact_review={"version": contact_ranking.VERSION, "candidates": [None, {}]},
        contact_confirmations={key: {"assessment": assessment}},
    )
    record(db, cafe, Channel.email, ref)
    record(db, cafe, Channel.other_social, "https://[")
    db.commit()
    assert [row["value"] for row in contacts.find_contacts(db, cafe)["candidates"]] == ["+441632960001"]
    summary = client.get(LIST).json()["items"][0]["list_summary"]
    a, b = summary["contacts"]
    assert a["note"] == "人工核对门店" and a["recommended"]
    assert b["reason"] and not b["selectable"]
    assert client.get(f"/api/leads/{cafe.id}").json()["list_summary"] == summary


def test_source_change_during_lookup_does_not_save_stale_phone(client, db, monkeypatch):
    login(client, db)
    cafe = store(db, "Revised", source_sync={"candidates": [{"phone": "+441632960001"}]})
    db.commit()
    original = contacts.find_contacts

    def changed(session, lead, scan):
        result = original(session, lead, scan)
        lead.raw = {"source_sync": {"candidates": [{"phone": "+441632960002"}]}}
        session.flush()
        return result

    monkeypatch.setattr(contacts, "find_contacts", changed)
    with pytest.raises(ValueError, match="已保留最新资料"):
        contacts.collect(db, cafe)
    assert db.scalar(select(ChannelEligibility)) is None
    assert "contacts_scan" not in cafe.raw


@pytest.mark.parametrize("size", [935, 5000])
def test_large_list_contact_queries_are_batched(client, db, size):
    login(client, db)
    leads = [Lead(source_key=f"fixture:{i}", source_name="fixture", name=f"Cafe {i}") for i in range(size)]
    db.add_all(leads)
    db.flush()
    for i, lead in enumerate(leads):
        record(db, lead, Channel.email, f"store{i}@demo.example")
    db.commit()
    statements = []

    def count(conn, cursor, statement, params, context, many):
        if statement.lstrip().startswith("SELECT"):
            statements.append(statement)

    engine = get_engine()
    event.listen(engine, "before_cursor_execute", count)
    try:
        page = client.get(LIST + "&limit=50&channel=email&contact_state=selectable&follow_up=uncontacted").json()
    finally:
        event.remove(engine, "before_cursor_execute", count)
    assert len(page["items"]) == 50 and page["contact_stats"]["selectable"] == size
    assert len(statements) < 30
