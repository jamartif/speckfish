"""C1: shell access is opt-in per exact step kind, with Claude profiles and Codex limited to implement."""
from __future__ import annotations

import json
import os
import sys
from pathlib import Path
from types import SimpleNamespace as NS

import pytest

from speckfish import cli as C
from speckfish import execution_policy as EP
from speckfish import runner as R
from speckfish import steps as S
from speckfish.config import Config
from speckfish.harnesses import ClaudeHarness, CodexHarness, CodexPolicyError


def _cfg(root: Path, **kw) -> Config:
    cfg = Config(root=root.resolve())
    for key, value in kw.items():
        setattr(cfg, key, value)
    return cfg


def test_claude_has_no_shell_by_default_and_opt_in_restores_it(tmp_path):
    cfg = _cfg(tmp_path)
    allowed, denied = ClaudeHarness(cfg).tool_rules("plan")
    assert "Bash" in denied and "PowerShell" in denied and "Bash" not in allowed
    cfg.allowed_shell = frozenset({"plan"})
    allowed, denied = ClaudeHarness(cfg).tool_rules("plan")
    assert "Bash" in allowed and "PowerShell" in allowed and "Bash" not in denied


def test_plan_without_consent_fails_before_building_the_agent(tmp_path):
    built = []
    h = NS(name="claude", build=lambda **kwargs: built.append(kwargs))
    with pytest.raises(EP.ShellPolicyError) as error:
        R.run_step(_cfg(tmp_path), h, "plan", "p", tmp_path, "rid", None, kind="plan")
    assert error.value.code == 3 and not built


def test_allow_shell_flag_grants_only_that_execution(tmp_path, monkeypatch):
    seen = {}
    monkeypatch.setattr(C, "HANDLERS", {"status": lambda run: seen.setdefault(
        "allowed", run.cfg.allowed_shell) and 0})
    assert C.main(["--root", str(tmp_path), "--allow-shell", "plan", "status"]) == C.EXIT_OK
    assert seen["allowed"] == frozenset({"plan"})


def test_config_allow_shell_is_saved_in_home_and_not_the_repo(tmp_path):
    assert C.main(["--root", str(tmp_path), "config", "allow_shell=plan,tasks"]) == C.EXIT_OK
    cfg = Config.load(tmp_path)
    assert cfg.allowed_shell == frozenset({"plan", "tasks"})
    stored = json.loads((tmp_path / ".speckfish" / "config.json").read_text(encoding="utf-8"))
    assert "allow_shell" not in stored
    home = Path(os.environ["SPECKFISH_HOME"])
    assert json.loads((home / "shell.json").read_text())["projects"][str(tmp_path.resolve())] == ["plan", "tasks"]


def test_repo_cannot_grant_shell_consent(tmp_path):
    (tmp_path / ".speckfish").mkdir()
    (tmp_path / ".speckfish" / "config.json").write_text(
        json.dumps({"allow_shell": ["plan", "tasks"]}), encoding="utf-8")
    assert Config.load(tmp_path).allowed_shell == frozenset()


@pytest.mark.parametrize("kind", ["review", "drift", "split", "plan", "tasks"])
def test_codex_is_rejected_outside_implement(tmp_path, kind):
    with pytest.raises(CodexPolicyError) as error:
        CodexHarness(_cfg(tmp_path)).build(kind, "p", tmp_path, tmp_path, None, None, 60, None)
    assert error.value.code == 3


def test_codex_implement_needs_the_existing_unsafe_consent(tmp_path):
    cfg = _cfg(tmp_path)
    inv = CodexHarness(cfg).build("implement", "p", tmp_path, tmp_path, None, None, 60, None)
    assert "--dangerously-bypass-approvals-and-sandbox" in inv.argv
    with pytest.raises(SystemExit):
        R.run_step(cfg, CodexHarness(cfg), "implement", "p", tmp_path, "rid", None,
                   dry_run=True, kind="implement")


def test_codex_fallback_on_a_read_step_is_rejected(tmp_path, monkeypatch):
    monkeypatch.setattr(S, "_fallback_for", lambda cfg, name: NS(name="codex"))

    def quota(*_a, **_k):
        from speckfish.runner import StepResult
        return StepResult(step="review", kind="review", ok=False, exit_code=3, duration_s=0,
                          error="quota", error_kind="quota")

    with pytest.raises(CodexPolicyError):
        S.run_batch(_cfg(tmp_path), "review", [], NS(name="claude"), "rid", quota, fallback="codex")


@pytest.mark.parametrize("command", ["go", "next"])
def test_go_and_next_preflight_the_whole_chain_once(tmp_path, monkeypatch, command):
    seen = {}
    monkeypatch.setattr(C, "HANDLERS", {command: lambda run: seen.setdefault(
        "allowed", run.cfg.allowed_shell) and 0})
    monkeypatch.setattr(sys, "stdin", NS(isatty=lambda: True))
    monkeypatch.setattr(sys, "stderr", type("E", (), {"isatty": lambda self: True,
                                                       "write": lambda self, text: len(text),
                                                       "flush": lambda self: None})())
    monkeypatch.setattr("builtins.input", lambda prompt="": "y")
    argv = ["--root", str(tmp_path), command] + (["an idea"] if command == "go" else [])
    assert C.main(argv) == C.EXIT_OK
    assert seen["allowed"] == frozenset(EP.FULL_CHAIN)


def test_go_fails_closed_with_the_full_chain_command(tmp_path, monkeypatch, capsys):
    monkeypatch.setattr(C, "HANDLERS", {"go": lambda run: C.EXIT_OK})
    assert C.main(["--root", str(tmp_path), "go", "an idea"]) == C.EXIT_ENV
    assert "--allow-shell specify,plan,tasks,analyze,revise" in capsys.readouterr().out
