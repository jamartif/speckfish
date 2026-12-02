"""Traceability, report only: which spec requirements no task cites, and which tasks cite none.

It never blocks anything: too strict a gate is a failure of its own (PLAN.md, phase 4.5).
"""
from __future__ import annotations

from pathlib import Path

from .workspace import spec_refs


def normalize(ref: str) -> str:
    """`FR-1`, `fr-001` -> `FR-001`; `us01`, `User Story 1` -> `US1` (the same reading as tasks.md)."""
    found = spec_refs(ref)
    return found[0] if found else ref.strip().upper()


def spec_ids(text: str) -> list[str]:
    """The FR-xxx, SC-xxx and User Story N ids a spec.md defines or mentions, in order of appearance."""
    return spec_refs(text)


def trace(feature: Path, tasks: list[dict]) -> dict:
    """{spec_ids, covered, uncovered, orphans}: spec ids against the `refs` of the tasks."""
    try:
        text = (Path(feature) / "spec.md").read_text(encoding="utf-8", errors="replace")
    except OSError:
        text = ""
    ids = spec_ids(text)
    cited = {normalize(r) for t in tasks for r in t.get("refs", [])}
    return {"spec_ids": ids,
            "covered": [i for i in ids if i in cited],
            "uncovered": [i for i in ids if i not in cited],
            "orphans": [t["id"] for t in tasks if not t.get("refs") and not t.get("manual")]}


def render_lines(report: dict) -> list[str]:
    ids = report["spec_ids"]
    if not ids:
        return ["spec.md names no FR-xxx, SC-xxx or User Story ids: nothing to trace."]
    return [f"Spec ids covered by a task: {len(report['covered'])}/{len(ids)}",
            "Without a task: " + (", ".join(report["uncovered"]) or "none"),
            "Tasks citing no spec id: " + (", ".join(report["orphans"]) or "none")]
