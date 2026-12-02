"""Done means evidence: run each task's `check:` command and classify the outcome (PLAN.md, phase 4).

speckfish runs outside the agent, so it can execute the checks itself and does not have to take a
ticked checkbox on trust. Nothing here fails open: a timeout, a command that cannot start or a missing
command is `failing`, never `passing`.

States:
    proven    failed before the chunk, passes after it (red -> green)
    passing   passes now, nothing measured before (a stand-alone `speckfish verify`)
    vacuous   already passed before the work: the check proves nothing
    failing   non-zero exit, timeout, or a command that does not exist
    not-run   the task declares no check
"""
from __future__ import annotations

import os
import re
import subprocess
import sys
import time
from dataclasses import dataclass
from pathlib import Path

from . import proctree
from .store import write_json_atomic, write_text_atomic

PROVEN, PASSING, VACUOUS, FAILING, NOT_RUN = "proven", "passing", "vacuous", "failing", "not-run"
# the agent changed (or added) a task's `check:` during the chunk: a check it rewrote proves nothing
CHECK_CHANGED = "check-changed"
COUNTS_AS_DONE = (PROVEN, PASSING, VACUOUS)       # vacuous counts, with a warning (a failure under --strict)
DEFAULT_TIMEOUT = 300
_MAX_OUTPUT = 200_000


@dataclass
class CheckResult:
    cmd: str
    ok: bool
    exit_code: int | None = None
    timed_out: bool = False
    error: str = ""
    output: str = ""
    duration_s: float = 0.0

    @property
    def summary(self) -> str:
        if self.timed_out:
            return "timed out"
        if self.error:
            return self.error
        return f"exit {self.exit_code}"


def _clip(text: str) -> str:
    return text if len(text) <= _MAX_OUTPUT else text[:_MAX_OUTPUT] + "\n[output truncated]\n"


def run_check(cmd: str, cwd: Path | str, timeout: float = DEFAULT_TIMEOUT, echo: bool = True) -> CheckResult:
    """Run `cmd` through the shell in `cwd`, capturing stdout and stderr together.

    The command is printed first (it comes from tasks.md, so the person must be able to see what runs).
    """
    if echo:
        print(f"  $ {cmd}", file=sys.stderr, flush=True)
    t0 = time.monotonic()
    kwargs: dict = {"stdout": subprocess.PIPE, "stderr": subprocess.STDOUT, "stdin": subprocess.DEVNULL,
                    "cwd": str(cwd), "shell": True}
    if os.name == "nt":
        kwargs["creationflags"] = getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0)
    else:
        kwargs["start_new_session"] = True            # its own group, so a timeout can stop the whole tree
    try:
        proc = subprocess.Popen(cmd, **kwargs)
    except (OSError, ValueError) as exc:
        return CheckResult(cmd, False, error=f"could not start: {exc}", duration_s=time.monotonic() - t0)
    job = proctree.start(proc) if os.name == "nt" else None
    timed_out = False
    try:
        out, _ = proc.communicate(timeout=timeout)
    except subprocess.TimeoutExpired:
        timed_out = True
        proctree.kill_tree(proc, job)
        try:
            out, _ = proc.communicate(timeout=5)
        except (subprocess.TimeoutExpired, OSError, ValueError):
            out = b""                                 # a grandchild still holds the pipe: give up on the output
    except OSError as exc:
        proctree.kill_tree(proc, job)
        return CheckResult(cmd, False, error=f"could not read its output: {exc}", duration_s=time.monotonic() - t0)
    except BaseException:
        # Ctrl+C (or anything else) while a check runs: on POSIX the check has its own session, so the
        # terminal's SIGINT never reaches it. Stop the whole tree before letting the interrupt through.
        proctree.kill_tree(proc, job)
        raise
    finally:
        if job is not None:
            job.close()
    text = _clip((out or b"").decode("utf-8", errors="replace"))
    code = proc.returncode
    return CheckResult(cmd, ok=(not timed_out and code == 0), exit_code=code, timed_out=timed_out, output=text,
                       error="" if code is not None else "no exit code", duration_s=time.monotonic() - t0)


def classify(check: str | None, before: CheckResult | None, after: CheckResult | None) -> str:
    """The state of one task from what its check did before the work (if measured) and after it."""
    if not check:
        return NOT_RUN
    if after is None or not after.ok:
        return FAILING
    if before is None:
        return PASSING
    return VACUOUS if before.ok else PROVEN


def counts_as_done(state: str, strict: bool = False) -> bool:
    return state in COUNTS_AS_DONE and not (strict and state == VACUOUS)


# ---------------- evidence on disk ----------------

def _safe(task_id: str) -> str:
    return re.sub(r"[^A-Za-z0-9._-]+", "-", task_id.lstrip("~")).strip("-")[:60] or "task"


def evidence_dir(runs_dir: Path, rid: str, feature: str) -> Path:
    d = Path(runs_dir) / rid / "artifacts" / f"verify-{feature}"
    d.mkdir(parents=True, exist_ok=True)
    return d


def write_log(folder: Path, task_id: str, phase: str, res: CheckResult) -> Path:
    """`<task>.before.log` / `<task>.after.log`: the command, how it ended and everything it printed."""
    path = Path(folder) / f"{_safe(task_id)}.{phase}.log"
    head = f"$ {res.cmd}\n[{res.summary}; {res.duration_s:.1f}s]\n\n"
    write_text_atomic(path, head + res.output)
    return path


def load_entries(folder: Path) -> dict[str, dict]:
    from .store import read_json_retry
    data = read_json_retry(Path(folder) / "verify.json")
    return dict(data.get("tasks") or {}) if isinstance(data, dict) else {}


def write_entries(folder: Path, feature: str, entries: dict[str, dict], extra: dict | None = None) -> Path:
    """`verify.json`: one entry per task, merged by the caller so chunks of one run add to each other."""
    counts: dict[str, int] = {}
    for e in entries.values():
        counts[e["state"]] = counts.get(e["state"], 0) + 1
    path = Path(folder) / "verify.json"
    write_json_atomic(path, {"feature": feature, "counts": counts, "tasks": entries, **(extra or {})})
    return path


def entry(task: dict, state: str, before: CheckResult | None, after: CheckResult | None,
          folder: Path | None = None) -> dict:
    e = {"state": state, "check": task.get("check"), "text": task.get("text", "")[:200]}
    for phase, res in (("before", before), ("after", after)):
        if res is not None:
            e[phase] = {"ok": res.ok, "exit_code": res.exit_code, "timed_out": res.timed_out,
                        "error": res.error, "duration_s": round(res.duration_s, 2)}
            if folder is not None:
                e[phase]["log"] = f"{_safe(task['id'])}.{phase}.log"
    return e


def record_entry(folder: Path, feature: str, task: dict, state: str, before: CheckResult | None,
                 after: CheckResult | None) -> None:
    entries = load_entries(folder)
    old = entries.get(task["id"], {})
    new = entry(task, state, before, after, folder)
    if before is None and "before" in old:
        new["before"] = old["before"]               # keep the red measurement an earlier call took
    entries[task["id"]] = new
    write_entries(folder, feature, entries)


def render_markdown(feature: str, tasks: list[dict], entries: dict[str, dict], manual: list[str],
                    trace_report: dict | None = None, strict: bool = False,
                    decisions: list[str] | None = None) -> str:
    """`verification.md`: the closing record, readable without opening anything else."""
    counts: dict[str, int] = {}
    for e in entries.values():
        counts[e["state"]] = counts.get(e["state"], 0) + 1
    lines = [f"# Verification: {feature}", "",
             "Each ticked task's `check:` was run by speckfish itself (no agent).", "",
             "| State | Tasks |", "|---|---|"]
    for state in (PROVEN, PASSING, VACUOUS, FAILING, CHECK_CHANGED, NOT_RUN):
        lines.append(f"| {state} | {counts.get(state, 0)} |")
    lines += ["", "## Tasks", "", "| Task | State | Check | Log |", "|---|---|---|---|"]
    for t in tasks:
        found = entries.get(t["id"])
        if not found:
            continue
        log = (found.get("after") or {}).get("log", "")
        check = f"`{found['check']}`" if found.get("check") else ""
        lines.append(f"| {t['id']} | {found['state']} | {check} | {log} |")
    bad = [t["id"] for t in tasks if entries.get(t["id"], {}).get("state") in (FAILING, CHECK_CHANGED)]
    vac = [t["id"] for t in tasks if entries.get(t["id"], {}).get("state") == VACUOUS]
    notrun = [t["id"] for t in tasks if entries.get(t["id"], {}).get("state") == NOT_RUN]
    if bad:
        lines += ["", "## Failing", "", ", ".join(bad)]
    if vac:
        lines += ["", "## Vacuous" + (" (a failure with --strict)" if strict else " (warning)"), "",
                  "The check already passed before the work, so it proves nothing: " + ", ".join(vac)]
    lines += ["", "## Not verified", "",
              "No check (not-run): " + (", ".join(notrun) or "none"),
              "Marked [MANUAL] (for a person): " + (", ".join(manual) or "none")]
    if decisions:
        lines += ["", "## Open decisions (decision-queue.md)", "", *[f"- {d}" for d in decisions]]
    if trace_report is not None:
        from .trace import render_lines
        lines += ["", "## Traceability (report only)", "", *render_lines(trace_report)]
    return "\n".join(lines) + "\n"


def write_markdown(folder: Path, text: str) -> Path:
    path = Path(folder) / "verification.md"
    write_text_atomic(path, text)
    return path


__all__ = [
    "CHECK_CHANGED",
    "FAILING",
    "NOT_RUN",
    "PASSING",
    "PROVEN",
    "VACUOUS",
    "CheckResult",
    "classify",
    "counts_as_done",
    "entry",
    "evidence_dir",
    "load_entries",
    "record_entry",
    "render_markdown",
    "run_check",
    "write_entries",
    "write_log",
    "write_markdown",
]
