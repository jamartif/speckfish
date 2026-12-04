"""The `use` command lists and switches SpecKit's active feature."""
from __future__ import annotations

import io
import json
import sys
from pathlib import Path

import pytest

from speckfish import cli as C
from speckfish import steps as S
from speckfish.config import Config


def _features(root: Path, *names: str) -> None:
    for name in names:
        feature = root / "specs" / name
        feature.mkdir(parents=True)
        (feature / "spec.md").write_text("# spec\n", encoding="utf-8")


class _TTY(io.StringIO):
    def isatty(self) -> bool:
        return True


class _NoTTY(io.StringIO):
    def isatty(self) -> bool:
        return False


def test_use_feature_sets_the_active_feature(tmp_path, capsys):
    _features(tmp_path, "001-a", "002-b", "003-c")

    assert C.main(["--root", str(tmp_path), "use", "002"]) == C.EXIT_OK

    assert "active feature: 002-b" in capsys.readouterr().out
    assert S.active_feature(Config.load(tmp_path)).name == "002-b"


def test_use_without_tty_prints_the_feature_list(tmp_path, monkeypatch, capsys):
    _features(tmp_path, "001-a", "002-b")
    cfg = Config.load(tmp_path)
    S.set_active_feature(cfg, tmp_path / "specs" / "002-b")
    monkeypatch.setattr(sys, "stdin", _NoTTY())
    monkeypatch.setattr("builtins.input", lambda prompt="": pytest.fail("input must not block"))

    assert C.main(["--root", str(tmp_path), "use"]) == C.EXIT_OK

    out = capsys.readouterr().out
    assert "1. 001-a" in out and "2. 002-b" in out and "(active)" in out


def test_use_with_tty_stdin_but_piped_stdout_prints_the_list(tmp_path, monkeypatch, capsys):
    _features(tmp_path, "001-a", "002-b")
    cfg = Config.load(tmp_path)
    S.set_active_feature(cfg, tmp_path / "specs" / "002-b")
    monkeypatch.setattr(sys, "stdin", _TTY())
    monkeypatch.setattr("builtins.input", lambda prompt="": pytest.fail("input must not block"))

    assert C.main(["--root", str(tmp_path), "use"]) == C.EXIT_OK

    out = capsys.readouterr().out
    assert "1. 001-a" in out and "2. 002-b" in out and "(active)" in out


def test_use_json_lists_features_without_prompting(tmp_path, monkeypatch, capsys):
    _features(tmp_path, "001-a", "002-b")
    cfg = Config.load(tmp_path)
    S.set_active_feature(cfg, tmp_path / "specs" / "001-a")
    monkeypatch.setattr(sys, "stdin", _TTY())
    monkeypatch.setattr("builtins.input", lambda prompt="": pytest.fail("input must not block"))

    assert C.main(["--root", str(tmp_path), "--json", "use"]) == C.EXIT_OK

    data = json.loads(capsys.readouterr().out)
    assert data["active"] == "001-a"
    assert [row["name"] for row in data["features"]] == ["001-a", "002-b"]


def test_use_with_tty_selects_by_number(tmp_path, monkeypatch):
    _features(tmp_path, "001-a", "002-b")
    cfg = Config.load(tmp_path)
    S.set_active_feature(cfg, tmp_path / "specs" / "001-a")
    monkeypatch.setattr(sys, "stdin", _TTY())
    stdout = _TTY()
    monkeypatch.setattr(sys, "stdout", stdout)
    prompts: list[str] = []

    def answer(prompt: str = "") -> str:
        prompts.append(prompt)
        return "2"

    monkeypatch.setattr("builtins.input", answer)
    assert C.main(["--root", str(tmp_path), "use"]) == C.EXIT_OK

    assert "Feature number or name" in prompts[0]
    assert S.active_feature(Config.load(tmp_path)).name == "002-b"
    assert "active feature: 002-b" in stdout.getvalue()


def test_use_with_tty_and_enter_cancels_without_changing(tmp_path, monkeypatch):
    _features(tmp_path, "001-a", "002-b")
    cfg = Config.load(tmp_path)
    S.set_active_feature(cfg, tmp_path / "specs" / "001-a")
    monkeypatch.setattr(sys, "stdin", _TTY())
    monkeypatch.setattr(sys, "stdout", _TTY())
    monkeypatch.setattr("builtins.input", lambda prompt="": "")

    assert C.main(["--root", str(tmp_path), "use"]) == C.EXIT_OK

    assert S.active_feature(Config.load(tmp_path)).name == "001-a"


def test_use_unknown_feature_fails_and_keeps_the_active_one(tmp_path, capsys):
    _features(tmp_path, "001-a", "002-b")
    cfg = Config.load(tmp_path)
    S.set_active_feature(cfg, tmp_path / "specs" / "001-a")

    assert C.main(["--root", str(tmp_path), "use", "999"]) == C.EXIT_ENV

    assert "feature not found" in capsys.readouterr().out
    assert S.active_feature(Config.load(tmp_path)).name == "001-a"
