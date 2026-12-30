"""已保存来源与显式查找共用联系值。使用本地样例，不请求真实服务。"""

from copy import deepcopy

import pytest
from sqlalchemy import select

from app.modules.leads import google_places
from app.modules.leads.models import Lead, ScreeningClass
from app.modules.sales import contacts
from app.modules.sales.models import (
    Channel,
    ChannelEligibility,
    ContactUsable,
    Eligibility,
    Suppression,
    SuppressionScope,
)

FIRST = "+441314960456"
SECOND = "+441314960457"
PROFILE = "https://www.facebook.com/1234567"
ALIAS = "https://m.facebook.com/profile.php?id=1234567"
EMAIL = "hello@cafe.example"


def _store(db, **raw):
    lead = Lead(name="Cafe", source_key="fixture:cafe", source_name="fixture", raw=raw)
    db.add(lead)
    db.flush()
    return lead


def _stop(db, lead, value=None):
    db.add(
        Suppression(
            lead_id=lead.id,
            scope=SuppressionScope.contact if value else SuppressionScope.lead,
            contact_ref=value,
            reason="reject",
            created_at=contacts.service.now(),
        )
    )


def test_source_signature_compatible_and_only_valid_new_emails_change_it():
    raw: dict = {
        "overture": {"matched": True, "phones": ["0131 496 0456"], "socials": [ALIAS]},
        "source_sync": {"candidates": [{"phone": "+44 131 496 0456", "place_id": "g1"}]},
    }
    lead = Lead(raw=raw)
    original = contacts.source_signature(lead)
    assert original == "372d6e00a7110003881dfd5d8ac27d13fd9596d18d59613b697d65d4b1571c0d"
    lead.raw = {**raw, "overture": {**raw["overture"], "emails": [None, {}, "x@example.com", "abc", "x@a.png"]}}
    assert contacts.source_signature(lead) == original
    lead.raw = {**raw, "overture": {**raw["overture"], "emails": [EMAIL, EMAIL.upper()]}}
    changed = contacts.source_signature(lead)
    assert changed != original
    lead.raw = {**raw, "overture": {**raw["overture"], "emails": [EMAIL]}}
    assert contacts.source_signature(lead) == changed
    lead.raw = {"overture": {"matched": False, "emails": [EMAIL]}}
    assert contacts.source_signature(lead) is None and not contacts.source_candidates(lead)
    lead.raw = {"overture": {"matched": True, "emails": [EMAIL]}}
    assert contacts.source_signature(lead)
    assert [c["value"] for c in contacts.source_candidates(lead)] == [EMAIL]


def test_legacy_incomplete_identity_preserves_independent_overture_candidates():
    for incomplete in ({"manual_entry": None}, {"google_places_link": "legacy"}):
        lead = Lead(
            raw={
                **incomplete,
                "source_sync": {"fingerprint": "old", "candidates": [{"phone": FIRST}]},
                "overture": {"matched": True, "emails": [EMAIL]},
            }
        )
        assert contacts.source_signature(lead)
        assert [c["value"] for c in contacts.source_candidates(lead)] == [EMAIL]


def test_source_sync_without_fetch_and_later_website_lookup_reuses_records(db, monkeypatch):
    def unexpected(*args, **kwargs):
        pytest.fail("来源同步不得访问官网、调用 AI 或自行提交")

    monkeypatch.setattr(contacts, "scan_website", unexpected)
    monkeypatch.setattr(contacts.contact_ranking, "rank", unexpected)
    lead = _store(
        db,
        overture={
            "matched": True,
            "place_id": "ov1",
            "phones": ["0131 496 0456", "not a phone", "123"],
            "emails": [EMAIL.upper(), EMAIL, None, "bad", "error@sentry.io"],
            "socials": [ALIAS, "https://www.facebook.com/reg", None],
        },
        source_sync={"candidates": [None, {"place_id": "g1", "phone": FIRST, "website": PROFILE}]},
        contacts_scan={"at": "2026-12-28T00:00:00+00:00", "pages_failed": 1},
    )
    lead.website = "https://cafe.example"
    before = deepcopy(lead.raw)
    candidates = contacts.source_candidates(lead)
    assert [c["value"] for c in candidates] == [EMAIL, FIRST, PROFILE]
    with monkeypatch.context() as ctx:
        ctx.setattr(db, "commit", unexpected)
        assert contacts.materialize(db, lead) == {"found": 3, "created": 3, "skipped": 0, "unconfirmed_phones": []}
        assert contacts.materialize(db, lead)["created"] == 0
    assert lead.raw == before
    rows = {row.contact_ref: row for row in db.scalars(select(ChannelEligibility))}
    assert set(rows) == {EMAIL, FIRST, PROFILE}
    assert all(r.contact_source.startswith(contacts.SOURCE_PREFIX) for r in rows.values())
    assert all(
        r.eligibility == Eligibility.unknown and r.contact_usable == ContactUsable.unknown for r in rows.values()
    )
    assert all(r.reviewed_at is None and r.reviewed_by is None for r in rows.values())
    assert "ov1" in rows[FIRST].contact_source and "Google Places:g1" in rows[FIRST].contact_source
    scan = {
        "pages": [{"url": lead.website, "ok": True}],
        "contacts": [{"kind": "email", "value": EMAIL, "page_url": lead.website}],
    }
    found = contacts.find_contacts(db, lead, scan)["candidates"]
    assert [c["id"] for c in found] == [c["id"] for c in candidates]
    assert all(c["recorded"] for c in found)
    assert [s["type"] for s in found[0]["sources"]] == ["website", "overture"]
    assert lead.raw == before


def test_stale_google_identity_cannot_add_old_phone_or_profile(db):
    lead = _store(
        db,
        overture={"matched": True, "emails": [EMAIL]},
        source_sync={"fingerprint": "old", "candidates": [{"phone": FIRST, "website": PROFILE}]},
    )
    lead.website, lead.website_source = PROFILE, "Google Places 来源同步"
    assert [c["value"] for c in contacts.find_contacts(db, lead)["candidates"]] == [EMAIL]
    assert contacts.materialize(db, lead)["created"] == 1
    assert list(db.scalars(select(ChannelEligibility.contact_ref))) == [EMAIL]
    assert lead.raw
    lead.raw = {
        **lead.raw,
        "source_sync": {**lead.raw["source_sync"], "fingerprint": google_places._fingerprint(lead)},
    }
    assert contacts.materialize(db, lead)["created"] == 2
    assert set(db.scalars(select(ChannelEligibility.contact_ref))) == {EMAIL, FIRST, PROFILE}


def test_ambiguous_places_require_attribution_and_never_fake_a_scan(db):
    places = [{"place_id": "one", "phone": FIRST}, {"place_id": "two", "phone": SECOND}]
    lead = _store(db, source_sync={"candidates": places})
    assert contacts.materialize(db, lead)["unconfirmed_phones"] == [FIRST, SECOND]
    assert db.scalar(select(ChannelEligibility)) is None
    assert lead.raw and "contacts_scan" not in lead.raw
    lead.raw = {"source_sync": {"candidates": [{**places[0], "postcode_match": True}, places[1]]}}
    assert contacts.materialize(db, lead)["unconfirmed_phones"] == [SECOND]
    assert list(db.scalars(select(ChannelEligibility.contact_ref))) == [FIRST]
    lead.raw = {**lead.raw, "google_places_link": {"place_id": "two"}}
    assert contacts.materialize(db, lead)["unconfirmed_phones"] == []
    assert set(db.scalars(select(ChannelEligibility.contact_ref))) == {FIRST, SECOND}
    assert "contacts_scan" not in lead.raw


def test_google_pause_uses_only_matched_overture_including_profile_in_websites(db):
    google_profile = "https://www.instagram.com/othercafe"
    lead = _store(
        db,
        overture={"matched": True, "websites": [PROFILE], "phones": [FIRST], "emails": [EMAIL]},
        source_sync={"candidates": [{"phone": SECOND, "website": google_profile}]},
    )
    lead.website = google_profile
    candidates = contacts.source_candidates(lead, overture_only=True)
    assert {c["value"] for c in candidates} == {FIRST, EMAIL, PROFILE}
    assert {s["type"] for c in candidates for s in c["sources"]} == {"overture"}
    assert contacts.materialize(db, lead, overture_only=True)["created"] == 3
    assert set(db.scalars(select(ChannelEligibility.contact_ref))) == {FIRST, EMAIL, PROFILE}


def test_phone_suppression_covers_aliases_in_source_lookup_and_recording_but_not_numeric_profiles(db):
    local = "0131 496 0456"
    profile = "https://www.facebook.com/441314960457"
    lead = _store(db, overture={"matched": True, "phones": [FIRST]})
    _stop(db, lead, local)
    _stop(db, lead, profile)
    assert contacts.suppression_key(local) == contacts.suppression_key(FIRST)
    assert contacts.suppression_key(profile) != contacts.suppression_key(SECOND)
    assert not contacts.service.is_suppressed(db, lead.id, SECOND)
    assert contacts.service.is_suppressed(db, lead.id, FIRST)
    assert not contacts.materialize(db, lead)["created"]
    assert not contacts.collect(db, lead)["recorded"]
    assert not contacts.record_contacts(db, lead.id, [{"channel": "whatsapp", "contact_ref": FIRST}])["created"]
    assert db.scalar(select(ChannelEligibility)) is None
    _stop(db, lead, "+44 (0)131 496-0457")
    assert contacts.service.is_suppressed(db, lead.id, "01314960457")
    assert contacts.service.is_suppressed(db, lead.id, "0044 131 496 0457")


def test_existing_manual_and_suppressed_aliases_are_never_restored_or_counted_as_ambiguous(db):
    lead = _store(
        db,
        overture={"matched": True, "emails": [EMAIL, "reject@cafe.example"], "socials": [PROFILE]},
        source_sync={"candidates": [{"phone": FIRST}, {"phone": SECOND}]},
    )
    manual = ChannelEligibility(
        lead_id=lead.id,
        channel=Channel.email,
        contact_ref=EMAIL.upper(),
        eligibility=Eligibility.blocked,
        reviewed_by="op",
    )
    invalid = ChannelEligibility(
        lead_id=lead.id, channel=Channel.phone, contact_ref="0131 496 0456", contact_usable=ContactUsable.invalid
    )
    db.add_all([manual, invalid])
    for value in [" Reject@Cafe.Example ", ALIAS, SECOND]:
        _stop(db, lead, value)
    assert contacts.materialize(db, lead) == {"found": 5, "created": 0, "skipped": 5, "unconfirmed_phones": []}
    db.refresh(manual)
    db.refresh(invalid)
    assert (
        manual.eligibility == Eligibility.blocked and manual.reviewed_by == "op" and manual.contact_ref == EMAIL.upper()
    )
    assert invalid.contact_usable == ContactUsable.invalid and invalid.contact_ref == "0131 496 0456"
    assert set(db.scalars(select(ChannelEligibility.id))) == {manual.id, invalid.id}


@pytest.mark.parametrize("excluded", [True, False])
def test_excluded_or_stopped_lead_has_no_source_writes_or_pending_phones(db, excluded):
    lead = _store(
        db,
        overture={"matched": True, "emails": [EMAIL]},
        source_sync={"candidates": [{"phone": FIRST}, {"phone": SECOND}]},
    )
    if excluded:
        lead.screening_class = ScreeningClass.excluded_closed
    else:
        _stop(db, lead)
    result = contacts.materialize(db, lead)
    assert not result["created"] and not result["unconfirmed_phones"]
    assert db.scalar(select(ChannelEligibility)) is None
