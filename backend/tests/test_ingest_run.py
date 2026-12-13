import hashlib
from pathlib import Path

import pytest

from app.db import SCHEMA_VERSION
from app.ingest.run import (
    collection_of,
    diff,
    display_name_of,
    doc_id,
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


def test_display_name_is_original_folder_truncated():
    assert display_name_of(Path("top.md")) == "Default"
    assert display_name_of(Path("My Docs!/a.md")) == "My Docs!"
    assert display_name_of(Path(f"{'x' * 150}/a.md")) == "x" * 100


def test_title_is_file_name_as_words():
    assert title_of(Path("public/press-release-2031.md")) == "press release 2031"
    assert title_of(Path("a_b--c.PDF")) == "a b c"


def test_schema_version_bumped_so_old_indexes_must_be_rebuilt():
    assert SCHEMA_VERSION >= 3  # v1 embedded bare chunk text, v2 lacked the 'injection' refusal reason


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
    """Stub connection: only the documents listing; fails the test on any other SQL."""

    def __init__(self, stored):
        self.stored = stored

    def execute(self, sql, *a):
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
