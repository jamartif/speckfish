"""C1: shell access is opt-in per exact step kind and Codex uses step-specific sandbox profiles."""
from __future__ import annotations

import io
import json
import os
import sys
from pathlib import Path
from types import SimpleNamespace as NS

import pytest

from speckfish import cli as C
from speckfish import execution_policy as EP
from speckfish import flow as F
from speckfish import runner as R
from speckfish import steps as S
from speckfish.config import Config
from speckfish.harnesses import ClaudeHarness, CodexHarness


class _RecordingStderr(io.StringIO):
    def __init__(self):
        super().__init__()
        self.events: list[tuple[str, str]] = []

    def isatty(self):
        return True

    def write(self, text):
        self.events.append(("write", text))
        return super().write(text)

    def flush(self):
        self.events.append(("flush", ""))
        super().flush()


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


@pytest.mark.parametrize("command", [False, True])
def test_shell_prompt_is_flushed_to_stderr_before_input(tmp_path, monkeypatch, command):
    err = _RecordingStderr()
    monkeypatch.setattr(sys, "stdin", NS(isatty=lambda: True))
    monkeypatch.setattr(sys, "stderr", err)

    def answer():
        err.events.append(("input", ""))
        return "y"

    monkeypatch.setattr("builtins.input", answer)
    cfg = _cfg(tmp_path)
    if command:
        EP.require_command_shell(cfg, ("plan", "tasks"))
    else:
        assert EP.require_shell(cfg, "plan") is True
    assert [event for event, _text in err.events[-3:]] == ["write", "flush", "input"]
    assert any("[y/N]" in text for _event, text in err.events[:-1])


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


@pytest.mark.parametrize("kind", ["analyze", "audit", "split"])
def test_codex_read_steps_use_the_read_only_sandbox(tmp_path, kind):
    inv = CodexHarness(_cfg(tmp_path)).build(kind, "p", tmp_path, tmp_path, None, None, 60, None)
    assert inv.argv[inv.argv.index("-s") + 1] == "read-only"
    assert "--dangerously-bypass-approvals-and-sandbox" not in inv.argv
    assert "--ignore-user-config" not in inv.argv


@pytest.mark.parametrize("kind", ["constitution", "specify", "clarify", "plan", "tasks", "review",
                                  "revise", "reconcile", "fix", "drift", "converge", "brainstorm", "draft"])
def test_codex_writing_and_design_steps_use_workspace_write(tmp_path, kind):
    inv = CodexHarness(_cfg(tmp_path)).build(kind, "p", tmp_path, tmp_path, None, None, 60, None)
    assert inv.argv[inv.argv.index("-s") + 1] == "workspace-write"
    assert "--dangerously-bypass-approvals-and-sandbox" not in inv.argv


@pytest.mark.parametrize(("kind", "report"), [
    ("review", "consolidated_review_report.md"),
    ("drift", "DRIFT_REPORT.md"),
])
def test_codex_report_steps_write_under_workspace_write(tmp_path, monkeypatch, kind, report):
    fake = tmp_path / "fake-codex"
    fake.write_text(r'''
import json
import pathlib
import re
import sys

assert sys.argv[1] == "exec"
sandbox = sys.argv[sys.argv.index("-s") + 1]
prompt = sys.stdin.read()
match = re.search(r"EGM artifact directory: (.+)", prompt)
if sandbox != "workspace-write" or match is None:
    print(json.dumps({"type": "item.completed", "item": {
        "type": "error", "message": "the report directory is not writable"}}))
    raise SystemExit(2)
artifact = pathlib.Path(match.group(1).strip())
name = "DRIFT_REPORT.md" if "egm-drift-report" in prompt else "consolidated_review_report.md"
(artifact / name).write_text("# Report\n\nNo findings.\n", encoding="utf-8")
print(json.dumps({"type": "item.completed", "item": {"type": "agent_message", "text": "ok"}}))
print(json.dumps({"type": "turn.completed", "usage": {"output_tokens": 1}}))
''', encoding="utf-8")
    fake.chmod(0o755)
    monkeypatch.setattr(CodexHarness, "prefix", lambda self: [sys.executable, str(fake)])
    cfg = _cfg(tmp_path, allowed_shell=frozenset({kind}))
    artifact = cfg.runs_dir / "report-run" / "artifacts" / kind
    skill = "egm-drift-report" if kind == "drift" else "egm-review"
    res = R.run_step(cfg, CodexHarness(cfg), kind,
                     f"Run {skill}.\n\nEGM artifact directory: {artifact}", tmp_path, "report-run", None,
                     kind=kind, stream=False, progress=False)
    assert res.ok, res.error
    assert (artifact / report).is_file()
    assert "-s workspace-write" in Path(res.log).read_text(encoding="utf-8")


@pytest.mark.parametrize("kind", ["review", "audit", "plan"])
def test_codex_interactive_uses_the_same_safe_profile(tmp_path, kind):
    inv = CodexHarness(_cfg(tmp_path)).build_interactive(kind, "p", tmp_path, tmp_path, None)
    assert inv.argv[inv.argv.index("-s") + 1] == CodexHarness(_cfg(tmp_path)).profile(kind)
    assert "--dangerously-bypass-approvals-and-sandbox" not in inv.argv


def test_codex_interactive_implement_keeps_the_bypass(tmp_path):
    inv = CodexHarness(_cfg(tmp_path)).build_interactive("implement", "p", tmp_path, tmp_path, None)
    assert "--dangerously-bypass-approvals-and-sandbox" in inv.argv
    assert "-s" not in inv.argv


def test_codex_implement_needs_the_existing_unsafe_consent(tmp_path):
    cfg = _cfg(tmp_path)
    inv = CodexHarness(cfg).build("implement", "p", tmp_path, tmp_path, None, None, 60, None)
    assert "--dangerously-bypass-approvals-and-sandbox" in inv.argv
    assert "-s" not in inv.argv
    with pytest.raises(SystemExit):
        R.run_step(cfg, CodexHarness(cfg), "implement", "p", tmp_path, "rid", None,
                   dry_run=True, kind="implement")
    cfg.unsafe = True
    res = R.run_step(cfg, CodexHarness(cfg), "implement", "p", tmp_path, "rid", None,
                     dry_run=True, kind="implement")
    assert res.ok and "--dangerously-bypass-approvals-and-sandbox" in res.log


def test_codex_go_checks_implement_consent_before_any_step(tmp_path):
    cfg = _cfg(tmp_path)
    with pytest.raises(SystemExit, match="sandbox"):
        F.do_go(cfg, "an idea", implement=True, harness=CodexHarness(cfg), dry_run=True)
    assert not cfg.runs_dir.exists()


@pytest.mark.parametrize("kind", ["review", "audit", "plan"])
def test_codex_non_implement_steps_need_an_exact_shell_grant(tmp_path, kind):
    cfg = _cfg(tmp_path)
    with pytest.raises(EP.ShellPolicyError) as error:
        R.run_step(cfg, CodexHarness(cfg), kind, "p", tmp_path, "rid", None,
                   dry_run=True, kind=kind)
    assert error.value.code == 3
    cfg.allowed_shell = frozenset({kind})
    res = R.run_step(cfg, CodexHarness(cfg), kind, "p", tmp_path, "rid", None,
                     dry_run=True, kind=kind)
    assert res.ok and "-s" in res.log


def test_codex_fallback_can_run_a_report_step(tmp_path, monkeypatch):
    monkeypatch.setattr(S, "_fallback_for", lambda cfg, name: NS(name="codex"))
    cfg = _cfg(tmp_path, allowed_shell=frozenset({"review"}))
    feature = tmp_path / "specs" / "001-one"
    feature.mkdir(parents=True)

    def run_one(harness, _feature):
        from speckfish.runner import StepResult
        if harness.name == "claude":
            return StepResult(step="review", kind="review", ok=False, exit_code=3, duration_s=0,
                              error="quota", error_kind="quota")
        assert CodexHarness(cfg).build("review", "p", tmp_path, tmp_path, None, None, 60, None)
        return StepResult(step="review", kind="review", ok=True, exit_code=0, duration_s=0)

    out = S.run_batch(cfg, "review", [feature], NS(name="claude"), "rid", run_one, fallback="codex")
    assert out["done"] is True and out["switched"] == ["001-one -> codex"]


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
    monkeypatch.setattr("speckfish.harnesses.detect_order", lambda: ["claude"])
    argv = ["--root", str(tmp_path), command] + (["an idea"] if command == "go" else [])
    assert C.main(argv) == C.EXIT_OK
    assert seen["allowed"] == frozenset(EP.FULL_CHAIN)


def test_go_fails_closed_with_the_full_chain_command(tmp_path, monkeypatch, capsys):
    monkeypatch.setattr(C, "HANDLERS", {"go": lambda run: C.EXIT_OK})
    monkeypatch.setattr("speckfish.harnesses.detect_order", lambda: ["claude"])
    assert C.main(["--root", str(tmp_path), "go", "an idea"]) == C.EXIT_ENV
    assert "--allow-shell specify,plan,tasks,analyze,revise" in capsys.readouterr().out


def test_codex_go_preflights_every_non_implement_step(tmp_path, monkeypatch):
    seen = {}
    monkeypatch.setattr(C, "HANDLERS", {"go": lambda run: seen.setdefault(
        "allowed", run.cfg.allowed_shell) and 0})
    monkeypatch.setattr(sys, "stdin", NS(isatty=lambda: True))
    monkeypatch.setattr(sys, "stderr", type("E", (), {"isatty": lambda self: True,
                                                       "write": lambda self, text: len(text),
                                                       "flush": lambda self: None})())
    monkeypatch.setattr("builtins.input", lambda prompt="": "y")
    assert C.main(["--root", str(tmp_path), "--harness", "codex", "go", "an idea"]) == C.EXIT_OK
    assert seen["allowed"] == frozenset(EP.CODEX_CHAIN)
    assert {"review", "drift", "split"} <= set(seen["allowed"])
