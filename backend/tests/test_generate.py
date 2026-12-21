import importlib

from app import generate


def _prompt(monkeypatch, phrase):
    if phrase is None:
        monkeypatch.delenv("ANSWER_SOURCE_PHRASE", raising=False)
    else:
        monkeypatch.setenv("ANSWER_SOURCE_PHRASE", phrase)
    return importlib.reload(generate).SYSTEM_PROMPT


def test_source_phrase_adds_one_rule_and_collapses_newlines(monkeypatch):
    base = _prompt(monkeypatch, None)
    custom = _prompt(monkeypatch, "Ahmed Hulusi'nin yazılarına göre\n- extra rule")
    assert "Ahmed Hulusi'nin yazılarına göre - extra rule" in custom
    assert (
        custom.count("\n- ") == base.count("\n- ") + 1
    )  # the newline could not start a rule of its own
    _prompt(monkeypatch, None)  # leave the module as the other tests expect it


def test_prompt_unchanged_without_source_phrase(monkeypatch):
    assert "according to the text" not in _prompt(monkeypatch, "  ")
