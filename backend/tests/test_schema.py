import asyncio
from contextlib import asynccontextmanager

import pytest

from app import db


class _Res:
    def __init__(self, row):
        self.row = row

    def fetchone(self):
        return self.row


class FakeConn:
    """Just enough of a connection for init_schema: `meta` is None until the DDL has run."""

    def __init__(self, meta=None):
        self.meta, self.ddl = meta, None

    def execute(self, sql, params=None):
        if "to_regclass" in sql:
            return _Res(("meta",) if self.meta is not None else (None,))
        if "CREATE EXTENSION" in sql:
            self.ddl = sql
            self.meta = {} if self.meta is None else self.meta
            return _Res(None)
        if sql.startswith("INSERT INTO meta"):
            self.meta.setdefault(*params)
            return _Res(None)
        key = params[0] if params else "schema_version"
        v = self.meta.get(key)
        return _Res((v,) if v is not None else None)


def test_init_schema_substitutes_dim_and_fts_and_writes_meta():
    conn = FakeConn()
    db.init_schema(conn, "m", 384)
    assert "vector(384)" in conn.ddl and "'english'::regconfig" in conn.ddl
    assert "{dim}" not in conn.ddl and "{fts}" not in conn.ddl
    assert conn.meta == {
        "schema_version": str(db.SCHEMA_VERSION),
        "embedder": "m:384",
        "fts_config": "english",
    }


def test_init_schema_is_repeatable():
    conn = FakeConn()
    db.init_schema(conn, "m", 384)
    db.init_schema(conn, "m", 384)


def test_init_schema_refuses_other_version_before_ddl():
    conn = FakeConn({"schema_version": "0"})
    with pytest.raises(RuntimeError, match="schema_version.*bootstrap.sql"):
        db.init_schema(conn, "m", 384)
    assert conn.ddl is None


def test_init_schema_refuses_other_embedder():
    conn = FakeConn()
    db.init_schema(conn, "m", 384)
    with pytest.raises(RuntimeError, match="embedder"):
        db.init_schema(conn, "other", 384)


class _APool:
    def __init__(self, version):
        self.version = version

    @asynccontextmanager
    async def connection(self):
        version = self.version

        class C:
            async def execute(self, sql):
                class Cur:
                    async def fetchone(self):
                        return (version,) if version else None

                return Cur()

        yield C()


def test_verify_schema():
    asyncio.run(db.verify_schema(_APool(str(db.SCHEMA_VERSION))))
    with pytest.raises(RuntimeError, match="bootstrap.sql"):
        asyncio.run(db.verify_schema(_APool("0")))
    with pytest.raises(RuntimeError, match="no schema yet.*make ingest"):
        asyncio.run(db.verify_schema(_APool(None)))
