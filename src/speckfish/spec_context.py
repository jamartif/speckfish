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
_CHECK_STEPS = {"analyze", "drift", "review"}


def _timestamp() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="milliseconds").replace("+00:00", "Z")


def _status(feature: Path, kind: str, ok: bool, previous: object) -> str:
    """The feature status after one step, keeping a finished feature finished after a later check."""
    if not ok:
        return "draft" if kind == "specify" else "in_progress"
    if kind == "specify":
        return "draft"
    if kind == "implement":
        done, total = count_tasks(feature / "tasks.md")
        return "completed" if total > 0 and done >= total else "in_progress"
    if kind in _CHECK_STEPS and previous == "completed":
        return "completed"
    return "in_progress"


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

        history = data.get("history")
        if not isinstance(history, list):
            history = []
        entry = {
            "step": kind or step,
            "status": "completed" if res.ok else "failed",
            "timestamp": _timestamp(),
            "runId": res.run_id or run_id or "",
        }
        model = getattr(res, "model", None)
        if isinstance(model, str) and model:
            entry["model"] = model
        harness_name = getattr(harness, "name", None)
        if isinstance(harness_name, str) and harness_name:
            entry["harness"] = harness_name
        history.append(entry)

        data["currentStep"] = kind or step
        data["status"] = _status(feature, kind, res.ok, data.get("status"))
        data["history"] = history
        with contextlib.suppress(Exception):
            write_json_atomic(path, data)
            return True
    return False
