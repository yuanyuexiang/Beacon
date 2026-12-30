"""准备可恢复、不绕过审批、重复操作复用、实际执行与回复闭环。"""

import uuid
from datetime import UTC, datetime

import pytest
from sqlalchemy import select

from app.core.models import Operator
from app.modules.sales.workbench import manual_target
from tests.test_assets import setup_lead
from tests.test_imports import upload
from tests.test_sales import _elig, _ready


def prepare(client, identity, **kw):
    response = client.post("/api/communication/prepare", json={"lead_ids": [identity], **kw})
    assert response.status_code == 200, response.text
    return response.json()["items"][0]


def activate(client, draft):
    return client.post("/api/communication/activate", json={"draft_ids": [draft]}).json()["items"][0]


def test_incomplete_draft_survives_and_reuses_without_task(client, db):
    identity = setup_lead(client, db)
    draft = prepare(client, identity, batch_key="b1")["draft"]
    assert len(draft["blockers"]) == 2
    assert prepare(client, identity)["draft"]["id"] == draft["id"]
    assert "error" in activate(client, draft["id"])
    assert client.get(f"/api/tasks?lead_id={identity}").json() == []
    assert client.get(f"/api/communication/leads/{identity}").json()["progress"]["status"] == "preparing"
    assert client.get("/api/leads").json()[0]["communication_progress"]["status"] == "preparing"
    for query in ["", "?channel=email", "?assigned_to=tester", "?batch_key=b1"]:
        assert client.get(f"/api/communication/overview{query}").json() == {"total": 0, "items": []}


def test_overview_only_contains_tasks_or_communication_and_filters_before_pagination(client, db):
    identity, _, _ = _ready(client, db)
    _elig(client, identity)
    draft = prepare(client, identity)["draft"]
    assert client.get("/api/communication/overview").json()["total"] == 0
    task = activate(client, draft["id"])
    assert task["task_id"]  # 尚未发送的任务已经应进入沟通页。
    upload(client, "b1", "fhrsid,name\n2,Earlier Cafe\n3,Another Raw Lead\n")
    other = next(x["id"] for x in client.get("/api/leads").json() if x["name"] == "Earlier Cafe")
    client.post(
        f"/api/leads/{other}/events",
        json={
            "event_key": "manual:historic",
            "kind": "note",
            "channel": "facebook",
            "payload": {"summary": "已有人工沟通记录"},
        },
    )
    result = client.get("/api/communication/overview?page_size=1").json()
    assert result["total"] == 2 and len(result["items"]) == 1
    page2 = client.get("/api/communication/overview?page_size=1&page=2").json()
    assert page2["total"] == 2 and page2["items"][0]["id"] != result["items"][0]["id"]
    email = client.get("/api/communication/overview?channel=email").json()
    assert email["total"] == 1 and email["items"][0]["id"] == identity
    facebook = client.get("/api/communication/overview?channel=facebook").json()
    assert facebook["total"] == 1 and facebook["items"][0]["id"] == other
    assert facebook["items"][0]["progress"]["status"] == "recorded"
    assert client.get("/api/communication/overview?q=Raw").json()["total"] == 0


def test_activate_open_sent_reply_and_suppression(client, db):
    identity, _, _ = _ready(client, db)
    _elig(client, identity)
    draft = prepare(client, identity, batch_key="b1")["draft"]
    assert not draft["blockers"]
    task = activate(client, draft["id"])
    assert not task["reused"]
    assert activate(client, draft["id"])["task_id"] == task["task_id"]
    assert prepare(client, identity)["existing_task"]["id"] == task["task_id"]
    opened = client.post(f"/api/communication/tasks/{task['task_id']}/manual-open")
    assert opened.status_code == 200, opened.text
    assert opened.json()["url"].startswith("mailto:")
    assert client.get(f"/api/tasks?lead_id={identity}").json()[0]["sent_at"] is None
    sent = client.post(f"/api/tasks/{task['task_id']}/sent", json={"sent_at": datetime.now(UTC).isoformat()})
    assert sent.status_code == 200
    assert prepare(client, identity)["existing_task"]["id"] == task["task_id"]
    followup = prepare(client, identity, purpose="followup")["draft"]
    assert followup and followup["id"] != draft["id"]
    next_task = activate(client, followup["id"])
    event = {"event_key": "manual:reply", "kind": "reply", "channel": "email"}
    assert client.post(f"/api/leads/{identity}/events", json=event).status_code == 200
    context = client.get(f"/api/communication/leads/{identity}").json()
    assert context["progress"]["status"] == "replied"
    assert next(t for t in context["tasks"] if t["id"] == next_task["task_id"])["status"] == "paused"
    assert client.post(f"/api/communication/tasks/{next_task['task_id']}/manual-open").status_code == 409
    assert client.get(f"/api/communication/activity/{identity}").json()["timeline"]
    client.post(f"/api/leads/{identity}/events", json={**event, "event_key": "manual:stop", "kind": "unsubscribe"})
    assert "error" in prepare(client, identity)
    assert client.get(f"/api/communication/leads/{identity}").json()["progress"]["status"] == "suppressed"


def test_cross_customer_and_channel_guards_and_partial_batch(client, db):
    identity, _, piece = _ready(client, db)
    eligibility = _elig(client, identity).json()
    upload(client, "b1", "fhrsid,name\n2,Second Restaurant\n")
    other = next(x["id"] for x in client.get("/api/leads").json() if x["id"] != identity)
    draft = prepare(client, other)["draft"]
    for field, value in [("eligibility_id", eligibility["id"]), ("content_id", piece["id"])]:
        assert client.patch(f"/api/communication/drafts/{draft['id']}", json={field: value}).status_code == 422
    assert (
        client.patch(
            f"/api/communication/drafts/{draft['id']}", json={"follow_up_at": "2026-10-20T12:00:00"}
        ).status_code
        == 422
    )
    assert (
        client.post(
            "/api/communication/prepare", json={"lead_ids": [other], "channel": "tiktok", "execution_mode": "gmail"}
        ).status_code
        == 422
    )
    result = client.post("/api/communication/prepare", json={"lead_ids": [identity, str(uuid.uuid4()), other]}).json()[
        "items"
    ]
    assert len(result) == 3 and "error" in result[1] and result[2]["draft"]["id"] == draft["id"]
    event = {"event_key": "global-key", "kind": "reply", "channel": "email"}
    client.post(f"/api/leads/{identity}/events", json=event)
    assert client.post(f"/api/leads/{other}/events", json=event).status_code == 409


def test_activation_rechecks_content_version_and_approval(client, db):
    identity, _, piece = _ready(client, db)
    _elig(client, identity)
    draft = prepare(client, identity)["draft"]
    client.post(f"/api/content/{piece['id']}/revise", json={"body_text": piece["body_text"] + " Updated."})
    assert "审批" in activate(client, draft["id"])["error"]
    assert client.get(f"/api/tasks?lead_id={identity}").json() == []
    client.post(f"/api/content/{piece['id']}/approve", json={"decision": "approved"})
    # 外部提交旧版本审批仍不足以绕过内容版本校验。
    assert "error" in activate(client, draft["id"])


def test_group_filter_owner_and_viewer_permissions(client, db):
    from tests.test_users import create, session

    identity, _, _ = _ready(client, db)
    _elig(client, identity)
    assigned = create(client, "owner", "member")
    assert (
        client.post(
            "/api/assignment/apply",
            json={"expected": {identity: None}, "assigned_to": "owner", "reason": "测试门店归属"},
        ).status_code
        == 200
    )
    draft = prepare(client, identity, assigned_to="owner", batch_key="b1")["draft"]
    group = str(uuid.uuid4())
    result = client.post(
        "/api/communication/activate", json={"draft_ids": [str(uuid.uuid4()), draft["id"]], "group_id": group}
    ).json()["items"]
    assert "error" in result[0] and result[1]["task_id"]
    overview = client.get(f"/api/communication/overview?preparation_group={group}&assigned_to=owner").json()
    assert overview["total"] == 1
    assert client.get(f"/api/communication/overview?preparation_group={uuid.uuid4()}").json()["total"] == 0
    task = client.get(f"/api/communication/leads/{identity}").json()["tasks"][0]
    assert task["assigned_to"] == assigned["username"]
    viewer = create(client, "reader", "viewer")
    viewer_op = db.scalar(select(Operator).where(Operator.username == viewer["username"]))
    viewer_op.must_change_password = False
    db.commit()
    reader = session(viewer_op)
    assert reader.get("/api/communication/overview").status_code == 200
    for path, payload in [
        ("/api/communication/prepare", {"lead_ids": [identity]}),
        ("/api/communication/activate", {"draft_ids": [draft["id"]]}),
    ]:
        assert reader.post(path, json=payload).status_code == 403


@pytest.mark.parametrize(
    "channel,target",
    [
        ("linkedin", "https://facebook.com/test"),
        ("facebook", "javascript:alert(1)"),
        ("tiktok", "https://127.0.0.1/x"),
        ("instagram", "https://instagram.com.evil.test/a"),
        ("email", "a@example.com?bcc=evil@example.com"),
    ],
)
def test_unsafe_manual_targets(channel, target):
    assert manual_target(channel, target) is None


@pytest.mark.parametrize(
    "channel,target",
    [
        ("linkedin", "https://www.linkedin.com/company/test"),
        ("facebook", "https://facebook.com/test"),
        ("tiktok", "https://www.tiktok.com/@test"),
        ("instagram", "https://instagram.com/test"),
    ],
)
def test_platform_targets(channel, target):
    assert manual_target(channel, target) == target


def test_read_draft_rechecks_explicit_block_without_creating_task(client, db):
    from app.core.models import AuditLog
    from app.modules.sales.models import ChannelEligibility, Eligibility
    from tests.test_auth import make_operator
    from tests.test_users import session

    identity, _, _ = _ready(client, db)
    e = _elig(client, identity, eligibility="unknown").json()
    d = prepare(client, identity)["draft"]
    assert d["blockers"] == []
    before = len(list(db.scalars(select(AuditLog))))
    endpoint = f"/api/communication/drafts/{d['id']}"
    assert client.get(endpoint).json()["blockers"] == []
    row = db.get(ChannelEligibility, uuid.UUID(e["id"]))
    row.eligibility = Eligibility.blocked
    db.commit()
    assert "禁止联系" in str(client.get(endpoint).json()["blockers"])
    row.eligibility = Eligibility.allowed
    db.commit()
    assert client.get(endpoint).json()["blockers"] == []
    assert len(list(db.scalars(select(AuditLog)))) == before
    assert client.get(f"/api/tasks?lead_id={identity}").json() == []
    other = make_operator(db, "unassigned-member")
    other.role = "member"
    db.commit()
    assert session(other).get(endpoint).status_code == 404


def test_auto_selected_contact_reuses_draft_in_batch(client, db):
    lead = setup_lead(client, db)
    contact = _elig(client, lead).json()
    draft = prepare(client, lead)["draft"]
    assert draft["eligibility_id"] == contact["id"]
    assert prepare(client, lead)["draft"]["id"] == draft["id"]
    assert prepare(client, lead, eligibility_id=contact["id"])["draft"]["id"] == draft["id"]


def test_list_query_budget_and_revision(client, db):
    from sqlalchemy import event

    from app.modules.leads.models import Batch, Lead
    from app.modules.sales import overview, summary
    from app.modules.sales.models import Event, EventKind

    setup_lead(client, db)
    upload(client, "b1", "fhrsid,name\n" + "".join(f"{i},Cafe {i}\n" for i in range(10, 41)))
    before = client.get("/api/communication/revision").json()
    stamp = datetime.now(UTC)
    for lid in db.scalars(select(Lead.id)):
        db.add(
            Event(
                lead_id=lid,
                kind=EventKind.note,
                channel="email",
                event_key=f"note:{lid}",
                payload={},
                recorded_by="tester",
                recorded_at=stamp,
                occurred_at=stamp,
            )
        )
    db.commit()
    after = client.get("/api/communication/revision").json()
    assert "revision" in after and after != before and client.get("/api/communication/revision").json() == after
    op = db.scalar(select(Operator).where(Operator.username == "tester"))
    batch = db.scalar(select(Batch).where(Batch.batch_key == "b1"))
    sql = []

    def record(conn, cursor, statement, *args):
        sql.append(statement)

    engine = db.get_bind()
    event.listen(engine, "before_cursor_execute", record)
    try:
        assert len(overview.overview(db=db, op=op, page_size=30)["items"]) == 30
        assert len(sql) <= 20
        sql.clear()
        assert len(summary.per_lead_rows(db, batch)) >= 30
        assert len(sql) <= 12
    finally:
        event.remove(engine, "before_cursor_execute", record)


def test_today_matches_filtered_customers_and_new_reply(client, db):
    from datetime import timedelta

    from app.modules.sales.models import ManualTask

    lid, _, _ = _ready(client, db)
    contact = _elig(client, lid).json()["id"]
    task = activate(client, prepare(client, lid)["draft"]["id"])
    path = "/api/communication"

    def check(focus, expected):
        counts = client.get(path + "/today").json()
        rows = client.get(f"{path}/overview?focus={focus}&page_size=1").json()
        assert counts[focus] == rows["total"] == expected
        if expected:
            assert rows["items"][0]["focus_contact"] == contact

    t = db.get(ManualTask, uuid.UUID(task["task_id"]))
    t.follow_up_at = datetime.now(UTC) - timedelta(days=1)
    db.commit()
    check("pending", 1)
    check("due", 1)
    check("unread", 0)
    assert client.post(f"/api/communication/tasks/{t.id}/manual-open").status_code == 200
    assert client.post(f"/api/tasks/{t.id}/sent", json={"sent_at": datetime.now(UTC).isoformat()}).status_code == 200
    db.refresh(t)
    t.sent_at = datetime.now(UTC) - timedelta(days=8)
    db.commit()
    check("stale", 1)
    check("waiting", 1)
    assert (
        client.post(
            f"/api/leads/{lid}/events",
            json={
                "kind": "reply",
                "channel": "email",
                "event_key": "abc:reply",
                "payload": {"eligibility_id": contact},
            },
        ).status_code
        == 200
    )
    check("unread", 1)
    check("waiting", 0)
    check("stale", 0)
    conv = client.get(f"{path}/conversations/{lid}").json()["items"][0]
    assert (
        client.put(f"{path}/conversations/{lid}/{contact}/read", json={"through": conv["read_through"]}).status_code
        == 200
    )
    check("unread", 0)


def test_batch_preselects_only_usable_number_even_without_recommendation(client, db, monkeypatch):
    from app.modules.sales import contact_ranking

    lead = setup_lead(client, db)
    monkeypatch.setattr(contact_ranking, "stored", lambda *args: {"recommendation": "backup"})
    for number, state, usable in [
        ("+447700900100", "blocked", "valid"),
        ("+447700900101", "allowed", "invalid"),
        ("wrong", "unknown", "unknown"),
        ("+447700900102", "unknown", "unknown"),
    ]:
        result = _elig(client, lead, channel="phone", contact_ref=number, eligibility=state, contact_usable=usable)
        assert result.status_code == 200, result.text
    draft = prepare(client, lead, channel="phone", execution_mode="manual")["draft"]
    assert draft["eligibility_id"] == result.json()["id"]
    assert draft["blockers"] == ["请先填写拨打话术"]
    _elig(client, lead, channel="phone", contact_ref="+447700900103", eligibility="unknown")
    another = prepare(client, lead, channel="phone", execution_mode="manual")["draft"]
    assert another["eligibility_id"] is None


def test_batch_with_multiple_targets_can_choose_another_despite_existing_task(client, db):
    lead, _, _ = _ready(client, db)
    first = _elig(client, lead).json()
    old = prepare(client, lead, eligibility_id=first["id"])["draft"]
    task = activate(client, old["id"])
    second = _elig(client, lead, contact_ref="another@example.org", eligibility="unknown").json()
    item = prepare(client, lead, batch_key="b1")
    assert item.get("draft") and item["draft"]["eligibility_id"] is None, item
    assert prepare(client, lead, eligibility_id=first["id"])["existing_task"]["id"] == task["task_id"]
    assert prepare(client, lead, eligibility_id=second["id"])["draft"]["eligibility_id"] == second["id"]
