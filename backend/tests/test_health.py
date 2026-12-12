from fastapi.testclient import TestClient

from app import api


class _Conn:
    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False

    def execute(self, sql):
        assert sql == "SELECT 1"


def test_health_ok(monkeypatch):
    monkeypatch.setattr(api, "connect", lambda: _Conn())
    r = TestClient(api.app).get("/health")
    assert r.status_code == 200 and r.json() == {"ok": True}
