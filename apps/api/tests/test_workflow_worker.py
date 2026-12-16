import uuid

from app.modules.leads import workflows
from app.modules.leads.worker import tick
from tests.test_imports import create_batch, login


def test_explicit_queue_survives_page_and_process_and_cancel(client, db, monkeypatch):
    login(client, db)
    create_batch(client)
    task = client.post("/api/batches/b1/workflow", json={}).json()
    assert tick(db) is False  # Historical/not-yet-submitted work never starts itself.
    calls = []

    def advance(db, batch, row):
        calls.append(row.id)
        row.step += 1
        row.status = "completed"
        workflows.save_progress(db, row)
        return row

    monkeypatch.setattr(workflows, "advance", advance)
    url = f"/api/batches/b1/workflow/{task['id']}"
    assert client.post(url + "/resume").status_code == 200
    row = db.get(workflows.Workflow, uuid.UUID(task["id"]))
    row.status = "running"  # Interrupted old process; database lock was released.
    db.commit()
    assert tick(db) is True
    assert tick(db) is False
    assert len(calls) == 1
    task2 = client.post("/api/batches/b1/workflow", json={}).json()
    url2 = f"/api/batches/b1/workflow/{task2['id']}"
    client.post(url2 + "/resume")
    assert client.post(url2 + "/cancel").json()["status"] == "cancelled"
    assert tick(db) is False
    assert client.post(url2 + "/resume").json()["status"] == "cancelled"


def test_failed_worker_needs_explicit_retry(client, db, monkeypatch):
    login(client, db)
    create_batch(client)
    task = client.post("/api/batches/b1/workflow", json={}).json()
    url = f"/api/batches/b1/workflow/{task['id']}/resume"
    client.post(url)

    def fail(db, batch, row):
        row.status = "failed"
        row.error = "network"
        workflows.save_progress(db, row)
        return row

    monkeypatch.setattr(workflows, "advance", fail)
    assert tick(db)
    assert not tick(db)
    resumed = client.post(url).json()
    assert resumed["params"]["retry_requested"] is True
    assert tick(db)


def test_workflow_usage_isolated_and_counts_only_reported_tokens():
    from app.integrations.ai_observation import count_usage, current_usage, track_workflow

    with track_workflow(None):
        count_usage({"usage": {"total_tokens": 9, "input_tokens": 3, "output_tokens": 6}, "status": "succeeded"})
        saved = current_usage()
        assert saved == {"calls": 1, "failed": 0, "tokens": 9, "reported": 1}
    assert current_usage() is None
    with track_workflow(saved):
        count_usage({"usage": {"prompt_tokens": 1, "completion_tokens": 4}, "status": "succeeded"})
        count_usage({"usage": None, "status": "failed"})
        assert current_usage() == {"calls": 3, "failed": 1, "tokens": 14, "reported": 2}
        assert saved["calls"] == 1


def test_usage_persisted_to_workflow_and_history(client, db, monkeypatch):
    from app.integrations.ai_observation import observe
    from app.modules.leads import source_sync

    login(client, db)
    create_batch(client)
    task = client.post("/api/batches/b1/workflow", json={"phase": "review"}).json()

    def fake_sync(*_):
        with observe("test", "fake", "local") as row:
            row["usage"] = {"total_tokens": 23}
        return {"done": False, "processed": ["a"], "remaining": 5}

    monkeypatch.setattr(source_sync, "advance", fake_sync)
    assert client.post(f"/api/batches/b1/workflow/{task['id']}/resume").status_code == 200
    assert tick(db)
    task = client.get("/api/batches/b1/workflow").json()
    assert task["params"]["ai_usage"] == {"calls": 1, "failed": 0, "reported": 1, "tokens": 23}
    assert task["results"][0]["eta_seconds"] >= 1
    history = client.get("/api/batches/b1/enrichment-history").json()
    assert history[0]["ai_usage"] == task["params"]["ai_usage"]
