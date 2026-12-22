"""Incremental ingest: python -m app.ingest.run (owner DATABASE_URL, direct)."""

import hashlib
import os
import re
import signal
import sys
import time
from pathlib import Path

from app.access import public_setting
from app.db import FTS_CONFIG, connect, init_schema
from app.ingest.chunk import chunk
from app.ingest.embed import load_embedder
from app.ingest.parsers import MIME, parse
from app.rules import looks_like_injection


def chunk_params() -> tuple[int, int]:
    """CHUNK_SIZE / CHUNK_OVERLAP in characters, validated."""
    try:
        size = int(os.environ.get("CHUNK_SIZE") or 1000)
        overlap = int(os.environ.get("CHUNK_OVERLAP") or 150)
    except ValueError:
        raise RuntimeError("CHUNK_SIZE and CHUNK_OVERLAP must be integers") from None
    if size < 100 or not 0 <= overlap < size:
        raise RuntimeError(
            f"CHUNK_SIZE={size} CHUNK_OVERLAP={overlap}: need size >= 100 and 0 <= overlap < size"
        )
    return size, overlap


def _h16(*parts: str) -> str:
    return hashlib.sha256("\0".join(parts).encode()).hexdigest()[:16]


def doc_id(rel: Path) -> str:
    return _h16(rel.as_posix())


def collection_of(rel: Path) -> str:
    """First folder under SOURCES_DIR, slugged to fit collections.name; top-level files go to 'default'."""
    if len(rel.parts) < 2:
        return "default"
    # The CHECK needs a leading [a-z0-9], so leading "_" and "-" go too ("_Archive" -> "archive").
    slug = re.sub(r"[^a-z0-9_-]+", "-", rel.parts[0].lower()).strip("-").lstrip("_-")
    return slug[:63] or "default"


def check_folders(files: dict[str, Path]) -> None:
    """Abort when slugging would merge two folders, or turn a folder into a public collection."""
    try:
        public = public_setting()
    except ValueError as e:
        raise SystemExit(f"ingest aborted: {e}") from None
    folders: dict[str, str] = {}  # collection -> the folder it came from
    for rel in files.values():
        if len(rel.parts) < 2:
            continue
        folder, coll = rel.parts[0], collection_of(rel)
        if (other := folders.setdefault(coll, folder)) != folder:
            raise SystemExit(
                f"ingest aborted: folders {other!r} and {folder!r} both map to collection {coll!r}; "
                "rename one"
            )
        if coll in public and folder.lower() != coll:
            raise SystemExit(
                f"ingest aborted: folder {folder!r} maps to the public collection {coll!r}; "
                "rename it"
            )


def display_name_of(rel: Path) -> str:
    """The original first-folder name, cut to the display_name CHECK (1..100); top-level files: 'Default'."""
    return rel.parts[0][:100] if len(rel.parts) > 1 else "Default"


def scan(root: Path) -> dict[str, Path]:
    """rel posix path -> relative Path, supported types only."""
    return {
        (rel := p.relative_to(root)).as_posix(): rel
        for p in sorted(root.rglob("*"))
        if p.is_file() and p.suffix.lower() in MIME
    }


def title_of(path: Path) -> str:
    """File name as words ("press-release-2031.md" -> "press release 2031")."""
    return re.sub(r"[-_]+", " ", path.stem).strip()


def file_sha(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def diff(found: dict[str, str], stored: dict[str, str]):
    """found/stored: rel path -> sha256. Returns (new, changed, unchanged, removed) path lists."""
    new = [p for p in found if p not in stored]
    changed = [p for p in found if p in stored and found[p] != stored[p]]
    same = [p for p in found if p in stored and found[p] == stored[p]]
    removed = [p for p in stored if p not in found]
    return new, changed, same, removed


def _vec(v: list[float]) -> str:
    return str(v)  # '[0.1, 0.2]' casts to vector


def ingest_file(conn, embedder, root: Path, rel: Path, sha: str) -> int:
    path = root / rel
    did, coll = doc_id(rel), collection_of(rel)
    size, overlap = chunk_params()
    pieces = [
        (page, t) for page, text in parse(path) for t in chunk(text, size, overlap)
    ]
    for ord_, (_, text) in enumerate(pieces):
        if looks_like_injection(text):  # rule 4: log only, the chunk is still indexed
            print(f"flagged {rel} chunk {ord_}: instruction-like text", file=sys.stderr)
    # The title is indexed (embedding + tsvector) but not stored in chunks.text, so questions that
    # name a document ("the press release") match it; users and the LLM still see the raw chunk.
    indexed = [f"{title_of(path)}\n\n{t}" for _, t in pieces]
    vectors = embedder.embed(indexed) if pieces else []  # outside the transaction
    seen: dict[str, int] = {}
    rows = []
    for ord_, ((page, text), vec, idx) in enumerate(zip(pieces, vectors, indexed)):
        dup = seen[text] = (
            seen.get(text, -1) + 1
        )  # identical text in one doc still gets a unique id
        rows.append(
            (_h16(did, text, str(dup)), did, coll, ord_, page, text, _vec(vec), idx)
        )
    with conn.transaction():
        conn.execute(
            "INSERT INTO collections (name, display_name) VALUES (%s, %s) ON CONFLICT DO NOTHING",
            (coll, display_name_of(rel)),
        )
        conn.execute(
            "INSERT INTO documents (id, path, title, mime, collection, sha256, size_bytes)"
            " VALUES (%s, %s, %s, %s, %s, %s, %s)"
            " ON CONFLICT (id) DO UPDATE SET title = EXCLUDED.title, mime = EXCLUDED.mime,"
            " sha256 = EXCLUDED.sha256, size_bytes = EXCLUDED.size_bytes, ingested_at = now()",
            (
                did,
                rel.as_posix(),
                path.stem,
                MIME[path.suffix.lower()],
                coll,
                sha,
                path.stat().st_size,
            ),
        )
        conn.execute("DELETE FROM chunks WHERE doc_id = %s", (did,))
        with conn.cursor() as cur:
            cur.executemany(
                "INSERT INTO chunks (id, doc_id, collection, ord, page, text, embedding, tsv)"
                f" VALUES (%s, %s, %s, %s, %s, %s, %s::vector, to_tsvector('{FTS_CONFIG}'::regconfig, %s))",
                rows,
            )
    return len(rows)


def fmt_duration(seconds: float) -> str:
    """Seconds -> mm:ss, or h:mm:ss from one hour."""
    m, s = divmod(int(seconds), 60)
    h, m = divmod(m, 60)
    return f"{h}:{m:02}:{s:02}" if h else f"{m:02}:{s:02}"


def run(conn, embedder, root: Path, prune: bool = False) -> str:
    if not root.is_dir():
        raise SystemExit(f"ingest aborted: sources root {root} is not a directory")
    files = scan(root)
    if not files:
        raise SystemExit(f"ingest aborted: no supported files under {root}")
    check_folders(files)
    found = {k: file_sha(root / rel) for k, rel in files.items()}
    stored = dict(conn.execute("SELECT path, sha256 FROM documents").fetchall())
    new, changed, same, removed = diff(found, stored)
    if removed and not prune and len(removed) * 2 > len(stored):
        raise SystemExit(
            f"ingest aborted: {len(removed)} of {len(stored)} stored documents would be removed; "
            "rerun with --prune if intended"
        )
    print(
        f"ingest: {len(files)} files found: {len(new)} new, {len(changed)} changed, "
        f"{len(same)} unchanged (skipped), {len(removed)} to remove",
        file=sys.stderr,
    )
    # Before any embedding: a file moved to a restricted folder must not stay readable at its old path.
    if removed:
        conn.execute(
            "DELETE FROM documents WHERE path = ANY(%s)", (removed,)
        )  # chunks cascade
    chunks = failed = 0
    todo = new + changed
    start = time.monotonic()
    stop = False
    done = 0

    def on_sigint(signum, frame):
        nonlocal stop
        if stop:  # second Ctrl+C: abort as before
            signal.signal(signal.SIGINT, previous)
            signal.default_int_handler(signum, frame)
        stop = True
        print(
            "Ctrl+C: finishing the current file, then stopping (press again to abort now)",
            file=sys.stderr,
        )

    try:
        previous = signal.signal(signal.SIGINT, on_sigint)
    except ValueError:  # not the main thread: run without the handler
        previous = None
    try:
        for done, key in enumerate(todo, 1):
            n, status = 0, "ok"
            try:
                n = ingest_file(conn, embedder, root, files[key], found[key])
                chunks += n
            except Exception as e:  # noqa: BLE001 (one bad file must not abort the run)
                failed += 1
                status = "failed"
                print(f"failed {key}: {e}", file=sys.stderr)
            elapsed = time.monotonic() - start
            print(
                f"[{done}/{len(todo)} {done * 100 // len(todo)}%] {status}  {key}  chunks={n}"
                f"  total_chunks={chunks}  failed={failed}  elapsed={fmt_duration(elapsed)}"
                f"  eta={fmt_duration(elapsed / done * (len(todo) - done))}",
                file=sys.stderr,
            )
            if stop:
                break
    finally:
        if previous is not None:
            signal.signal(signal.SIGINT, previous)
    summary = (
        f"added {len(new)}, updated {len(changed)}, removed {len(removed)}, "
        f"skipped {len(same)}, failed {failed}; {chunks} chunks written"
    )
    if stop:  # removals are already done; the next run embeds the remaining files
        return f"interrupted after {done} of {len(todo)} files; {summary}"
    return summary


LOCK_ID = 727274  # arbitrary; the same on every host so two ingests of one database never overlap


def watch_seconds(args: list[str]) -> int | None:
    """`--watch N`: rerun every N seconds in this process (the model loads once). None = single run."""
    if "--watch" not in args:
        return None
    try:
        n = int(args[args.index("--watch") + 1])
    except (IndexError, ValueError):
        raise SystemExit("usage: --watch SECONDS") from None
    if n < 1:
        raise SystemExit("--watch needs SECONDS >= 1")
    return n


def main() -> None:
    args = sys.argv[1:]
    root = Path(os.environ.get("SOURCES_DIR", "../sources")).resolve()
    size, overlap = chunk_params()  # fail before the model loads
    embedder = load_embedder()
    every = watch_seconds(args)
    with connect() as conn:
        init_schema(conn, embedder.name, embedder.dim, chunking=f"{size}:{overlap}")
        if (
            "--init-only" in args
        ):  # tables only, so the API can start while the real ingest is still to come
            print("schema ready")
            return
        while True:
            # Session lock: released when the connection closes, so a crashed run never blocks the next one.
            if conn.execute("SELECT pg_try_advisory_lock(%s)", (LOCK_ID,)).fetchone()[  # type: ignore[index]  # SELECT without FROM always returns a row
                0
            ]:
                try:
                    summary = run(conn, embedder, root, prune="--prune" in args)
                    print(summary)
                    if summary.startswith(
                        "interrupted"
                    ):  # Ctrl+C: stop, do not wait for the next round
                        return
                except SystemExit as e:
                    if every is None:
                        raise
                    print(e, file=sys.stderr)  # a bad run must not end the schedule
                finally:
                    conn.execute("SELECT pg_advisory_unlock(%s)", (LOCK_ID,))
            else:
                print("ingest: another run holds the lock, skipping", file=sys.stderr)
            if every is None:
                return
            try:
                time.sleep(every)
            except KeyboardInterrupt:  # Ctrl+C while waiting is a normal way to stop
                print("ingest: stopped", file=sys.stderr)
                return


if __name__ == "__main__":
    main()
