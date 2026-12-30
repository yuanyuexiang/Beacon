"""Overture 邮箱来自已匹配的同一地点。用临时 GeoParquet 验证新名单与旧快照。"""

import struct
from types import SimpleNamespace

import pyarrow as pa
import pyarrow.parquet as pq
import pytest

from app.integrations import overture
from app.modules.leads import overture_cache
from app.modules.leads.models import Batch, BatchLead, Lead


def test_load_places_keeps_valid_emails_and_handles_old_schema(tmp_path):
    data: dict[str, list] = {
        "id": ["abc"],
        "names": [{"primary": "Silver Finch"}],
        "geometry": [struct.pack("<BIdd", 1, 1, -2.1, 57.1)],
        "phones": [["+441224000001"]],
        "socials": [["https://www.facebook.com/silverfinch"]],
        "brand": [{"names": {"primary": "Finch"}}],
    }
    path = tmp_path / "places.parquet"
    pq.write_table(pa.table(data), path)
    assert overture.load_places(path)[0].emails == []
    data["emails"] = [[" Contact@Finch.co.uk ", None, "contact@finch.co.uk", "a@b.png", "hello@example.com", "bad"]]
    pq.write_table(pa.table(data), path)
    row = overture.match("Silver Finch", 57.1, -2.1, overture.load_places(path))
    assert row and row["emails"] == ["contact@finch.co.uk"]
    assert row["phones"] == data["phones"][0] and row["socials"] == data["socials"][0] and row["brand"] == "Finch"


def test_cache_skips_unusable_files_and_limits_to_matched_ids(tmp_path):
    path = tmp_path / "places.parquet"
    wanted = {"abc", "no-email"}
    assert overture.read_cached_emails(path, wanted) == {}
    path.write_bytes(b"incomplete")
    assert overture.read_cached_emails(path, wanted) == {}
    pq.write_table(pa.table({"id": ["abc"]}), path)
    assert overture.read_cached_emails(path, wanted) == {}
    pq.write_table(
        pa.table(
            {
                "id": pa.array(["other"] * 4096 + ["abc", "no-email"], type=pa.string_view()),
                "emails": [["other@finch.co.uk"]] * 4096 + [[" INFO@Finch.co.uk ", "bad"], None],
            }
        ),
        path,
    )
    assert overture.read_cached_emails(path, wanted) == {"abc": ["info@finch.co.uk"]}


def test_apply_checks_current_match_and_preserves_other_sources():
    lookup = {"abc": ["info@finch.co.uk"]}
    row = {"matched": True, "place_id": "abc", "phones": ["+441224000001"]}
    original = {"overture": row, "source_sync": {"candidates": [{}]}}
    lead = Lead(raw=original)
    assert overture_cache.apply_cached_emails(lead, lookup)
    assert lead.raw == {**original, "overture": {**row, "emails": lookup["abc"]}}
    assert "emails" not in row
    changes: list[dict] = [{"place_id": "other"}, {"matched": False}, {"emails": []}, {"emails": ["new@finch.co.uk"]}]
    for updates in changes:
        snapshot = {"overture": {**row, **updates}}
        lead.raw = snapshot
        assert not overture_cache.apply_cached_emails(lead, lookup)
        assert lead.raw is snapshot


def test_cache_uses_historical_boxes_and_batch_fallback_without_download(db, tmp_path, monkeypatch):
    from app.modules.leads import service
    from app.modules.leads.workflows import Workflow

    monkeypatch.setattr(overture_cache, "get_settings", lambda: SimpleNamespace(data_dir=tmp_path))
    monkeypatch.setattr(overture, "ensure_places", lambda *a, **kw: pytest.fail("历史补录不得下载"))
    monkeypatch.setattr(db, "commit", lambda: pytest.fail("应由调用方提交"))
    batches = [Batch(batch_key=key, country="GB", source_name="fsa") for key in ("old", "direct")]
    leads = [
        Lead(
            name=key,
            source_key=key,
            source_name="fsa",
            lat=57.1,
            lng=-2.1,
            raw={"overture": {"matched": True, "place_id": key}},
        )
        for key in ("abc", "xyz")
    ]
    db.add_all([*batches, *leads])
    db.flush()
    for batch, lead in zip(batches, leads, strict=True):
        db.add(BatchLead(batch_id=batch.id, lead_id=lead.id))
    old_box = (-2.5, 57.0, -2.0, 57.5)
    db.add(
        Workflow(
            batch_id=batches[0].id,
            kind="enrich",
            steps=["overture"],
            params={},
            started_by="admin",
            results=[{"bbox": old_box}, {"bbox": ["bad", 57, None, 58]}],
        )
    )
    db.flush()
    old_file = overture.cache_path(old_box, tmp_path)
    old_file.parent.mkdir()
    pq.write_table(pa.table({"id": ["abc", "xyz"], "emails": [["old@finch.co.uk"], ["wrong@finch.co.uk"]]}), old_file)
    box = service.batch_bbox(db, batches[1])
    assert box
    pq.write_table(pa.table({"id": ["xyz"], "emails": [["new@finch.co.uk"]]}), overture.cache_path(box, tmp_path))
    assert overture_cache.cached_emails(db, leads) == {"abc": ["old@finch.co.uk"], "xyz": ["new@finch.co.uk"]}
    assert all(lead.raw and "emails" not in lead.raw["overture"] for lead in leads)
