"""The decision queue: park what needs a person, keep going with the rest (PLAN.md, phase 5.3)."""
from __future__ import annotations

import io
import json
import os
import sys
import time
from pathlib import Path
from types import SimpleNamespace as NS

from speckfish import cli as C
from speckfish import decisions as D
from speckfish import flow
from speckfish import ledger as L
from speckfish import runner as R
from speckfish import steps as S
from speckfish import verify as V
from speckfish import workspace as W
from speckfish.config import Config
from speckfish.runner import StepResult

TASKS = "# Tasks\n- [ ] T001 Bootstrap\n- [ ] T002 Probe on the phone\n- [ ] T003 Identity model\n"


class _TTYErr(io.StringIO):
    def __init__(self):
        super().__init__()
        self.events: list[tuple[str, str]] = []

    def isatty(self):
        return True

    def write(self, text):
        self.events.append(("write", text))
        return super().write(text)

    def flush(self):
        self.events.append(("flush", ""))
        super().flush()


def _confirm(monkeypatch) -> None:
    monkeypatch.setattr(sys, "stdin", NS(isatty=lambda: True))
    monkeypatch.setattr(sys, "stderr", _TTYErr())
    monkeypatch.setattr("builtins.input", lambda prompt="": "y")


def _feature(root: Path, tasks: str = TASKS, name: str = "001-a") -> Path:
    d = root / "specs" / name
    d.mkdir(parents=True, exist_ok=True)
    for fname, body in (("spec.md", "# s"), ("plan.md", "# p"), ("tasks.md", tasks)):
        (d / fname).write_text(body, encoding="utf-8")
        os.utime(d / fname, (time.time() - 10_000,) * 2)
    return d


def _cfg(root: Path, **kw) -> Config:
    cfg = Config(root=root.resolve())
    for k, v in kw.items():
        setattr(cfg, k, v)
    return cfg


# ---------------- the file ----------------

def test_entries_have_exactly_the_documented_shape(tmp_path):
    feat = _feature(tmp_path)
    a = D.add(feat, D.BLOCKING, "approve the schema change", "specs/001-a/plan.md", "T003")
    b = D.add(feat, D.REVIEW_AFTER, "assumed UTC", "questions.md", "clarify")
    lines = [ln for ln in (feat / "decision-queue.md").read_text(encoding="utf-8").splitlines() if ln.startswith("- ")]
    assert lines == ["- [blocking] Q1 — approve the schema change, specs/001-a/plan.md, T003",
                     "- [review-after] Q2 — assumed UTC, questions.md, clarify"]
    assert (a.id, b.id) == ("Q1", "Q2")
    assert [e.id for e in D.open_entries(feat, D.BLOCKING)] == ["Q1"]


def test_the_same_open_entry_is_not_added_twice_and_ids_are_never_reused(tmp_path):
    feat = _feature(tmp_path)
    D.add(feat, D.BLOCKING, "approve it", "a.md", "T001")
    assert D.add(feat, D.BLOCKING, "approve it", "other-evidence.md", "T001").id == "Q1"
    D.add(feat, D.BLOCKING, "second thing", "a.md", "T002")
    D.decide(feat, "Q1", True, "fine", today="2026-01-02")
    assert D.add(feat, D.BLOCKING, "approve it", "a.md", "T001").id == "Q3", "a closed id is never given again"
    assert [e.id for e in D.read(feat)] == ["Q1", "Q2", "Q3"]


def test_decide_records_the_decision_the_note_and_the_date_in_place(tmp_path):
    feat = _feature(tmp_path)
    D.add(feat, D.BLOCKING, "approve it", "a.md", "T001")
    D.add(feat, D.REVIEW_AFTER, "assumed UTC", "q.md", "clarify")
    e = D.decide(feat, "q1", False, "no, use the old table", today="2026-03-04")
    assert e.tag == D.REJECTED
    text = (feat / "decision-queue.md").read_text(encoding="utf-8")
    assert "- [rejected] Q1 — approve it, a.md, T001 (was blocking; rejected 2026-03-04: no, use the old table)" in text
    assert "- [review-after] Q2 — assumed UTC, q.md, clarify" in text            # the rest is untouched
    assert D.decide(feat, "Q1", True) is None and D.decide(feat, "Q9", True) is None
    assert [e.id for e in D.open_entries(feat)] == ["Q2"]


def test_a_blocking_entry_parks_its_tasks_only_while_open(tmp_path):
    feat = _feature(tmp_path)
    D.add(feat, D.BLOCKING, "needs the phone", "log", "T002 T003")
    D.add(feat, D.REVIEW_AFTER, "assumption", "log", "T001")
    assert D.parked_ids(feat) == {"T002", "T003"}
    D.decide(feat, "Q1", True)
    assert D.parked_ids(feat) == set()


# ---------------- who feeds it ----------------

def test_clarify_defaults_become_review_after_entries(tmp_path, monkeypatch):
    feat = _feature(tmp_path)
    cfg = _cfg(tmp_path)

    def run_step(cfg_, h, step, prompt, cwd, rid, egm, **k):
        art = cfg_.runs_dir / rid / "artifacts" / k["artifact_name"]
        art.mkdir(parents=True)
        (art / "questions.md").write_text(
            "# Questions\n- Which timezone? Assumed UTC because the spec is silent.\n"
            "2. Max upload size? Assumed 10 MB.\n", encoding="utf-8")
        return StepResult(step=step, kind="clarify", ok=True, exit_code=0, duration_s=1.0)

    monkeypatch.setattr(S, "run_step", run_step)
    S.do_skill(cfg, "clarify", "", "rid", NS(name="fake"), feature="001-a", step_name="clarify-001-a")
    entries = D.open_entries(feat, D.REVIEW_AFTER)
    assert len(entries) == 2 and "Assumed UTC" in entries[0].text and entries[0].scope == "clarify"
    assert ".speckfish/runs/rid/artifacts/clarify-001-a/questions.md" in entries[0].text
    assert not D.open_entries(feat, D.BLOCKING)


PASS = f'"{sys.executable}" -c "import sys; sys.exit(0)"'


def test_a_vacuous_check_becomes_a_review_after_entry(tmp_path, monkeypatch):
    feat = _feature(tmp_path, f"- [ ] T001 Always green check: `{PASS}`\n")
    cfg = _cfg(tmp_path, verify=True, verify_timeout=60)

    def do_skill(cfg_, skill, args, rid, h, stream, dry, feature=None, step_name=None):
        p = feat / "tasks.md"
        p.write_text(p.read_text(encoding="utf-8").replace("- [ ] T001", "- [x] T001"), encoding="utf-8")
        return StepResult(step=step_name, kind="implement", ok=True, exit_code=0, duration_s=1.0)

    monkeypatch.setattr(S, "do_skill", do_skill)
    flow.do_implement_chunk(cfg, feat, "rid", NS(name="fake"), chunk=0)
    (e,) = D.open_entries(feat, D.REVIEW_AFTER)
    assert "T001" in e.text and "already passed" in e.text and e.scope == "T001"
    assert "T001.before.log" in e.text and not D.open_entries(feat, D.BLOCKING)
    assert V.VACUOUS == "vacuous"


# ---------------- the loop parks and goes on ----------------

def _chunk_agent(monkeypatch, feat: Path, blocked: set[str]):
    """An agent that ticks every task it is given, except the ones in `blocked`, which it reports."""
    sent: list[list[str]] = []

    def do_skill(cfg, skill, args, rid, h, stream, dry, feature=None, step_name=None):
        ids = [t for t in ("T001", "T002", "T003") if f"- {t} " in args]
        sent.append(ids)
        said = "".join(f"BLOCKED: {t} - needs a device\n" for t in ids if t in blocked)
        text = (feat / "tasks.md").read_text(encoding="utf-8")
        for t in ids:
            if t not in blocked:
                text = text.replace(f"- [ ] {t} ", f"- [x] {t} ")
        (feat / "tasks.md").write_text(text, encoding="utf-8")
        return StepResult(step=step_name, kind="implement", ok=True, exit_code=0, duration_s=1.0,
                          agent_message=said, blocked=W.parse_blocked(said), log=str(feat / "x.log"))

    monkeypatch.setattr(S, "do_skill", do_skill)
    monkeypatch.setattr(flow, "run_step", lambda *a, **k: StepResult(
        step="r", kind="reconcile", ok=True, exit_code=0, duration_s=1.0))
    return sent


def test_a_blocked_task_is_parked_and_the_loop_goes_on_with_the_independent_ones(tmp_path, monkeypatch):
    feat = _feature(tmp_path)
    sent = _chunk_agent(monkeypatch, feat, {"T002"})
    out = flow.implement_loop(_cfg(tmp_path), feat, "rid", NS(name="fake"), chunk=1)
    assert sent == [["T001"], ["T002"], ["T003"]], "T003 was sent after T002 was blocked"
    tasks = {t["id"]: t["done"] for t in W.parse_tasks(feat / "tasks.md")}
    assert tasks == {"T001": True, "T002": False, "T003": True}
    (q,) = D.open_entries(feat, D.BLOCKING)
    assert q.id == "Q1" and q.tasks == ["T002"] and "needs a device" in q.text
    assert out["stopped"] == "blocked" and "T002" in out["reason"]


def test_a_parked_task_is_not_sent_again_until_a_person_decides(tmp_path, monkeypatch):
    feat = _feature(tmp_path, "- [x] T001 a\n- [ ] T002 Probe\n")
    D.add(feat, D.BLOCKING, "needs the phone", "log", "T002")
    sent = _chunk_agent(monkeypatch, feat, set())
    out = flow.implement_loop(_cfg(tmp_path), feat, "rid", NS(name="fake"), chunk=0)
    assert sent == [] and out["stopped"] == "blocked"
    D.decide(feat, "Q1", True, "device available now")
    out = flow.implement_loop(_cfg(tmp_path), feat, "rid", NS(name="fake"), chunk=0)
    assert sent == [["T002"]] and out["stopped"] is None


def test_state_and_next_step_say_what_is_parked(tmp_path):
    feat = _feature(tmp_path, "- [x] T001 a\n- [ ] T002 Probe\n")
    D.add(feat, D.BLOCKING, "needs the phone", "log", "T002")
    cfg = _cfg(tmp_path)
    st = flow.feature_state(cfg, feat)
    assert st["tasks_pending"] == 0 and st["tasks_parked"] == ["T002"] and st["decisions"][0]["id"] == "Q1"
    st.update(review={"status": "ok"}, review_current=True, blockers=0, majors=0, analyzed=True, drift=None)
    kind, why = flow.next_step(cfg, feat, implement=True, state=st)
    assert kind is None and "parked in decision-queue.md" in why and "T002" in why


# ---------------- a design that does not converge ----------------

def test_a_design_that_does_not_settle_is_parked_and_a_person_closes_it(tmp_path, monkeypatch):
    from test_ledger import A_AGAIN, A, B, Rounds
    cfg, feat = _cfg(tmp_path), _feature(tmp_path)
    fake = Rounds(cfg, monkeypatch, [[A], [A_AGAIN, B], [B], [B]])
    out = flow.advance(cfg, feat, "20260101-000000", NS(name="fake"), analyze=False, drift=False, max_rounds=10)
    assert out["stopped"] == "revise" and "parked as Q1" in out["reason"]
    (q,) = D.open_entries(feat, D.BLOCKING)
    assert q.scope == "[001-a/doc]"
    # approving accepts what is left: the findings stop blocking and the loop moves on
    _confirm(monkeypatch)
    assert C.main(["--root", str(tmp_path), "decide", "Q1", "accept the rest", "--approve"]) == C.EXIT_OK
    assert D.open_entries(feat) == []
    assert flow.feature_state(cfg, feat)["blockers"] == 0
    assert len(fake.revise_got) == 2


def test_rejecting_a_parked_design_gives_it_fresh_rounds(tmp_path, monkeypatch):
    from test_ledger import A_AGAIN, A, B, Rounds
    cfg, feat = _cfg(tmp_path), _feature(tmp_path)
    fake = Rounds(cfg, monkeypatch, [[A], [A_AGAIN, B], [B], [B]])
    flow.advance(cfg, feat, "20260101-000000", NS(name="fake"), analyze=False, drift=False, max_rounds=10)
    assert len(fake.revise_got) == 2
    _confirm(monkeypatch)
    assert C.main(["--root", str(tmp_path), "decide", "Q1", "--reject"]) == C.EXIT_OK
    assert L.rounds_used(L.read(cfg.root), "001-a/doc", cfg.root) == 0
    flow.advance(cfg, feat, "20260101-000000", NS(name="fake"), analyze=False, drift=False, max_rounds=10)
    assert len(fake.revise_got) == 3, "the same blocker is sent again after a rejection"


def test_human_decision_prompt_is_flushed_to_stderr_before_input(monkeypatch):
    err = _TTYErr()
    monkeypatch.setattr(sys, "stdin", NS(isatty=lambda: True))
    monkeypatch.setattr(sys, "stderr", err)

    def answer():
        err.events.append(("input", ""))
        return "y"

    monkeypatch.setattr("builtins.input", answer)
    run = NS(emit=lambda *_args: None)
    assert C._confirm_human_decision(run, "Close Q1?") is True
    assert [event for event, _text in err.events[-3:]] == ["write", "flush", "input"]
    assert any("Confirm? [y/N]" in text for _event, text in err.events[:-1])


# ---------------- an agent never closes a decision ----------------

def _agent(script: str) -> NS:
    return NS(name="fake", parse_output=lambda out, err, code: {},
              build=lambda **k: NS(argv=[sys.executable, "-c", script], env={}))


def test_a_step_that_edits_the_queue_fails_and_the_file_is_put_back(tmp_path):
    feat = _feature(tmp_path)
    D.add(feat, D.BLOCKING, "approve it", "a.md", "T001")
    before = (feat / "decision-queue.md").read_text(encoding="utf-8")
    script = ("p = r'%s'; t = open(p).read(); open(p, 'w').write(t.replace('[blocking]', '[approved]'))"
              % (feat / "decision-queue.md"))
    res = R.run_step(_cfg(tmp_path), _agent(script), "plan", "p", tmp_path, "rid", None, stream=False,
                     progress=False, kind="plan")
    assert res.ok is False and "decision queue" in res.error and "decide" in res.error
    assert (feat / "decision-queue.md").read_text(encoding="utf-8") == before
    assert D.open_entries(feat, D.BLOCKING)


def test_a_step_that_creates_or_deletes_a_queue_is_caught_too(tmp_path):
    feat = _feature(tmp_path)
    script = "open(r'%s', 'w').write('- [approved] Q1 — x, y, z\\n')" % (feat / "decision-queue.md")
    res = R.run_step(_cfg(tmp_path), _agent(script), "plan", "p", tmp_path, "rid", None, stream=False,
                     progress=False, kind="plan")
    assert res.ok is False and not (feat / "decision-queue.md").exists()
    D.add(feat, D.BLOCKING, "approve it", "a.md", "T001")
    script = "import os; os.remove(r'%s')" % (feat / "decision-queue.md")
    res = R.run_step(_cfg(tmp_path), _agent(script), "plan", "p", tmp_path, "rid2", None, stream=False,
                     progress=False, kind="plan")
    assert res.ok is False and D.open_entries(feat)


def test_a_step_that_leaves_the_queue_alone_is_not_affected(tmp_path):
    feat = _feature(tmp_path)
    D.add(feat, D.BLOCKING, "approve it", "a.md", "T001")
    res = R.run_step(_cfg(tmp_path), _agent("print('ok')"), "plan", "p", tmp_path, "rid", None, stream=False,
                     progress=False, kind="plan")
    assert res.ok is True


# ---------------- the commands ----------------

def test_decide_reject_unticks_the_entrys_tasks_and_unknown_ids_fail(tmp_path, capsys):
    feat = _feature(tmp_path, "- [x] T001 a\n- [x] T002 b\n- [ ] T003 c\n")
    D.add(feat, D.BLOCKING, "sensitive change (risk tier 2)", "chunk-1.diff", "T001 T002")
    assert C.main(["--root", str(tmp_path), "decide", "Q7", "--approve"]) == C.EXIT_ERROR
    capsys.readouterr()
    assert C.main(["--root", str(tmp_path), "--json", "decide", "Q1", "--reject", "--feature", "001"]) == C.EXIT_OK
    assert json.loads(capsys.readouterr().out)["unticked"] == ["T001", "T002"]
    assert [t["done"] for t in W.parse_tasks(feat / "tasks.md")] == [False, False, False]
    assert C.main(["--root", str(tmp_path), "decide", "Q1", "--approve"]) == C.EXIT_ERROR      # already closed


def test_decide_finds_the_entry_in_another_feature(tmp_path):
    _feature(tmp_path, name="001-a")
    other = _feature(tmp_path, name="002-b")
    D.add(other, D.REVIEW_AFTER, "assumed", "q.md", "clarify")
    assert C.main(["--root", str(tmp_path), "decide", "Q1", "--approve"]) == C.EXIT_OK
    assert D.open_entries(other) == []


def test_decide_needs_a_decision(tmp_path):
    import pytest
    with pytest.raises(SystemExit):
        C.main(["--root", str(tmp_path), "decide", "Q1"])


def test_status_and_report_show_open_entries(tmp_path, capsys):
    feat = _feature(tmp_path)
    D.add(feat, D.BLOCKING, "approve it", "a.md", "T001")
    D.add(feat, D.REVIEW_AFTER, "assumed UTC", "q.md", "clarify")
    assert C.main(["--root", str(tmp_path), "status"]) == C.EXIT_OK
    out = capsys.readouterr().out
    assert "open Q1 [blocking] approve it" in out and "open Q2 [review-after] assumed UTC" in out
    cfg = _cfg(tmp_path)
    art = cfg.runs_dir / "r1" / "artifacts" / "review-001-a"
    art.mkdir(parents=True)
    (art / "consolidated_review_report.md").write_text("# Report\nfine\n", encoding="utf-8")
    assert C.main(["--root", str(tmp_path), "report"]) == C.EXIT_OK
    out = capsys.readouterr().out
    assert "Open decisions" in out and "001-a Q1 [blocking]" in out
    assert C.main(["--root", str(tmp_path), "--json", "report"]) == C.EXIT_OK
    assert [d["id"] for d in json.loads(capsys.readouterr().out)["decisions"]] == ["Q1", "Q2"]


def test_verify_exits_1_while_a_blocking_entry_is_open_and_says_so_in_the_record(tmp_path, capsys):
    feat = _feature(tmp_path, f"- [x] T001 Green check: `{PASS}`\n")
    assert C.main(["--root", str(tmp_path), "--json", "verify", "--yes"]) == C.EXIT_OK
    capsys.readouterr()
    D.add(feat, D.REVIEW_AFTER, "assumed UTC", "q.md", "clarify")
    assert C.main(["--root", str(tmp_path), "--json", "verify", "--yes"]) == C.EXIT_OK, "review-after never stops anything"
    capsys.readouterr()
    D.add(feat, D.BLOCKING, "approve the migration", "plan.md", "T001")
    assert C.main(["--root", str(tmp_path), "--json", "verify", "--yes"]) == C.EXIT_BLOCKERS
    out = json.loads(capsys.readouterr().out)
    assert out["ok"] is False and out["blocking"] == ["Q2"]
    record = Path(out["record"]).read_text(encoding="utf-8")
    assert "## Open decisions" in record and "Q2 [blocking] approve the migration" in record
    D.decide(feat, "Q2", True)
    assert C.main(["--root", str(tmp_path), "--json", "verify", "--yes"]) == C.EXIT_OK


def test_go_exits_1_while_a_blocking_entry_is_open(tmp_path, monkeypatch):
    feat = _feature(tmp_path)
    monkeypatch.setattr(flow, "advance", lambda *a, **k: {"name": feat.name, "steps": [], "stopped": None,
                                                           "reason": "done", "switched": []})
    monkeypatch.setattr(C, "get_harness", lambda *a, **k: NS(name="fake"))
    assert C.main(["--root", str(tmp_path), "config",
                   "allow_shell=specify,plan,tasks,analyze,revise"]) == C.EXIT_OK
    assert C.main(["--root", str(tmp_path), "go", "--no-init"]) == C.EXIT_OK
    D.add(feat, D.REVIEW_AFTER, "assumed UTC", "q.md", "clarify")
    assert C.main(["--root", str(tmp_path), "go", "--no-init"]) == C.EXIT_OK
    D.add(feat, D.BLOCKING, "approve it", "a.md", "T001")
    assert C.main(["--root", str(tmp_path), "go", "--no-init"]) == C.EXIT_BLOCKERS
    D.decide(feat, "Q2", False)
    assert C.main(["--root", str(tmp_path), "go", "--no-init"]) == C.EXIT_OK


def test_flow_exit_code_only_changes_for_a_clean_run():
    assert C.flow_exit_code({"ok": True, "blocking": {"001-a": ["Q1"]}}) == C.EXIT_BLOCKERS
    assert C.flow_exit_code({"ok": True, "blocking": {}}) == C.EXIT_OK
    assert C.flow_exit_code({"ok": True}) == C.EXIT_OK
