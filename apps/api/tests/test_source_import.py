"""来源同步后列表立即可用，旧名单仅使用已有资料和本机缓存。"""

from datetime import UTC, datetime
from threading import Event
from types import SimpleNamespace

import pyarrow as pa
import pyarrow.parquet as pq
import pytest
from sqlalchemy import func, select

from app.core.models import AuditLog
from app.integrations import overture
from app.integrations.google_places import Place, PlacesError
from app.modules.leads import google_places, overture_cache, runs, source_import, source_sync, worker, workflows
from app.modules.leads.models import Batch, BatchLead, Lead
from app.modules.sales import contacts
from app.modules.sales.models import Channel, ChannelEligibility, Suppression, SuppressionScope
from tests.test_imports import login
from tests.test_lead_policy import setup_lead
from tests.test_sales_workspace import LIST, record, store


def forbidden(*args, **kwargs):
    pytest.fail("保存已有来源不应下载、扫描官网、调用 AI 或重新请求 Google")


def test_legacy_list_backfill_resume_and_readonly_projection(client, db, monkeypatch, tmp_path):
    login(client, db)
    monkeypatch.setattr(overture_cache, "get_settings", lambda: SimpleNamespace(data_dir=tmp_path))
    monkeypatch.setattr(overture, "ensure_places", forbidden)
    monkeypatch.setattr(contacts, "scan_website", forbidden)
    monkeypatch.setattr(contacts.contact_ranking, "rank", forbidden)
    monkeypatch.setattr(google_places, "_client", forbidden)
    batch = Batch(batch_key="fixture-935", country="GB", source_name="fsa")
    db.add(batch)
    # 840 家有明确联系值，38 家只有冲突号码，25 家仅有官网，32 家无来源。
    shops = []
    for i in range(935):
        phones = []
        if i < 800 or 840 <= i < 878:
            phones.append({"phone": f"+441632960{i:03d}", "place_id": f"g{i}"})
        if 840 <= i < 878:
            phones.append({"phone": f"+441314960{i:03d}", "place_id": f"other{i}"})
        raw: dict = {
            "source_sync": {"candidates": phones, "status": "completed", "fetched_at": "2026-12-30T10:00:00+00:00"}
        }
        if i < 221 or 800 <= i < 840:
            raw["overture"] = {"matched": True, "place_id": str(i), "socials": [f"https://instagram.com/cafe{i}"]}
        site = "https://demo.example" if i < 798 or 878 <= i < 903 else None
        shops.append(Lead(name=f"Cafe {i:03d}", source_key=f"local:{i}", source_name="fsa", website=site, raw=raw))
    db.add_all(shops)
    db.flush()
    db.add_all([BatchLead(batch_id=batch.id, lead_id=lead.id) for lead in shops])
    bbox = (-2.35, 57.1, -2.03, 57.27)
    path = overture.cache_path(bbox, tmp_path)
    path.parent.mkdir(parents=True)
    pq.write_table(
        pa.table({"id": [str(i) for i in range(221)], "emails": [[f"info{i}@demo.example"] for i in range(221)]}),
        path,
    )
    db.add(
        workflows.Workflow(
            batch_id=batch.id,
            kind="create",
            status="completed",
            started_by="tester",
            params={},
            steps=["pool", "overture", "google_sync"],
            results=[{}, {"bbox": bbox}, {"done": True}],
        )
    )
    db.commit()
    url = LIST + "&batch_key=fixture-935"
    assert client.get(url).json()["contact_stats"] == {"recorded": 0, "selectable": 0, "total": 935, "pending": 903}
    assert not db.scalar(select(ChannelEligibility))
    assert source_import.backfill_next(db)
    db.expire_all()
    assert source_import.backfill_next(db)
    assert not source_import.backfill_next(db)
    page = client.get(url).json()
    assert page["contact_stats"] == {"recorded": 840, "selectable": 840, "total": 935, "pending": 861}
    assert len(client.get(url + "&channel=email").json()["matching_ids"]) == 221
    assert len(client.get(url + "&channel=phone").json()["matching_ids"]) == 800
    assert len(client.get(url + "&channel=social").json()["matching_ids"]) == 261
    assert client.get(url + "&q=info53@demo.example").json()["matching_ids"] == [str(shops[53].id)]
    assert not db.scalar(select(runs.BatchJob))
    assert db.scalar(select(func.count()).select_from(ChannelEligibility)) == 1282
    assert not db.scalar(select(Lead.id).where(Lead.raw.has_key("contacts_scan")))
    logs = db.scalars(select(AuditLog).where(AuditLog.action == "backfill_source_contacts")).all()
    assert sum(log.after["leads"] for log in logs) == 935
    assert sum(log.after["restored_email_stores"] for log in logs) == 221
    assert sum(log.after["source_phones_held"] for log in logs) == 76
    assert all("@" not in str(log.after) for log in logs)
    for i, state in [(1, "found"), (845, "unsearched"), (889, "unsearched"), (910, "no_source")]:
        detail = client.get(f"/api/leads/{shops[i].id}").json()["list_summary"]
        assert detail["contact_state"] == state and detail["scan_kind"] == "source"
        assert detail["activity_times"]["contacts"] == "2026-12-30T10:00:00+00:00"
        if i == 845:
            assert set(detail["unconfirmed_phones"]) == {"+441632960845", "+441314960845"}
            assert not detail["contacts"] and detail["unconfirmed_sources"] == 2


def test_source_stage_scope_cached_and_new_phones(client, db, monkeypatch):
    batch, lead = setup_lead(client, db)
    lead.raw = {"overture": {"matched": True, "phones": ["0131 496 0456"], "emails": ["sales@demo.example"]}}
    other = store(db, "Not selected", overture={"matched": True, "emails": ["else@demo.example"]})
    db.add(BatchLead(batch_id=batch.id, lead_id=other.id))
    db.commit()
    monkeypatch.setattr(contacts, "scan_website", forbidden)
    monkeypatch.setattr(source_sync.places_credentials, "configured", lambda: True)
    calls = []

    class Fake:
        def search(self, query):
            calls.append(query)
            return [Place(id="one"), Place(id="two")]

        def enrichment_details(self, key):
            return Place(id=key, internationalPhoneNumber="+441314960456" if key == "one" else "+441314960457")

    monkeypatch.setattr(google_places, "_client", lambda *args, **kwargs: Fake())
    for created in (2, 0):
        task = workflows.start(db, batch, workflows.WorkflowIn(phase="sync", lead_ids=[lead.id]), "tester")
        for _ in range(2):
            workflows.advance(db, batch, task)
        assert task.status == "completed"
        assert task.results[-1]["source_contacts_created"] == created and task.results[-1]["source_phones_held"] == 1
    assert len(calls) == 1
    assert set(db.scalars(select(ChannelEligibility.contact_ref))) == {"+441314960456", "sales@demo.example"}
    assert not db.scalar(select(ChannelEligibility).where(ChannelEligibility.lead_id == other.id))
    info = client.get(f"/api/leads/{lead.id}").json()["list_summary"]
    assert info["unconfirmed_phones"] == ["+441314960457"]
    assert info["contact_state"] == "found" and info["needs_lookup"]
    assert not lead.raw.get("contacts_scan")
    record(db, lead, Channel.phone, "0131 496 0457")
    db.commit()
    assert client.get(f"/api/leads/{lead.id}").json()["list_summary"]["unconfirmed_sources"] == 0


@pytest.mark.parametrize("enabled", [True, False])
def test_overture_saved_when_google_unavailable(client, db, monkeypatch, enabled):
    batch, lead = setup_lead(client, db)
    lead.raw = {"overture": {"matched": True, "emails": ["orders@demo.example"]}}
    if enabled:
        lead.raw = {
            **lead.raw,
            "source_sync": {
                "status": "completed",
                "fetched_at": "2001-01-01T00:00:00+00:00",
                "fingerprint": google_places._fingerprint(lead),
                "candidates": [{"phone": "+441314960455"}],
            },
        }
    db.commit()
    monkeypatch.setattr(source_sync.places_credentials, "configured", lambda: enabled)

    class Capped:
        def search(self, query):
            raise PlacesError("quota", 429)

    monkeypatch.setattr(google_places, "_client", lambda *args, **kwargs: Capped())
    task = workflows.start(db, batch, workflows.WorkflowIn(phase="sync"), "tester")
    for _ in range(2):
        workflows.advance(db, batch, task)
    assert task.status == "completed" and task.results[-1]["source_contacts_created"] == 1
    assert list(db.scalars(select(ChannelEligibility.contact_ref))) == ["orders@demo.example"]
    assert not source_import.backfill_next(db)


def test_history_worker_protects_manual_and_stopped_contacts_and_prior_scan(client, db, monkeypatch):
    login(client, db)
    full = {"pages_ok": 1, "pages_failed": 2, "found": 0}
    lead = store(
        db,
        "Partial",
        contacts_scan=full,
        overture={"matched": True, "emails": ["sales@demo.example", "hi@demo.example"]},
    )
    manual = record(db, lead, Channel.email, "Sales@demo.example", contact_source="人工")
    other = store(db, "Held", source_sync={"candidates": [{"phone": "+441314960455"}, {"phone": "+441314960456"}]})
    db.commit()

    class Stop(Event):
        waits = 0

        def is_set(self):
            return self.waits >= 2

        def wait(self, timeout=None):
            self.waits += 1
            return self.is_set()

    worker.run(Stop())
    db.expire_all()
    assert not source_import.backfill_next(db)
    assert manual.contact_source == "人工" and lead.raw["contacts_scan"] == full
    assert client.get(f"/api/leads/{lead.id}").json()["list_summary"]["contact_state"] == "partial"
    assert set(db.scalars(select(ChannelEligibility.contact_ref))) == {"Sales@demo.example", "hi@demo.example"}
    db.add(
        Suppression(
            scope=SuppressionScope.contact,
            contact_ref="0131 496 0455",
            lead_id=lead.id,
            created_at=datetime.now(UTC),
            reason="reject",
        )
    )
    db.commit()
    assert client.get(f"/api/leads/{other.id}").json()["list_summary"]["unconfirmed_phones"] == ["+441314960456"]


def test_single_refresh_keeps_overture_if_google_fails(client, db, monkeypatch):
    _, lead = setup_lead(client, db)
    lead.lat, lead.lng = 57.1, -2.1
    db.commit()
    place = overture.Place(
        "local", lead.name, lead.lng, lead.lat, 1.0, [], [], [], None, None, emails=["team@demo.example"]
    )
    monkeypatch.setattr(overture, "ensure_places", lambda *a: "mock.parquet")
    monkeypatch.setattr(overture, "load_places", lambda path: [place])
    monkeypatch.setattr(source_sync.places_credentials, "configured", lambda: True)
    monkeypatch.setattr(contacts, "scan_website", forbidden)

    def no_quota(*args, **kwargs):
        raise PlacesError("quota", 429)

    monkeypatch.setattr(google_places, "_client", no_quota)
    response = client.post(f"/api/leads/{lead.id}/enrichment", json={"mode": "refresh", "items": ["website"]})
    assert response.status_code == 202
    assert worker.tick(db)
    db.expire_all()
    assert db.scalar(select(workflows.Workflow.status)) == "failed"
    assert db.scalar(select(ChannelEligibility.contact_ref)) == "team@demo.example"
    assert lead.website == "https://old.example.org"
    assert "contacts_scan" not in lead.raw
