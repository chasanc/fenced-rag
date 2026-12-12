from contextlib import asynccontextmanager

from fastapi import FastAPI, Request

from app.db import make_pool, verify_schema


@asynccontextmanager
async def lifespan(app: FastAPI):
    app.state.pool = make_pool()
    await app.state.pool.open()
    await verify_schema(app.state.pool)
    yield
    await app.state.pool.close()


app = FastAPI(title="fenced-rag", lifespan=lifespan)


@app.get("/health")
async def health(request: Request) -> dict:
    async with request.app.state.pool.connection() as conn:
        await conn.execute("SELECT 1")
    return {"ok": True}
