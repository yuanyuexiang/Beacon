"""联系方式采集只使用社媒主页地址，不将平台 HTML 当作餐厅资料。"""

from types import SimpleNamespace

import pytest
from sqlalchemy import select

from app.integrations import website_contacts as wc
from app.integrations import website_entity
from app.modules.leads import runs
from app.modules.leads.models import Lead
from app.modules.sales import contact_ranking, contacts
from app.modules.sales.models import Channel, ChannelEligibility, Eligibility

SITE = "https://thistle.example"
PROFILE = "https://www.facebook.com/profile.php?id=61559899926443"
ALIAS = "https://m.facebook.com/61559899926443/"
OTHER = "https://www.facebook.com/303588722844592"
UTILITY = "https://www.facebook.com/recover"


def html(url, text=""):
    return SimpleNamespace(status=200, kind="html", final_url=url, body=text.encode())


def test_social_urls_never_fetched_and_booking_links_still_work(monkeypatch):
    def unexpected(*args):
        pytest.fail(f"unexpected platform fetch {args}")

    monkeypatch.setattr(contacts, "site_fetch", unexpected)
    for url in [PROFILE, UTILITY, "https://www.instagram.com/thistle/"]:
        assert not wc.scan(url, unexpected)["pages"]
        assert not website_entity.scan(url, unexpected)["refs"]
        assert not contacts.scan_website(url)["contacts"]
    assert contacts.scan_websites([PROFILE, UTILITY]) == {}
    links = [("/lite", "Facebook Lite"), ("/booking", "Tables"), ("/contact", "Contact")]
    assert website_entity.legal_links(links, SITE, wc.PAGE_PRIORITY) == [SITE + "/contact", SITE + "/booking"]


def test_social_redirect_never_parses_html_and_does_not_prevent_fallback(monkeypatch):
    calls = []
    fallback = "https://other.example"

    def fetch(url):
        calls.append(url)
        if url == SITE:
            return html(PROFILE + "&tracking=private", '<a href="/lite">Facebook Lite</a> wrong@platform.example')
        assert url == fallback
        return html(url, "Contact us at info@thistle.example")

    lead = Lead(website=SITE, raw={"overture": {"matched": True, "websites": [fallback]}})
    monkeypatch.setattr(contacts, "site_fetch", lambda _: fetch)
    result, scans = contacts.scan_sources(lead)
    assert result and calls == [SITE, fallback]
    assert result["pages"][0]["social_profile"] == PROFILE
    assert [c["value"] for c in result["contacts"]] == ["info@thistle.example"]
    assert [d["url"] for d in result["identity_documents"]] == [fallback]
    assert "private" not in str(scans)
    lead.raw = {**(lead.raw or {}), "contact_source_scans": scans}
    assert contacts.scan_sources(lead) == (result, scans)
    assert calls == [SITE, fallback]
    blocked = wc.scan(SITE, lambda _: html(UTILITY, "wrong@platform.example"))
    assert not blocked["pages"][0]["ok"] and not blocked["contacts"] and not blocked["identity_documents"]


def test_legal_disclosure_uses_restaurant_pages_only():
    text = 'Company No. 12345678 <a href="/privacy">Privacy</a>'
    site = website_entity.scan(SITE, lambda url: html(url, text))
    assert [ref["value"] for ref in site["refs"]] == ["12345678"]
    assert len(site["pages"]) == 2
    redirected = website_entity.scan(SITE, lambda _: html(PROFILE, text))
    assert not redirected["refs"] and len(redirected["pages"]) == 1


def test_cache_and_partial_review_do_not_revive_platform_links():
    def candidate(value, url):
        return {
            "kind": "facebook",
            "channel": "facebook",
            "value": value,
            "page_url": url,
            "sources": [{"type": "website", "ref": url}],
            "evidence": [{"page_url": url, "text": "Contact"}],
            "assessment": contact_ranking.pending(),
        }

    stale = [candidate(UTILITY, SITE), candidate(OTHER, PROFILE)]
    old_scan = {
        "pages": [{"url": SITE, "ok": True}],
        "contacts": stale,
        "identity_documents": [{"id": "page1", "url": PROFILE, "text": "Facebook footer"}],
    }
    lead = Lead(
        website=SITE,
        raw={
            "contact_source_scans": {SITE: {"at": contacts.service.now().isoformat(), "scan": old_scan}},
            "contact_review": {"website": SITE, "candidates": stale + [candidate(PROFILE, SITE)]},
        },
    )
    assert contacts.cached_scan(lead, SITE) is None
    read, _ = contacts.scan_sources(lead, old_scan)
    assert read and read["contacts"] == [] and read["identity_documents"] == []
    current: dict = {"website": {"pages": [{"ok": False}]}, "candidates": []}
    contacts.preserve_partial_review(lead, current, {})
    assert [c["value"] for c in current["candidates"]] == [PROFILE]
    assert current["candidates"][0]["evidence"][0]["page_url"] == SITE


def test_db_social_only_lead_retains_distinct_profiles_and_phone_without_rescanning(db, monkeypatch):
    def unexpected(url):
        pytest.fail(f"unexpected platform scan {url}")

    monkeypatch.setattr(contacts, "scan_website", unexpected)
    monkeypatch.setattr(runs.ai_runtime, "available", lambda: False)
    lead = Lead(
        name="The Thistle Bar",
        website=PROFILE,
        source_name="manual",
        source_key="manual:thistle",
        raw={
            "source_sync": {"candidates": [{"website": PROFILE, "phone": "+441307463366"}]},
            "overture": {"matched": True, "socials": [ALIAS, OTHER, UTILITY]},
            "contact_source_scans": {
                PROFILE: {"at": contacts.service.now().isoformat(), "scan": {"pages": [{"ok": True}]}}
            },
        },
    )
    db.add(lead)
    db.flush()
    result = contacts.collect(db, lead)
    assert (result["found"], result["recorded"], result["pages_ok"], result["pages_failed"]) == (3, 3, 0, 0)
    assert not runs._needs_contact_scan(lead)
    assert lead.raw and not lead.raw["contact_source_scans"]
    rows = db.scalars(select(ChannelEligibility).where(ChannelEligibility.lead_id == lead.id)).all()
    assert {r.contact_ref for r in rows} == {PROFILE, OTHER, "+441307463366"}
    assert all(r.eligibility == Eligibility.unknown for r in rows)
    first = next(c for c in lead.raw["contact_review"]["candidates"] if c["value"] == PROFILE)
    assert {s["type"] for s in first["sources"]} == {"website", "overture"}
    lead.raw = {**lead.raw, "overture": {"matched": True, "websites": [SITE]}}
    assert runs._needs_contact_scan(lead)


def test_db_alias_keeps_existing_decision_and_combines_evidence_across_pages(db, monkeypatch):
    def fetch(url):
        if url == SITE:
            return html(url, f'<a href="{ALIAS}">Facebook</a> <a href="/contact">Contact</a>')
        assert url == SITE + "/contact"
        return html(url, f'<a href="{PROFILE}">Find us</a>')

    monkeypatch.setattr(contacts, "site_fetch", lambda _: fetch)
    lead = Lead(
        name="Thistle",
        website=PROFILE,
        source_name="manual",
        source_key="manual:aliases",
        raw={"overture": {"matched": True, "websites": [SITE]}},
    )
    db.add(lead)
    db.flush()
    row = ChannelEligibility(
        lead_id=lead.id,
        channel=Channel.facebook,
        contact_ref=ALIAS,
        eligibility=Eligibility.blocked,
        reviewed_by="manual",
    )
    db.add(row)
    db.flush()
    result = contacts.find_contacts(db, lead, {"url": PROFILE, "pages": [], "contacts": []})
    assert list(result["source_scans"]) == [SITE]
    (candidate,) = result["candidates"]
    assert candidate["recorded"] and candidate["eligibility"] == "blocked" and candidate["value"] == ALIAS
    assert {e["raw_value"] for e in candidate["evidence"]} == {ALIAS, PROFILE}
    assert {s["ref"] for s in candidate["sources"]} == {PROFILE, SITE, SITE + "/contact"}
    items = [{"channel": "facebook", "contact_ref": ref} for ref in (PROFILE, UTILITY, OTHER, OTHER + "/")]
    assert contacts.record_contacts(db, lead.id, items) == {"created": 1, "skipped": 3}
    db.refresh(row)
    assert row.contact_ref == ALIAS and row.eligibility == Eligibility.blocked and row.reviewed_by == "manual"
