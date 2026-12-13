"""Which collections a caller may read."""

import os

from fastapi import HTTPException

DEFAULT_PUBLIC_COLLECTIONS = "public"


def public_collections() -> list[str]:
    raw = os.environ.get("PUBLIC_COLLECTIONS", DEFAULT_PUBLIC_COLLECTIONS)
    return [c.strip() for c in raw.split(",") if c.strip()]


async def allowed_for(pool, requested: list[str] | None, is_admin: bool) -> list[str]:
    """Anonymous = PUBLIC_COLLECTIONS; an admin session may pick any existing tiers."""
    if not requested or not is_admin:
        return public_collections()
    async with pool.connection() as conn:
        cur = await conn.execute(
            "SELECT name FROM collections WHERE name = ANY(%s)", (requested,)
        )
        known = {r[0] for r in await cur.fetchall()}
    if unknown := sorted(set(requested) - known):
        raise HTTPException(422, f"unknown collections: {', '.join(unknown)}")
    return requested
