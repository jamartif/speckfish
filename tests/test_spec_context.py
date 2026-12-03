"""Spec Kit's `.spec-context.json` follows the step without changing the fields it owns."""
from __future__ import annotations

import json
import sys
from datetime import datetime
from pathlib import Path
from types import SimpleNamespace as NS

import pytest

from speckfish import flow, spec_context
from speckfish.config import Config
from speckfish.runner import StepResult


def _feature(root: Path, tasks: str | None = None) -> Path:
    feature = root / "specs" / "001-meter-capture-normalization"
    feature.mkdir(parents=True)
    (feature / "spec.md").write_text("# Meter capture\n", encoding="utf-8")
    if tasks is not None:
        (feature / "tasks.md").write_text(tasks, encoding="utf-8")
    return feature


def _write_context(feature: Path, **overrides: object) -> Path:
    path = feature / spec_context.CONTEXT_FILE
    data = {
        "workflow": "speckit",
        "specName": "001-meter-capture-normalization",
        "branch": "001-meter-capture-normalization",
        "selectedAt": "2026-12-03T20:19:33.353Z",
        "currentStep": "specify",
        "status": "draft",
        "history": [{"step": "specify", "status": "completed",
                     "timestamp": "2026-12-03T20:20:00.000Z", "runId": "older"}],
        "telemetryInstanceId": "telemetry-1",
    }
    data.update(overrides)
    path.write_text(json.dumps(data), encoding="utf-8")
    return path


def _result(*, ok: bool = True, kind: str = "plan", run_id: str = "rid",
            model: str | None = "model-x") -> StepResult:
    return StepResult(step=f"{kind}-001", kind=kind, ok=ok, exit_code=0 if ok else 1,
                      duration_s=1.0, run_id=run_id, model=model)


def _read(path: Path) -> dict:
    return json.loads(path.read_text(encoding="utf-8"))


def test_step_preserves_unknown_fields_and_appends_history(tmp_path):
    feature = _feature(tmp_path)
    path = _write_context(feature)
    before = _read(path)

    assert spec_context.sync_spec_context(tmp_path, "plan-001", "plan", _result(),
                                          NS(name="claude")) is True
    after = _read(path)

    for key in ("workflow", "specName", "branch", "selectedAt", "telemetryInstanceId"):
        assert after[key] == before[key]
    assert after["currentStep"] == "plan"
    assert after["status"] == "in_progress"
    assert after["history"][0] == before["history"][0]
    entry = after["history"][-1]
    assert entry["step"] == "plan"
    assert entry["status"] == "completed"
    assert entry["runId"] == "rid"
    assert entry["model"] == "model-x"
    assert entry["harness"] == "claude"
    assert datetime.fromisoformat(entry["timestamp"].replace("Z", "+00:00")).tzinfo is not None
    assert not list(feature.glob(".spec-context.json.*.tmp"))


def test_no_context_file_is_not_created(tmp_path):
    feature = _feature(tmp_path)

    assert spec_context.sync_spec_context(tmp_path, "plan", "plan", _result()) is False
    assert not (feature / spec_context.CONTEXT_FILE).exists()


@pytest.mark.parametrize("body", ["{not json", "[]"])
def test_broken_context_is_ignored_safely(tmp_path, body):
    feature = _feature(tmp_path)
    path = feature / spec_context.CONTEXT_FILE
    path.write_text(body, encoding="utf-8")
    before = path.read_bytes()

    assert spec_context.sync_spec_context(tmp_path, "plan", "plan", _result()) is False
    assert path.read_bytes() == before


def test_non_list_history_is_repaired_without_losing_the_object(tmp_path):
    feature = _feature(tmp_path)
    path = _write_context(feature, history="not-a-list")

    assert spec_context.sync_spec_context(tmp_path, "plan", "plan", _result()) is True
    data = _read(path)
    assert data["specName"] == "001-meter-capture-normalization"
    assert [h["step"] for h in data["history"]] == ["plan"]


def test_history_accumulates_and_a_failure_is_recorded(tmp_path):
    feature = _feature(tmp_path)
    path = _write_context(feature)
    assert spec_context.sync_spec_context(tmp_path, "plan", "plan", _result())
    assert spec_context.sync_spec_context(tmp_path, "tasks", "tasks", _result(ok=False, kind="tasks"))

    data = _read(path)
    assert [h["step"] for h in data["history"]] == ["specify", "plan", "tasks"]
    assert data["history"][-1]["status"] == "failed"
    assert data["currentStep"] == "tasks"
    assert data["status"] == "in_progress"


def test_specify_is_draft_and_implement_completes_only_with_every_task(tmp_path):
    feature = _feature(tmp_path, "- [ ] T001 one\n- [ ] T002 two\n")
    path = _write_context(feature)

    assert spec_context.sync_spec_context(tmp_path, "specify", "specify", _result(kind="specify"))
    assert _read(path)["status"] == "draft"

    assert spec_context.sync_spec_context(tmp_path, "implement-001", "implement",
                                          _result(kind="implement"))
    assert _read(path)["status"] == "in_progress"

    (feature / "tasks.md").write_text("- [x] T001 one\n- [x] T002 two\n", encoding="utf-8")
    assert spec_context.sync_spec_context(tmp_path, "implement-001-r2", "implement",
                                          _result(kind="implement"))
    assert _read(path)["status"] == "completed"


def test_a_later_check_keeps_a_completed_feature_completed(tmp_path):
    feature = _feature(tmp_path)
    path = _write_context(feature, status="completed", currentStep="implement")

    assert spec_context.sync_spec_context(tmp_path, "review", "review", _result(kind="review"))
    data = _read(path)
    assert data["currentStep"] == "review"
    assert data["status"] == "completed"


def test_run_step_ignores_a_corrupt_context(tmp_path):
    feature = _feature(tmp_path)
    path = feature / spec_context.CONTEXT_FILE
    path.write_text("{broken", encoding="utf-8")
    before = path.read_bytes()
    agent = NS(name="fake", parse_output=lambda out, err, code: {},
               build=lambda **k: NS(argv=[sys.executable, "-c", "pass"], env={}))

    from speckfish import runner
    res = runner.run_step(Config(root=tmp_path), agent, "analyze", "p", tmp_path, "rid", None,
                          kind="analyze", stream=False, progress=False)

    assert res.ok
    assert path.read_bytes() == before


def test_run_step_updates_an_existing_context(tmp_path):
    feature = _feature(tmp_path)
    path = _write_context(feature)
    agent = NS(name="fake", parse_output=lambda out, err, code: {},
               build=lambda **k: NS(argv=[sys.executable, "-c", "pass"], env={}))

    from speckfish import runner
    res = runner.run_step(Config(root=tmp_path), agent, "analyze", "p", tmp_path, "rid", None,
                          kind="analyze", stream=False, progress=False)

    assert res.ok
    data = _read(path)
    assert data["currentStep"] == "analyze"
    assert data["status"] == "in_progress"
    assert data["history"][-1]["step"] == "analyze"
    assert data["history"][-1]["runId"] == "rid"


def test_project_step_does_not_update_a_feature_context(tmp_path):
    feature = _feature(tmp_path)
    path = _write_context(feature)
    before = path.read_bytes()
    agent = NS(name="fake", parse_output=lambda out, err, code: {},
               build=lambda **k: NS(argv=[sys.executable, "-c", "pass"], env={}))

    from speckfish import runner
    res = runner.run_step(Config(root=tmp_path), agent, "constitution", "p", tmp_path, "rid", None,
                          kind="constitution", stream=False, progress=False)

    assert res.ok
    assert path.read_bytes() == before


def test_implement_chunk_records_completion_when_no_task_is_left(tmp_path):
    feature = _feature(tmp_path, "- [x] T001 done\n")
    path = _write_context(feature, status="in_progress", currentStep="plan")

    res = flow.do_implement_chunk(Config(root=tmp_path), feature, "rid", NS(name="fake"))

    assert res.ok
    data = _read(path)
    assert data["currentStep"] == "implement"
    assert data["status"] == "completed"
    assert data["history"][-1]["step"] == "implement"
    assert data["history"][-1]["runId"] == "rid"
