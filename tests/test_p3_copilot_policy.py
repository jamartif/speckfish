"""P3: Copilot is limited to implement, and policy refusals carry exit code 3."""
from __future__ import annotations

import json
from types import SimpleNamespace as NS

import pytest

from speckfish import cli as C
from speckfish import flow
from speckfish import runner as R
from speckfish import steps as S
from speckfish.config import Config
from speckfish.harnesses import CopilotHarness, CopilotPolicyError, StepInvocation
from speckfish.runner import StepResult


def _cfg(root):
    return Config(root=root.resolve())


@pytest.mark.parametrize("kind", ["review", "drift", "split", "plan"])
def test_copilot_build_refuses_everything_but_implement(tmp_path, kind):
    with pytest.raises(CopilotPolicyError) as e:
        CopilotHarness(_cfg(tmp_path)).build(kind, "p", tmp_path, tmp_path, None, None, 60, None)
    assert e.value.code == 3 and kind in str(e.value) and "Claude or Codex" in str(e.value)


def test_copilot_build_allows_implement(tmp_path):
    inv = CopilotHarness(_cfg(tmp_path)).build("implement", "p", tmp_path, tmp_path, None, None, 60, None)
    assert "--allow-all-tools" in inv.argv and "--allow-all-paths" in inv.argv


def test_cli_allows_copilot_for_implement(tmp_path, monkeypatch):
    feat = tmp_path / "specs" / "001-a"
    feat.mkdir(parents=True)
    (feat / "spec.md").write_text("# s", encoding="utf-8")
    (feat / "plan.md").write_text("# p", encoding="utf-8")
    (feat / "tasks.md").write_text("- [ ] T001 Do it\n", encoding="utf-8")
    seen = {}
    monkeypatch.setattr(C, "get_harness", lambda cfg, name=None: NS(name="copilot"))

    def loop(cfg, feature, rid, harness, **kwargs):
        seen["harness"] = harness.name
        return {"name": feature.name, "steps": [], "stopped": None, "reason": "", "switched": []}

    monkeypatch.setattr("speckfish.flow.implement_loop", loop)
    assert C.main(["--root", str(tmp_path), "implement", "--yes", "--harness", "copilot"]) == C.EXIT_OK
    assert seen == {"harness": "copilot"}


@pytest.mark.parametrize("kind", ["review", "drift", "split"])
def test_run_step_refuses_copilot_read_only_before_building(tmp_path, kind):
    launched = []
    h = NS(name="copilot", echo_stdout=False, build=lambda **k: launched.append(k))
    with pytest.raises(CopilotPolicyError) as e:
        R.run_step(_cfg(tmp_path), h, kind, "p", tmp_path, "rid", None, kind=kind)
    assert e.value.code == 3 and not launched


@pytest.mark.parametrize("kind", ["review", "drift", "split"])
def test_cli_rejects_copilot_for_read_only_steps(tmp_path, monkeypatch, kind):
    feat = tmp_path / "specs" / "001-a"
    feat.mkdir(parents=True)
    (feat / "spec.md").write_text("# s", encoding="utf-8")
    (feat / "plan.md").write_text("# p", encoding="utf-8")
    monkeypatch.setattr(C, "get_harness", lambda cfg, name=None: NS(name="copilot"))
    if kind == "split":
        argv = ["--root", str(tmp_path), "--json", "specify", "--split", "a brief", "--harness", "copilot"]
    else:
        argv = ["--root", str(tmp_path), "--json", kind, "--harness", "copilot"]
    assert C.main(argv) == C.EXIT_ENV


def test_fallback_to_copilot_in_a_review_is_refused(tmp_path, monkeypatch):
    feat = tmp_path / "specs" / "001-a"
    feat.mkdir(parents=True)
    (feat / "spec.md").write_text("# s", encoding="utf-8")
    monkeypatch.setattr(S, "_fallback_for", lambda cfg, name: NS(name="copilot"))

    def quota(*_a, **_k):
        return StepResult(step="review", kind="review", ok=False, exit_code=1, duration_s=0.0,
                          error="quota", error_kind="quota")

    with pytest.raises(CopilotPolicyError) as e:
        S.run_batch(_cfg(tmp_path), "review", [feat], NS(name="claude"), "rid", quota,
                    fallback="copilot")
    assert e.value.code == 3


def test_flow_fallback_to_copilot_in_a_review_is_refused(tmp_path, monkeypatch):
    monkeypatch.setattr(S, "_fallback_for", lambda cfg, name: NS(name="copilot"))
    res = StepResult(step="review", kind="review", ok=False, exit_code=1, duration_s=0.0,
                     error="quota", error_kind="quota")
    with pytest.raises(CopilotPolicyError) as e:
        flow.run_with_fallback(_cfg(tmp_path), "copilot", NS(name="claude"), lambda _h: res)
    assert e.value.code == 3


def test_meta_records_permission_source_and_effective_harness(tmp_path):
    cfg = Config(root=tmp_path.resolve(), permission_source="user")
    run_dir = tmp_path / "run"
    (run_dir / "logs").mkdir(parents=True)
    h = NS(name="copilot", doctor=lambda: {}, permissions=lambda kind: "all tools")
    inv = StepInvocation(argv=["copilot"])
    res = StepResult(step="implement-001-a", kind="implement", ok=True, exit_code=0, duration_s=1.0)
    R.write_meta(cfg, h, inv, "prompt", res, "implement", "implement-001-a", "now", None, run_dir)
    meta = json.loads((run_dir / "logs" / "implement-001-a.meta.json").read_text(encoding="utf-8"))
    assert meta["permission_source"] == "user" and meta["harness"] == "copilot"


def test_repo_permissions_are_ignored_and_meta_never_says_repo(tmp_path):
    (tmp_path / ".speckfish").mkdir()
    (tmp_path / ".speckfish" / "config.json").write_text(json.dumps({"permissions": "open"}), encoding="utf-8")
    cfg = Config.load(tmp_path)
    assert cfg.permission_source == "auto" and cfg.permissions_in_repo == "open"
    run_dir = tmp_path / "run"
    (run_dir / "logs").mkdir(parents=True)
    h = NS(name="fake", doctor=lambda: {}, permissions=lambda kind: "scoped")
    res = StepResult(step="review-001-a", kind="review", ok=True, exit_code=0, duration_s=1.0)
    R.write_meta(cfg, h, StepInvocation(argv=["fake"]), "prompt", res, "review", "review-001-a",
                 "now", None, run_dir)
    meta = json.loads((run_dir / "logs" / "review-001-a.meta.json").read_text(encoding="utf-8"))
    assert meta["permission_source"] == "auto" and meta["harness"] == "fake"


@pytest.mark.parametrize("argv", [["review"], ["drift"], ["specify", "--split", "a brief"]])
def test_no_copilot_permissions_warning_when_the_step_will_be_refused(tmp_path, monkeypatch, capsys, argv):
    monkeypatch.setattr(C, "HANDLERS", {argv[0]: lambda run: C.EXIT_OK})
    assert C.main(["--root", str(tmp_path), "--fallback", "copilot", *argv]) == C.EXIT_OK
    assert "warning: fallback copilot" not in capsys.readouterr().err


def test_copilot_permissions_warning_is_kept_for_implement(tmp_path, monkeypatch, capsys):
    monkeypatch.setattr(C, "HANDLERS", {"implement": lambda run: C.EXIT_OK})
    assert C.main(["--root", str(tmp_path), "--fallback", "copilot", "implement", "--yes"]) == C.EXIT_OK
    assert "warning: fallback copilot" in capsys.readouterr().err
