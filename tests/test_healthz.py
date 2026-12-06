import json


def test_healthy(client):
    resp = client.get("/healthz")
    assert resp.status_code == 200
    body = json.loads(resp.data)
    assert body["status"] == "ok" and body["database"] == "ok"
    assert body["scheduler"] in ("running", "stopped", "disabled")


def test_is_not_redirected_to_a_language_path(client):
    assert client.get("/healthz").status_code == 200


def test_not_cached(client):
    assert client.get("/healthz").headers["Cache-Control"] == "no-store"


def test_head_request_works(client):
    assert client.head("/healthz").status_code == 200


def test_never_rate_limited(app, client):
    from core import limiter
    limiter.enabled = True
    try:
        codes = {client.get("/healthz").status_code for _ in range(70)}
    finally:
        limiter.enabled = False
    assert codes == {200}


def test_reports_database_failure_with_503(client, monkeypatch):
    import sqlite3

    import core

    def broken(*args, **kwargs):
        raise sqlite3.OperationalError("unable to open database file")

    monkeypatch.setattr(core, "connect_db", broken)
    resp = client.get("/healthz")
    assert resp.status_code == 503
    body = json.loads(resp.data)
    assert body["status"] == "error" and body["database"] == "error"
    assert "unable to open" not in resp.get_data(as_text=True)
