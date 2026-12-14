import asyncio
from contextlib import asynccontextmanager

import pytest

from app import access, api


class _Pool:
    def __init__(self, names=(), fail=False):
        self.names, self.fail, self.queries = names, fail, []

    @asynccontextmanager
    async def connection(self):
        pool = self

        class Cur:
            async def fetchall(self):
                return [(n,) for n in pool.names]

        class Conn:
            async def execute(self, sql, params=None):
                pool.queries.append(sql)
                if pool.fail:
                    raise RuntimeError("db down")
                return Cur()

        yield Conn()


def anon(pool):
    return asyncio.run(access.allowed_for(pool, None, False))


def test_default_and_lists_never_touch_the_db(monkeypatch):
    pool = _Pool(["secret"])
    monkeypatch.delenv("PUBLIC_COLLECTIONS", raising=False)
    assert anon(pool) == ["public"]
    monkeypatch.setenv("PUBLIC_COLLECTIONS", "a, b")
    assert anon(pool) == ["a", "b"]
    assert pool.queries == []


@pytest.mark.parametrize("value", ["*", " * "])
def test_wildcard_resolves_against_the_db_each_time(monkeypatch, value):
    monkeypatch.setenv("PUBLIC_COLLECTIONS", value)
    pool = _Pool(["exec", "public"])
    assert anon(pool) == ["exec", "public"]
    pool.names = ["exec", "new", "public"]  # ingested later, no restart
    assert anon(pool) == ["exec", "new", "public"]


def test_wildcard_fails_closed(monkeypatch):
    monkeypatch.setenv("PUBLIC_COLLECTIONS", "*")
    assert anon(_Pool([])) == []  # empty means no access, not "no filter"
    with pytest.raises(RuntimeError):
        anon(_Pool(fail=True))


@pytest.mark.parametrize("value", ["a,*", "*,a", "*,*"])
def test_wildcard_mixed_with_names_is_rejected(monkeypatch, value):
    monkeypatch.setenv("PUBLIC_COLLECTIONS", value)
    with pytest.raises(ValueError, match="whole value"):
        access.public_setting()
    monkeypatch.setenv("IP_HASH_KEY", "k")
    monkeypatch.setenv("APP_DATABASE_URL", "postgresql://x")
    with pytest.raises(ValueError, match="whole value"):
        api.check_env()


@pytest.mark.parametrize("value, warns", [("*", True), ("public", False)])
def test_check_env_warns_loudly_on_wildcard(monkeypatch, caplog, value, warns):
    monkeypatch.setenv("IP_HASH_KEY", "k")
    monkeypatch.setenv("APP_DATABASE_URL", "postgresql://x")
    monkeypatch.setenv("PUBLIC_COLLECTIONS", value)
    with caplog.at_level("WARNING", logger="fenced-rag"):
        api.check_env()
    assert ("EVERY collection is readable without login" in caplog.text) is warns
