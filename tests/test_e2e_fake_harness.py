"""End-to-end `go` and `next` through the real CLI and runner with an artifact-writing fake harness."""
from __future__ import annotations

import json
import sys

from speckfish import cli as C
from speckfish.harnesses import StepInvocation


class ArtifactHarness:
    name = "claude"
    echo_stdout = False
    slash_commands = False
    budget_unit = "usd"

    def build(self, kind, prompt, cwd, artifact_dir, egm_root, budget, timeout, schema):
        script = r'''
import pathlib, sys
kind, root, artifact = sys.argv[1], pathlib.Path(sys.argv[2]), pathlib.Path(sys.argv[3])
specs = root / "specs"
feature = next(iter(sorted(specs.glob("*/"))), None)
if kind == "specify":
    feature = specs / "001-demo"
    feature.mkdir(parents=True, exist_ok=True)
    (feature / "spec.md").write_text("# Demo\n\nA small feature.\n", encoding="utf-8")
elif kind == "plan" and feature is not None:
    (feature / "plan.md").write_text("# Plan\n\n- one module\n", encoding="utf-8")
elif kind == "tasks" and feature is not None:
    (feature / "tasks.md").write_text("# Tasks\n\n- [x] T001 build it\n", encoding="utf-8")
elif kind == "review":
    artifact.mkdir(parents=True, exist_ok=True)
    import os, time
    for doc in feature.glob("*.md"):
        os.utime(doc, (time.time() - 5, time.time() - 5))
    (artifact / "consolidated_review_report.md").write_text(
        "# Review\n\nThe design meets the feature-spec standard.\n", encoding="utf-8")
elif kind == "drift":
    artifact.mkdir(parents=True, exist_ok=True)
    (artifact / "DRIFT_REPORT.md").write_text("# Drift\n\nNo drift.\n", encoding="utf-8")
print('{"type":"result","result":"ok","structured":{"verdict":"ok","meets_standard":true,'
      '"blockers":[],"majors":0,"nits":0,"reports":[]}}')
'''
        return StepInvocation(argv=[sys.executable, "-c", script, kind, str(cwd), str(artifact_dir)])

    def parse_output(self, out, err, code):
        structured = None
        if '"structured"' in out:
            structured = {"verdict": "ok", "meets_standard": True, "blockers": [], "majors": 0,
                          "nits": 0, "reports": []}
        return {"cost_usd": 0.01, "structured": structured, "text_tail": "ok"}

    def permissions(self, kind):
        return "fake"


def _run(monkeypatch, tmp_path, argv):
    fake = ArtifactHarness()
    monkeypatch.setattr(C, "get_harness", lambda cfg, name=None: fake)
    return C.main(["--root", str(tmp_path), "--allow-shell",
                   "specify,plan,tasks,analyze,review,revise,drift,implement,fix,converge", *argv])


def test_go_reaches_a_reviewed_design_with_a_fake_harness(tmp_path, monkeypatch, capsys):
    code = _run(monkeypatch, tmp_path, ["go", "--no-init", "a small demo"])
    assert code == C.EXIT_OK
    feature = tmp_path / "specs" / "001-demo"
    assert (feature / "spec.md").exists()
    assert (feature / "plan.md").exists()
    assert (feature / "tasks.md").exists()
    assert list((tmp_path / ".speckfish" / "runs").glob("*/go.json"))
    assert "001-demo" in capsys.readouterr().out


def test_next_runs_the_one_missing_step_with_the_same_fake_harness(tmp_path, monkeypatch, capsys):
    feature = tmp_path / "specs" / "001-demo"
    feature.mkdir(parents=True)
    (feature / "spec.md").write_text("# Demo\n", encoding="utf-8")
    code = _run(monkeypatch, tmp_path, ["next"])
    assert code == C.EXIT_OK
    assert (feature / "plan.md").exists()
    state = next((tmp_path / ".speckfish" / "runs").glob("*/state.json"))
    assert json.loads(state.read_text(encoding="utf-8"))
    assert "plan" in capsys.readouterr().out.lower()
