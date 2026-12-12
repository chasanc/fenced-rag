from contextlib import asynccontextmanager

from fastapi.testclient import TestClient

from app import api


class _Conn:
    async def execute(self, sql):
        assert sql == "SELECT 1"


class _Pool:
    @asynccontextmanager
    async def connection(self):
        yield _Conn()


def test_health_ok():
    api.app.state.pool = (
        _Pool()
    )  # TestClient without `with` skips the lifespan, so no real DB
    r = TestClient(api.app).get("/api/health")
    assert r.status_code == 200 and r.json() == {"ok": True}
