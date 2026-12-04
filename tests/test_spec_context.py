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
        "history": [{"step": "specify", "substep": None, "kind": "complete",
                     "by": "cli", "at": "2026-12-03T20:20:00.000Z", "runId": "older"}],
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


def _assert_history_schema(entry: dict) -> None:
    assert {"step", "substep", "kind", "by", "at"} <= entry.keys()
    assert entry["step"] in spec_context.SPEC_STEPS
    assert entry["substep"] is None or isinstance(entry["substep"], str)
    assert entry["kind"] in {"start", "complete"}
    assert entry["by"] == "cli"
    assert datetime.fromisoformat(entry["at"].replace("Z", "+00:00")).tzinfo is not None


def _assert_context_schema(data: dict) -> None:
    assert data["currentStep"] in spec_context.SPEC_STEPS
    assert data["status"] in spec_context.SPEC_STATUSES
    for entry in data["history"]:
        _assert_history_schema(entry)


def test_constants_match_the_speckit_companion_schema():
    assert spec_context.SPEC_STEPS == (
        "specify", "clarify", "plan", "tasks", "analyze", "implement", "converge",
    )
    assert spec_context.SPEC_STATUSES == (
        "draft", "specifying", "specified", "planning", "planned", "tasking",
        "ready-to-implement", "implementing", "implemented", "completed", "archived",
    )
    assert spec_context.STEP_STATUS == {
        "specify": {"inFlight": "specifying", "completed": "specified"},
        "clarify": {"inFlight": "specifying", "completed": "specified"},
        "plan": {"inFlight": "planning", "completed": "planned"},
        "tasks": {"inFlight": "tasking", "completed": "ready-to-implement"},
        "analyze": {"inFlight": "tasking", "completed": "ready-to-implement"},
        "implement": {"inFlight": "implementing", "completed": "implemented"},
    }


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
    assert after["status"] == "planned"
    assert after["history"][0] == before["history"][0]
    entry = after["history"][-1]
    assert entry["step"] == "plan"
    assert entry["substep"] is None
    assert entry["kind"] == "complete"
    assert entry["by"] == "cli"
    assert entry["status"] == "completed"
    assert entry["runId"] == "rid"
    assert entry["model"] == "model-x"
    assert entry["harness"] == "claude"
    _assert_history_schema(entry)
    _assert_context_schema(after)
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
    assert data["history"][-1]["kind"] == "start"
    assert data["history"][-1]["status"] == "failed"
    assert data["currentStep"] == "tasks"
    assert data["status"] == "tasking"
    _assert_history_schema(data["history"][-1])
    _assert_context_schema(data)


def test_specify_is_draft_and_implement_completes_only_with_every_task(tmp_path):
    feature = _feature(tmp_path, "- [ ] T001 one\n- [ ] T002 two\n")
    path = _write_context(feature)

    assert spec_context.sync_spec_context(tmp_path, "specify", "specify", _result(kind="specify"))
    assert _read(path)["status"] == "specified"

    assert spec_context.sync_spec_context(tmp_path, "implement-001", "implement",
                                          _result(kind="implement"))
    assert _read(path)["status"] == "implementing"

    (feature / "tasks.md").write_text("- [x] T001 one\n- [x] T002 two\n", encoding="utf-8")
    assert spec_context.sync_spec_context(tmp_path, "implement-001-r2", "implement",
                                          _result(kind="implement"))
    assert _read(path)["status"] == "implemented"
    _assert_context_schema(_read(path))


@pytest.mark.parametrize(("kind", "status"), [
    ("specify", "specified"),
    ("clarify", "specified"),
    ("plan", "planned"),
    ("tasks", "ready-to-implement"),
    ("analyze", "ready-to-implement"),
    ("converge", "implemented"),
])
def test_canonical_steps_use_the_schema_lifecycle_status(tmp_path, kind, status):
    feature = _feature(tmp_path, "- [x] T001 done\n")
    path = _write_context(feature)

    assert spec_context.sync_spec_context(tmp_path, kind, kind, _result(kind=kind))

    data = _read(path)
    assert data["currentStep"] == kind
    assert data["status"] == status
    assert data["history"][-1]["step"] == kind
    assert data["history"][-1]["substep"] is None
    _assert_context_schema(data)


def test_a_later_check_keeps_a_completed_feature_completed(tmp_path):
    feature = _feature(tmp_path)
    path = _write_context(feature, status="completed", currentStep="implement")

    assert spec_context.sync_spec_context(tmp_path, "review", "review", _result(kind="review"))
    data = _read(path)
    assert data["currentStep"] == "implement"
    assert data["status"] == "completed"
    assert data["history"][-1]["step"] == "implement"
    assert data["history"][-1]["substep"] == "review"
    assert data["history"][-1]["kind"] == "complete"
    _assert_history_schema(data["history"][-1])
    _assert_context_schema(data)


@pytest.mark.parametrize("kind", ["checklist", "review", "revise", "drift"])
def test_extra_actions_keep_the_valid_spec_kit_step(tmp_path, kind):
    feature = _feature(tmp_path)
    path = _write_context(feature, currentStep="plan", status="planned")

    assert spec_context.sync_spec_context(tmp_path, kind, kind, _result(kind=kind))

    data = _read(path)
    assert data["currentStep"] == "plan"
    assert data["status"] == "planned"
    assert data["history"][-1]["step"] == "plan"
    assert data["history"][-1]["substep"] == kind
    _assert_history_schema(data["history"][-1])
    _assert_context_schema(data)


def test_invalid_previous_context_is_normalized_from_history(tmp_path):
    feature = _feature(tmp_path)
    path = _write_context(
        feature,
        currentStep="review",
        status="in_progress",
        history=[{"step": "plan", "substep": None, "kind": "complete",
                  "by": "cli", "at": "2026-12-03T20:21:00.000Z"}],
    )

    assert spec_context.sync_spec_context(tmp_path, "drift", "drift", _result(kind="drift"))

    data = _read(path)
    assert data["currentStep"] == "plan"
    assert data["status"] == "planned"
    assert data["history"][-1]["step"] == "plan"
    assert data["history"][-1]["substep"] == "drift"
    _assert_context_schema(data)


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
    assert data["status"] == "ready-to-implement"
    assert data["history"][-1]["step"] == "analyze"
    assert data["history"][-1]["runId"] == "rid"
    _assert_history_schema(data["history"][-1])
    _assert_context_schema(data)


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


def test_implement_loop_records_one_entry_for_several_chunks(tmp_path, monkeypatch):
    feature = _feature(tmp_path, "- [ ] T001 one\n- [ ] T002 two\n- [ ] T003 three\n- [ ] T004 four\n")
    path = _write_context(feature, status="ready-to-implement", currentStep="tasks")

    def chunk(cfg, feature, rid, harness, *args, **kwargs):
        chunk = args[0] if args else 1
        tasks = [line for line in (feature / "tasks.md").read_text(encoding="utf-8").splitlines()
                 if "- [ ]" in line][:chunk]
        text = (feature / "tasks.md").read_text(encoding="utf-8")
        for line in tasks:
            text = text.replace(line, line.replace("- [ ]", "- [x]"))
        (feature / "tasks.md").write_text(text, encoding="utf-8")
        return StepResult(step="implement-fake", kind="implement", ok=True, exit_code=0,
                          duration_s=1.0, run_id=rid, model="model-x")

    monkeypatch.setattr(flow, "do_implement_chunk", chunk)
    out = flow.implement_loop(Config(root=tmp_path), feature, "rid", NS(name="claude"), chunk=2)

    assert out["stopped"] is None
    data = _read(path)
    implement_entries = [entry for entry in data["history"]
                         if entry["step"] == "implement" and entry["substep"] is None]
    assert len(implement_entries) == 1
    assert data["currentStep"] == "implement"
    assert data["status"] == "implemented"
    assert implement_entries[0]["kind"] == "complete"
    assert implement_entries[0]["runId"] == "rid"
    assert implement_entries[0]["model"] == "model-x"
    assert implement_entries[0]["harness"] == "claude"
    _assert_history_schema(implement_entries[0])
    _assert_context_schema(data)


def test_implement_loop_records_one_failed_entry_when_a_chunk_stops(tmp_path, monkeypatch):
    feature = _feature(tmp_path, "- [ ] T001 one\n- [ ] T002 two\n")
    path = _write_context(feature, status="ready-to-implement", currentStep="tasks")

    def chunk(cfg, feature, rid, harness, *args, **kwargs):
        return StepResult(step="implement-fake", kind="implement", ok=False, exit_code=1,
                          duration_s=1.0, error="blocked by the test", run_id=rid)

    monkeypatch.setattr(flow, "do_implement_chunk", chunk)
    out = flow.implement_loop(Config(root=tmp_path), feature, "rid", NS(name="fake"))

    assert out["stopped"] == "implement"
    data = _read(path)
    implement_entries = [entry for entry in data["history"]
                         if entry["step"] == "implement" and entry["substep"] is None]
    assert len(implement_entries) == 1
    assert implement_entries[0]["kind"] == "start"
    assert implement_entries[0]["status"] == "failed"
    assert data["status"] == "implementing"
    _assert_context_schema(data)


def test_advance_records_one_implement_entry_for_several_chunks(tmp_path, monkeypatch):
    feature = _feature(tmp_path, "- [ ] T001 one\n- [ ] T002 two\n- [ ] T003 three\n- [ ] T004 four\n")
    path = _write_context(feature, status="ready-to-implement", currentStep="tasks")
    steps = iter([("implement", "two tasks"), ("implement", "two tasks"), (None, "done")])
    monkeypatch.setattr(flow, "next_step", lambda *args, **kwargs: next(steps))

    def run_kind(cfg, kind, feature, rid, harness, **kwargs):
        tasks = [line for line in (feature / "tasks.md").read_text(encoding="utf-8").splitlines()
                 if "- [ ]" in line][:2]
        text = (feature / "tasks.md").read_text(encoding="utf-8")
        for line in tasks:
            text = text.replace(line, line.replace("- [ ]", "- [x]"))
        (feature / "tasks.md").write_text(text, encoding="utf-8")
        return StepResult(step="implement-fake", kind="implement", ok=True, exit_code=0,
                          duration_s=1.0, run_id=rid, model="model-x")

    monkeypatch.setattr(flow, "run_kind", run_kind)
    out = flow.advance(Config(root=tmp_path), feature, "rid", NS(name="claude"),
                       implement=True, analyze=False, drift=False)

    assert out["stopped"] is None
    data = _read(path)
    implement_entries = [entry for entry in data["history"]
                         if entry["step"] == "implement" and entry["substep"] is None]
    assert len(implement_entries) == 1
    assert data["status"] == "implemented"
    _assert_context_schema(data)


def test_do_implement_chunk_defers_context_to_the_feature_loop(tmp_path, monkeypatch):
    feature = _feature(tmp_path, "- [ ] T001 one\n")
    path = _write_context(feature, status="ready-to-implement", currentStep="tasks")
    before = path.read_bytes()
    monkeypatch.setattr(flow, "_do_implement_chunk", lambda *args, **kwargs: StepResult(
        step="implement-fake", kind="implement", ok=True, exit_code=0, duration_s=1.0, run_id="rid"))

    res = flow.do_implement_chunk(Config(root=tmp_path), feature, "rid", NS(name="fake"))

    assert res.ok
    assert path.read_bytes() == before


def test_runner_does_not_sync_implement_chunks():
    from speckfish import runner

    assert runner._syncs_spec_context("implement", "implement") is False
    assert runner._syncs_spec_context("plan", "plan") is True
