"""Keep Spec Kit's `.spec-context.json` in step with a speckfish run.

The editor extension creates the file. speckfish never creates it; when it is already there, a
completed or failed step updates the current step, the feature status and the history while leaving
every field it does not own untouched. A broken file is ignored: its corruption must not fail a step.
"""
from __future__ import annotations

import contextlib
import json
from datetime import datetime, timezone
from pathlib import Path
from typing import TYPE_CHECKING

from .store import file_lock, write_json_atomic
from .workspace import count_tasks, feature_dir

if TYPE_CHECKING:
    from .harnesses import Harness
    from .runner import StepResult

CONTEXT_FILE = ".spec-context.json"

# Spec Kit Companion's spec-context schema. Its workflow steps are deliberately narrower than
# speckfish's: review, revise, drift and checklist are extra actions, not Spec Kit pipeline steps.
SPEC_STEPS = ("specify", "clarify", "plan", "tasks", "analyze", "implement", "converge")
SPEC_STATUSES = ("draft", "specifying", "specified", "planning", "planned", "tasking",
                 "ready-to-implement", "implementing", "implemented", "completed", "archived")
STEP_STATUS = {
    "specify": {"inFlight": "specifying", "completed": "specified"},
    "clarify": {"inFlight": "specifying", "completed": "specified"},
    "plan": {"inFlight": "planning", "completed": "planned"},
    "tasks": {"inFlight": "tasking", "completed": "ready-to-implement"},
    "analyze": {"inFlight": "tasking", "completed": "ready-to-implement"},
    "implement": {"inFlight": "implementing", "completed": "implemented"},
}
_STATUS_STEP = {
    "specifying": "specify", "specified": "specify",
    "planning": "plan", "planned": "plan",
    "tasking": "tasks", "ready-to-implement": "tasks",
    "implementing": "implement", "implemented": "implement",
}
_TERMINAL_STATUSES = {"completed", "archived"}


def _timestamp() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="milliseconds").replace("+00:00", "Z")


def _entry_step(entry: object) -> str | None:
    """The valid Spec Kit step in one history entry, if it has one."""
    if not isinstance(entry, dict):
        return None
    step = entry.get("step")
    return step if step in SPEC_STEPS else None


def _current_step(kind: str, previous: object, history: list[object]) -> str:
    """The valid current step: the schema step itself, or the prior step for an extra action."""
    if kind in SPEC_STEPS:
        return kind
    if previous in SPEC_STEPS:
        return str(previous)
    for entry in reversed(history):
        step = _entry_step(entry)
        if step is not None:
            return step
    return "specify"


def _completed(history: list[object], step: str) -> bool:
    """Whether a step-level completion exists in the (possibly legacy) history."""
    return any(_entry_step(entry) == step and isinstance(entry, dict)
               and entry.get("substep") is None and entry.get("kind") == "complete"
               for entry in history)


def _status(feature: Path, current_step: str, kind: str, ok: bool, previous: object,
            history: list[object]) -> str:
    """The schema-valid lifecycle status after a step.

    Spec Kit records implement as ``implemented`` only when all tasks are ticked. Extra speckfish
    checks keep the lifecycle status they found, unless that status is missing or belongs to another
    step, in which case it is derived from the canonical step and its existing history.
    """
    lifecycle = "implement" if current_step == "converge" else current_step
    states = STEP_STATUS[lifecycle]
    if kind in SPEC_STEPS:
        if not ok:
            return states["inFlight"]
        if lifecycle == "implement":
            done, total = count_tasks(feature / "tasks.md")
            return "implemented" if total > 0 and done >= total else "implementing"
        return states["completed"]

    if isinstance(previous, str) and previous in _TERMINAL_STATUSES:
        return str(previous)
    if previous in SPEC_STATUSES and _STATUS_STEP.get(str(previous)) == lifecycle:
        return str(previous)
    if _completed(history, current_step):
        return states["completed"]
    if current_step == "specify" and not history:
        return "draft"
    return states["inFlight"]


def sync_spec_context(cwd: Path, step: str, kind: str, res: StepResult,
                      harness: Harness | None = None, run_id: str | None = None) -> bool:
    """Update the active feature's existing `.spec-context.json`; return whether it was written.

    `step` is the run label (`plan`, `review-001-foo`) and `kind` the canonical workflow step
    (`plan`, `review`). The context records the canonical name, so one feature's history stays readable.
    """
    root = Path(cwd)
    feature = feature_dir(root)
    if feature is None:
        return False
    try:
        feature.resolve().relative_to((root / "specs").resolve())
    except (OSError, ValueError):
        return False
    path = feature / CONTEXT_FILE
    if not path.is_file():
        return False

    with file_lock(path):
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError, TypeError):
            return False
        if not isinstance(data, dict):
            return False

        history: list[object] = []
        raw_history = data.get("history")
        if isinstance(raw_history, list):
            history.extend(raw_history)
        current_step = _current_step(kind, data.get("currentStep"), history)
        at = _timestamp()
        entry = {
            "step": current_step,
            "substep": None if kind in SPEC_STEPS else kind,
            "kind": "complete" if res.ok else "start",
            "by": "cli",
            "at": at,
            "status": "completed" if res.ok else "failed",
            "runId": res.run_id or run_id or "",
        }
        model = getattr(res, "model", None)
        if isinstance(model, str) and model:
            entry["model"] = model
        harness_name = getattr(harness, "name", None)
        if isinstance(harness_name, str) and harness_name:
            entry["harness"] = harness_name
        history.append(entry)

        data["currentStep"] = current_step
        data["status"] = _status(feature, current_step, kind, res.ok, data.get("status"), history)
        data["history"] = history
        with contextlib.suppress(Exception):
            write_json_atomic(path, data)
            return True
    return False
