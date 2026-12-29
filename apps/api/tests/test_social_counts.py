"""旧社媒平台导航链接不计入当前联系方式，历史任务和回复仍按原始记录统计。"""

import uuid
from datetime import UTC, datetime

from sqlalchemy import select

from app.modules.leads import enrichment
from app.modules.leads.models import Batch, Lead, ScreeningClass
from app.modules.sales.models import (
    Channel,
    ChannelEligibility,
    Eligibility,
    Event,
    EventKind,
    ManualTask,
    Suppression,
    SuppressionScope,
    TaskStatus,
)
from tests.test_imports import CSV_A, create_batch, login, upload
from tests.test_sales import _ready


def test_current_contacts_consistent_across_list_detail_filters_and_enrichment(client, db):
    login(client, db)
    create_batch(client)
    upload(client, "b1", CSV_A)
    empty, valid = db.scalars(select(Lead).order_by(Lead.name)).all()
    empty.raw = {**(empty.raw or {}), "contacts_scan": {"found": 2, "pages_failed": 0}}
    for lead, path in (
        (empty, "reg"),
        (empty, "recover"),
        (valid, "settings"),
        (valid, "profile.php?id=1000123"),
        (valid, "1000123"),
    ):
        db.add(
            ChannelEligibility(
                lead_id=lead.id, channel=Channel.facebook, contact_ref=f"https://www.facebook.com/{path}"
            )
        )
    db.commit()

    path = "/api/leads?batch_key=b1&paged=true&sort=follow_up&descending=false&limit=1"
    page = client.get(path).json()
    assert page["matching_ids"] == [str(valid.id), str(empty.id)]
    assert page["items"][0]["contact_count"] == 1
    assert page["items"][0]["list_summary"]["channels"] == ["facebook"]
    assert client.get(f"/api/leads/{valid.id}").json()["contact_count"] == 1

    missing = client.get(path + "&missing=contacts").json()
    assert missing["matching_ids"] == [str(empty.id)]
    detail = client.get(f"/api/leads/{empty.id}").json()
    assert missing["items"][0]["contact_count"] == detail["contact_count"] == 0
    assert detail["list_summary"]["channels"] == []
    assert detail["list_summary"]["completeness"]["contacts"] == "pending"
    item = next(item for item in enrichment.items(db, empty) if item["key"] == "contacts")
    assert item["needed"] and "已记录 0 项" in item["description"]
    assert empty.raw["contacts_scan"]["found"] == 2


def test_historical_platform_link_excluded_from_allowed_but_preserves_replies(client, db):
    lead_id, _, content = _ready(client, db)
    lead = db.get(Lead, uuid.UUID(lead_id))
    batch = db.scalar(select(Batch).where(Batch.batch_key == "b1"))
    lead.screening_class = ScreeningClass.candidate
    contact = ChannelEligibility(
        lead_id=lead.id,
        channel=Channel.facebook,
        contact_ref="https://www.facebook.com/about",
        eligibility=Eligibility.allowed,
        reviewed_by="tester",
    )
    db.add(contact)
    db.flush()
    now = datetime.now(UTC)
    db.add(
        ManualTask(
            lead_id=lead.id,
            source_batch_id=batch.id,
            channel=contact.channel,
            eligibility_id=contact.id,
            content_id=uuid.UUID(content["id"]),
            content_hash=content["content_hash"],
            status=TaskStatus.sent_manual,
            sent_at=now,
        )
    )
    db.add(
        Event(
            lead_id=lead.id,
            channel=contact.channel,
            kind=EventKind.reply,
            event_key="legacy-facebook-reply",
            recorded_at=now,
            payload={"contact_ref": contact.contact_ref},
        )
    )
    db.commit()
    summary = client.get("/api/batches/b1/summary").json()
    assert summary["counts"]["E"] == 0
    assert summary["by_channel"] == {"facebook": {"sent": 1, "replied": 1}}

    db.add(
        ChannelEligibility(
            lead_id=lead.id,
            channel=Channel.facebook,
            contact_ref="https://www.facebook.com/profile.php?id=1000123",
            eligibility=Eligibility.allowed,
        )
    )
    db.commit()
    assert client.get("/api/batches/b1/summary").json()["counts"]["E"] == 1
    db.add(
        Suppression(
            scope=SuppressionScope.contact,
            contact_ref="https://www.facebook.com/1000123",
            reason="unsubscribe",
            created_at=now,
        )
    )
    db.commit()
    assert client.get("/api/batches/b1/summary").json()["counts"]["E"] == 0
