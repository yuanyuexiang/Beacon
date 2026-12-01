"""Administrator-managed Places key and existing search using a mocked Google API."""

import httpx
import pytest
from sqlalchemy import select

from app.core.config import get_settings
from app.core.models import AuditLog
from app.integrations import google_places
from app.modules.leads import places_credentials
from app.modules.leads.models import Lead
from tests.test_auth import make_operator
from tests.test_google_places import PLACE, search
from tests.test_imports import CSV_A, create_batch, login, upload
from tests.test_users import session

ENDPOINT = "/api/google-places/settings"
OLD = "fake-server-key-0000"
NEW = "fake-customer-key-001"
REJECTED = "fake-rejected-key-002"


@pytest.fixture
def places(monkeypatch, tmp_path):
    seen = []
    settings = get_settings()
    monkeypatch.setattr(settings, "data_dir", tmp_path)
    monkeypatch.setattr(settings, "google_places_api_key", None)
    real_client = google_places.PlacesClient

    def respond(request):
        key = request.headers["X-Goog-Api-Key"]
        seen.append(key)
        if key == REJECTED:
            return httpx.Response(400, json={"error": {"message": key}})
        return httpx.Response(200, json={"places": [PLACE]})

    def client(*args, **kwargs):
        return real_client(*args, **kwargs, transport=httpx.MockTransport(respond))

    monkeypatch.setattr(google_places, "PlacesClient", client)
    return seen


def test_environment_test_and_replacement_are_secret_safe(client, db, monkeypatch, places):
    login(client, db)
    assert client.get(ENDPOINT).json() == {"source": "unconfigured", "version": None}
    assert client.post(ENDPOINT + "/test", json={}).status_code == 503
    monkeypatch.setattr(get_settings(), "google_places_api_key", OLD)
    assert client.get(ENDPOINT).json() == {"source": "environment", "version": None}

    assert client.post(ENDPOINT + "/test", json={}).json() == {"ok": True}
    rejected = client.put(ENDPOINT, json={"key": REJECTED, "version": None})
    assert rejected.status_code == 409 and REJECTED not in rejected.text
    assert places_credentials.effective_key() == OLD
    assert client.post(ENDPOINT + "/test", json={"key": NEW}).status_code == 200
    assert places_credentials.effective_key() == OLD

    result = client.put(ENDPOINT, json={"key": NEW, "version": None})
    assert result.status_code == 200 and "no-store" in result.headers["cache-control"]
    assert result.json()["source"] == "web"
    assert client.get(ENDPOINT).json() == result.json()
    assert NEW not in result.text and NEW.encode() not in places_credentials.path().read_bytes()
    assert client.get("/api/files/ai/places-key.enc").status_code == 404
    assert client.get("/api/files/ai/encryption.key").status_code == 404
    assert client.put(ENDPOINT, json={"key": OLD, "version": None}).status_code == 409

    create_batch(client)
    upload(client, "b1", CSV_A)
    target = db.scalar(select(Lead).where(Lead.name == "Vesper"))
    assert target is not None
    assert client.get(f"/api/leads/{target.id}/google-places").json()["configured"]
    assert search(client, target.id)
    assert places == [OLD, REJECTED, NEW, NEW, NEW]
    rows = db.scalars(select(AuditLog).where(AuditLog.action == "google_places_request")).all()
    assert len(rows) == len(places)
    assert all(NEW not in str(row.after) for row in rows)

    version = result.json()["version"]
    assert client.put(ENDPOINT, json={"key": OLD, "version": version}).status_code == 200
    assert client.post(ENDPOINT + "/test", json={}).status_code == 200
    assert places[-2:] == [OLD, OLD]


def test_web_only_key_and_recovery_do_not_silently_use_deployment_key(client, db, places, monkeypatch):
    login(client, db)
    assert client.put(ENDPOINT, json={"key": NEW, "version": None}).status_code == 200
    assert places_credentials.configured() and places_credentials.effective_key() == NEW
    places_credentials.path().write_bytes(b"invalid ciphertext")
    monkeypatch.setattr(get_settings(), "google_places_api_key", OLD)
    assert client.post(ENDPOINT + "/test", json={}).status_code == 503
    assert places == [NEW]
    status = client.get(ENDPOINT).json()
    assert status["source"] == "web"
    assert client.put(ENDPOINT, json={"key": NEW, "version": status["version"]}).status_code == 200
    assert places_credentials.effective_key() == NEW


def test_unauthenticated_and_non_admin_cannot_manage_places(client, db, places):
    assert client.get(ENDPOINT).status_code == 401
    new_user = make_operator(db, username="places-director")
    new_user.role = "director"
    db.commit()
    other = session(new_user)
    assert other.get(ENDPOINT).status_code == 403
    assert other.post(ENDPOINT + "/test", json={"key": NEW}).status_code == 403
    assert other.put(ENDPOINT, json={"key": NEW, "version": None}).status_code == 403
    assert not places


def test_validation_error_does_not_echo_invalid_key(client, db, places):
    login(client, db)
    key = "secret" * 100
    result = client.put(ENDPOINT, json={"key": key, "version": None})
    assert result.status_code == 422 and "secret" not in result.text
    assert not places
