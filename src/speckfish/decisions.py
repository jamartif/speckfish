"""The decision queue: park what needs a person, keep going with what does not (PLAN.md, phase 5.3).

`specs/<feature>/decision-queue.md`, one line per entry:

    - [blocking] Q3 — <what must be decided>, <evidence (path)>, <task or scope>
    - [review-after] Q4 — <assumption taken>, <where it is recorded>, <task or scope>

`blocking` entries park their tasks (the implement loop skips them and carries on with the independent
ones) and keep `verify` and `go` from exiting 0. `review-after` entries stop nothing: they are listed in the
final report. Only a person closes an entry (`speckfish decide Q3 --approve|--reject`): the line becomes
`[approved]` or `[rejected]` with the note and the date, and its id is never reused. An agent step that
edits the file fails (`run_step` compares the files before and after, as `reconcile` does for the tree).
"""
from __future__ import annotations

import contextlib
import re
from dataclasses import dataclass
from datetime import date
from pathlib import Path

from .store import file_lock, write_bytes_atomic, write_text_atomic

QUEUE = "decision-queue.md"
BLOCKING, REVIEW_AFTER = "blocking", "review-after"
APPROVED, REJECTED = "approved", "rejected"
_LINE = re.compile(rf"^- \[(?P<tag>{BLOCKING}|{REVIEW_AFTER}|{APPROVED}|{REJECTED})\] Q(?P<n>\d+) — (?P<text>.*)$")
_TASK = re.compile(r"\bT\d+\b")
_HEADER = "# Decision queue\n\nClosed with `speckfish decide Qn --approve|--reject`; an agent never edits this file.\n\n"


@dataclass
class Entry:
    n: int
    tag: str
    text: str

    @property
    def id(self) -> str:
        return f"Q{self.n}"

    @property
    def is_open(self) -> bool:
        return self.tag in (BLOCKING, REVIEW_AFTER)

    @property
    def scope(self) -> str:
        """The last comma-separated field: a task id list or `<feature>/doc`."""
        return self.text.rsplit(", ", 1)[-1].split(" (was ", 1)[0].strip()

    @property
    def tasks(self) -> list[str]:
        return list(dict.fromkeys(t.upper() for t in _TASK.findall(self.scope)))

    def line(self) -> str:
        return f"- [{self.tag}] {self.id} — {self.text}"

    def to_dict(self) -> dict:
        return {"id": self.id, "kind": self.tag, "text": self.text, "scope": self.scope, "tasks": self.tasks}


def path_for(feature: Path) -> Path:
    return Path(feature) / QUEUE


def read(feature: Path) -> list[Entry]:
    try:
        text = path_for(feature).read_text(encoding="utf-8")
    except OSError:
        return []
    out = []
    for ln in text.splitlines():
        m = _LINE.match(ln.rstrip())
        if m:
            out.append(Entry(int(m.group("n")), m.group("tag"), m.group("text")))
    return out


def open_entries(feature: Path, kind: str | None = None) -> list[Entry]:
    return [e for e in read(feature) if e.is_open and (kind is None or e.tag == kind)]


def parked_ids(feature: Path) -> set[str]:
    """Ids of the tasks an open `blocking` entry parks: the implement loop does not send them."""
    return {t for e in open_entries(feature, BLOCKING) for t in e.tasks}


def _clean(text: str) -> str:
    return " ".join(str(text).split())


def add(feature: Path, kind: str, what: str, evidence: str = "", scope: str = "") -> Entry:
    """Append an entry (the next free id) unless the same one is already open. Returns the entry."""
    text = ", ".join(p for p in (_clean(what), _clean(evidence), _clean(scope)) if p)
    path = path_for(feature)
    with file_lock(path):
        entries = read(feature)
        for e in entries:
            if e.is_open and e.tag == kind and e.scope == _clean(scope) \
                    and (e.text == text or e.text.startswith(_clean(what) + ", ")):
                return e                                  # the same thing, still open: not a second entry
        entry = Entry(max((e.n for e in entries), default=0) + 1, kind, text)
        try:
            old = path.read_text(encoding="utf-8")
        except OSError:
            old = _HEADER
        if old and not old.endswith("\n"):
            old += "\n"
        write_text_atomic(path, old + entry.line() + "\n")
    return entry


def decide(feature: Path, qid: str, approve: bool, note: str = "", today: str | None = None) -> Entry | None:
    """Close an open entry in place. None when there is no open entry with that id."""
    m = re.fullmatch(r"[Qq](\d+)", qid.strip())
    if not m:
        return None
    n = int(m.group(1))
    path = path_for(feature)
    with file_lock(path):
        try:
            lines = path.read_text(encoding="utf-8").splitlines(keepends=True)
        except OSError:
            return None
        for i, ln in enumerate(lines):
            hit = _LINE.match(ln.rstrip())
            if hit and int(hit.group("n")) == n and hit.group("tag") in (BLOCKING, REVIEW_AFTER):
                tag = APPROVED if approve else REJECTED
                tail = f"was {hit.group('tag')}; {tag} {today or date.today().isoformat()}"
                tail += f": {_clean(note)}" if note.strip() else ""
                entry = Entry(n, tag, f"{hit.group('text')} ({tail})")
                lines[i] = entry.line() + "\n"
                write_text_atomic(path, "".join(lines))
                return entry
    return None


def find_open(cfg_root: Path, feature: Path | None, qid: str) -> tuple[Path, Entry] | None:
    """The feature (the given one first, then every other) that has an open entry `qid`."""
    candidates = [feature] if feature else []
    candidates += [p.parent for p in sorted((Path(cfg_root) / "specs").glob(f"*/{QUEUE}")) if p.parent != feature]
    for f in candidates:
        for e in open_entries(f):
            if e.id.lower() == qid.strip().lower():
                return f, e
    return None


# ---------------- what feeds the queue ----------------

def record_clarify(feature: Path, questions: Path, root: Path) -> list[Entry]:
    """The defaults `clarify` assumed (questions.md, one question per line) become `review-after` entries."""
    try:
        text = questions.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return []
    try:
        evidence = questions.resolve().relative_to(Path(root).resolve()).as_posix()
    except ValueError:
        evidence = questions.as_posix()
    out = []
    for ln in text.splitlines():
        item = re.sub(r"^\s*(?:[-*]|\d+[.)])\s*(?:\[[ xX]\]\s*)?", "", ln).strip()
        if len(item) < 8 or item.startswith("#"):
            continue
        out.append(add(feature, REVIEW_AFTER, f"clarify assumed a default: {item[:200]}", evidence, "clarify"))
        if len(out) >= 20:
            break
    return out


def summary(feature: Path) -> dict:
    return {"blocking": [e.to_dict() for e in open_entries(feature, BLOCKING)],
            "review_after": [e.to_dict() for e in open_entries(feature, REVIEW_AFTER)]}


def render_open(feature: Path) -> list[str]:
    return [f"{e.id} [{e.tag}] {e.text}" for e in open_entries(feature)]


# ---------------- an agent step must not touch the queue ----------------

def snapshot(root: Path) -> dict[Path, bytes]:
    """The content of every decision queue under `specs/` (what an agent step must leave as it found it)."""
    out: dict[Path, bytes] = {}
    for p in (Path(root) / "specs").glob(f"*/{QUEUE}"):
        with contextlib.suppress(OSError):
            out[p] = p.read_bytes()
    return out


def restore_changed(root: Path, before: dict[Path, bytes]) -> tuple[list[str], list[str]]:
    """Restore edited or created queues and return `(changed, failed)` paths.

    A missing entry in `before` means the agent created the queue, so restoring it means deleting it. The
    contents are checked after every write: the caller must not report a queue as restored when it is not.
    """
    now = snapshot(root)
    changed = []
    failed = []
    for p in sorted(set(before) | set(now)):
        if before.get(p) == now.get(p):
            continue
        changed.append(p.as_posix())
        try:
            if p in before:
                write_bytes_atomic(p, before[p])
                if p.read_bytes() != before[p]:
                    failed.append(p.as_posix())
            else:
                p.unlink()
                if p.exists():
                    failed.append(p.as_posix())
        except OSError:
            failed.append(p.as_posix())
    return changed, failed


__all__ = ["APPROVED", "BLOCKING", "QUEUE", "REJECTED", "REVIEW_AFTER", "Entry", "add", "decide", "find_open",
           "open_entries", "parked_ids", "path_for", "read", "record_clarify", "render_open",
           "restore_changed", "snapshot", "summary"]
