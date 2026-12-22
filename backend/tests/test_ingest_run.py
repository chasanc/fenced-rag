import hashlib
import os
import signal
from pathlib import Path

import pytest

from app.db import SCHEMA_VERSION
from app.ingest.run import (
    check_folders,
    collection_of,
    diff,
    display_name_of,
    doc_id,
    fmt_duration,
    run,
    scan,
    title_of,
)


def test_doc_id_depends_only_on_relative_path():
    assert doc_id(Path("a/b.md")) == doc_id(Path("a/b.md"))
    assert doc_id(Path("a/b.md")) != doc_id(Path("a/c.md"))
    assert len(doc_id(Path("x.md"))) == 16


def test_collection_from_first_folder():
    assert collection_of(Path("top.md")) == "default"
    assert collection_of(Path("hr/policies/leave.md")) == "hr"
    assert collection_of(Path("My Docs!/a.md")) == "my-docs"
    assert collection_of(Path("!!!/a.md")) == "default"
    assert (
        collection_of(Path("_Archive/a.md")) == "archive"
    )  # leading "_" violates the CHECK
    assert collection_of(Path("___/a.md")) == "default"


@pytest.mark.parametrize(
    "public, folders, message",
    [
        ("public", ["hr", "HR!"], "both map to collection 'hr'"),
        ("public", ["x" * 63 + "a", "x" * 63 + "b"], "both map to collection"),
        ("public", ["_public"], "public collection 'public'"),
        ("public", [".public"], "public collection 'public'"),
        ("public", ["Public!"], "public collection 'public'"),
        ("public,default", ["!!!"], "public collection 'default'"),
        ("public,*", ["hr"], "must be the whole value"),
        ("*", ["a b", "a-b"], "both map to collection 'a-b'"),
    ],
)
def test_run_aborts_before_any_write_on_unsafe_folder_names(
    tmp_path, monkeypatch, public, folders, message
):
    monkeypatch.setenv("PUBLIC_COLLECTIONS", public)
    for name in folders:
        (tmp_path / name).mkdir()
        (tmp_path / name / "a.md").write_text("x")
    conn = _Conn({"gone.md": "1"})
    with pytest.raises(SystemExit, match=message):
        run(conn, None, tmp_path, prune=True)
    assert conn.deleted == []


@pytest.mark.parametrize(
    "public, folders",
    [
        ("public", ["Public", "My Docs!", "_Archive", "!!!"]),
        ("*", ["_public", "Public!x"]),
    ],
)
def test_check_folders_accepts_safe_names(monkeypatch, public, folders):
    monkeypatch.setenv("PUBLIC_COLLECTIONS", public)
    check_folders({f: Path(f) / "a.md" for f in folders})


def test_display_name_is_original_folder_truncated():
    assert display_name_of(Path("top.md")) == "Default"
    assert display_name_of(Path("My Docs!/a.md")) == "My Docs!"
    assert display_name_of(Path(f"{'x' * 150}/a.md")) == "x" * 100


def test_title_is_file_name_as_words():
    assert title_of(Path("public/press-release-2031.md")) == "press release 2031"
    assert title_of(Path("a_b--c.PDF")) == "a b c"


def test_schema_version_bumped_so_old_indexes_must_be_rebuilt():
    assert (
        SCHEMA_VERSION >= 3
    )  # v1 embedded bare chunk text, v2 lacked the 'injection' refusal reason


def test_scan_skips_unsupported_types(tmp_path):
    (tmp_path / "a.md").write_text("x")
    (tmp_path / "img.png").write_bytes(b"x")
    (tmp_path / "sub").mkdir()
    (tmp_path / "sub" / "b.TXT").write_text("x")
    assert set(scan(tmp_path)) == {"a.md", "sub/b.TXT"}


def test_diff_classifies_new_changed_unchanged_removed():
    found = {"new": "1", "chg": "2b", "same": "3"}
    stored = {"chg": "2a", "same": "3", "gone": "4"}
    assert diff(found, stored) == (["new"], ["chg"], ["same"], ["gone"])


class _Conn:
    """Stub connection: documents listing and removal; fails the test on any other SQL."""

    def __init__(self, stored):
        self.stored = stored
        self.deleted: list[str] = []

    def execute(self, sql, *a):
        if sql.startswith("DELETE FROM documents"):
            self.deleted += a[0][0]
            return None
        assert sql.startswith("SELECT path"), sql
        return type("R", (), {"fetchall": lambda s: list(self.stored.items())})()


def test_run_aborts_on_missing_or_empty_root(tmp_path):
    with pytest.raises(SystemExit, match="not a directory"):
        run(_Conn({}), None, tmp_path / "nope")
    with pytest.raises(SystemExit, match="no supported files"):
        run(_Conn({"a.md": "1"}), None, tmp_path)


def test_run_aborts_when_most_documents_would_be_removed(tmp_path):
    (tmp_path / "keep.md").write_text("x")
    sha = hashlib.sha256(b"x").hexdigest()
    stored = {"keep.md": sha, "a.md": "1", "b.md": "2"}
    with pytest.raises(SystemExit, match="--prune"):
        run(_Conn(stored), None, tmp_path)


def test_run_removes_first_and_stops_after_current_file_on_ctrl_c(
    tmp_path, monkeypatch
):
    for name in ("a.md", "b.md", "s1.md", "s2.md"):
        (tmp_path / name).write_text("x")
    sha = hashlib.sha256(b"x").hexdigest()
    stored = {
        "s1.md": sha,
        "s2.md": sha,
        "gone.md": "1",
    }
    conn = _Conn(stored)
    ingested = []

    def fake_ingest(_, embedder, root, rel, sha):
        assert conn.deleted == ["gone.md"]  # removed before anything is embedded
        ingested.append(rel.name)
        os.kill(os.getpid(), signal.SIGINT)  # handler only sets the flag
        return 1

    monkeypatch.setattr("app.ingest.run.ingest_file", fake_ingest)
    before = signal.getsignal(signal.SIGINT)
    summary = run(conn, None, tmp_path)
    assert ingested == ["a.md"]
    assert summary.startswith("interrupted after 1 of 2 files; ")
    assert signal.getsignal(signal.SIGINT) is before


def test_fmt_duration():
    assert fmt_duration(0) == "00:00"
    assert fmt_duration(65.9) == "01:05"
    assert fmt_duration(3599) == "59:59"
    assert fmt_duration(3661) == "1:01:01"


def test_run_prints_header_and_one_progress_line_per_file(
    tmp_path, monkeypatch, capsys
):
    (tmp_path / "a.md").write_text("x")
    (tmp_path / "b.md").write_text("y")

    def fake_ingest(conn, embedder, root, rel, sha):
        if rel.name == "b.md":
            raise ValueError("boom")
        return 3

    monkeypatch.setattr("app.ingest.run.ingest_file", fake_ingest)
    summary = run(_Conn({}), None, tmp_path)
    err = capsys.readouterr().err.splitlines()
    assert (
        err[0]
        == "ingest: 2 files found: 2 new, 0 changed, 0 unchanged (skipped), 0 to remove"
    )
    assert "failed b.md: boom" in err
    assert sum(l.startswith("[") for l in err) == 2
    assert any(l.startswith("[1/2 50%] ok  a.md  chunks=3") for l in err)
    assert any(
        l.startswith("[2/2 100%] failed  b.md  chunks=0") and "failed=1" in l
        for l in err
    )
    assert summary.endswith("failed 1; 3 chunks written")
