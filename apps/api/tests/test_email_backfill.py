"""只读模拟官网，验证名单补查邮箱的范围、幂等、拒收及可恢复执行。"""

from collections import Counter
from copy import deepcopy
from datetime import UTC, datetime

import pytest
from sqlalchemy import select

from app.modules.leads.models import Lead, ScreeningClass
from app.modules.leads.worker import tick
from app.modules.sales import admission, contact_ranking, contacts
from app.modules.sales.models import (
    Channel,
    ChannelEligibility,
    ContactUsable,
    Eligibility,
    ManualTask,
    Suppression,
    SuppressionScope,
)
from tests.test_imports import CSV_A, CSV_B, create_batch, login, upload

URL = "/api/batches/b1/workflow"
BODY = {"kind": "enrich", "phase": "email_backfill"}


@pytest.fixture
def stores(client, db, monkeypatch):
    login(client, db)
    create_batch(client)
    assert upload(client, "b1", CSV_A).json()["created_count"] == 2
    leads = db.scalars(select(Lead).order_by(Lead.name)).all()
    for index, lead in enumerate(leads):
        lead.website = f"https://cafe{index}.example"
    db.commit()

    def unexpected(*args, **kwargs):
        pytest.fail("邮箱补查不能运行整店推荐、自动准入或未模拟的官网访问")

    monkeypatch.setattr(contact_ranking, "rank", unexpected)
    monkeypatch.setattr(admission, "prepare", unexpected)
    monkeypatch.setattr(admission, "apply", unexpected)
    monkeypatch.setattr(contacts, "scan_website", unexpected)
    return leads


def start(client, *leads):
    selection = {"lead_ids": [str(lead.id) for lead in leads]} if leads else {}
    response = client.post(URL, json={**BODY, **selection})
    assert response.status_code == 201, response.text
    task = response.json()
    assert task["steps"] == ["email_backfill"]
    return f"{URL}/{task['id']}"


def advance(client, url, expected="completed"):
    response = client.post(url + "/advance")
    assert response.status_code == 200, response.text
    task = response.json()
    assert task["status"] == expected, task
    return task["results"][0]


def scan(url, *emails, partial=False):
    pages = [{"url": url, "ok": True}]
    if partial:
        pages.append({"url": url + "/contact", "ok": False, "error": "模拟读取失败"})
    return {
        "url": url,
        "pages": pages,
        "contacts": [
            {
                "kind": "email",
                "value": address,
                "page_url": url,
                "evidence": [{"page_url": url, "text": f"Contact {address}"}],
            }
            for address in emails
        ]
        + [{"kind": "phone", "value": "+447700900999", "page_url": url, "evidence": []}],
        "identity_documents": [],
    }


def emails(db):
    return list(db.scalars(select(ChannelEligibility).where(ChannelEligibility.channel == Channel.email)))


def test_backfill_reads_old_successes_and_saves_only_new_permitted_addresses(client, db, stores, monkeypatch):
    cafe, other = stores
    old = {
        "website": cafe.website,
        "ranking_version": contact_ranking.VERSION,
        "pages_ok": 1,
        "pages_failed": 0,
        "with_email": False,
        "ai_status": "completed",
    }
    cafe.raw = {**(cafe.raw or {}), "contacts_scan": old, "contact_review": {"candidates": [], "website": cafe.website}}
    previous = deepcopy(cafe.raw)
    phone = ChannelEligibility(
        lead_id=cafe.id,
        channel=Channel.phone,
        contact_ref="+447700900123",
        eligibility=Eligibility.allowed,
        reviewed_by="tester",
        rule_version="manual",
        evidence="人工核对",
        conditions={"decision": "allowed"},
    )
    db.add_all(
        [
            phone,
            Suppression(
                scope=SuppressionScope.contact,
                contact_ref="NoThanks@Cafe.Example",
                reason="reject",
                created_at=datetime.now(UTC),
            ),
            ChannelEligibility(
                lead_id=other.id,
                channel=Channel.email,
                contact_ref="existing@other.example",
                eligibility=Eligibility.blocked,
            ),
        ]
    )
    db.commit()
    calls = []

    def website(url):
        calls.append(url)
        return scan(url, "info@cafe.example", "info@cafe.example", "nothanks@cafe.example", "team@cafe.example")

    monkeypatch.setattr(contacts, "scan_website", website)
    result = advance(client, start(client))
    assert calls == [cafe.website]
    assert result["scope_count"] == 2
    totals = result["totals"]
    assert (totals["total"], totals["stores_added"], totals["emails_added"], totals["skipped"]) == (1, 1, 2, 0)
    db.expire_all()
    new = [e for e in emails(db) if e.lead_id == cafe.id]
    assert sorted(e.contact_ref for e in new) == ["info@cafe.example", "team@cafe.example"]
    for row in new:
        assert row.contact_usable == ContactUsable.unknown and row.eligibility == Eligibility.unknown
        assert not row.conditions and not row.rule_version and not row.reviewed_by
        assert row.contact_source and cafe.website in row.contact_source
    assert db.scalars(select(ChannelEligibility).where(ChannelEligibility.channel != Channel.email)).all() == [phone]
    assert (phone.eligibility, phone.reviewed_by, phone.evidence) == (Eligibility.allowed, "tester", "人工核对")
    assert phone.conditions == {"decision": "allowed"}
    assert cafe.raw["contact_review"] == previous["contact_review"]
    assert cafe.raw["contacts_scan"] == previous["contacts_scan"]
    assert not db.scalar(select(ManualTask.id))

    run_url = f"/api/runs/{result['run_id']}"
    (job,) = client.get(run_url).json()["jobs"]
    assert (job["step"], job["lead_id"]) == ("contacts", str(cafe.id))
    assert job["contact_result"]
    cafe.raw = {**cafe.raw, "contacts_scan": {"found": 99}}
    db.commit()
    assert client.get(run_url).json()["jobs"][0]["contact_result"] == job["contact_result"]
    history = client.get("/api/batches/b1/enrichment-history").json()[0]
    assert history["phase"] == "email_backfill" and history["results"][0] == result
    assert advance(client, start(client))["totals"]["total"] == 0
    assert calls == [cafe.website] and len(emails(db)) == 3


def test_selected_scope_deduplicates_and_supports_source_websites(client, db, stores, monkeypatch):
    selected, untouched = stores
    source = "https://independent.example"
    selected.website = "https://www.facebook.com/mockcafe"
    selected.raw = {**(selected.raw or {}), "source_sync": {"candidates": [{"website": source}]}}
    db.commit()
    calls = []

    def website(url):
        calls.append(url)
        return scan(url, "contact@independent.example")

    monkeypatch.setattr(contacts, "scan_website", website)
    url = start(client, selected, selected)
    assert client.post(url + "/resume").status_code == 200
    assert tick(db) and not tick(db)
    task = client.get(URL).json()
    assert task["status"] == "completed", task
    result = task["results"][0]
    assert result["scope_count"] == result["totals"]["total"] == 1
    assert calls == [source]
    assert [row.lead_id for row in emails(db)] == [selected.id]
    assert not db.scalar(select(ChannelEligibility.id).where(ChannelEligibility.lead_id == untouched.id))


def test_skip_excluded_suppressed_and_social_only_without_fetching(client, db, stores):
    cafe, other = stores
    cafe.website = "https://www.facebook.com/mockcafe"
    other.screening_class = ScreeningClass.excluded_closed
    db.commit()
    assert advance(client, start(client))["totals"]["total"] == 0
    other.screening_class = ScreeningClass.candidate
    db.add(
        Suppression(scope=SuppressionScope.lead, lead_id=other.id, reason="unsubscribe", created_at=datetime.now(UTC))
    )
    db.commit()
    assert advance(client, start(client))["totals"]["total"] == 0
    assert not emails(db)


def test_invalid_scope_and_cancellation_never_expand_to_whole_batch(client, db, stores):
    create_batch(client, "other")
    assert upload(client, "other", CSV_B).json()["created_count"] == 1
    outsider = db.scalar(select(Lead).where(Lead.source_key == "fsa:999001"))
    assert outsider
    for ids in ([], [str(stores[0].id), str(outsider.id)]):
        assert client.post(URL, json={**BODY, "lead_ids": ids}).status_code == 422
    url = start(client, stores[0])
    assert client.post(url + "/resume").status_code == 200
    assert client.post(url + "/cancel").json()["status"] == "cancelled"
    assert not tick(db) and not emails(db)


def test_partial_read_keeps_addresses_and_retries_only_missing_store(client, db, stores, monkeypatch):
    partial, failed = stores
    calls: Counter[str] = Counter()

    def website(url):
        calls[url] += 1
        if url == partial.website:
            return scan(url, "first@cafe.example", partial=True)
        if calls[url] == 1:
            raise RuntimeError("模拟官网超时")
        return scan(url, "second@cafe.example")

    monkeypatch.setattr(contacts, "scan_website", website)
    url = start(client)
    initial = advance(client, url, "failed")
    assert initial["totals"]["emails_added"] == 1
    assert [row.contact_ref for row in emails(db)] == ["first@cafe.example"]
    retry = advance(client, url)
    assert retry["run_id"] == initial["run_id"]
    totals = retry["totals"]
    assert (totals["total"], totals["stores_added"], totals["emails_added"], totals["skipped"]) == (2, 2, 2, 1)
    assert calls == {partial.website: 1, failed.website: 2}
    assert sorted(row.contact_ref for row in emails(db)) == ["first@cafe.example", "second@cafe.example"]


def test_suppressed_email_does_not_stop_search_and_missing_filter_matches(client, db, stores, monkeypatch):
    cafe, other = stores
    fallback = "https://second.example"
    cafe.raw = {**(cafe.raw or {}), "source_sync": {"candidates": [{"website": fallback}]}}
    db.add_all(
        [
            Suppression(
                scope=SuppressionScope.contact,
                contact_ref="NoThanks@Cafe.Example",
                reason="reject",
                created_at=datetime.now(UTC),
            ),
            ChannelEligibility(lead_id=cafe.id, channel=Channel.phone, contact_ref="+447700900123"),
            ChannelEligibility(
                lead_id=other.id,
                channel=Channel.email,
                contact_ref="blocked@other.example",
                eligibility=Eligibility.blocked,
            ),
        ]
    )
    db.commit()
    path = "/api/leads?batch_key=b1&paged=true&missing=email"
    assert client.get(path).json()["matching_ids"] == [str(cafe.id)]
    calls = []

    def website(url):
        calls.append(url)
        return scan(url, "nothanks@cafe.example" if url == cafe.website else "team@cafe.example")

    monkeypatch.setattr(contacts, "scan_website", website)
    result = advance(client, start(client))
    assert calls == [cafe.website, fallback]
    assert result["totals"]["emails_added"] == result["totals"]["with_email"] == 1
    assert [row.contact_ref for row in emails(db) if row.lead_id == cafe.id] == ["team@cafe.example"]
    assert client.get(path).json()["matching_ids"] == []
    run_url = f"/api/runs/{result['run_id']}"
    for action in ["resume", "continue"]:
        assert client.post(f"{run_url}/{action}", json={}).status_code == 409


@pytest.mark.parametrize("change", ["manual", "website", "suppressed"])
def test_recheck_before_writing_when_store_changes_during_read(client, db, stores, monkeypatch, change):
    cafe, _ = stores

    def website(url):
        if change == "manual":
            db.add(
                ChannelEligibility(
                    lead_id=cafe.id,
                    channel=Channel.email,
                    contact_ref="Manual@cafe.example",
                    reviewed_by="tester",
                    eligibility=Eligibility.blocked,
                )
            )
        elif change == "website":
            cafe.website = "https://changed.example"
        else:
            db.add(
                Suppression(scope=SuppressionScope.lead, lead_id=cafe.id, reason="reject", created_at=datetime.now(UTC))
            )
        db.commit()
        return scan(url, "stale@cafe.example")

    monkeypatch.setattr(contacts, "scan_website", website)
    totals = advance(client, start(client, cafe))["totals"]
    assert totals["skipped"] == 1 and totals["emails_added"] == 0
    assert [row.contact_ref for row in emails(db)] == (["Manual@cafe.example"] if change == "manual" else [])


def test_cancel_during_read_prevents_writing(client, db, stores, monkeypatch):
    from app.modules.leads.workflows import Workflow

    url = start(client, stores[0])

    def website(address):
        task = db.scalar(select(Workflow))
        task.status = "cancelled"
        db.commit()
        return scan(address, "late@cafe.example")

    monkeypatch.setattr(contacts, "scan_website", website)
    response = client.post(url + "/advance")
    assert response.json()["status"] == "cancelled"
    assert not emails(db)
