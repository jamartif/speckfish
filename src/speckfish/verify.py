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

import contextlib
import hashlib
import json
import os
import re
import subprocess
import sys
import threading
import time
from dataclasses import dataclass
from pathlib import Path

from . import proctree
from .config import set_verify_consent, verify_env
from .store import secure_dir, secure_file, write_json_atomic, write_text_atomic

PROVEN, PASSING, VACUOUS, FAILING, NOT_RUN = "proven", "passing", "vacuous", "failing", "not-run"
# the agent changed (or added) a task's `check:` during the chunk: a check it rewrote proves nothing
CHECK_CHANGED = "check-changed"
COUNTS_AS_DONE = (PROVEN, PASSING, VACUOUS)       # vacuous counts, with a warning (a failure under --strict)
DEFAULT_TIMEOUT = 300
_MAX_OUTPUT = 200_000


def checks_hash(tasks: list[dict]) -> str:
    """A stable hash of the exact, ordered `check:` strings in tasks.md."""
    checks = [t.get("check") for t in tasks if t.get("check")]
    raw = json.dumps(checks, ensure_ascii=False, separators=(",", ":"))
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


def consent_matches(cfg, tasks: list[dict]) -> bool:
    """True when the person's saved consent covers exactly this list.

    `None` is the in-memory/test form (`Config(root=..., verify=True)`): there is no persisted list to compare.
    A loaded legacy record has an empty hash and therefore asks once before it is upgraded.
    """
    if not getattr(cfg, "verify", False):
        return False
    saved = getattr(cfg, "verify_consent_hash", None)
    return saved is None or saved == checks_hash(tasks)


def remember_consent(cfg, tasks: list[dict]) -> None:
    digest = checks_hash(tasks)
    set_verify_consent(cfg.root, True, digest)
    cfg.verify = True
    cfg.verify_consent_hash = digest


def ensure_consent(cfg, tasks: list[dict], yes: bool = False) -> tuple[bool, str]:
    """Ask for the exact check list when needed; `yes` accepts it for this run only."""
    if not any(t.get("check") for t in tasks) or consent_matches(cfg, tasks):
        return True, ""
    if yes:
        return True, ""
    cmds = [t["check"] for t in tasks if t.get("check")]
    listing = "\n".join(f"  $ {display_command(c)}" for c in dict.fromkeys(cmds))
    msg = ("speckfish runs the check: commands of tasks.md outside any sandbox. Read them, then run again "
           "with --yes (or accept them for this project: `speckfish config verify=true`)")
    if not (sys.stdin.isatty() and sys.stderr.isatty()):
        return False, msg
    env_names = ", ".join(sorted(verify_env(getattr(cfg, "verify_env_allowlist", "")))) or "(none)"
    print(f"speckfish will run these commands from tasks.md, outside any sandbox:\n{listing}\n"
          f"environment: {env_names} (names only). --yes is not a sandbox.", file=sys.stderr)
    try:
        answer = input("Run them? [y/N] ").strip().lower()
    except EOFError:
        answer = ""
    if answer not in ("y", "yes", "s", "si", "sí"):
        return False, "not confirmed"
    remember_consent(cfg, tasks)
    return True, ""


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


_ANSI_CSI = re.compile(r"\x1b\[[0-?]*[ -/]*[@-~]")
_ANSI_OSC = re.compile(r"\x1b\][^\x07\x1b]*(?:\x07|\x1b\\)")
_ANSI_ESC = re.compile(r"\x1b[@-_]?")
_CONTROL = re.compile(r"[\x00-\x1f\x7f-\x9f\u202a-\u202e\u2066-\u2069]")


def display_command(cmd: str) -> str:
    """The command as it may be printed: no ANSI/OSC or control characters from tasks.md.

    The original stays in `CheckResult.cmd` and in the evidence log; only the terminal copy is cleaned.
    """
    text = _ANSI_OSC.sub("", cmd)
    text = _ANSI_CSI.sub("", text)
    text = _ANSI_ESC.sub("", text)
    return _CONTROL.sub(" ", text).strip()


class _BoundedOutput:
    """Accumulate at most the cap while the reader keeps draining the pipe (the child must not block)."""

    def __init__(self, limit: int):
        self.limit = limit
        self.data = bytearray()
        self.truncated = False
        self.lock = threading.Lock()

    def feed(self, chunk: bytes) -> None:
        with self.lock:
            room = self.limit - len(self.data)
            if room > 0:
                self.data.extend(chunk[:room])
            if len(chunk) > room:
                self.truncated = True

    def text(self) -> str:
        with self.lock:
            text = bytes(self.data).decode("utf-8", errors="replace")
            return text + ("\n[output truncated]\n" if self.truncated else "")


def _drain(stream, sink: _BoundedOutput) -> None:
    read = getattr(stream, "read1", stream.read)
    try:
        while chunk := read(8192):
            sink.feed(chunk)
    except (OSError, ValueError):
        pass


def run_check(cmd: str, cwd: Path | str, timeout: float = DEFAULT_TIMEOUT, echo: bool = True,
              env: dict | None = None) -> CheckResult:
    """Run `cmd` through the shell in `cwd`, capturing stdout and stderr together.

    The command is printed first (it comes from tasks.md, so the person must be able to see what runs).
    """
    if echo:
        print(f"  $ {display_command(cmd)}", file=sys.stderr, flush=True)
    t0 = time.monotonic()
    kwargs: dict = {"stdout": subprocess.PIPE, "stderr": subprocess.STDOUT, "stdin": subprocess.DEVNULL,
                    "cwd": str(cwd), "shell": True, "env": verify_env() if env is None else env}
    if os.name == "nt":
        kwargs["creationflags"] = getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0)
    else:
        kwargs["start_new_session"] = True            # its own group, so a timeout can stop the whole tree
    try:
        proc = subprocess.Popen(cmd, **kwargs)
    except (OSError, ValueError) as exc:
        return CheckResult(cmd, False, error=f"could not start: {exc}", duration_s=time.monotonic() - t0)
    job = proctree.start(proc) if os.name == "nt" else None
    stream = proc.stdout
    if stream is None:                        # Popen(PIPE) always gives a stream; keep the type honest
        proctree.kill_tree(proc, job)
        return CheckResult(cmd, False, error="could not read its output: no pipe",
                           duration_s=time.monotonic() - t0)
    timed_out = False
    sink = _BoundedOutput(_MAX_OUTPUT)
    reader = threading.Thread(target=_drain, args=(stream, sink), daemon=True)
    reader.start()
    try:
        proc.wait(timeout=timeout)
    except subprocess.TimeoutExpired:
        timed_out = True
        proctree.kill_tree(proc, job)
        with contextlib.suppress(subprocess.TimeoutExpired, OSError, ValueError):
            proc.wait(timeout=5)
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
    reader.join(timeout=5)
    if reader.is_alive():
        with contextlib.suppress(OSError, ValueError):
            stream.close()
        reader.join(timeout=1)
    text = sink.text()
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
    secure_dir(d)
    return d


def write_log(folder: Path, task_id: str, phase: str, res: CheckResult) -> Path:
    """`<task>.before.log` / `<task>.after.log`: the command, how it ended and everything it printed."""
    path = Path(folder) / f"{_safe(task_id)}.{phase}.log"
    head = f"$ {res.cmd}\n[{res.summary}; {res.duration_s:.1f}s]\n\n"
    write_text_atomic(path, head + res.output)
    secure_file(path)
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
    secure_file(path)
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
    secure_file(path)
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
