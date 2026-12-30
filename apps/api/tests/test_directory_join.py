"""门店池建名单。测试仅用隔离数据库和虚构来源，不请求外部服务。"""

import uuid
from datetime import UTC, datetime

from sqlalchemy import func, select

from app.modules.directory import join
from app.modules.directory.models import Entry
from app.modules.leads import service, source_sync, worker, workflows
from app.modules.leads.models import Batch, BatchLead, Lead
from tests.test_assignment import person
from tests.test_directory import pool as pool
from tests.test_directory import rows, sync
from tests.test_users import session

JOIN = "/api/directory/join"
PREVIEW = JOIN + "/preview"
BASE = {"mode": "create", "authority_id": 277, "scope": "filtered", "batch_key": "Adur · 外卖店", "lookup": False}


def preview(client, **kwargs):
    response = client.post(PREVIEW, json={**BASE, **kwargs})
    assert response.status_code == 200, response.text
    return response.json()


def commit(client, **kwargs):
    before = preview(client, **kwargs)
    result = client.post(JOIN, json={**BASE, **kwargs, "token": before["token"]})
    assert result.status_code == 200, result.text
    assert result.json() == {
        **before,
        "batch_key": kwargs.get("batch_key", BASE["batch_key"]),
        "workflow_id": result.json()["workflow_id"],
    }
    return result.json()


def test_join_filtered_and_selected_reuses_and_preserves_masters(pool, db):
    client, data = pool
    person(db, "alice", "member")
    person(db, "bob", "member")
    data[1][0]["BusinessName"] = "Tea_100%"
    sync(client, db)
    visible = client.get("/api/directory/entries", params={"authority_id": 277, "q": "a_100%"})
    assert visible.json()["total"] == 1 and visible.json()["items"][0]["lead_id"] is None
    assert "no-store" in visible.headers["cache-control"]
    result = preview(client, q="%", business_type_id=1)
    assert result["created"] == result["total"] == 1
    assert not db.scalar(select(Batch)) and not db.scalar(select(Lead))
    first = commit(client, q="_", assigned_to="alice")
    assert first["selected"] == first["created"] == 1 and first["workflow_id"] is None
    initial = db.scalar(select(Lead))
    initial.website = "https://manual.invalid/"
    db.commit()
    commit(client, batch_key="other", scope="selected", fhrsids=[1000, 1001])
    a = commit(client, mode="append", assigned_to="bob")
    assert a["already_in_list"] == 1 and a["existing_lead_ids"] == [str(initial.id)]
    assert a["created"] == a["linked"] == 1 and a["unassigned"] == 2
    assert preview(client, batch_key="third")["owner_counts"] == {"alice": 1, "bob": 2}
    db.expire_all()
    assert len(db.scalars(select(Lead)).all()) == 3
    assert initial.assigned_to == "alice" and initial.website == "https://manual.invalid/"
    assert client.get(f"/api/leads/{initial.id}/assignment-history").json()[0]["after"]["assigned_to"] == "alice"
    assert not db.scalar(select(workflows.Workflow))
    items = client.get("/api/directory/entries?authority_id=277").json()["items"]
    assert set(items[0]["batch_keys"]) == {BASE["batch_key"], "other"}
    assert items[1]["assigned_to"] == items[2]["assigned_to"] == "bob"
    assert items[2]["batch_keys"] == [BASE["batch_key"]]
    assert db.scalar(select(func.count()).select_from(BatchLead)) == 5
    assert all(m.source_snapshot["sync_id"] for m in db.scalars(select(BatchLead)))
    again = preview(client, mode="append")
    assert again["already_in_list"] == 3 and again["selected"] == 0
    assert client.post(JOIN, json={**BASE, "mode": "append", "token": again["token"]}).status_code == 409


def test_scope_keeps_filters_across_pages_and_never_truncates(pool, db, monkeypatch):
    client, data = pool
    data[1] = rows(*range(102))
    sync(client, db)
    assert preview(client)["total"] == 102
    second = client.get("/api/directory/entries?authority_id=277&page=2").json()["items"]
    assert len(second) == 2
    monkeypatch.setattr(join, "MAX_ENTRIES", 100)
    assert client.post(PREVIEW, json=BASE).status_code == 422
    choice = {"scope": "selected", "fhrsids": [1000, second[0]["fhrsid"]]}
    assert client.post(PREVIEW, json={**BASE, **choice, "q": "Place 0"}).status_code == 409
    assert client.post(PREVIEW, json={**BASE, **choice, "business_type_id": 7844}).status_code == 409
    invalid_inputs: list[dict] = [
        {"scope": "selected"},
        {"scope": "selected", "fhrsids": []},
        {"scope": "selected", "fhrsids": [1000, 1000]},
        {"fhrsids": [1000]},
        {"scope": "selected", "fhrsids": [1] * 5001},
        {"batch_key": "../"},
    ]
    for invalid in invalid_inputs:
        assert client.post(PREVIEW, json={**BASE, **invalid}).status_code == 422
    assert commit(client, **choice)["selected"] == 2


def test_missing_and_changed_filters_do_not_add_historical_stores(pool, db):
    client, data = pool
    sync(client, db)
    data[1] = rows(1, 2, 3)
    data[1][1]["BusinessName"] = "Updated"
    sync(client, db)
    assert preview(client, view="added")["total"] == 1
    assert preview(client, view="changed", q="updated")["selected"] == 1
    assert preview(client, view="missing")["selected"] == 0
    out = commit(client, view="all")
    assert out["total"] == 4 and out["selected"] == 3 and out["skipped"] == 1 and out["skipped_reason"]
    assert "fsa:1000" not in db.scalars(select(Lead.source_key)).all()


def test_join_changes_in_snapshot_or_options_abort_atomically(pool, db):
    client, data = pool
    sync(client, db)
    body = {**BASE, "token": preview(client)["token"]}
    assert client.post(JOIN, json={**body, "lookup": True}).status_code == 409
    assert client.post(JOIN, json={**body, "batch_key": "other"}).status_code == 409
    data[1] = rows(0, 1, 3)  # 相同数量，不同成员
    sync(client, db)
    assert client.post(JOIN, json=body).status_code == 409
    assert not db.scalar(select(Batch)) and not db.scalar(select(Lead))
    body = {**BASE, "token": preview(client)["token"]}
    sync(client, db)  # 成员不变，但来源版本变化
    assert client.post(JOIN, json=body).status_code == 409
    commit(client, batch_key="other")
    body = {**BASE, "token": preview(client)["token"]}
    person(db, "new-owner", "member")
    lead = db.scalar(select(Lead))
    lead.assigned_to = "new-owner"
    db.commit()
    assert client.post(JOIN, json=body).status_code == 409
    assert not db.scalar(select(Batch).where(Batch.batch_key == BASE["batch_key"]))


def test_roles_same_region_and_operator_bound_confirmation(pool, db):
    client, _ = pool
    sync(client, db)
    director = session(person(db, "boss", "director"))
    proof = preview(client)["token"]
    for role in ("member", "viewer"):
        c = session(person(db, role, role))
        assert c.post(PREVIEW, json=BASE).status_code == 403
        assert c.post(JOIN, json={**BASE, "token": proof}).status_code == 403
    assert director.post(JOIN, json={**BASE, "token": proof}).status_code == 409
    assert director.post("/api/directory/regions/277/sync").status_code == 403
    commit(director)
    db.add_all(
        [
            Batch(batch_key="abroad", country="FR", region="Adur", source_name="csv"),
            Batch(batch_key="other", country="GB", region="London", source_name="csv"),
            Batch(
                batch_key="homonym",
                country="GB",
                region="Adur",
                source_name="fsa",
                sampling_method="localAuthorityId=444",
            ),
        ]
    )
    db.commit()
    result = director.get("/api/directory/regions/277/batches")
    assert result.json() == [{"batch_key": BASE["batch_key"], "candidate_count": 3}]
    for name in ("abroad", "other", "homonym"):
        rejected = director.post(PREVIEW, json={**BASE, "batch_key": name, "mode": "append"})
        assert rejected.status_code == 409


def test_lookup_queued_only_for_new_members_and_worker_respects_scope(pool, db, monkeypatch):
    client, _ = pool
    sync(client, db)
    commit(client, scope="selected", fhrsids=[1000, 1002])
    joined = commit(client, mode="append", lookup=True)
    assert joined["already_in_list"] == 2 and joined["selected"] == 1
    new_lead = db.scalar(select(Lead).where(Lead.source_key == "fsa:1001"))
    task = db.get(workflows.Workflow, uuid.UUID(joined["workflow_id"]))
    expected = [str(new_lead.id)]
    assert task.params["lead_ids"] == expected and task.history_scope["lead_ids"] == expected
    assert task.steps == ["overture", "google_sync", "screen", "contacts"] and task.status == "pending"
    scopes = []

    def check_overture(db, batch, lead_ids):
        scopes.append(lead_ids)
        return {}

    monkeypatch.setattr(service, "enrich_overture", check_overture)
    monkeypatch.setattr(source_sync.places_credentials, "configured", lambda: False)
    for _ in range(4):
        assert worker.tick(db)
    db.expire_all()
    assert scopes == [expected] and task.status == "completed"
    assert set(db.scalars(select(Lead.source_key).where(Lead.raw.has_key("screening_auto")))) == {"fsa:1001"}
    # 在现有名单内选择同步来源也必须保留选择，不能扩大到另外两家。
    out = client.post(
        f"/api/batches/{BASE['batch_key']}/workflow", json={"kind": "enrich", "phase": "sync", "lead_ids": expected}
    )
    assert out.status_code == 201 and out.json()["params"]["lead_ids"] == expected
    response = client.post(f"/api/batches/{BASE['batch_key']}/workflow/{out.json()['id']}/advance")
    assert response.status_code == 200 and scopes == [expected, expected]


def test_failed_enqueue_rolls_back_membership_and_assignment(pool, db, monkeypatch):
    client, _ = pool
    sync(client, db)
    person(db, "alice", "member")
    params = {**BASE, "lookup": True, "assigned_to": "alice"}
    params["token"] = preview(client, lookup=True, assigned_to="alice")["token"]
    from fastapi import HTTPException

    def fail(*args, **kwargs):
        raise HTTPException(409, "同时有单店任务")

    monkeypatch.setattr(workflows, "prepare", fail)
    assert client.post(JOIN, json=params).status_code == 409
    assert not db.scalar(select(Batch)) and not db.scalar(select(Lead)) and not db.scalar(select(BatchLead))
    assert db.scalar(select(Entry)) is not None


def test_join_lookup_reuses_recent_sources_on_shared_store(pool, db, monkeypatch):
    client, _ = pool
    sync(client, db)
    commit(client, scope="selected", fhrsids=[1000])
    cached = db.scalar(select(Lead))
    now = datetime.now(UTC).isoformat()
    cached.raw = {
        **cached.raw,
        "overture": {"checked_at": now, "matched": False},
        "source_sync": {
            "status": "completed",
            "fingerprint": source_sync.google_places._fingerprint(cached),
            "fetched_at": now,
        },
    }
    db.commit()
    res = commit(client, batch_key="other", lookup=True)
    assert res["linked"] == 1 and res["created"] == 2
    uncached = [row for row in db.scalars(select(Lead).order_by(Lead.source_key)) if row.id != cached.id]
    calls = []

    def capture(db, batch, lead_ids):
        calls.append(lead_ids)
        return {}

    monkeypatch.setattr(service, "enrich_overture", capture)
    monkeypatch.setattr(source_sync.places_credentials, "configured", lambda: True)
    google = []
    monkeypatch.setattr(source_sync, "sync_one", lambda db, lead, op, key: google.append(lead.id))
    assert worker.tick(db) and worker.tick(db)
    assert calls == [[str(row.id) for row in uncached]] and google == [row.id for row in uncached]


def test_overlapping_and_disjoint_lookups_and_double_click(pool, db):
    client, _ = pool
    sync(client, db)
    commit(client, scope="selected", fhrsids=[1000, 1001])
    existing = client.get("/api/leads").json()
    first = next(row for row in existing if row["source_key"] == "fsa:1000")
    started = client.post(
        f"/api/batches/{BASE['batch_key']}/workflow",
        json={"kind": "enrich", "phase": "sync", "lead_ids": [first["id"]]},
    )
    assert started.status_code == 201
    overlapping = {**BASE, "scope": "selected", "fhrsids": [1000, 1002], "batch_key": "other", "lookup": True}
    overlap = client.post(JOIN, json={**overlapping, "token": preview(client, **overlapping)["token"]})
    assert overlap.status_code == 409 and "其他名单" in overlap.text
    assert not db.scalar(select(Lead).where(Lead.source_key == "fsa:1002"))
    different = {**overlapping, "fhrsids": [1001, 1002]}
    params = {**different, "token": preview(client, **different)["token"]}
    assert client.post(JOIN, json=params).status_code == 200
    assert client.post(JOIN, json=params).status_code == 409
    assert db.scalar(select(func.count()).select_from(workflows.Workflow)) == 2
    # 与当前其他名单查询重叠，但未请求第二份查找任务，依然允许复用同一家。
    assert commit(client, batch_key="third", scope="selected", fhrsids=[1000])["linked"] == 1


def test_old_append_reuses_new_scope_and_does_not_sync_old_members_when_empty(pool, db, monkeypatch):
    client, _ = pool
    sync(client, db)
    commit(client, scope="selected", fhrsids=[1000, 1002])
    url = f"/api/batches/{BASE['batch_key']}/workflow"
    calls = []

    def capture(db, batch, lead_ids):
        calls.append(lead_ids)
        return {}

    monkeypatch.setattr(service, "enrich_overture", capture)
    monkeypatch.setattr(source_sync.places_credentials, "configured", lambda: True)
    google = []
    monkeypatch.setattr(source_sync, "sync_one", lambda db, lead, op, key: google.append(lead.source_key))
    for expected in [1, 0]:
        task = client.post(url, json={"kind": "append", "authority_id": 277, "authority_name": "Adur"}).json()
        for _ in range(3):
            task = client.post(f"{url}/{task['id']}/advance").json()
        assert task["status"] == "completed" and task["results"][0]["selected"] == expected
    new = db.scalar(select(Lead.id).where(Lead.source_key == "fsa:1001"))
    assert calls == [[str(new)], []] and google == ["fsa:1001"]


def test_checkpoint_keeps_lookup_range_and_later_members_stay_out(pool, db, monkeypatch):
    client, data = pool
    data[1] = rows(*range(7))
    sync(client, db)
    commit(client)
    url = f"/api/batches/{BASE['batch_key']}/workflow"
    task = client.post(url, json={"kind": "enrich", "phase": "review"}).json()
    # 模拟检查点恢复前另行加入的旧数据，不能扩大已冻结范围。
    later = Lead(source_name="manual", source_key="manual:outside", name="Outside")
    db.add(later)
    db.flush()
    db.add(BatchLead(batch_id=uuid.UUID(task["batch_id"]), lead_id=later.id))
    db.commit()
    monkeypatch.setattr(source_sync.places_credentials, "configured", lambda: True)
    google = []
    monkeypatch.setattr(source_sync, "sync_one", lambda db, lead, op, key: google.append(lead.source_key))
    for total in [2, 4, 6, 7]:
        task = client.post(f"{url}/{task['id']}/advance").json()
        assert len(google) == total and task["results"][0]["remaining"] == 7 - total
    assert google == [f"fsa:{n}" for n in range(1000, 1007)]
    assert "pending_ids" not in task["results"][0]


def test_mock_region_935_only_joins_254_takeaways(pool, db):
    """按截图中的三类数量构造虚构地区，验证多于一页和按类型选取。"""
    client, data = pool
    data[1] = rows(*range(506))
    sync(client, db)
    assert (
        client.patch(
            "/api/directory/regions/277", json={"business_type_ids": [1, 7843, 7844], "auto_sync": False}
        ).status_code
        == 200
    )
    for kind, begin, end in [(7843, 506, 681), (7844, 681, 935)]:
        data[kind] = [{**row, "BusinessTypeID": kind} for row in rows(*range(begin, end))]
    sync(client, db)
    assert preview(client)["total"] == 935
    joined = commit(client, business_type_id=7844)
    assert joined["created"] == joined["selected"] == 254
    assert db.scalar(select(func.count()).select_from(BatchLead)) == 254
    assert set(db.scalars(select(Lead.source_key))) == {f"fsa:{i}" for i in range(1681, 1935)}
    repeated = preview(client, business_type_id=7844, mode="append")
    assert len(repeated["existing_lead_ids"]) == 254 and repeated["selected"] == 0
