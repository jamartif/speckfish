"""The whole loop in few commands: status, next, revise and go (PLAN.md, phase 1).

Everything here is derived from files and from what earlier runs recorded, never from memory kept in
this process, so any of it can be interrupted and resumed with the same command.
"""
from __future__ import annotations

import contextlib
import json
import re
import sys
import threading
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime
from pathlib import Path

from . import decisions as D
from . import ledger as L
from . import prompts, spec_context, toolchain
from . import risk as RK
from . import steps as S
from . import verify as V
from .config import Config, find_report, norm, parse_consolidated
from .harnesses import CopilotPolicyError, copilot_allowed, require_step_consent
from .runner import StepResult, run_step
from .store import read_json_cached, write_json_atomic
from .workspace import (
    blocked_ids,
    changed_besides,
    count_tasks,
    git_snapshot,
    next_chunk,
    open_manual,
    parse_tasks,
    set_task_marks,
)

_MARKS = re.compile(r"\[[ xX]\]")

MAX_STEPS_PER_FEATURE = 24      # a guard against a loop that never settles
CHUNK_DEFAULT = 5               # tasks per implement call: a whole feature (90-170 tasks) is too much


# ---------------- what earlier runs recorded ----------------

def _runs_newest_first(cfg: Config) -> list[Path]:
    if not cfg.runs_dir.exists():
        return []
    return sorted((p for p in cfg.runs_dir.iterdir() if p.is_dir()), reverse=True)


_KINDS = ("review", "analyze", "drift")
_REVISION = re.compile(r"-r\d+$")


class RunIndex:
    """The newest recorded step per (kind, feature) over every run, built from one pass over the runs.

    `latest_record` used to walk the runs newest-first and parse each `state.json` again for every kind
    of every feature: with 20 features and 500 runs that was thousands of JSON parses per `status`.
    """

    def __init__(self, cfg: Config):
        self.records: dict[tuple[str, str], dict] = {}
        for run in _runs_newest_first(cfg):
            data = read_json_cached(run / "state.json")
            steps = (data.get("steps") if isinstance(data, dict) else None) or {}
            for key, entry in steps.items():
                for kind in _KINDS:
                    if not key.startswith(kind + "-"):
                        continue
                    rest = key[len(kind) + 1:]
                    # `review-001-a-r2` is a second round of 001-a (or a feature that really ends in -r2)
                    for feature in {rest, _REVISION.sub("", rest)}:
                        when = (entry.get("started_at") or "") if isinstance(entry, dict) else ""
                        current = self.records.get((kind, feature))
                        if current is None or when > (current.get("started_at") or ""):
                            self.records[(kind, feature)] = {**entry, "key": key, "run": run.name}
                    break

    def get(self, kind: str, feature: str) -> dict | None:
        return self.records.get((kind, feature))


_INDEX: dict = {}


def run_index(cfg: Config) -> RunIndex:
    """The index, rebuilt only when a run folder or a state.json changed (a step just recorded one)."""
    runs = _runs_newest_first(cfg)
    sig = []
    for run in runs:
        try:
            st = (run / "state.json").stat()
            sig.append((run.name, st.st_size, st.st_mtime_ns, st.st_ino))
        except OSError:
            sig.append((run.name, 0, 0, 0))
    key = (str(cfg.runs_dir), tuple(sig))
    if _INDEX.get("key") != key:
        _INDEX["key"], _INDEX["index"] = key, RunIndex(cfg)
    return _INDEX["index"]


def latest_record(cfg: Config, kind: str, feature: str) -> dict | None:
    """The newest recorded step of this kind for this feature (`review-<feature>`, `review-<feature>-r2`)."""
    if kind in _KINDS:
        return run_index(cfg).get(kind, feature)
    for run in _runs_newest_first(cfg):
        data = read_json_cached(run / "state.json")
        steps = (data.get("steps") if isinstance(data, dict) else None) or {}
        pat = re.compile(rf"{re.escape(kind)}-{re.escape(feature)}(-r\d+)?")
        hits = [(v.get("started_at") or "", k, v) for k, v in steps.items() if pat.fullmatch(k)]
        if hits:
            _when, key, entry = max(hits, key=lambda h: h[0])
            return {**entry, "key": key, "run": run.name}
    return None


def _started_at(entry: dict) -> float:
    try:
        return datetime.fromisoformat(entry["started_at"]).timestamp()
    except (KeyError, TypeError, ValueError):
        return 0.0


def review_is_current(feature: Path, entry: dict | None) -> bool:
    """A review counts only if no document was edited since it started (an edit during it counts too)."""
    if not entry or entry.get("status") != "ok":
        return False
    started = _started_at(entry)
    names = ["spec.md", "plan.md"]
    # implement ticks checkboxes in tasks.md: that is progress, not a change of the design
    if count_tasks(feature / "tasks.md")[0] == 0:
        names.append("tasks.md")
    docs = [feature / n for n in names]
    return all(d.stat().st_mtime <= started for d in docs if d.exists())


def _ok_record(entry: dict | None) -> dict | None:
    """A step that failed is not a step done: only successful records count."""
    return entry if entry and entry.get("status") == "ok" else None


def doc_scope(feature: str) -> str:
    return f"{feature}/doc"


def _review_counts(review: dict | None, cfg: Config | None = None, feature: str = "") -> tuple[int, int]:
    """(blockers, majors) of a recorded review, read again from its consolidated report.

    The counts saved in `state.json` come from the parser of the speckfish that ran the review; a
    report written in a format that parser did not know was recorded as 0 and stayed 0. The report
    on disk is the source of truth, so it is parsed again now and the larger count wins.
    """
    review = review or {}
    blockers, majors = int(review.get("blockers") or 0), int(review.get("majors") or 0)
    art = review.get("artifact_dir")
    if art:
        report = find_report(Path(art), "consolidated_review_report.md")
        if report is not None:
            parsed = parse_consolidated(report)
            texts = parsed.get("blockers") or []
            blockers = max(blockers, len(texts))
            majors = max(majors, int(parsed.get("majors") or 0))
            if cfg is not None and texts:
                # a finding a person closed (false, intentional, irrelevant) is not a blocker any more
                blockers = max(0, blockers - len(L.suppressed(cfg.root, doc_scope(feature), texts)))
    return blockers, majors


def feature_state(cfg: Config, feature: Path) -> dict:
    name = feature.name
    tasks = parse_tasks(feature / "tasks.md")
    done, total = sum(1 for t in tasks if t["done"]), len(tasks)
    parked = D.parked_ids(feature)                          # an open `blocking` decision parks its tasks
    review = latest_record(cfg, "review", name)
    current = review_is_current(feature, review)           # stats the documents: once, not twice
    blockers, majors = _review_counts(review, cfg, name) if current else (None, None)
    return {
        "name": name, "path": norm(feature),
        "spec": (feature / "spec.md").exists(), "plan": (feature / "plan.md").exists(),
        "tasks": (feature / "tasks.md").exists(),
        "tasks_done": done, "tasks_total": total,
        "tasks_pending": len(next_chunk(tasks, 0, parked)),      # what the agent can still do
        "tasks_parked": [t["id"] for t in tasks if not t["done"] and not t.get("manual")
                         and t["id"].upper() in parked],
        "decisions": [e.to_dict() for e in D.open_entries(feature)],
        "tasks_manual": open_manual(tasks),              # what is left for a person
        "review": review, "review_current": current,
        "blockers": blockers, "majors": majors,
        "analyzed": _ok_record(latest_record(cfg, "analyze", name)),
        "drift": _ok_record(latest_record(cfg, "drift", name)),
    }


def next_step(cfg: Config, feature: Path, implement: bool = False, analyze: bool = True,
              drift: bool = True, majors: bool = False,
              state: dict | None = None) -> tuple[str | None, str]:
    """(kind, why) of the step this feature needs next; kind None means there is nothing to do.

    Pass `state` (from `feature_state`) when you already have it: it is not computed twice.
    """
    st = state or feature_state(cfg, feature)
    if not st["spec"]:
        return "specify", "no spec.md"
    if not st["plan"]:
        return "plan", "spec.md has no plan.md"
    if not st["tasks"]:
        return "tasks", "plan.md has no tasks.md"
    # analyze is the cheap check *before* a review: once the design was reviewed it has nothing to add
    if analyze and not st["analyzed"] and not st["review"]:
        return "analyze", "spec, plan and tasks were never cross-checked"
    if not st["review_current"]:
        return "review", ("never reviewed" if not st["review"]
                          else "the documents changed after the last review")
    if st["blockers"]:
        return "revise", f"the review left {st['blockers']} blocker(s)"
    if majors and st["majors"]:
        return "revise", f"the review left {st['majors']} major finding(s)"
    if not implement:
        if st["tasks_total"] > 0 and st["tasks_done"] == st["tasks_total"]:
            return None, "implemented (all tasks done)"
        return None, "design reviewed with no blockers; add --implement --yes to write the code"
    pending = st["tasks_pending"] if "tasks_pending" in st else st["tasks_total"] - st["tasks_done"]
    if st["tasks_total"] and pending > 0:
        return "implement", f"{pending} task(s) pending"
    if st.get("tasks_parked"):
        return None, (f"{len(st['tasks_parked'])} task(s) parked in decision-queue.md "
                      f"({', '.join(st['tasks_parked'])}): `speckfish decide Qn --approve|--reject`")
    if drift and not st["drift"]:
        return "drift", "code written; compare it with the design"
    manual = st.get("tasks_manual") or []
    if manual:
        return None, f"done, except {len(manual)} [MANUAL] task(s) left for you: {', '.join(manual)}"
    return None, "done"


def command_for(kind: str, feature: str) -> str:
    extra = " --yes" if kind == "implement" else ""
    return f"speckfish {kind} --feature {feature}{extra}"


def status_rows(cfg: Config) -> list[dict]:
    rows = []
    for f in S.features_with_spec(cfg):
        st = feature_state(cfg, f)
        kind, why = next_step(cfg, f, implement=True, state=st)
        st["next"] = {"kind": kind, "why": why, "command": command_for(kind, f.name) if kind else None}
        rows.append(st)
    return rows


def total_cost(cfg: Config) -> dict[str, float]:
    """What every run spent, per unit: usd and credits are different currencies and are never added."""
    totals: dict[str, float] = {}
    for run in _runs_newest_first(cfg):
        summary = S.run_summary(cfg, run.name)
        if summary.get("cost"):
            unit = summary.get("cost_unit") or "usd"
            totals[unit] = round(totals.get(unit, 0.0) + float(summary["cost"]), 3)
    return totals


# ---------------- revise ----------------

def review_report_for(cfg: Config, feature: str) -> Path | None:
    """The newest consolidated review report written for this feature."""
    hits = []
    for run in _runs_newest_first(cfg):
        hits += list((run / "artifacts").glob(f"review-{feature}*/consolidated_review_report.md"))
    return max(hits, key=lambda p: p.stat().st_mtime) if hits else None


def revise_prompt(feature: Path, report: Path, majors: bool = False, findings: list[str] | None = None) -> str:
    scope = "every Blocker and every Major" if majors else "every Blocker"
    fix = f"fix {scope} it lists. "
    if findings is not None:
        # the ledger sent the others in an earlier round: they are not asked for again
        listing = "\n".join(f"- {t}" for t in findings)
        fix = (f"fix exactly these Blocker findings from it{' and every Major' if majors else ''}; an earlier "
               f"round already handled the other findings of the report, leave them alone:\n{listing}\n\n")
    return (
        f"Revise the design documents of the feature in {norm(feature)} so that the findings of a "
        f"review are resolved.\n\n"
        f"Read the consolidated review report at {norm(report)} and {fix}Edit only "
        f"the documents of that feature folder (spec.md, plan.md, tasks.md, research.md, "
        f"data-model.md, contracts/). Do not write source code and do not edit the report.\n\n"
        f"{prompts.NO_QUESTIONS} Where a finding needs a decision, take the most conservative option "
        f"and record it in the document under a 'Decisions' heading, with the finding it answers. "
        f"If a finding is wrong, say so under 'Decisions' instead of changing the design.\n\n"
        f"Finish with a one-line summary of what changed.")


def _snapshot(feature: Path) -> dict:
    snap = {}
    for p in feature.rglob("*"):
        if p.is_file():
            st = p.stat()
            snap[str(p.relative_to(feature))] = (st.st_size, st.st_mtime_ns)
    return snap


def unique_label(cfg: Config, rid: str, base: str) -> str:
    """`review-001-a`, then `review-001-a-r2`, ... so two rounds in one run do not overwrite."""
    state = cfg.runs_dir / rid / "state.json"
    try:
        used = set(json.loads(state.read_text(encoding="utf-8")).get("steps") or {})
    except (OSError, ValueError):
        used = set()
    if base not in used:
        return base
    n = 2
    while f"{base}-r{n}" in used:
        n += 1
    return f"{base}-r{n}"


def _budget_left(budget: float | None, *costs: float | None) -> float | None:
    """What remains for later calls in the same chain after the calls already made."""
    if budget is None:
        return None
    return max(0.0, float(budget) - sum(float(c or 0) for c in costs))


def _budget_exhausted(budget: float | None) -> bool:
    return budget is not None and budget <= 0


def _budget_stop(step: str, kind: str, before: str) -> StepResult:
    return StepResult(step=step, kind=kind, ok=False, exit_code=2, duration_s=0.0,
                      error=f"budget reached before {before}", error_kind="budget")


def _budget_kwargs(budget: float | None) -> dict:
    return {} if budget is None else {"budget": budget}


def do_revise(cfg: Config, feature: Path, rid: str, harness, majors: bool = False,
              stream: bool = True, dry_run: bool = False, report: Path | None = None,
              findings: list[str] | None = None,
              budget: float | None = None) -> StepResult:
    """One fix pass over the feature's documents; `report` overrides the recorded review's report.

    `findings` (from the ledger) are the blockers not sent in an earlier round: only those are asked for.
    """
    report = report or review_report_for(cfg, feature.name)
    label = unique_label(cfg, rid, f"revise-{feature.name}")
    if _budget_exhausted(budget):
        return _budget_stop(label, "revise", "the revision")
    if report is None:
        return StepResult(step=label, kind="revise", ok=False, exit_code=2, duration_s=0.0,
                          error=f"no review report for {feature.name}: run `speckfish review` first")
    prompt = S.with_language(revise_prompt(feature, report, majors, findings), cfg)
    before = _snapshot(feature)
    res = run_step(cfg, harness, label, prompt, cfg.root, rid, cfg.egm_path(), kind="revise",
                   stream=stream, dry_run=dry_run, budget=budget)
    if res.ok and not dry_run and _snapshot(feature) == before:
        res.ok = False
        res.error = "the agent answered but changed no document in the feature folder"
    return res


# ---------------- implement, a chunk of tasks at a time ----------------
# One agent call over a whole tasks.md (90-170 tasks) ends early: it fixes "the critical points",
# summarises and never ticks. A few tasks per call, named one by one, and a check that they got ticked.

def chunk_args(chunk: list[dict]) -> str:
    listing = "\n".join(f"- {t['id']} {t['text']}".rstrip() for t in chunk)
    return (
        f"Implement ONLY these {len(chunk)} task(s), in order, and nothing else:\n{listing}\n\n"
        f"Write the real code and tests each one asks for. The moment a task is finished (its code "
        f"exists and the project builds), change that task's `- [ ]` to `- [x]` in tasks.md: one "
        f"edit per task, never left for the end. Do not start any other task. If the build or the "
        f"tests fail, fix the cause even when it is in code from an earlier task or outside these "
        f"tasks (the smallest change that makes them pass): a task is not done on a broken build. "
        f"Never delete, skip or weaken a test to make the build pass, and list every file you changed "
        f"outside these tasks in your final message. "
        f"Do not stop at a build error you can fix. When all of them are "
        f"done, or one is blocked, stop and say which. For every task you could not finish (a missing "
        f"tool, a device, a decision you cannot make) do not tick it and end your final message with one "
        f"line per task: `BLOCKED: <task id> - <the reason>`.")


def reconcile_prompt(feature: Path, tasks: list[dict]) -> str:
    listing = "\n".join(f"- {t['id']} {t['text']}".rstrip() for t in tasks)
    return (
        f"These tasks of {norm(feature / 'tasks.md')} were attempted but are not ticked:\n{listing}\n\n"
        f"For each one, check the repository: if the code (and the test, when the task asks for one) "
        f"exists and is complete, change its `- [ ]` to `- [x]` in tasks.md. If it is missing or "
        f"incomplete, leave it unticked. Do not write or change any code and do not edit anything "
        f"except the checkboxes. {prompts.NO_QUESTIONS}\n\n"
        f"Finish with one line: which tasks you ticked and which you left.")


def _unticked(feature: Path, ids: list[str]) -> list[dict]:
    return [t for t in parse_tasks(feature / "tasks.md") if t["id"] in ids and not t["done"]]


def _measure(cfg: Config, tasks: list[dict], phase: str, folder, env: dict | None = None) -> dict:
    """Run the `check:` of each task and keep its log (`<task>.<phase>.log`). {task id: CheckResult}."""
    out = {}
    for t in tasks:
        if t.get("check"):
            print(f"verify ({phase}) {t['id']}", file=sys.stderr, flush=True)
            out[t["id"]] = V.run_check(t["check"], cfg.root, cfg.verify_timeout, env=env)
            V.write_log(folder, t["id"], phase, out[t["id"]])
    return out


def _verify_chunk(cfg: Config, feature: Path, rid: str, ids: list[str], before: dict,
                  checks: dict[str, str | None], env: dict | None = None) -> tuple[list[str], str]:
    """After a chunk: run the checks of its ticked tasks, untick the ones that fail. (unticked ids, note).

    `checks` is each task's `check:` as it was BEFORE the agent ran. The command run now is that one, never
    what tasks.md says after the agent: an agent that rewrites `pytest ...` into `true` (or adds a check of
    its own) gets `check-changed`, which fails, instead of a green it wrote itself.
    """
    tasks_md = feature / "tasks.md"
    now = {t["id"]: t for t in parse_tasks(tasks_md)}
    lost = [i for i in ids if i not in now]           # a task with no T-number whose text the agent changed
    done = [now[i] for i in ids if i in now and now[i]["done"] and (now[i].get("check") or checks.get(i))]
    if not done and not lost:
        return [], ""
    folder = V.evidence_dir(cfg.runs_dir, rid, feature.name)
    strict = bool(getattr(cfg, "verify_strict", False))
    failed, notes = [], []
    for t in done:
        original = checks.get(t["id"])
        if (t.get("check") or None) != original:
            state, after = V.CHECK_CHANGED, None
            print(f"verify: {t['id']} check changed during the chunk: {original!r} -> {t.get('check')!r}",
                  file=sys.stderr, flush=True)
            V.record_entry(folder, feature.name, {**t, "check": original}, state, before.get(t["id"]), None)
        else:
            after = _measure(cfg, [t], "after", folder, env=env).get(t["id"])
            state = V.classify(original, before.get(t["id"]), after)
            V.record_entry(folder, feature.name, t, state, before.get(t["id"]), after)
        if not V.counts_as_done(state, strict):
            failed.append(t["id"])
        if state == V.VACUOUS:
            D.add(feature, D.REVIEW_AFTER, f"the check of {t['id']} already passed before the work, so it "
                  f"proves nothing", _rel(cfg, folder / f"{V._safe(t['id'])}.before.log"), t["id"])
        notes.append(f"{t['id']} {state}")
    if failed:
        set_task_marks(tasks_md, {i: False for i in failed})
    parts = [", ".join(notes)] if notes else []
    if failed:
        parts.append(f"unticked {', '.join(failed)}")
    if lost:
        parts.append("not found after the agent (a task without a T-number whose text changed, not verified): "
                     + ", ".join(i.lstrip("~")[:40] for i in lost))
    return failed, "  [verify: " + "; ".join(parts) + "]"


def _do_implement_chunk(cfg: Config, feature: Path, rid: str, harness, chunk: int = CHUNK_DEFAULT,
                        stream: bool = True, dry_run: bool = False,
                        skip: frozenset[str] = frozenset(),
                        budget: float | None = None) -> StepResult:
    """Implement the next `chunk` pending tasks; with `--review-chunks`, then review what they changed."""
    if _budget_exhausted(budget):
        return _budget_stop(f"implement-{feature.name}", "implement", "the chunk")
    if not getattr(cfg, "review_chunks", False) or dry_run:
        return _implement_chunk(cfg, feature, rid, harness, chunk, stream, dry_run, skip, budget)
    if getattr(harness, "slash_commands", False) and not cfg.egm_path():
        raise SystemExit("--review-chunks needs EGM: run `speckfish init` or set egm_root in .speckfish/config.json")
    base = RK.capture(cfg.root)
    res = _implement_chunk(cfg, feature, rid, harness, chunk, stream, dry_run, skip, budget)
    if not res.ok or not getattr(res, "sent_ids", None):
        return res
    if base is None:
        res.verdict += "  [review-chunks: not a git repository, nothing to compare]"
        return res
    return _review_chunk(cfg, feature, rid, harness, res, base, stream, budget=budget)


def do_implement_chunk(cfg: Config, feature: Path, rid: str, harness, chunk: int = CHUNK_DEFAULT,
                       stream: bool = True, dry_run: bool = False,
                       skip: frozenset[str] = frozenset(),
                       budget: float | None = None) -> StepResult:
    """Run one implement chunk, including its reconcile, verify and review.

    The feature-level caller records the single ``implement`` context entry once the chunk loop ends.
    """
    return _do_implement_chunk(cfg, feature, rid, harness, chunk, stream, dry_run, skip, budget)


def _implement_open(feature: Path) -> bool:
    """Whether implement has actionable or parked tasks left."""
    tasks = parse_tasks(feature / "tasks.md")
    parked = D.parked_ids(feature)
    pending = next_chunk(tasks, 0, parked)
    parked_open = any(not task["done"] and task["id"].upper() in parked for task in tasks)
    return bool(pending or parked_open)


def _sync_implement_context(cfg: Config, feature: Path, rid: str, harness, steps: list[dict]) -> None:
    """Append the one Spec Kit context entry for a completed or stopped feature implementation."""
    implement_steps = [step for step in steps if step.get("kind") == "implement"]
    if not implement_steps:
        return
    last = implement_steps[-1]
    model = last.get("model") if isinstance(last.get("model"), str) else None
    complete = not _implement_open(feature)
    result = StepResult(step=f"implement-{feature.name}", kind="implement",
                        ok=complete, exit_code=0 if complete else 1,
                        duration_s=sum(float(step.get("duration_s") or 0) for step in implement_steps),
                        run_id=rid, model=model)
    with contextlib.suppress(Exception):  # editor metadata must never fail a step that already ran
        spec_context.sync_spec_context(cfg.root, "implement", "implement", result, harness, run_id=rid)


def _implement_chunk(cfg: Config, feature: Path, rid: str, harness, chunk: int = CHUNK_DEFAULT,
                       stream: bool = True, dry_run: bool = False,
                       skip: frozenset[str] = frozenset(),
                       budget: float | None = None) -> StepResult:
    """Implement the next `chunk` pending tasks, then make sure the ones that got done are ticked."""
    name = feature.name
    all_tasks = parse_tasks(feature / "tasks.md")
    tasks = next_chunk(all_tasks, chunk, frozenset(skip) | D.parked_ids(feature))
    label = unique_label(cfg, rid, f"implement-{name}")
    if _budget_exhausted(budget):
        return _budget_stop(label, "implement", "the chunk")
    if not tasks:
        return StepResult(step=label, kind="implement", ok=True, exit_code=0, duration_s=0.0,
                          verdict="no pending task")
    ids = [t["id"] for t in tasks]
    verify_on = bool(getattr(cfg, "verify", False)) and not dry_run
    if verify_on:
        # `implement` always needs --yes for its own writes. In a terminal, still ask for a changed check list;
        # in CI/non-interactive, --yes is the one-run consent and must not update the persistent hash.
        one_run = bool(getattr(cfg, "verify_yes", False)) and not (sys.stdin.isatty() and sys.stderr.isatty())
        consented, why = V.ensure_consent(cfg, all_tasks, yes=one_run)
        if not consented:
            return StepResult(step=label, kind="implement", ok=False, exit_code=3, duration_s=0.0,
                              error=why, error_kind="verify")
    before: dict = {}
    check_env = V.verify_env(cfg.verify_env_allowlist) if verify_on else None
    all_checks = {t["id"]: t.get("check") for t in all_tasks}
    checks = {t["id"]: t.get("check") for t in tasks}      # frozen now: the agent may edit tasks.md
    if verify_on:                       # the red measurement: what each check says before the agent starts
        before = _measure(cfg, tasks, "before", V.evidence_dir(cfg.runs_dir, rid, name), env=check_env)
    res = S.do_skill(cfg, "implement", chunk_args(tasks), rid, harness, stream, dry_run,
                     feature=name, step_name=label, **_budget_kwargs(budget))
    res.sent_ids = [i.upper() for i in ids]        # what THIS call was given: a fallback agent gets its own set
    if dry_run:
        return res
    if verify_on:
        after_all = {t["id"]: t.get("check") for t in parse_tasks(feature / "tasks.md")}
        outside = [i for i, c in all_checks.items()
                   if not i.startswith("~") and i not in ids and after_all.get(i) != c]
        outside += [i for i, c in after_all.items()
                    if not i.startswith("~") and i not in all_checks and i not in ids and c]
        if outside:
            res.ok = False
            res.error_kind = "verify"
            res.error = ("verify: the agent changed the check: of task(s) outside this chunk: "
                         + ", ".join(dict.fromkeys(outside)))
            res.verdict = res.error
            return res
    left = _unticked(feature, ids)
    stuck_on_ticks = (res.error or "").startswith("implement finished without ticking")
    recovered, reconciled_ids = False, []
    if left and (res.ok or stuck_on_ticks):
        remaining = _budget_left(budget, res.cost)
        if _budget_exhausted(remaining):
            res.ok = False
            res.error_kind = "budget"
            res.error = "budget reached before reconcile"
            return res
        # the agent wrote code but left the boxes alone: check the work against the code and tick it
        tasks_md = feature / "tasks.md"
        text_before = tasks_md.read_text(encoding="utf-8", errors="replace")
        snap_before = git_snapshot(cfg.root)
        rec = run_step(cfg, harness, unique_label(cfg, rid, f"reconcile-{name}"),
                       S.with_language(reconcile_prompt(feature, left), cfg), cfg.root, rid,
                       cfg.egm_path(), kind="reconcile", stream=stream,
                       budget=remaining)
        res.reconcile_message = rec.agent_message
        if rec.cost:
            res.cost = float(res.cost or 0) + float(rec.cost)
        text_after = tasks_md.read_text(encoding="utf-8", errors="replace")
        stray = changed_besides(snap_before, git_snapshot(cfg.root), tasks_md)
        if _MARKS.sub("[ ]", text_before) != _MARKS.sub("[ ]", text_after) or stray:
            res.ok, res.error = False, "reconcile edited more than checkboxes"
            res.verdict = "reconcile edited more than checkboxes"
            return res
        newly = [t["id"] for t in parse_tasks(tasks_md) if t["id"] in ids and t["done"]
                 and t["id"] in {x["id"] for x in left}]
        reconciled_ids = newly
        left = _unticked(feature, ids)
        recovered = True
    unticked_by_verify: list[str] = []
    verify_note = ""
    if verify_on:
        unticked_by_verify, verify_note = _verify_chunk(cfg, feature, rid, ids, before, checks, env=check_env)
        left = _unticked(feature, ids)
    ticked = len(ids) - len(left)
    res.tasks_done, res.tasks_total = count_tasks(feature / "tasks.md")
    res.verdict = f"{ticked}/{len(ids)} of this chunk ticked  ({res.tasks_done}/{res.tasks_total} overall)"
    if reconciled_ids:
        res.verdict += "  [reconcile ticked: " + ", ".join(reconciled_ids) + "]"
    res.verdict += verify_note
    if recovered and ticked and stuck_on_ticks and res.exit_code == 0:
        res.ok, res.error = True, ""          # only the missing ticks failed it, and the reconcile fixed that
    elif not ticked and res.ok and not unticked_by_verify:
        # (a chunk the checks unticked is not "ticked nothing": it goes round again, and the stall rule stops it)
        res.ok = False
        res.error = (f"none of the {len(ids)} task(s) of this chunk got ticked, "
                     f"even after checking the code against them")
    if not ticked and res.blocked:
        # the agent said why: that is the news, not "ticked nothing". Do not retry what it cannot do
        res.ok = False
        res.error_kind = "blocked"
        res.error = "blocked: " + "; ".join(res.blocked)[:400]
    return res


# ---------------- one fresh-context review per chunk (implement --review-chunks, PLAN.md 5.4) ----------------

_BOOKKEEPING = {"tasks.md", D.QUEUE, ".spec-context.json"}  # speckfish keeps these up to date
_MAX_DIFF = 1_500_000


def _chunk_changes(base: RK.Baseline) -> dict | None:
    changes = RK.diff_since(base)
    if changes is None:
        return None
    return {p: c for p, c in changes.items() if Path(p).name not in _BOOKKEEPING}


def _write_diff(path: Path, changes: dict) -> Path:
    from .store import write_text_atomic
    text = "".join(c["diff"] for _, c in sorted(changes.items()))
    if len(text) > _MAX_DIFF:
        text = text[:_MAX_DIFF] + "\n[diff truncated]\n"
    write_text_atomic(path, text)
    return path


def _chunk_number(folder: Path) -> int:
    used = [int(m.group(1)) for p in folder.glob("chunk-*.diff") if (m := re.fullmatch(r"chunk-(\d+)\.diff", p.name))]
    return max(used, default=0) + 1


def chunk_scope(name: str, rid: str, n: int) -> str:
    """A ledger scope that cannot be reused by the next run's own `chunk-1`."""
    return f"{name}/{rid}/chunk-{n}"


def _review_chunk(cfg: Config, feature: Path, rid: str, harness, res: StepResult, base: RK.Baseline,
                  stream: bool, budget: float | None = None) -> StepResult:
    """Classify what the chunk changed (5.1) and review it as that tier says; the findings go to the ledger.

    Tier 0: nothing. Tier 1: one review, and a fix pass with only the findings not seen before, up to the
    ledger's three rounds (from round 2 only the new diff is reviewed). Tier 2: the same, and a `blocking`
    entry that parks the chunk's tasks for a person.
    """
    name = feature.name
    changes = _chunk_changes(base)
    if changes is None:
        res.verdict += "  [review-chunks: could not read the change]"
        return res
    risk = RK.classify_diff(changes, RK.extra_patterns(cfg))
    if risk.tier == RK.DOC:
        res.verdict += "  [risk 0: docs only, not reviewed]"
        return res
    ids = [i.upper() for i in res.sent_ids]
    tasks = [t for t in parse_tasks(feature / "tasks.md") if t["id"].upper() in ids]
    folder = cfg.runs_dir / rid / "artifacts" / f"chunks-{name}"
    folder.mkdir(parents=True, exist_ok=True)
    n = _chunk_number(folder)
    scope = chunk_scope(name, rid, n)
    where = f"{' '.join(ids)} [{scope}]"
    notes = [f"risk {risk.tier}"]
    egm = cfg.egm_path()
    spent = float(res.cost or 0)
    if _budget_exhausted(_budget_left(budget, spent)):
        res.ok, res.error_kind = False, "budget"
        res.error = "budget reached before the chunk review"
        res.verdict += "  [budget reached before the chunk review]"
        return res

    def park(why: str, evidence: Path) -> None:
        q = D.add(feature, D.BLOCKING, f"the chunk {' '.join(ids)} needs a decision: {why}", _rel(cfg, evidence), where)
        notes.append(f"parked as {q.id}")

    first_diff = _write_diff(folder / f"chunk-{n}.diff", changes)
    if risk.tier == RK.SENSITIVE:
        why = "; ".join(f"{r['path']}: {r['why']}" for r in risk.reasons[:3])
        park(f"sensitive change (risk tier 2: {why})", first_diff)
    current, round_no, diff_path = changes, 1, first_diff
    while True:
        remaining = _budget_left(budget, spent)
        if _budget_exhausted(remaining):
            res.ok, res.error_kind = False, "budget"
            res.error = "budget reached before the chunk review"
            notes.append("budget reached")
            break
        if round_no > 1:
            diff_path = _write_diff(folder / f"chunk-{n}-r{round_no}.diff", current)
        brief = folder / f"chunk-{n}-r{round_no}.brief.md" if round_no > 1 else folder / f"chunk-{n}.brief.md"
        from .store import write_text_atomic
        write_text_atomic(brief, prompts.chunk_brief(feature / "spec.md", diff_path, tasks))
        label = unique_label(cfg, rid, f"chunk-review-{name}-{n}-{round_no}")
        prompt = S.with_language(prompts.chunk_review_prompt(
            harness.name, bool(getattr(harness, "slash_commands", False)), diff_path, feature / "spec.md", brief,
            cfg.runs_dir / rid / "artifacts" / label, egm or cfg.root), cfg)
        rev = run_step(cfg, harness, label, prompt, cfg.root, rid, egm, kind="review",
                       schema=prompts.SCHEMAS["review"], stream=stream,
                       budget=remaining)
        spent += float(rev.cost or 0)
        if not rev.ok:
            D.add(feature, D.REVIEW_AFTER, f"the review of the chunk {' '.join(ids)} did not run: "
                  f"{(rev.error or 'failed')[:120]}", _rel(cfg, rev.log) if rev.log else diff_path.name, where)
            notes.append("review failed")
            break
        blockers = list(rev.blockers or [])
        rr = L.record_round(cfg.root, scope, blockers, f"{rid}/{label}")
        notes.append(f"round {round_no}: {len(blockers)} blocker(s)")
        if rr["open"] == 0:
            notes.append("converged")
            break
        if rr["refused"] or rr["parked"] or not rr["new"]:
            park("the review did not converge" if rr["parked"] or rr["refused"]
                 else "every blocker repeats one already sent", diff_path)
            break
        before_fix = RK.capture(cfg.root)
        remaining = _budget_left(budget, spent)
        if _budget_exhausted(remaining):
            res.ok, res.error_kind = False, "budget"
            res.error = "budget reached before the chunk fix"
            notes.append("budget reached")
            break
        fix = run_step(cfg, harness, unique_label(cfg, rid, f"fix-{name}-{n}"),
                       S.with_language(prompts.chunk_fix_prompt(tasks, [f["text"] for f in rr["new"]], diff_path), cfg),
                       cfg.root, rid, egm, kind="fix", stream=stream,
                       budget=remaining)
        spent += float(fix.cost or 0)
        current = _chunk_changes(before_fix) if before_fix is not None else None
        if not fix.ok or not current:
            park("the fix pass failed" if not fix.ok else "the fix pass changed nothing", diff_path)
            break
        round_no += 1
    if spent:
        res.cost = spent
    res.verdict += f"  [{'; '.join(notes)}]"
    return res


def implement_loop(cfg: Config, feature: Path, rid: str, harness, *, chunk: int = CHUNK_DEFAULT,
                   max_chunks: int = 0, fallback: str | None = None, budget: Budget | None = None,
                   stream: bool = True, dry_run: bool = False) -> dict:
    """Implement a feature chunk by chunk until every task is ticked or it stops making progress."""
    budget = budget or Budget(None)
    out: dict = {"name": feature.name, "steps": [], "stopped": None, "reason": "", "switched": []}
    stalled, sticky = 0, {}
    blocked: set[str] = set()              # reported by the agent: parked in the decision queue, not sent again
    last_harness = harness

    def finish() -> dict:
        if not dry_run:
            _sync_implement_context(cfg, feature, rid, last_harness, out["steps"])
        return out

    gone = [] if dry_run else toolchain.missing(cfg.root, cfg.require_tools, feature / "plan.md", cfg.skip_tools)
    if gone and next_chunk(parse_tasks(feature / "tasks.md"), 0):
        out.update(stopped="blocked", error_kind="blocked",
                   reason="not installed: " + "; ".join(gone) + ". Install it (or set "
                          "SPECKFISH_SKIP_TOOL_CHECK=1, or `config skip_tools=<tool>` for one it got wrong) and run `implement` again; nothing was started")
        return finish()
    for _ in range(max_chunks or 10_000):
        tasks = parse_tasks(feature / "tasks.md")
        done, total = sum(1 for t in tasks if t["done"]), len(tasks)
        blocked |= D.parked_ids(feature)   # a person has not decided yet: carry on with the independent tasks
        if not total or not next_chunk(tasks, 0, blocked):
            manual = open_manual(tasks)
            left = [t["id"] for t in tasks if not t["done"] and t["id"].upper() in blocked]
            if left:
                out.update(stopped="blocked", error_kind="blocked",
                           reason=f"{len(left)} task(s) the agent reported as blocked are left: {', '.join(left)}"
                                  + (f"; {len(manual)} marked [MANUAL] are for you: {', '.join(manual)}"
                                     if manual else ""))
            else:
                out["reason"] = (f"all {total} task(s) ticked" if not manual else
                                 f"the agent's part is done; {len(manual)} task(s) marked [MANUAL] are left for "
                                 f"you: {', '.join(manual)}")
            return finish()
        if budget.exhausted:
            out.update(stopped="budget",
                       reason=budget.describe())
            return finish()

        def run_chunk(h, skip=frozenset(blocked)) -> StepResult:
            nonlocal last_harness
            last_harness = h
            return do_implement_chunk(
                cfg, feature, rid, h, chunk, stream, dry_run, skip=skip,
                **_budget_kwargs(_step_budget(budget, h)))

        res, switched = run_with_fallback(cfg, fallback, harness, run_chunk, sticky)
        if switched:
            out["switched"].append(f"implement: {switched}")
        budget.add(res)
        new_blocked = blocked_ids(res.blocked) & set(res.sent_ids)  # an id it made up, or was not given, is not skipped
        if res.blocked and not res.sent_ids:
            # a result that never went through do_implement_chunk (the agent did not start, no harness...):
            # the BLOCKED lines cannot be tied to tasks, so they are not parked. Say it instead of losing them.
            print("warning: the agent reported BLOCKED but the chunk's task ids are unknown (the step did not run "
                  "normally); those tasks will be sent again: " + "; ".join(res.blocked)[:300],
                  file=sys.stderr, flush=True)
        blocked |= new_blocked
        if not dry_run:
            for reason in res.blocked:
                for tid in blocked_ids([reason]) & new_blocked:
                    D.add(feature, D.BLOCKING, f"the agent reported {tid} as blocked: {reason[:200]}",
                          _rel(cfg, res.log) if res.log else "the step log", tid)
        out["steps"].append({"kind": "implement", **res.to_dict()})
        if (not res.ok and res.error_kind == "blocked" and new_blocked and not dry_run
                and next_chunk(parse_tasks(feature / "tasks.md"), 0, blocked)):
            continue                                       # parked: the tasks that do not depend on it go on
        if not res.ok:
            out.update(stopped="blocked" if res.error_kind == "blocked" else "implement",
                       reason=res.error or "the chunk failed", error_kind=res.error_kind)
            return finish()
        if dry_run:
            return finish()
        stalled = stalled + 1 if count_tasks(feature / "tasks.md")[0] <= done else 0
        if stalled >= 2:
            out.update(stopped="implement", reason="two chunks in a row ticked nothing")
            return finish()
    done, total = count_tasks(feature / "tasks.md")
    ran = len(out["steps"])
    out["reason"] = f"{total - done} task(s) pending after {ran} chunk(s): run it again to continue"
    return finish()


# ---------------- one step of one feature ----------------

def run_kind(cfg: Config, kind: str, feature: Path, rid: str, harness, *, stack: str = "",
             stream: bool = True, dry_run: bool = False, majors: bool = False,
             chunk: int = CHUNK_DEFAULT, findings: list[str] | None = None,
             budget: float | None = None) -> StepResult:
    """Run one step for one feature with a label that stays unique within the run."""
    name = feature.name
    S.set_active_feature(cfg, feature)
    if kind == "implement":
        return do_implement_chunk(cfg, feature, rid, harness, chunk, stream, dry_run,
                                  **_budget_kwargs(budget))
    label = unique_label(cfg, rid, f"{kind}-{name}")
    if kind == "plan":
        return S.do_plan(cfg, stack, rid, harness, stream, dry_run, feature=name,
                         step_name=label, **_budget_kwargs(budget))
    if kind == "review":
        target = feature / "plan.md" if (feature / "plan.md").exists() else feature / "spec.md"
        return S.do_review(cfg, str(target), rid, harness, stream=stream, dry_run=dry_run,
                           default_file=target.name, step_name=label, **_budget_kwargs(budget))
    if kind == "drift":
        return S.do_drift(cfg, str(feature), rid, harness, stream=stream, dry_run=dry_run,
                          step_name=label, **_budget_kwargs(budget))
    if kind == "revise":
        extra = {} if findings is None else {"findings": findings}
        return do_revise(cfg, feature, rid, harness, majors, stream, dry_run, **extra,
                         **_budget_kwargs(budget))
    return S.do_skill(cfg, kind, "", rid, harness, stream, dry_run, feature=name,
                      step_name=label, **_budget_kwargs(budget))


def run_with_fallback(cfg: Config, fallback: str | None, harness, call,
                      sticky: dict | None = None) -> tuple[StepResult, str | None]:
    """`call(harness)`; on a quota/auth stop retry once with the fallback harness.

    With a `sticky` dict, once the main harness was out of quota the fallback is used straight away
    for the rest of that loop instead of failing on the main one again at every step.
    """
    if sticky and sticky.get("alt") is not None:
        return call(sticky["alt"]), None
    res = call(harness)
    alt = S._fallback_for(cfg, fallback)
    if S._needs_fallback(res) and alt is not None:
        if alt.name == "copilot" and getattr(res, "kind", "") and not copilot_allowed(res.kind):
            raise CopilotPolicyError(res.kind)
        if sticky is not None:
            sticky["alt"] = alt
        return call(alt), f"{harness.name} -> {alt.name}"
    return res, None


class Budget:
    """A cap on what one `go` may spend, in ONE currency.

    Claude reports dollars, Copilot reports credits, and the two must never be added: a fallback agent in
    another currency used to count its 30 credits as 30 dollars and stop the chain. The cap applies to
    the unit of the first cost seen (`unit` fixes it up front); spending in any other unit is tracked in
    `other` and shown, but does not count against the limit. `None` or `0` means no limit.
    """

    def __init__(self, limit: float | None, unit: str | None = None):
        self.limit = limit
        self.unit = unit
        self.counted = 0.0
        self.other: dict[str, float] = {}
        self._lock = threading.Lock()

    @property
    def spent(self) -> float:
        with self._lock:
            return self.counted

    @spent.setter
    def spent(self, value: float) -> None:
        with self._lock:
            self.counted = float(value)

    def add_cost(self, cost, unit: str | None) -> None:
        if not cost:
            return
        unit = unit or "usd"
        with self._lock:
            if self.unit is None:
                self.unit = unit
            if unit == self.unit:
                self.counted += float(cost)
            else:
                self.other[unit] = self.other.get(unit, 0.0) + float(cost)

    def add(self, res: StepResult) -> None:
        self.add_cost(res.cost, res.cost_unit)

    def remaining_for(self, unit: str | None) -> float | None:
        """What this harness may still spend, or None when it has no enforceable cap in this unit."""
        with self._lock:
            if not self.limit or not unit:
                return None
            if self.unit is not None and self.unit != unit:
                return None
            return max(0.0, float(self.limit) - self.counted)

    @property
    def exhausted(self) -> bool:
        with self._lock:
            return bool(self.limit) and self.counted >= self.limit

    def describe(self) -> str:
        with self._lock:
            unit = f" {self.unit}" if self.unit else ""
            return f"budget of {self.limit:g}{unit} reached ({self.counted:.2f} spent)"


def _step_budget(budget: Budget, harness) -> float | None:
    """The remaining chain cap in the harness's own currency, ready for `run_step`."""
    return budget.remaining_for(getattr(harness, "budget_unit", None))


def _review_blockers(cfg: Config, feature: Path) -> tuple[list[str], str]:
    """(blocker texts of the newest review, the id of that review step), or ([], "") with no report to read."""
    review = latest_record(cfg, "review", feature.name)
    art = (review or {}).get("artifact_dir")
    report = find_report(Path(art), "consolidated_review_report.md") if art else None
    if report is None:
        return [], ""
    return list(parse_consolidated(report).get("blockers") or []), f"{review.get('run')}/{review.get('key')}"


def _settle_clean_review(cfg: Config, feature: Path) -> None:
    """A review with no blocker left closes what the ledger still had open for the design, as `fixed`."""
    scope = doc_scope(feature.name)
    entries = L.read(cfg.root)
    done = L.outcomes(entries)
    if not any(not f.get("repeat_of") and f["id"] not in done for f in L.findings(entries, scope)):
        return
    st = feature_state(cfg, feature)
    if not st["review_current"] or st["blockers"]:
        return
    review = st["review"] or {}
    L.record_round(cfg.root, scope, [], f"{review.get('run')}/{review.get('key')}")


def _rel(cfg: Config, path: Path | str) -> str:
    try:
        return Path(path).resolve().relative_to(cfg.root.resolve()).as_posix()
    except (ValueError, OSError):
        return str(path)


def _park_doc(cfg: Config, feature: Path, what: str, dry_run: bool) -> str:
    """The design scope stops iterating: a `blocking` entry asks a person. Returns what to tell the reader."""
    if dry_run:
        return "read the report"
    report = review_report_for(cfg, feature.name)
    q = D.add(feature, D.BLOCKING, f"design review of {feature.name} did not settle ({what}): accept the "
              f"remaining findings or send it back", _rel(cfg, report) if report else "the review report",
              f"[{doc_scope(feature.name)}]")
    return f"parked as {q.id} in {_rel(cfg, D.path_for(feature))}: read the report"


def _revise_gate(cfg: Config, feature: Path, why: str, revisions: int, max_rounds: int,
                 dry_run: bool) -> dict:
    """Before a revise pass: the ledger decides what to send and whether the scope has run out of rounds.

    {stop, reason, send}. `send` is None when there is no report to read the findings from (the pass then
    asks for every blocker, as it always did).
    """
    texts, source = _review_blockers(cfg, feature)
    rr = L.record_round(cfg.root, doc_scope(feature.name), texts, source) if texts and not dry_run else None
    if rr is not None and (rr["refused"] or rr["parked"] or not rr["new"]):
        why_parked = ("every blocker repeats one a previous round already sent" if not rr["new"]
                      and not rr["parked"] and not rr["refused"]
                      else f"no convergence after {L.MAX_ROUNDS} review round(s)")
        return {"stop": True, "send": None,
                "reason": f"{why}: {why_parked}; " + _park_doc(cfg, feature, why_parked, dry_run)}
    if revisions >= max_rounds:
        return {"stop": True, "send": None,
                "reason": f"{why} after {max_rounds} revision round(s): " + _park_doc(cfg, feature, why, dry_run)}
    return {"stop": False, "reason": "", "send": [f["text"] for f in rr["new"]] if rr is not None else None}


def advance(cfg: Config, feature: Path, rid: str, harness, *, implement: bool = False,
            analyze: bool = True, drift: bool = True, stack: str = "", max_rounds: int = 2,
            majors: bool = False, fallback: str | None = None, budget: Budget | None = None,
            stream: bool = True, dry_run: bool = False, only_one: bool = False,
            chunk: int = CHUNK_DEFAULT, sticky: dict | None = None) -> dict:
    """Take a feature as far as the options allow, one step at a time, stopping at the first problem."""
    if implement:
        require_step_consent(cfg, harness, "implement")
    budget = budget or Budget(None)
    out: dict = {"name": feature.name, "steps": [], "stopped": None, "reason": "", "switched": []}
    revisions = converges = stalled = design_steps = 0
    sticky = sticky if sticky is not None else {}
    last_harness = harness
    implement_steps: list[dict] = []
    implement_synced = False

    def sync_implementation(force: bool = False) -> None:
        nonlocal implement_synced
        if dry_run or implement_synced or not implement_steps:
            return
        if force or not _implement_open(feature):
            _sync_implement_context(cfg, feature, rid, last_harness, implement_steps)
            implement_synced = True

    while True:
        kind, why = next_step(cfg, feature, implement=implement, analyze=analyze, drift=drift,
                              majors=majors)
        out["reason"] = why
        if kind != "revise" and not dry_run:
            _settle_clean_review(cfg, feature)
        if kind is None:
            return out
        # only design steps count against the guard: implement is bounded by the task list and by
        # the "two chunks ticked nothing" rule, and a feature can need dozens of chunks
        if kind != "implement":
            design_steps += 1
            if design_steps > MAX_STEPS_PER_FEATURE:
                out["stopped"] = "loop"
                out["reason"] = f"no settled state after {design_steps - 1} design steps"
                return out
        if kind == "specify":
            out["stopped"] = "specify"
            return out
        send: list[str] | None = None
        if kind == "revise":
            gate = _revise_gate(cfg, feature, why, revisions, max_rounds, dry_run)
            if gate["stop"]:
                out["stopped"] = "revise"
                out["reason"] = gate["reason"]
                return out
            send = gate["send"]
            revisions += 1
        done_before = count_tasks(feature / "tasks.md")[0] if kind == "implement" else 0
        if budget.exhausted:
            sync_implementation(force=True)
            out["stopped"] = "budget"
            out["reason"] = budget.describe()
            return out

        def run_one(h, k=kind, findings=send) -> StepResult:
            nonlocal last_harness
            if k == "implement":
                last_harness = h
            return run_kind(
                cfg, k, feature, rid, h, stack=stack, stream=stream, dry_run=dry_run, majors=majors,
                chunk=chunk, findings=findings, budget=_step_budget(budget, h))

        res, switched = run_with_fallback(cfg, fallback, harness, run_one, sticky)
        if switched:
            out["switched"].append(f"{kind}: {switched}")
        budget.add(res)
        out["steps"].append({"kind": kind, **res.to_dict()})
        if kind == "implement":
            implement_steps.append(out["steps"][-1])
        if not res.ok:
            if kind == "implement":
                sync_implementation(force=True)
            out["stopped"] = kind
            out["reason"] = res.error or "the step failed"
            out["error_kind"] = res.error_kind
            return out
        if kind == "implement":
            stalled = stalled + 1 if count_tasks(feature / "tasks.md")[0] <= done_before else 0
            sync_implementation(force=only_one or stalled >= 2)
            if stalled >= 2:
                out["stopped"] = "implement"
                out["reason"] = "two chunks in a row ticked nothing"
                return out
        if dry_run or only_one:
            return out
        if kind == "drift" and implement and converges < 1 and (res.structured or {}).get("drift_found"):
            # the code diverged from the design: add the missing work to tasks.md, then implement again
            converges += 1
            conv, switched = run_with_fallback(cfg, fallback, harness, lambda h: run_kind(
                cfg, "converge", feature, rid, h, stream=stream, dry_run=dry_run,
                budget=_step_budget(budget, h)), sticky)
            if switched:
                out["switched"].append(f"converge: {switched}")
            budget.add(conv)
            out["steps"].append({"kind": "converge", **conv.to_dict()})
            if not conv.ok:
                out["stopped"] = "converge"
                out["reason"] = conv.error or "converge failed"
                return out


# ---------------- revise loop: review -> fix -> review ----------------

def do_fix_loop(cfg: Config, feature: Path, rid: str, harness, *, max_rounds: int = 2,
                majors: bool = False, fallback: str | None = None, stream: bool = True,
                dry_run: bool = False, budget: Budget | None = None) -> dict:
    """Review the feature, fix the blockers, review again; stop when clean or out of rounds."""
    out = advance(cfg, feature, rid, harness, implement=False, analyze=False, drift=False,
                  max_rounds=max_rounds, majors=majors, fallback=fallback, stream=stream,
                  dry_run=dry_run, budget=budget)
    st = feature_state(cfg, feature)
    out["blockers"] = st["blockers"]
    out["clean"] = bool(st["review_current"] and not st["blockers"])
    return out


# ---------------- go ----------------

def _split_wanted(material: str, cfg: Config, force: bool) -> bool:
    if force:
        return True
    body, src = prompts.expand_input(material, cfg.root)
    size = len(body)
    if src:
        # for an `@file` the "body" is only the instruction to read it: measure the file itself
        with contextlib.suppress(OSError):
            size = max(size, Path(src).stat().st_size)
    return size > 6000


def _all_features_completed(cfg: Config) -> bool:
    """Whether every Spec Kit feature has tasks and all of them are ticked."""
    features = S.features_with_spec(cfg)
    if not features:
        return False
    for feature in features:
        done, total = count_tasks(feature / "tasks.md")
        if total == 0 or done != total:
            return False
    return True


def _split_with_fallback(cfg: Config, fallback: str | None, harness, call,
                         sticky: dict) -> tuple[dict, str | None]:
    """Like `run_with_fallback`, for the dict result of `specify --split`."""
    if sticky.get("alt") is not None:
        return call(sticky["alt"]), None
    out = call(harness)
    if out.get("error_kind") not in ("quota", "auth"):
        return out, None
    alt = S._fallback_for(cfg, fallback)
    if alt is None:
        return out, None
    if alt.name == "copilot" and not copilot_allowed("split"):
        raise CopilotPolicyError("split")
    sticky["alt"] = alt
    return call(alt), f"{harness.name} -> {alt.name}"


def do_go(cfg: Config, idea: str, *, stack: str = "", split: bool | None = None,
          max_features: int = 6, implement: bool = False, analyze: bool = True,
          chunk: int = CHUNK_DEFAULT,
          drift: bool = True, max_rounds: int = 2, majors: bool = False,
          budget: float | None = None, fallback: str | None = None, harness=None,
          stream: bool = True, dry_run: bool = False, init: bool = True,
          jobs: int = 1, review_spec: bool = False, feature: str | None = None) -> dict:
    """idea -> specs -> plans -> tasks -> reviewed design (-> code -> drift), resumable."""
    h = harness or S.get_harness(cfg)
    out: dict = {"run_id": None, "harness": h.name, "features": {}, "steps": {}, "ok": True,
                 "stopped_at": None, "blockers": 0}
    if feature and idea.strip():
        out.update(ok=False, stopped_at="feature",
                   error="--feature points to an existing feature and cannot be combined with a new idea")
        return out
    selected_feature = None
    if feature:
        try:
            selected_feature = S.find_feature(cfg, feature)
        except SystemExit as exc:
            out.update(ok=False, stopped_at="feature",
                       error=str(exc) or f"feature not found: {feature}")
            return out
    if implement:
        require_step_consent(cfg, h, "implement")
    rid = S.ensure_run(cfg, None)
    meter = Budget(budget)
    sticky: dict = {}
    out["run_id"] = rid
    if init and not (cfg.root / ".specify").exists() and not dry_run:
        out["init"] = S.do_init(cfg, None)
    features = [selected_feature] if selected_feature is not None else S.features_with_spec(cfg)
    start_new = selected_feature is None and (not features or (bool(idea.strip()) and _all_features_completed(cfg)))
    if start_new:
        if not idea.strip():
            out.update(ok=False, stopped_at="specify",
                       error="no feature yet: pass an idea or @brief.md")
            return out
        previous_features = {feature.resolve() for feature in features}
        if _split_wanted(idea, cfg, bool(split)) and split is not False:
            split_budget = meter.remaining_for(getattr(h, "budget_unit", None))
            sp, switched = _split_with_fallback(
                cfg, fallback, h,
                lambda hh: S.do_specify_split(cfg, idea, rid, hh, stream, dry_run, max_features,
                                               **_budget_kwargs(split_budget)), sticky)
            if switched:
                out.setdefault("switched", []).append(f"specify --split: {switched}")
            out["steps"]["specify"] = {"ok": bool(sp.get("ok") or sp.get("dry_run")),
                                       "specs": [s["path"] for s in sp.get("specs", [])],
                                       "error": sp.get("error", ""),
                                       "error_kind": sp.get("error_kind", "")}
            ok = out["steps"]["specify"]["ok"]
            for step in (sp.get("steps") or {}).values():
                meter.add_cost(step.get("cost"), step.get("cost_unit"))
        else:
            specify_budget = meter.remaining_for(getattr(h, "budget_unit", None))
            res, switched = run_with_fallback(
                cfg, fallback, h,
                lambda hh: S.do_specify(cfg, idea, rid, hh, stream, dry_run,
                                        **_budget_kwargs(specify_budget)), sticky)
            if switched:
                out.setdefault("switched", []).append(f"specify: {switched}")
            meter.add(res)
            out["steps"]["specify"] = res.to_dict()
            ok = res.ok
        if not ok:
            out.update(ok=False, stopped_at="specify", error=out["steps"]["specify"].get("error", ""),
                       error_kind=out["steps"]["specify"].get("error_kind", ""))
            return out
        if dry_run:
            return out
        features = [feature for feature in S.features_with_spec(cfg)
                    if feature.resolve() not in previous_features]
        if not features:
            out.update(ok=False, stopped_at="specify",
                       error="specify finished without creating a new feature")
            return out
    elif idea.strip():
        out["note"] = "features already exist: resuming them (the idea was not specified again)"

    if sticky.get("alt") is not None:
        h = sticky["alt"]                    # keep using the fallback for every remaining feature

    if review_spec and not dry_run:
        for f in features:
            if (f / "plan.md").exists():
                continue                         # the spec review is only for a feature about to be planned
            spec = f / "spec.md"
            if not spec.exists():
                continue
            review_budget = meter.remaining_for(getattr(h, "budget_unit", None))
            rev, switched = run_with_fallback(
                cfg, fallback, h,
                lambda hh, feature=f, target=spec, review_budget=review_budget: S.do_review(
                    cfg, str(target), rid, hh, stage="feature_spec", default_file="spec.md",
                    step_name=f"review-spec-{feature.name}", stream=stream, dry_run=dry_run,
                    **_budget_kwargs(review_budget)), sticky)
            if switched:
                out.setdefault("switched", []).append(f"review-spec: {switched}")
            meter.add(rev)
            out["steps"][f"review-spec-{f.name}"] = rev.to_dict()
            if not rev.ok:
                out.update(ok=False, stopped_at=f"{f.name}:review-spec",
                           error=rev.error or "the spec review failed", error_kind=rev.error_kind)
                return out
            if rev.blockers:
                out.update(ok=False, stopped_at=f"{f.name}:review-spec",
                           error=(f"the feature_spec review left {len(rev.blockers)} blocker(s); "
                                  "fix spec.md before planning it"))
                return out
    def run_feature(f: Path) -> tuple[dict, dict]:
        result = advance(cfg, f, rid, h, implement=implement, analyze=analyze, drift=drift,
                         stack=stack, max_rounds=max_rounds, majors=majors, fallback=fallback,
                         chunk=chunk, budget=meter, stream=stream, dry_run=dry_run, sticky=sticky)
        st = feature_state(cfg, f)
        result["state"] = {k: st[k] for k in ("spec", "plan", "tasks", "tasks_done", "tasks_total",
                                              "tasks_manual", "blockers", "review_current")}
        return result, st

    jobs = max(1, int(jobs))
    if jobs > 1 and (implement or getattr(cfg, "review_chunks", False)):
        jobs = 1                    # capture()/git_snapshot are repo-wide: code-writing steps stay serial
    if jobs == 1 or dry_run or len(features) < 2:
        completed = [(f, *run_feature(f)) for f in features]
    else:
        with ThreadPoolExecutor(max_workers=jobs, thread_name_prefix="speckfish-feature") as pool:
            futures = {f: pool.submit(run_feature, f) for f in features}
            by_future = {future: f for f, future in futures.items()}
            by_feature = {by_future[future]: future.result()
                          for future in as_completed(futures.values())}
        completed = [(f, *by_feature[f]) for f in features]

    for f, result, st in completed:
        out["features"][f.name] = result
        if st["blockers"]:
            out["blockers"] += int(st["blockers"])
        if result["stopped"]:
            out["ok"] = False
            out["stopped_at"] = out["stopped_at"] or f"{f.name}:{result['stopped']}"
            if result["stopped"] in ("budget",) or result.get("error_kind") in ("quota", "auth"):
                break
        if dry_run:
            break
    if completed and not dry_run:
        pending = [f for f, _result, st in completed if st["tasks_pending"] > 0]
        if not implement or pending:
            S.set_active_feature(cfg, pending[0] if pending else completed[0][0])
    blocking = {f.name: [e.id for e in D.open_entries(f, D.BLOCKING)] for f in features}
    out["blocking"] = {n: q for n, q in blocking.items() if q}       # a decision a person owes: go does not exit 0
    out["spent"] = round(meter.spent, 3)
    out["spent_unit"] = meter.unit
    if meter.other:
        out["spent_other"] = {u: round(v, 3) for u, v in meter.other.items()}
    out["budget"] = budget
    run_dir = cfg.runs_dir / rid
    run_dir.mkdir(parents=True, exist_ok=True)
    write_json_atomic(run_dir / "go.json", out)
    return out
