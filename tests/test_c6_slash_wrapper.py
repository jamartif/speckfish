"""C6: generated Claude slash commands use an exact, key-scoped wrapper."""
from __future__ import annotations

from speckfish import cli as C
from speckfish import editors as E


def test_claude_template_uses_the_exact_key_rule():
    text = E.claude_command("review", E.STEPS["review"], "speckfish")
    assert "Bash(speckfish slash review:*)" in text
    assert "Bash(speckfish:*)" not in text
    assert "speckfish slash review" in text


def test_slash_review_runs_only_review(tmp_path, monkeypatch):
    seen = []
    monkeypatch.setitem(C.HANDLERS, "review", lambda run: seen.append(run.args.cmd) or C.EXIT_OK)
    assert C.main(["--root", str(tmp_path), "slash", "review", "@.speckfish/input.md"]) == C.EXIT_OK
    assert seen == ["review"]


def test_slash_rejects_unknown_key_and_free_input(tmp_path, capsys):
    assert C.main(["--root", str(tmp_path), "slash", "review", "not-a-file"]) == C.EXIT_ENV
    assert C.main(["--root", str(tmp_path), "slash", "nope"]) == C.EXIT_ENV


def test_review_template_cannot_run_implement(tmp_path):
    text = E.claude_command("review", E.STEPS["review"], "speckfish")
    assert "speckfish slash implement" not in text
    assert "speckfish slash review" in text
