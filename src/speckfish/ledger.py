"""The findings ledger: what reviews reported, round by round, so a review loop converges (PLAN.md, phase 5.2).

`.speckfish/ledger.jsonl` is append-only, one JSON object per line:

    finding   a blocker a review reported (`repeat_of` when it is the same one again)
    round     one review of a scope, with the findings it reported and how many are still open
    outcome   how a finding ended: fixed (inferred), or false / intentional / irrelevant / fixed (by a person)
    reset     a person decided on a parked scope: its rounds start again

A scope is `<feature>/doc` (the design documents, `revise`) or `<feature>/<rid>/chunk-<n>` (a chunk of code, 5.4).
A scope gets MAX_ROUNDS reviews; the next one is refused and the scope is parked (decision queue, 5.3).
The same finding twice is not sent to the agent that fixes things twice.
"""
from __future__ import annotations

import contextlib
import hashlib
import json
import os
import re
import time
from datetime import datetime
from pathlib import Path
from typing import Any, cast

from .store import file_lock, read_json_cached, write_bytes_atomic, write_json_atomic, write_text_atomic

MAX_ROUNDS = 3
DECISIONS_LOCK_TIMEOUT = 3600
SAME_FILE = 0.5          # Jaccard overlap of the words that makes two findings of one file the same finding
SAME_CLASS = 0.2         # ... and of one class, whatever the file
OUTCOMES = ("fixed", "false", "intentional", "irrelevant")
HUMAN_CLOSED = ("false", "intentional", "irrelevant")      # a person said: do not raise it again

_WORD = re.compile(r"[a-z0-9_]{3,}")
_PATH = re.compile(r"(?<![\w/.-])((?:[\w.-]+/)*[\w-][\w.-]*\.[A-Za-z]\w{0,5})(?::(\d+))?(?![\w/])")
_NOT_PATHS = {"e.g", "i.e", "etc", "vs"}
_CLASSES = (
    ("security", ("security", "inject", "xss", "csrf", "secret", "credential", "password", "authz", "authn",
                  "sanitiz", "escape", "permission")),
    ("tests", ("test", "coverage", "assert", "fixture", "flaky")),
    ("errors", ("error handling", "exception", "unhandled", "swallow", "crash", "null", "timeout", "retry")),
    ("concurrency", ("race", "deadlock", "concurren", "thread", "atomic", "lock")),
    ("scope", ("unrequested", "not requested", "out of scope", "extra ", "beyond the spec", "no requirement")),
    ("spec", ("missing", "not implemented", "requirement", "misunderstood", "does not match the spec", "fr-0")),
    ("naming", ("naming", "rename", "typo", "style", "readab", "comment")),
    ("performance", ("performance", "slow", "n+1", "memory", "leak", "quadratic")),
)
# a failure scenario: what happens, and when
_SCENARIO = re.compile(r"\b(when|if|whenever|causes?|results? in|leads? to|fails?|raises?|crash\w*|breaks?|"
                       r"allows?|lets?|returns?|would|will|cuando|si|provoca|falla)\b", re.I)


def ledger_path(root: Path) -> Path:
    return Path(root) / ".speckfish" / "ledger.jsonl"


def _now() -> str:
    return datetime.now().isoformat(timespec="microseconds")


def _decisions_file(root: Path) -> Path:
    home = Path(os.environ.get("SPECKFISH_HOME") or (Path.home() / ".speckfish"))
    return home / "ledger-decisions.json"


def _decisions(root: Path) -> dict:
    data = read_json_cached(_decisions_file(root))
    projects = data.get("projects") if isinstance(data, dict) else None
    entry = (projects or {}).get(str(Path(root).resolve()))
    if not isinstance(entry, dict):
        return {"findings": {}, "resets": {}}
    return {"findings": dict(entry.get("findings") or {}), "resets": dict(entry.get("resets") or {})}


class JournalLockError(SystemExit):
    """The human journal lock could not be acquired."""


class _JournalLock:
    """An OS-owned lock: POSIX flock, Windows msvcrt locking. It has no mtime-based staleness."""

    def __init__(self, path: Path, timeout: float | None = None):
        self.path = Path(path)
        self.timeout = DECISIONS_LOCK_TIMEOUT if timeout is None else timeout
        self.fd = -1

    def _try_lock(self, fd: int) -> None:
        if os.name == "nt":
            import msvcrt
            module = cast(Any, msvcrt)
            if os.fstat(fd).st_size == 0:
                os.write(fd, b"\0")
            os.lseek(fd, 0, os.SEEK_SET)
            module.locking(fd, module.LK_NBLCK, 1)
        else:
            import fcntl
            module = cast(Any, fcntl)
            module.flock(fd, module.LOCK_EX | module.LOCK_NB)

    def __enter__(self) -> bool:
        self.path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        deadline = time.monotonic() + max(0.0, float(self.timeout))
        while True:
            fd = -1
            try:
                fd = os.open(self.path, os.O_CREAT | os.O_RDWR, 0o600)
                self._try_lock(fd)
                self.fd = fd
                return True
            except OSError:
                if fd >= 0:
                    with contextlib.suppress(OSError):
                        os.close(fd)
                if time.monotonic() >= deadline:
                    return False
                time.sleep(0.02)

    def __exit__(self, *_exc: object) -> None:
        if self.fd < 0:
            return
        try:
            if os.name == "nt":
                import msvcrt
                module = cast(Any, msvcrt)
                os.lseek(self.fd, 0, os.SEEK_SET)
                module.locking(self.fd, module.LK_UNLCK, 1)
            else:
                import fcntl
                module = cast(Any, fcntl)
                module.flock(self.fd, module.LOCK_UN)
        finally:
            with contextlib.suppress(OSError):
                os.close(self.fd)
            self.fd = -1


def _write_decisions(root: Path, data: dict) -> None:
    path = _decisions_file(root)
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    with decisions_lock(root) as acquired:
        if not acquired:
            raise JournalLockError("could not acquire the human decision journal lock; try again")
        current = read_json_cached(path)
        projects = dict(current.get("projects") or {}) if isinstance(current, dict) else {}
        projects[str(Path(root).resolve())] = data
        write_json_atomic(path, {"projects": projects})
        with contextlib.suppress(OSError):
            os.chmod(path, 0o600)


def _entry_hash(entry: dict) -> str:
    raw = json.dumps(entry, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


# ---------------- reading the words of a finding ----------------

def words(text: str) -> set[str]:
    return set(_WORD.findall(_PATH.sub(" ", text).lower()))


def jaccard(a: set[str], b: set[str]) -> float:
    return len(a & b) / len(a | b) if a and b else 0.0


def file_of(text: str) -> str:
    """The file a finding is about (`src/a.py:12` -> `src/a.py`), or ''."""
    for m in _PATH.finditer(text):
        if m.group(1).lower() not in _NOT_PATHS and not m.group(1).replace(".", "").isdigit():
            return m.group(1).replace("\\", "/")
    return ""


def class_of(text: str) -> str:
    low = text.lower()
    for name, keys in _CLASSES:
        if any(k in low for k in keys):
            return name
    return ""


def is_anchored(text: str) -> bool:
    """A blocker names a `file:line` and a failure scenario. Report only: it never changes an exit code."""
    return any(m.group(2) for m in _PATH.finditer(text)) and bool(_SCENARIO.search(text))


def same_finding(a: dict, b: dict) -> bool:
    """The rule of the plan: one file and >= 50 % of the words, or one class and >= 20 %."""
    score = jaccard(words(a["text"]), words(b["text"]))
    if a.get("file") and a.get("file") == b.get("file") and score >= SAME_FILE:
        return True
    return bool(a.get("class")) and a.get("class") == b.get("class") and score >= SAME_CLASS


# ---------------- the file ----------------

def read(root: Path) -> list[dict]:
    try:
        text = ledger_path(root).read_text(encoding="utf-8")
    except OSError:
        return []
    out = []
    for line in text.splitlines():
        try:
            obj = json.loads(line)
        except ValueError:
            continue                                  # a torn line must not hide the rest
        if isinstance(obj, dict):
            out.append(obj)
    return out


def _append_locked(root: Path, objs: list[dict]) -> None:
    """Add lines to the file; the caller holds the lock. The whole file is replaced atomically."""
    path = ledger_path(root)
    try:
        old = path.read_text(encoding="utf-8")
    except OSError:
        old = ""
    if old and not old.endswith("\n"):
        old += "\n"
    write_text_atomic(path, old + "".join(json.dumps(o, ensure_ascii=False) + "\n" for o in objs))


def append(root: Path, objs: list[dict]) -> None:
    with file_lock(ledger_path(root)):
        _append_locked(root, objs)


def snapshot(root: Path) -> bytes | None:
    """The complete ledger bytes before an agent runs, or None when it does not exist."""
    try:
        return ledger_path(root).read_bytes()
    except FileNotFoundError:
        return None
    except OSError:
        return b""                              # an unreadable file is still protected by a failed restore


def restore_if_changed(root: Path, before: bytes | None) -> tuple[bool, str]:
    """Put the exact ledger bytes back when an agent changed them. (changed, error)."""
    path = ledger_path(root)
    try:
        current = path.read_bytes()
    except FileNotFoundError:
        current = None
    except OSError as exc:
        return True, f"could not read the findings ledger to restore it: {exc}"
    if current == before:
        return False, ""
    try:
        if before is None:
            path.unlink()
        else:
            write_bytes_atomic(path, before)
        after = path.read_bytes() if path.exists() else None
        if after != before:
            return True, "the findings ledger changed and could not restore it exactly"
    except (OSError, UnicodeDecodeError) as exc:
        return True, f"the findings ledger changed and could not restore it: {exc}"
    return True, ""


def decisions_lock(root: Path, timeout: float | None = None):
    """The OS lock for the human journal; hold it across an agent run and its restore."""
    path = _decisions_file(root)
    return _JournalLock(path.with_name(path.name + ".lock"), timeout=timeout)


def decisions_snapshot(root: Path, *, lock: bool = True) -> bytes | None:
    """The complete human journal before an agent runs, or None when it does not exist."""
    path = _decisions_file(root)
    def read() -> bytes | None:
        try:
            return path.read_bytes()
        except FileNotFoundError:
            return None
        except OSError:
            return b""                              # an unreadable journal is still protected by a failed restore

    if not lock:
        return read()
    with decisions_lock(root) as acquired:
        if not acquired:
            raise JournalLockError("could not acquire the human decision journal lock")
        return read()


def restore_decisions_if_changed(root: Path, before: bytes | None, *, lock: bool = True) -> tuple[bool, str]:
    """Restore the complete human journal when an agent changed it. (changed, error)."""
    path = _decisions_file(root)

    def restore() -> tuple[bool, str]:
        try:
            current = path.read_bytes()
        except FileNotFoundError:
            current = None
        except OSError as exc:
            return True, f"could not read the human decision journal to restore it: {exc}"
        if current == before:
            return False, ""
        try:
            if before is None:
                path.unlink()
            else:
                write_bytes_atomic(path, before)
            after = path.read_bytes() if path.exists() else None
            if after != before:
                return True, "the human decision journal changed and could not restore it exactly"
        except (OSError, UnicodeDecodeError) as exc:
            return True, f"the human decision journal changed and could not restore it: {exc}"
        return True, ""

    if not lock:
        return restore()
    with decisions_lock(root) as acquired:
        if not acquired:
            return True, "could not acquire the human decision journal lock to restore it"
        return restore()


# ---------------- the state of a scope ----------------

def rounds_used(entries: list[dict], scope: str, root: Path | None = None) -> int:
    """Reviews of the scope since it last converged (a round with nothing open) or was reset by a person."""
    if root is not None:
        reset_at = _decisions(root)["resets"].get(scope)
        if isinstance(reset_at, str):
            entries = [e for e in entries if str(e.get("at") or "") > reset_at]
    n = 0
    for e in entries:
        if e.get("scope") != scope:
            continue
        if e.get("type") == "round":
            n = 0 if not e.get("open") else n + 1
    return n


def outcomes(entries: list[dict], root: Path | None = None) -> dict[str, dict]:
    """{finding id: its last automatic outcome}, plus this person's private outcomes when `root` is given."""
    done = {e["id"]: e for e in entries
            if e.get("type") == "outcome" and e.get("id") and e.get("by") == "auto"}
    if root is not None:
        done.update(_decisions(root)["findings"])
    return done


def findings(entries: list[dict], scope: str | None = None) -> list[dict]:
    return [e for e in entries if e.get("type") == "finding" and (scope is None or e.get("scope") == scope)]


def _root_id(f: dict) -> str:
    return f.get("repeat_of") or f["id"]


def _stale_ids(entries: list[dict], scope: str, root: Path | None = None) -> set[str]:
    """Findings registered before a person last reset the scope: they are history, not something to repeat."""
    cutoff = _decisions(root)["resets"].get(scope) if root is not None else None
    if isinstance(cutoff, str):
        return {e["id"] for e in entries if e.get("type") == "finding"
                and str(e.get("at") or "") <= cutoff}
    return set()


def match(entries: list[dict], scope: str, text: str, known: dict[str, dict] | None = None,
          root: Path | None = None) -> dict | None:
    """The registered finding of this scope a new text repeats (not one already fixed), or None.

    What a person closed as false, intentional or irrelevant is always remembered; everything else
    registered before the person last reset the scope is forgotten, so a retry starts clean.
    """
    done = known if known is not None else outcomes(entries, root)
    stale = _stale_ids(entries, scope, root)
    probe = {"text": text, "file": file_of(text), "class": class_of(text)}
    for f in findings(entries, scope):
        out = (done.get(_root_id(f)) or {}).get("outcome")
        if out == "fixed" or (f["id"] in stale and out not in HUMAN_CLOSED):
            continue                                  # it came back after a fix, or after a reset: a new finding
        if same_finding(probe, f):
            return f
    return None


def record_round(root: Path, scope: str, texts: list[str], source: str = "") -> dict:
    """Register one review of `scope` that reported `texts` as blockers.

    Returns {round, new, repeats, fixed, open, refused, parked}:
      new      findings seen for the first time: the only ones to send to the agent that fixes
      repeats  findings already registered (or closed by a person): not sent again
      fixed    ids that were open and are gone: closed as `fixed`
      refused  the scope had used its rounds: nothing was recorded
      parked   this was the last round and something is still open: stop iterating
    The same `source` (the review step it came from) is never recorded twice.
    """
    with file_lock(ledger_path(root)):
        entries = read(root)
        if source:
            reset_at = _decisions(root)["resets"].get(scope)
            recent = [e for e in entries if not isinstance(reset_at, str)
                      or str(e.get("at") or "") > reset_at]
            prior = [e for e in recent if e.get("type") == "round" and e.get("scope") == scope
                     and e.get("source") == source]
            if prior:
                ids = set(prior[-1].get("ids") or [])
                fs = [f for f in findings(entries, scope) if f["id"] in ids]
                done = outcomes(entries, root)
                return {"round": prior[-1]["round"], "new": [f for f in fs if not f.get("repeat_of")],
                        "repeats": [f for f in fs if f.get("repeat_of")], "fixed": [],
                        "open": prior[-1].get("open", 0), "refused": False,
                        "parked": bool(prior[-1].get("open")) and prior[-1]["round"] >= MAX_ROUNDS,
                        "closed_by_person": [f for f in fs if (done.get(_root_id(f)) or {}).get("outcome")
                                             in HUMAN_CLOSED]}
        used = rounds_used(entries, scope, root)
        if texts and used >= MAX_ROUNDS:
            return {"round": used + 1, "new": [], "repeats": [], "fixed": [], "open": len(texts),
                    "refused": True, "parked": True, "closed_by_person": []}
        n = used + 1
        done = outcomes(entries, root)
        counter = len(findings(entries))
        new_entries: list[dict] = []
        registered: list[dict] = []
        matched_roots: set[str] = set()
        seen_texts: set[str] = set()
        for text in texts:
            text = " ".join(text.split())[:400]
            if not text or text in seen_texts:
                continue
            seen_texts.add(text)
            prior_f = match(entries, scope, text, done, root)
            counter += 1
            f = {"type": "finding", "id": f"F{counter}", "scope": scope, "round": n, "sev": "blocker",
                 "text": text, "file": file_of(text), "class": class_of(text), "anchored": is_anchored(text),
                 "repeat_of": _root_id(prior_f) if prior_f else None, "at": _now()}
            new_entries.append(f)
            registered.append(f)
            if prior_f:
                matched_roots.add(_root_id(prior_f))
        fixed = []
        for f in findings(entries, scope):
            if f.get("repeat_of") or f["id"] in done or f["id"] in matched_roots:
                continue
            fixed.append(f["id"])                     # open before, not reported now: it was fixed
            new_entries.append({"type": "outcome", "id": f["id"], "outcome": "fixed", "by": "auto",
                                "round": n, "at": _now()})
        person = [f for f in registered if f.get("repeat_of") and
                  (done.get(f["repeat_of"]) or {}).get("outcome") in HUMAN_CLOSED]
        still_open = {f["id"] for f in registered if not f.get("repeat_of")}
        still_open |= {r for r in matched_roots if (done.get(r) or {}).get("outcome") not in HUMAN_CLOSED}
        new_entries.append({"type": "round", "scope": scope, "round": n, "source": source,
                            "ids": [f["id"] for f in registered], "open": len(still_open), "at": _now()})
        _append_locked(root, new_entries)
        return {"round": n, "new": [f for f in registered if not f.get("repeat_of")],
                "repeats": [f for f in registered if f.get("repeat_of")], "fixed": fixed,
                "open": len(still_open), "refused": False,
                "parked": bool(still_open) and n >= MAX_ROUNDS, "closed_by_person": person}


def suppressed(root: Path, scope: str, texts: list[str]) -> list[str]:
    """The texts a person already closed as false, intentional or irrelevant: they are not blockers any more."""
    entries = read(root)
    if not entries:
        return []
    done = outcomes(entries, root)
    out = []
    for t in texts:
        f = match(entries, scope, " ".join(t.split()), done, root)
        if f and (done.get(_root_id(f)) or {}).get("outcome") in HUMAN_CLOSED:
            out.append(t)
    return out


def set_outcome(root: Path, finding_id: str, outcome: str) -> str | None:
    """A person closes a finding in their private journal. Returns an error message, or None."""
    if outcome not in OUTCOMES:
        return f"outcome must be one of: {', '.join(OUTCOMES)}"
    with file_lock(ledger_path(root)):
        entries = read(root)
        target = next((f for f in findings(entries) if f["id"].lower() == finding_id.lower()), None)
        if target is None:
            return f"no finding {finding_id} in {ledger_path(root).name}"
        data = _decisions(root)
        data["findings"][target["id"]] = {"outcome": outcome, "scope": target["scope"],
                                          "at": _now(), "entry_sha256": _entry_hash(target)}
        try:
            _write_decisions(root, data)
        except JournalLockError as exc:
            return str(exc)
    return None


def settle_scope(root: Path, scope: str, outcome: str | None) -> str | None:
    """A person decided on a parked scope: journal it and start its rounds again."""
    with file_lock(ledger_path(root)):
        entries = read(root)
        done = outcomes(entries, root)
        data = _decisions(root)
        if outcome:
            for f in findings(entries, scope):
                if not f.get("repeat_of") and f["id"] not in done:
                    data["findings"][f["id"]] = {"outcome": outcome, "scope": f["scope"],
                                                 "at": _now(), "entry_sha256": _entry_hash(f)}
        data["resets"][scope] = _now()
        try:
            _write_decisions(root, data)
        except JournalLockError as exc:
            return str(exc)
    return None


# ---------------- reading it back ----------------

def view(root: Path, feature: str | None = None) -> list[dict]:
    """Findings with their current state: {..., state: open | repeat | fixed | false | ...}."""
    entries = read(root)
    done = outcomes(entries, root)
    rows = []
    for f in findings(entries):
        if feature and not f["scope"].startswith(feature + "/"):
            continue
        out = (done.get(_root_id(f)) or {}).get("outcome")
        state = out or ("repeat" if f.get("repeat_of") else "open")
        if f.get("repeat_of") and out is None:
            state = f"repeat of {f['repeat_of']}"
        rows.append({**f, "state": state, "outcome": (done.get(f["id"]) or {}).get("outcome")})
    return rows


def stats(root: Path, feature: str | None = None) -> dict:
    """The noise measured: repeats, findings a person called false, rounds per scope."""
    entries = read(root)
    keep = (lambda s: s.startswith(feature + "/")) if feature else (lambda s: True)
    fs = [f for f in findings(entries) if keep(f["scope"])]
    done = outcomes(entries, root)
    roots = [f for f in fs if not f.get("repeat_of")]
    by_outcome: dict[str, int] = {}
    for f in roots:
        o = (done.get(f["id"]) or {}).get("outcome") or "open"
        by_outcome[o] = by_outcome.get(o, 0) + 1
    rounds: dict[str, int] = {}
    for e in entries:
        if e.get("type") == "round" and keep(e["scope"]):
            rounds[e["scope"]] = rounds.get(e["scope"], 0) + 1
    judged = sum(by_outcome.get(k, 0) for k in HUMAN_CLOSED)
    return {"findings": len(roots), "repeats": len(fs) - len(roots),
            "unanchored": sum(1 for f in roots if not f.get("anchored")),
            "outcomes": by_outcome, "rounds": rounds,
            "false_rate": round(by_outcome.get("false", 0) / judged, 2) if judged else None}


__all__ = [
    "DECISIONS_LOCK_TIMEOUT",
    "HUMAN_CLOSED",
    "MAX_ROUNDS",
    "OUTCOMES",
    "JournalLockError",
    "append",
    "class_of",
    "decisions_lock",
    "decisions_snapshot",
    "file_of",
    "is_anchored",
    "ledger_path",
    "match",
    "read",
    "record_round",
    "restore_decisions_if_changed",
    "rounds_used",
    "same_finding",
    "set_outcome",
    "settle_scope",
    "stats",
    "suppressed",
    "view",
    "words",
]
