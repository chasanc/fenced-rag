"""Housekeeping: python -m app.cleanup (one run), the hourly lifespan loop, or the Vercel Cron route."""

import asyncio
import os

from psycopg_pool import AsyncConnectionPool

from app.db import make_pool

LOCK_ID = 7_301_001  # arbitrary, only has to be the same in every instance


async def run_cleanup(pool: AsyncConnectionPool) -> dict[str, int]:
    """Delete old rate-limit windows, expired admin sessions and (if retention > 0) old query_log rows.

    One transaction under a transaction-level advisory lock (safe behind PgBouncer): if another instance
    holds it, this run does nothing and returns {}. The deletes are idempotent.
    """
    days = int(os.environ.get("QUERY_LOG_RETENTION_DAYS", "90"))
    async with pool.connection() as conn, conn.transaction():
        cur = await conn.execute("SELECT pg_try_advisory_xact_lock(%s)", (LOCK_ID,))
        if not (await cur.fetchone())[0]:  # type: ignore[index]  # SELECT without FROM always returns a row
            return {}
        counts = {
            # 1 day: the admin page shows rate-limit hits for the last 24 h.
            "rate_limits": (
                await conn.execute(
                    "DELETE FROM rate_limits WHERE window_start < now() - interval '1 day'"
                )
            ).rowcount,
            "admin_sessions": (
                await conn.execute(
                    "DELETE FROM admin_sessions WHERE expires_at < now()"
                )
            ).rowcount,
        }
        if days > 0:
            counts["query_log"] = (
                await conn.execute(
                    "DELETE FROM query_log WHERE ts < now() - make_interval(days => %s)",
                    (days,),
                )
            ).rowcount
    return counts


async def cleanup_loop(pool: AsyncConnectionPool, every_s: int = 3600) -> None:
    """Runs at startup, then hourly, until cancelled by the lifespan."""
    while True:
        try:
            print("cleanup:", await run_cleanup(pool))
        except Exception as e:  # noqa: BLE001 (a failed run must not kill the loop)
            print(f"cleanup failed: {e}")
        await asyncio.sleep(every_s)


async def _once() -> None:
    pool = make_pool()
    await pool.open()
    try:
        print(await run_cleanup(pool))
    finally:
        await pool.close()


if __name__ == "__main__":
    asyncio.run(_once())
