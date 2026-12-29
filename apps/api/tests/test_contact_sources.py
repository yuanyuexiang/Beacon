from app.modules.sales import contacts
from tests.test_contacts import _lead_id


def scan(url, *, ok=True, values=None):
    return {
        "url": url,
        "pages": [{"url": url, "ok": ok}],
        "contacts": values or [],
        "identity_documents": [{"id": "page0", "url": url, "text": "Contact us"}],
    }


def test_failed_primary_falls_back_and_reuses_success_without_losing_sources(client, db, monkeypatch):
    from app.modules.leads.models import Lead

    identity = _lead_id(
        client,
        db,
        website="https://current.example",
        overture={
            "matched": True,
            "websites": ["https://fallback.example", "https://fallback.example/"],
            "phones": ["0131 496 0456"],
            "socials": ["https://www.facebook.com/cafe"],
        },
    )
    lead = db.get(Lead, identity)
    lead.raw = {
        **lead.raw,
        "source_sync": {"candidates": [{"place_id": "g1", "website": lead.website, "phone": "+44 131 496 0456"}]},
    }
    calls = []

    def read(url):
        calls.append(url)
        if url == lead.website:
            raise ValueError("network unavailable")
        return scan(url, values=[{"kind": "email", "value": "hello@fallback.example", "page_url": url}])

    monkeypatch.setattr(contacts, "scan_website", read)
    first = contacts.find_contacts(db, lead)
    assert calls == [lead.website, "https://fallback.example"]
    phone = next(c for c in first["candidates"] if c["kind"] == "phone")
    assert {s["type"] for s in phone["sources"]} == {"overture", "google_places"}
    assert any(c["kind"] == "email" for c in first["candidates"])
    assert len({d["id"] for d in first["website"]["identity_documents"]}) == 1
    lead.raw = {**lead.raw, "contact_source_scans": first["source_scans"]}
    calls.clear()
    second = contacts.find_contacts(db, lead)
    assert calls == [lead.website]  # retry failed source, reuse complete fallback
    assert second["candidates"] == first["candidates"]
    assert (
        second["source_scans"]["https://fallback.example"]["at"]
        == first["source_scans"]["https://fallback.example"]["at"]
    )
    assert lead.website == "https://current.example"
    monkeypatch.setattr(
        contacts,
        "scan_website",
        lambda url: scan(url, values=[{"kind": "phone", "value": "+441314960456", "page_url": url}]),
    )
    recovered = contacts.find_contacts(db, lead)
    assert any(c["kind"] == "email" for c in recovered["candidates"])  # cached fallback survives primary recovery
    assert len(recovered["website"]["identity_documents"]) == 2


def test_complete_primary_with_email_does_not_scan_alternatives(client, db, monkeypatch):
    from app.modules.leads.models import Lead

    identity = _lead_id(
        client, db, website="https://manual.example", overture={"matched": True, "websites": ["https://old.example"]}
    )
    lead = db.get(Lead, identity)
    calls = []

    def read(url):
        calls.append(url)
        return scan(url, values=[{"kind": "email", "value": "hello@manual.example", "page_url": url}])

    monkeypatch.setattr(contacts, "scan_website", read)
    contacts.find_contacts(db, lead)
    assert calls == [lead.website]


def test_phone_only_continues_to_email_but_does_not_import_unrelated_contacts(client, db, monkeypatch):
    from app.modules.leads.models import Lead

    second = "https://second.example"
    lead = db.get(Lead, _lead_id(client, db, overture={"matched": True, "websites": [second, "https://third.example"]}))
    calls = []

    def read(url):
        calls.append(url)
        values = [{"kind": "phone", "value": "+441314960456", "page_url": url}]
        if url == second:
            values = [
                {"kind": "phone", "value": "+441314960987", "page_url": url},
                {"kind": "email", "value": "hello@second.example", "page_url": url},
            ]
        return scan(url, values=values)

    monkeypatch.setattr(contacts, "scan_website", read)
    first = contacts.find_contacts(db, lead)
    assert calls == [lead.website, second]
    assert {c["value"] for c in first["candidates"]} == {"hello@second.example", "+441314960456"}
    assert next(c for c in first["candidates"] if c["channel"] == "email")["sources"][0]["ref"] == second
    lead.raw = {**(lead.raw or {}), "contact_source_scans": first["source_scans"]}
    assert contacts.find_contacts(db, lead)["candidates"] == first["candidates"]
    assert calls == [lead.website, second]


def test_known_email_keeps_manual_spelling_and_suppression(client, db, monkeypatch):
    from app.modules.leads.models import Lead
    from app.modules.sales.models import Channel, ChannelEligibility, Suppression, SuppressionScope

    lead = db.get(Lead, _lead_id(client, db))
    row = ChannelEligibility(lead_id=lead.id, channel=Channel.email, contact_ref="Info@Manual.example")
    db.add(row)
    db.add(
        Suppression(
            scope=SuppressionScope.contact,
            contact_ref="info@manual.example",
            reason="reject",
            created_at=contacts.service.now(),
        )
    )
    db.commit()
    monkeypatch.setattr(
        contacts,
        "scan_website",
        lambda url: scan(url, values=[{"kind": "email", "value": "info@manual.example", "page_url": url}]),
    )
    (candidate,) = contacts.find_contacts(db, lead)["candidates"]
    assert candidate["recorded"] and candidate["suppressed"] and candidate["value"] == row.contact_ref
    (saved,) = client.get(f"/api/leads/{lead.id}/eligibility").json()
    assert saved["suppressed"] is True
    assert (
        contacts.record_contacts(db, lead.id, [{"channel": "email", "contact_ref": "info@manual.example"}])["created"]
        == 0
    )


def test_source_contacts_survive_all_website_failures(client, db, monkeypatch):
    from app.modules.leads.models import Lead

    identity = _lead_id(
        client, db, website="https://offline.example", overture={"matched": True, "phones": ["0131 496 0456"]}
    )
    lead = db.get(Lead, identity)
    monkeypatch.setattr(contacts, "scan_website", lambda _: scan(lead.website, ok=False))
    result = contacts.find_contacts(db, lead)
    assert result["candidates"][0]["value"] == "+441314960456"
    assert result["website"]["pages"][0]["ok"] is False


def test_social_website_itself_is_a_contact_even_when_page_has_no_links(client, db, monkeypatch):
    from app.modules.leads.models import Lead

    url = "https://www.instagram.com/lilybank.bakehouse"
    identity = _lead_id(client, db, website=url)
    lead = db.get(Lead, identity)
    monkeypatch.setattr(contacts, "scan_website", lambda address: scan(address))
    result = contacts.collect(db, lead)
    db.commit()
    assert result["found"] == 1
    rows = client.get(f"/api/leads/{identity}/eligibility").json()
    assert len(rows) == 1
    assert rows[0]["channel"] == "instagram"
    assert "lilybank.bakehouse" in rows[0]["contact_ref"]


def test_read_completed_without_contacts_still_needs_enrichment(client, db):
    from app.modules.leads import enrichment
    from app.modules.leads.models import Lead
    from app.modules.sales import service

    identity = _lead_id(client, db)
    lead = db.get(Lead, identity)
    lead.raw = {
        **lead.raw,
        "contacts_scan": {
            "at": service.now().isoformat(),
            "found": 0,
            "website": lead.website,
            "pages_ok": 1,
            "pages_failed": 0,
            "ai_status": "completed",
            "ranking_version": contacts.contact_ranking.VERSION,
        },
    }
    item = next(i for i in enrichment.items(db, lead) if i["key"] == "contacts")
    assert item["needed"] is True


def test_email_suppressed_after_lookup_is_not_recorded(client, db):
    from app.modules.sales.models import Suppression, SuppressionScope

    lead_id = _lead_id(client, db)
    db.add(
        Suppression(
            scope=SuppressionScope.contact,
            contact_ref="Stop@Cafe.Example",
            created_at=contacts.service.now(),
            reason="reject",
        )
    )
    db.commit()
    result = contacts.record_contacts(db, lead_id, [{"channel": "email", "contact_ref": "stop@cafe.example"}])
    assert result == {"created": 0, "skipped": 1}
