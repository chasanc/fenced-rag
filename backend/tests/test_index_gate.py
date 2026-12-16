"""The API starts without an index (ingest runs separately) and answers 503 until it exists."""

import asyncio
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient

from app import api
from app.db import NoSchema
from app.ingest.run import watch_seconds


def _state(ready=False):
    return SimpleNamespace(
        index_ready=ready, pool=None, embedder=SimpleNamespace(name="m", dim=4)
    )


def _raise(exc):
    async def f(*_):
        raise exc

    return f


async def _ok(*_):
    return None


def test_ensure_index_waits_for_the_schema(monkeypatch):
    st = _state()
    monkeypatch.setattr(api, "verify_schema", _raise(NoSchema("no schema yet")))
    assert asyncio.run(api.ensure_index(st)) is False
    assert st.index_ready is False
    monkeypatch.setattr(api, "verify_schema", _ok)
    monkeypatch.setattr(api, "verify_index", _ok)
    assert asyncio.run(api.ensure_index(st)) is True
    assert st.index_ready is True


def test_ensure_index_still_refuses_a_mismatch(monkeypatch):
    monkeypatch.setattr(api, "verify_schema", _ok)
    monkeypatch.setattr(api, "verify_index", _raise(RuntimeError("embedder differs")))
    with pytest.raises(RuntimeError, match="embedder differs"):
        asyncio.run(api.ensure_index(_state()))


@pytest.mark.parametrize("path", ["/api/chat", "/api/documents", "/api/admin/login"])
def test_gate_returns_503_until_ingested(monkeypatch, path):
    monkeypatch.setattr(api.app.state, "index_ready", False, raising=False)
    monkeypatch.setattr(api.app.state, "pool", None, raising=False)
    monkeypatch.setattr(api.app.state, "embedder", _state().embedder, raising=False)
    monkeypatch.setattr(api, "verify_schema", _raise(NoSchema("no schema yet")))
    r = TestClient(api.app).post(path, json={})
    assert r.status_code == 503
    assert "not built yet" in r.json()["detail"]


def test_gate_reports_a_mismatch_as_503(monkeypatch):
    monkeypatch.setattr(api.app.state, "index_ready", False, raising=False)
    monkeypatch.setattr(api.app.state, "pool", None, raising=False)
    monkeypatch.setattr(api.app.state, "embedder", _state().embedder, raising=False)
    monkeypatch.setattr(api, "verify_schema", _ok)
    monkeypatch.setattr(api, "verify_index", _raise(RuntimeError("embedder differs")))
    r = TestClient(api.app).post("/api/chat", json={})
    assert r.status_code == 503
    assert "does not match" in r.json()["detail"]


def test_watch_seconds():
    assert watch_seconds(["--prune"]) is None
    assert watch_seconds(["--watch", "600"]) == 600
    for bad in (["--watch"], ["--watch", "x"], ["--watch", "0"]):
        with pytest.raises(SystemExit):
            watch_seconds(bad)
