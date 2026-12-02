"""The findings ledger: repeats are not sent twice, rounds are capped, outcomes are inferred (PLAN.md, 5.2)."""
from __future__ import annotations

import io
import json
import os
import sys
import time
from datetime import datetime
from pathlib import Path
from types import SimpleNamespace as NS

from speckfish import cli as C
from speckfish import flow
from speckfish import ledger as L
from speckfish import runner as R
from speckfish import steps as S
from speckfish.config import Config
from speckfish.runner import StepResult

RID = "20260101-000000"
A = "src/auth.py:12 login accepts an empty password, so anyone can sign in when the field is blank"
A_AGAIN = "src/auth.py login still accepts an empty password so anyone can sign in when blank"
B = "src/db.py:40 the query is built by string concatenation, which allows SQL injection"
C_ = "plan.md has no rollback step, so a failed deploy leaves the database half migrated"


class _TTYErr(io.StringIO):
    def isatty(self):
        return True


def _confirm(monkeypatch) -> None:
    monkeypatch.setattr(sys, "stdin", NS(isatty=lambda: True))
    monkeypatch.setattr(sys, "stderr", _TTYErr())
    monkeypatch.setattr("builtins.input", lambda prompt="": "y")


def _root(tmp_path) -> Path:
    return tmp_path.resolve()


# ---------------- reading a finding ----------------

def test_file_class_and_anchor_are_read_from_the_text():
    assert L.file_of(A) == "src/auth.py"
    assert L.file_of("see e.g. the docs, nothing here") == ""
    assert L.is_anchored(A) and not L.is_anchored("the design is vague about login")
    assert not L.is_anchored("src/auth.py has a problem")            # a file, but no failure scenario
    assert not L.is_anchored("when the field is blank the login accepts it")      # a scenario, no file:line
    assert L.class_of(B) == "security"


def test_same_file_needs_half_the_words_and_same_class_a_fifth():
    a = {"text": A, "file": L.file_of(A), "class": L.class_of(A)}
    assert L.same_finding({"text": A_AGAIN, "file": "src/auth.py", "class": L.class_of(A_AGAIN)}, a)
    other_file = {"text": "src/other.py login accepts an empty password so anyone can sign in when blank",
                  "file": "src/other.py", "class": ""}
    assert not L.same_finding(other_file, {**a, "class": ""})          # another file, no class: not the same
    unrelated = {"text": "src/auth.py rename the helper", "file": "src/auth.py", "class": ""}
    assert not L.same_finding(unrelated, a)
    same_class = {"text": "password handling elsewhere accepts blank values and signs anyone in",
                  "file": "src/x.py", "class": "security"}
    assert L.same_finding(same_class, a)                                # one class, >= 20 % of the words


# ---------------- rounds ----------------

def test_a_repeat_is_not_new_and_a_disappeared_finding_is_fixed(tmp_path):
    root = _root(tmp_path)
    r1 = L.record_round(root, "001/doc", [A, B], "s1")
    assert r1["round"] == 1 and len(r1["new"]) == 2 and r1["repeats"] == [] and r1["open"] == 2
    r2 = L.record_round(root, "001/doc", [A_AGAIN, C_], "s2")
    assert [f["text"] for f in r2["new"]] == [C_]
    assert [f["repeat_of"] for f in r2["repeats"]] == ["F1"]
    assert r2["fixed"] == ["F2"]                                       # B is gone: closed as fixed, no person involved
    view = {r["id"]: r["state"] for r in L.view(root)}
    assert view["F2"] == "fixed" and view["F1"] == "open"
    assert view["F3"] == "repeat of F1" and view["F4"] == "open"


def test_the_fourth_round_is_refused(tmp_path):
    root = _root(tmp_path)
    for n in (1, 2):
        r = L.record_round(root, "001/doc", [A], f"s{n}")
        assert not r["refused"] and not r["parked"]
    r3 = L.record_round(root, "001/doc", [A], "s3")
    assert r3["round"] == 3 and r3["parked"] and not r3["refused"]
    r4 = L.record_round(root, "001/doc", [A], "s4")
    assert r4["refused"] and r4["parked"]
    assert sum(1 for e in L.read(root) if e["type"] == "round") == 3, "a refused round writes nothing"


def test_a_clean_round_closes_everything_and_restarts_the_count(tmp_path):
    root = _root(tmp_path)
    L.record_round(root, "001/doc", [A, B], "s1")
    clean = L.record_round(root, "001/doc", [], "s2")
    assert sorted(clean["fixed"]) == ["F1", "F2"] and clean["open"] == 0
    assert L.rounds_used(L.read(root), "001/doc") == 0
    assert not L.record_round(root, "001/doc", [C_], "s3")["refused"]


def test_the_same_source_is_never_counted_twice(tmp_path):
    root = _root(tmp_path)
    first = L.record_round(root, "001/doc", [A], "run/review-001")
    again = L.record_round(root, "001/doc", [A], "run/review-001")
    assert again["round"] == first["round"] == 1
    assert [f["id"] for f in again["new"]] == ["F1"]
    assert len(L.findings(L.read(root))) == 1


def test_scopes_do_not_mix(tmp_path):
    root = _root(tmp_path)
    L.record_round(root, "001/doc", [A], "s1")
    r = L.record_round(root, "001/chunk-1", [A], "s1")
    assert [f["id"] for f in r["new"]] == ["F2"] and r["repeats"] == []


def test_a_fixed_finding_that_comes_back_is_new(tmp_path):
    root = _root(tmp_path)
    L.record_round(root, "s", [A], "1")
    L.record_round(root, "s", [B], "2")                       # A gone: fixed
    r = L.record_round(root, "s", [A], "3")
    assert [f["text"] for f in r["new"]] == [A] and r["repeats"] == []


def test_a_person_closing_a_finding_keeps_it_from_coming_back(tmp_path):
    root = _root(tmp_path)
    L.record_round(root, "001/doc", [A, B], "s1")
    assert L.set_outcome(root, "f1", "false") is None
    assert L.suppressed(root, "001/doc", [A_AGAIN, C_]) == [A_AGAIN]
    r = L.record_round(root, "001/doc", [A_AGAIN, B], "s2")
    assert r["new"] == [] and len(r["repeats"]) == 2 and r["open"] == 1       # A is closed by a person; B is open
    assert L.set_outcome(root, "F9", "false") and L.set_outcome(root, "F1", "maybe")


def test_the_file_is_append_only_jsonl_and_tolerates_a_torn_line(tmp_path):
    root = _root(tmp_path)
    L.record_round(root, "s", [A], "1")
    path = L.ledger_path(root)
    first = path.read_text(encoding="utf-8")
    with path.open("a", encoding="utf-8") as f:
        f.write("{torn")
    L.record_round(root, "s", [A], "2")
    text = path.read_text(encoding="utf-8")
    assert text.startswith(first), "earlier lines are never rewritten"
    assert all(json.loads(ln) for ln in first.splitlines())
    assert len(L.read(root)) >= 4


def test_stats_measure_the_noise(tmp_path):
    root = _root(tmp_path)
    L.record_round(root, "001/doc", [A, B], "1")
    L.record_round(root, "001/doc", [A_AGAIN, "vague complaint about everything"], "2")
    L.set_outcome(root, "F1", "false")
    st = L.stats(root, "001")
    assert st["findings"] == 3 and st["repeats"] == 1 and st["rounds"] == {"001/doc": 2}
    assert st["outcomes"]["false"] == 1 and st["false_rate"] == 1.0 and st["unanchored"] == 1


# ---------------- the CLI ----------------

def test_findings_command_lists_stats_and_closes(tmp_path, monkeypatch, capsys):
    root = _root(tmp_path)
    (root / "specs" / "001-a").mkdir(parents=True)
    L.record_round(root, "001-a/doc", [A, "no anchor here"], "1")
    assert C.main(["--root", str(root), "--json", "findings"]) == C.EXIT_OK
    rows = json.loads(capsys.readouterr().out)["findings"]
    assert [r["id"] for r in rows] == ["F1", "F2"] and rows[1]["anchored"] is False
    assert C.main(["--root", str(root), "findings", "--feature", "001"]) == C.EXIT_OK
    assert "[unanchored]" in capsys.readouterr().out
    assert C.main(["--root", str(root), "findings", "--stats"]) == C.EXIT_OK
    assert "findings: 2" in capsys.readouterr().out
    _confirm(monkeypatch)
    assert C.main(["--root", str(root), "findings", "outcome", "F1", "intentional"]) == C.EXIT_OK
    assert C.main(["--root", str(root), "findings", "outcome", "F9", "false"]) == C.EXIT_ENV
    assert C.main(["--root", str(root), "findings", "outcome", "F1", "bogus"]) == C.EXIT_ENV
    assert C.main(["--root", str(root), "findings", "nonsense"]) == C.EXIT_ENV
    assert L.outcomes(L.read(root), root)["F1"]["outcome"] == "intentional"


def test_unanchored_blockers_are_reported_but_the_exit_code_does_not_change(tmp_path, monkeypatch, capsys):
    (tmp_path / "specs" / "001-a").mkdir(parents=True)
    (tmp_path / "specs" / "001-a" / "plan.md").write_text("# p", encoding="utf-8")
    for blockers, code in (([A], C.EXIT_BLOCKERS), (["vague", "also vague"], C.EXIT_BLOCKERS)):
        res = StepResult(step="review", kind="review", ok=True, exit_code=0, duration_s=1.0, blockers=blockers)
        monkeypatch.setattr(S, "do_review", lambda *a, _r=res, **k: _r)
        monkeypatch.setattr(C, "get_harness", lambda *a, **k: NS(name="fake"))
        assert C.main(["--root", str(tmp_path), "review"]) == code
        err = capsys.readouterr().err
        assert ("unanchored" in err) == (blockers != [A])


# ---------------- inside advance / revise ----------------

def _write(path: Path, text: str, mtime: float | None = None) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")
    t = mtime if mtime is not None else time.time() - 10_000
    os.utime(path, (t, t))


class Rounds:
    """Reviews that write a real consolidated report with the blockers of that round."""

    def __init__(self, cfg: Config, monkeypatch, per_round: list[list[str]]):
        self.cfg, self.rounds, self.t = cfg, list(per_round), time.time() - 5_000
        self.revise_got: list[list[str] | None] = []
        monkeypatch.setattr(S, "do_review", self.review)
        monkeypatch.setattr(flow, "do_revise", self.revise)

    def review(self, cfg, target, rid, h, **k):
        texts = self.rounds.pop(0) if self.rounds else []
        label = k["step_name"]
        art = cfg.runs_dir / rid / "artifacts" / label
        body = "# Consolidated report\n\n## Blockers\n\n" + "".join(f"- {t}\n" for t in texts) + "\n## Majors\n"
        _write(art / "consolidated_review_report.md", body, self.t)
        self.t += 10
        res = StepResult(step=label, kind="review", ok=True, exit_code=0, duration_s=1.0,
                         blockers=list(texts), artifact_dir=str(art))
        R.record_state(cfg, R.run_dir_for(cfg, rid), rid, res, label, NS(name="fake"),
                       datetime.fromtimestamp(self.t).isoformat(timespec="seconds"))
        return res

    def revise(self, cfg, feature, rid, h, majors=False, stream=True, dry_run=False, findings=None):
        self.revise_got.append(findings)
        self.t += 10
        _write(feature / "plan.md", f"# p revised {len(self.revise_got)}", self.t)
        return StepResult(step=flow.unique_label(cfg, rid, f"revise-{feature.name}"), kind="revise", ok=True,
                          exit_code=0, duration_s=1.0)


def _feature(root: Path) -> Path:
    d = root / "specs" / "001-a"
    for n, body in (("spec.md", "# s"), ("plan.md", "# p"), ("tasks.md", "- [ ] T1\n")):
        _write(d / n, body)
    return d


def test_revise_sends_only_the_findings_it_has_not_sent_before(tmp_path, monkeypatch):
    cfg, feat = Config(root=tmp_path.resolve()), _feature(tmp_path)
    fake = Rounds(cfg, monkeypatch, [[A, B], [A_AGAIN, C_], []])
    out = flow.advance(cfg, feat, RID, NS(name="fake"), analyze=False, drift=False, max_rounds=5)
    assert out["stopped"] is None
    assert fake.revise_got == [[A, B], [C_]], "the repeat of A went to the fixer once, not twice"
    entries = L.read(cfg.root)
    outs = L.outcomes(entries)
    assert {i: o["outcome"] for i, o in outs.items()} == {"F1": "fixed", "F2": "fixed", "F4": "fixed"}


def test_a_scope_that_does_not_converge_stops_after_three_rounds(tmp_path, monkeypatch):
    cfg, feat = Config(root=tmp_path.resolve()), _feature(tmp_path)
    fake = Rounds(cfg, monkeypatch, [[A], [A_AGAIN, B], [B, C_], [B], [B]])
    out = flow.advance(cfg, feat, RID, NS(name="fake"), analyze=False, drift=False, max_rounds=10)
    assert out["stopped"] == "revise" and "parked" in out["reason"]
    assert len(fake.revise_got) == 2, "three reviews, two fix passes, no fourth round"
    again = flow.advance(cfg, feat, RID, NS(name="fake"), analyze=False, drift=False, max_rounds=10)
    assert again["stopped"] == "revise" and len(fake.revise_got) == 2


def test_when_every_blocker_is_a_repeat_nothing_is_sent_and_the_scope_stops(tmp_path, monkeypatch):
    cfg, feat = Config(root=tmp_path.resolve()), _feature(tmp_path)
    fake = Rounds(cfg, monkeypatch, [[A], [A_AGAIN]])
    out = flow.advance(cfg, feat, RID, NS(name="fake"), analyze=False, drift=False, max_rounds=10)
    assert out["stopped"] == "revise" and "repeats" in out["reason"]
    assert fake.revise_got == [[A]]


def test_a_blocker_a_person_closed_no_longer_blocks(tmp_path, monkeypatch):
    cfg, feat = Config(root=tmp_path.resolve()), _feature(tmp_path)
    Rounds(cfg, monkeypatch, [[A]])
    flow.advance(cfg, feat, RID, NS(name="fake"), analyze=False, drift=False, only_one=True)    # review
    assert flow.feature_state(cfg, feat)["blockers"] == 1
    L.record_round(cfg.root, "001-a/doc", [A], "x")
    L.set_outcome(cfg.root, "F1", "intentional")
    assert flow.feature_state(cfg, feat)["blockers"] == 0


def test_revise_prompt_without_findings_is_the_old_prompt():
    feat, rep = Path("/x/specs/001-a"), Path("/x/r.md")
    assert "fix every Blocker it lists. Edit only" in flow.revise_prompt(feat, rep)
    text = flow.revise_prompt(feat, rep, findings=["one thing", "another"])
    assert "- one thing" in text and "- another" in text and "leave them alone" in text
