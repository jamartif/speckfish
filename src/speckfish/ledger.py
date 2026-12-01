"""The findings ledger: what reviews reported, round by round, so a review loop converges (PLAN.md, phase 5.2).

`.speckfish/ledger.jsonl` is append-only, one JSON object per line:

    finding   a blocker a review reported (`repeat_of` when it is the same one again)
    round     one review of a scope, with the findings it reported and how many are still open
    outcome   how a finding ended: fixed (inferred), or false / intentional / irrelevant / fixed (by a person)
    reset     a person decided on a parked scope: its rounds start again

A scope is `<feature>/doc` (the design documents, `revise`) or `<feature>/<chunk>` (a chunk of code, 5.4).
A scope gets MAX_ROUNDS reviews; the next one is refused and the scope is parked (decision queue, 5.3).
The same finding twice is not sent to the agent that fixes things twice.
"""
from __future__ import annotations

import json
import re
from datetime import datetime
from pathlib import Path

from .store import file_lock, write_text_atomic

MAX_ROUNDS = 3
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
    return datetime.now().isoformat(timespec="seconds")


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


# ---------------- the state of a scope ----------------

def rounds_used(entries: list[dict], scope: str) -> int:
    """Reviews of the scope since it last converged (a round with nothing open) or was reset by a person."""
    n = 0
    for e in entries:
        if e.get("scope") != scope:
            continue
        if e.get("type") == "reset":
            n = 0
        elif e.get("type") == "round":
            n = 0 if not e.get("open") else n + 1
    return n


def outcomes(entries: list[dict]) -> dict[str, dict]:
    """{finding id: its last outcome entry}."""
    return {e["id"]: e for e in entries if e.get("type") == "outcome" and e.get("id")}


def findings(entries: list[dict], scope: str | None = None) -> list[dict]:
    return [e for e in entries if e.get("type") == "finding" and (scope is None or e.get("scope") == scope)]


def _root_id(f: dict) -> str:
    return f.get("repeat_of") or f["id"]


def _stale_ids(entries: list[dict], scope: str) -> set[str]:
    """Findings registered before a person last reset the scope: they are history, not something to repeat."""
    cut = max((i for i, e in enumerate(entries) if e.get("type") == "reset" and e.get("scope") == scope),
              default=-1)
    return {e["id"] for e in entries[:cut] if e.get("type") == "finding"} if cut >= 0 else set()


def match(entries: list[dict], scope: str, text: str, known: dict[str, dict] | None = None) -> dict | None:
    """The registered finding of this scope a new text repeats (not one already fixed), or None.

    What a person closed as false, intentional or irrelevant is always remembered; everything else
    registered before the person last reset the scope is forgotten, so a retry starts clean.
    """
    done = known if known is not None else outcomes(entries)
    stale = _stale_ids(entries, scope)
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
            last_reset = max((i for i, e in enumerate(entries)
                              if e.get("type") == "reset" and e.get("scope") == scope), default=-1)
            prior = [e for e in entries[last_reset + 1:] if e.get("type") == "round" and e.get("scope") == scope
                     and e.get("source") == source]
            if prior:
                ids = set(prior[-1].get("ids") or [])
                fs = [f for f in findings(entries, scope) if f["id"] in ids]
                done = outcomes(entries)
                return {"round": prior[-1]["round"], "new": [f for f in fs if not f.get("repeat_of")],
                        "repeats": [f for f in fs if f.get("repeat_of")], "fixed": [],
                        "open": prior[-1].get("open", 0), "refused": False,
                        "parked": bool(prior[-1].get("open")) and prior[-1]["round"] >= MAX_ROUNDS,
                        "closed_by_person": [f for f in fs if (done.get(_root_id(f)) or {}).get("outcome")
                                             in HUMAN_CLOSED]}
        used = rounds_used(entries, scope)
        if texts and used >= MAX_ROUNDS:
            return {"round": used + 1, "new": [], "repeats": [], "fixed": [], "open": len(texts),
                    "refused": True, "parked": True, "closed_by_person": []}
        n = used + 1
        done = outcomes(entries)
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
            prior_f = match(entries, scope, text, done)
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
    done = outcomes(entries)
    out = []
    for t in texts:
        f = match(entries, scope, " ".join(t.split()), done)
        if f and (done.get(_root_id(f)) or {}).get("outcome") in HUMAN_CLOSED:
            out.append(t)
    return out


def set_outcome(root: Path, finding_id: str, outcome: str) -> str | None:
    """A person closes a finding. Returns an error message, or None when it was recorded."""
    if outcome not in OUTCOMES:
        return f"outcome must be one of: {', '.join(OUTCOMES)}"
    with file_lock(ledger_path(root)):
        entries = read(root)
        target = next((f for f in findings(entries) if f["id"].lower() == finding_id.lower()), None)
        if target is None:
            return f"no finding {finding_id} in {ledger_path(root).name}"
        _append_locked(root, [{"type": "outcome", "id": target["id"], "outcome": outcome, "by": "human",
                               "round": rounds_used(entries, target["scope"]), "at": _now()}])
    return None


def settle_scope(root: Path, scope: str, outcome: str | None) -> None:
    """A person decided on a parked scope: close what is open as `outcome` (if any) and start its rounds again."""
    with file_lock(ledger_path(root)):
        entries = read(root)
        done = outcomes(entries)
        add: list[dict] = []
        if outcome:
            add += [{"type": "outcome", "id": f["id"], "outcome": outcome, "by": "human", "at": _now()}
                    for f in findings(entries, scope) if not f.get("repeat_of") and f["id"] not in done]
        add.append({"type": "reset", "scope": scope, "at": _now()})
        _append_locked(root, add)


# ---------------- reading it back ----------------

def view(root: Path, feature: str | None = None) -> list[dict]:
    """Findings with their current state: {..., state: open | repeat | fixed | false | ...}."""
    entries = read(root)
    done = outcomes(entries)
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
    done = outcomes(entries)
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


__all__ = ["HUMAN_CLOSED", "MAX_ROUNDS", "OUTCOMES", "append", "class_of", "file_of", "is_anchored",
           "ledger_path", "match", "read", "record_round", "rounds_used", "same_finding", "set_outcome",
           "settle_scope", "stats", "suppressed", "view", "words"]
