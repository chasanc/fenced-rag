"""Which collections a caller may read."""

import os

from fastapi import HTTPException

DEFAULT_PUBLIC_COLLECTIONS = "public"
WILDCARD = "*"  # only ever the whole value; never a collection name


def public_setting() -> list[str]:
    """The parsed PUBLIC_COLLECTIONS: names, or exactly ["*"]. Raises ValueError on a mixed list."""
    raw = os.environ.get("PUBLIC_COLLECTIONS", DEFAULT_PUBLIC_COLLECTIONS)
    names = [c.strip() for c in raw.split(",") if c.strip()]
    if WILDCARD in names and names != [WILDCARD]:
        raise ValueError(
            f"PUBLIC_COLLECTIONS: '{WILDCARD}' must be the whole value, not part of a list"
        )
    return names


async def public_collections(pool) -> list[str]:
    """What anonymous callers may read. `*` is resolved against the DB on every call, so new
    folders show up without a restart; a DB error propagates (fail closed), none found = []."""
    names = public_setting()
    if names != [WILDCARD]:
        return names
    async with pool.connection() as conn:
        cur = await conn.execute("SELECT name FROM collections ORDER BY name")
        return [r[0] for r in await cur.fetchall()]


async def allowed_for(pool, requested: list[str] | None, is_admin: bool) -> list[str]:
    """Anonymous = PUBLIC_COLLECTIONS; an admin session may pick any existing tiers."""
    if not requested or not is_admin:
        return await public_collections(pool)
    async with pool.connection() as conn:
        cur = await conn.execute(
            "SELECT name FROM collections WHERE name = ANY(%s)", (requested,)
        )
        known = {r[0] for r in await cur.fetchall()}
    if unknown := sorted(set(requested) - known):
        raise HTTPException(422, f"unknown collections: {', '.join(unknown)}")
    return requested
