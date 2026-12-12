from fastapi import FastAPI

from app.db import connect

app = FastAPI(title="fenced-rag")


@app.get("/health")
def health() -> dict:
    with connect() as conn:
        conn.execute("SELECT 1")
    return {"ok": True}
