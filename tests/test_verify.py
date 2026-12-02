"""Done means evidence: `check:` parsing, running and classifying, implement --verify, `speckfish verify`, trace."""
from __future__ import annotations

import json
import os
import sys
import time
from pathlib import Path
from types import SimpleNamespace as NS

from speckfish import cli as C
from speckfish import flow, trace
from speckfish import steps as S
from speckfish import verify as V
from speckfish import workspace as W
from speckfish.config import Config
from speckfish.runner import StepResult


def py(code: str) -> str:
    """A check command that works as written on a POSIX shell and on cmd.exe."""
    return f'"{sys.executable}" -c "{code}"'


PASS = py("import sys; sys.exit(0)")
FAIL = py("import sys; sys.exit(1)")
FLAG = py("import os, sys; sys.exit(0 if os.path.exists('flag.txt') else 1)")      # red until flag.txt exists


def _feature(root: Path, tasks: str, spec: str = "# s", name: str = "001-a") -> Path:
    d = root / "specs" / name
    d.mkdir(parents=True, exist_ok=True)
    for fname, body in (("spec.md", spec), ("plan.md", "# p"), ("tasks.md", tasks)):
        (d / fname).write_text(body, encoding="utf-8", newline="")   # CRLF in a test stays CRLF on Windows
        os.utime(d / fname, (time.time() - 10_000,) * 2)
    return d


def _cfg(root: Path, **kw) -> Config:
    cfg = Config(root=root.resolve())
    for k, v in kw.items():
        setattr(cfg, k, v)
    return cfg


# ---------------- parsing ----------------

def test_inline_and_continuation_checks_and_refs(tmp_path):
    feat = _feature(tmp_path, (
        "## Phase 1\n"
        "- [ ] T012 [P] [US1] Add the login route (FR-001) check: `pytest tests/test_auth.py::test_login`\n"
        "- [ ] T013 [US1] Reject a wrong password\n"
        "  check: `pytest tests/test_auth.py::test_bad_password`\n"
        "- [x] T014 [US2] [SC-002] Nothing to check\n"
        "- [ ] T015 No refs at all\n"))
    t = {x["id"]: x for x in W.parse_tasks(feat / "tasks.md")}
    assert t["T012"]["check"] == "pytest tests/test_auth.py::test_login"
    assert t["T012"]["refs"] == ["US1", "FR-001"]
    assert t["T013"]["check"] == "pytest tests/test_auth.py::test_bad_password"
    assert t["T014"]["check"] is None and t["T014"]["refs"] == ["US2", "SC-002"]
    assert t["T015"]["check"] is None and t["T015"]["refs"] == []


def test_a_check_line_belongs_only_to_the_task_right_above(tmp_path):
    feat = _feature(tmp_path, (
        "- [ ] T001 First\n"
        "- [ ] T002 Second\n"
        "\n"
        "  check: `echo orphan`\n"
        "- [ ] T003 Third\n"
        "  see the notes\n"
        "  check: `echo three`\n"
        "- [ ] T004 Fourth check: `echo inline`\n"
        "  check: `echo ignored`\n"))
    t = {x["id"]: x["check"] for x in W.parse_tasks(feat / "tasks.md")}
    assert t == {"T001": None, "T002": None, "T003": "echo three", "T004": "echo inline"}


def test_checks_inside_code_fences_are_examples(tmp_path):
    feat = _feature(tmp_path, (
        "- [ ] T001 Real\n"
        "```markdown\n"
        "- [ ] T099 Example check: `echo no`\n"
        "  check: `echo example`\n"
        "```\n"
        "  check: `echo real`\n"))
    tasks = W.parse_tasks(feat / "tasks.md")
    assert [t["id"] for t in tasks] == ["T001"]
    assert tasks[0]["check"] == "echo real"


def test_set_task_marks_changes_only_that_checkbox(tmp_path):
    feat = _feature(tmp_path, "- [x] T001 One\r\n- [x] T002 Two\r\n```\n- [x] T003 Example\n```\n- [ ] T004 Four\r\n")
    path = feat / "tasks.md"
    assert W.set_task_marks(path, {"T002": False, "T003": False, "T004": True}) == ["T002", "T004"]
    assert path.read_bytes() == (b"- [x] T001 One\r\n- [ ] T002 Two\r\n```\n- [x] T003 Example\n```\n"
                                 b"- [x] T004 Four\r\n")


# ---------------- running and classifying ----------------

def test_run_check_passes_and_fails_by_exit_code(tmp_path):
    ok = V.run_check(PASS, tmp_path, 60, echo=False)
    bad = V.run_check(FAIL, tmp_path, 60, echo=False)
    assert ok.ok and ok.exit_code == 0 and not bad.ok and bad.exit_code == 1


def test_run_check_captures_stdout_and_stderr_and_uses_cwd(tmp_path):
    res = V.run_check(py("import os, sys; print('out'); print('err', file=sys.stderr); print(os.getcwd())"),
                      tmp_path, 60, echo=False)
    assert "out" in res.output and "err" in res.output and tmp_path.name in res.output


def test_run_check_prints_the_command_before_running_it(tmp_path, capsys):
    V.run_check(PASS, tmp_path, 60)
    assert f"$ {PASS}" in capsys.readouterr().err


def test_a_timeout_is_failing_and_stops_the_command(tmp_path):
    t0 = time.monotonic()
    res = V.run_check(py("import time; time.sleep(60)"), tmp_path, 1, echo=False)
    assert res.timed_out and not res.ok and time.monotonic() - t0 < 30
    assert V.classify("x", None, res) == V.FAILING


def test_a_missing_command_is_failing_never_passing(tmp_path):
    res = V.run_check("speckfish-no-such-command-xyz --flag", tmp_path, 60, echo=False)
    assert not res.ok
    assert V.classify("speckfish-no-such-command-xyz", None, res) == V.FAILING


def test_a_command_that_cannot_start_is_failing(tmp_path):
    res = V.run_check(PASS, tmp_path / "no-such-folder", 60, echo=False)
    assert not res.ok and res.error


def test_classification_table():
    ok, bad = V.CheckResult("c", True, 0), V.CheckResult("c", False, 1)
    assert V.classify(None, None, None) == V.NOT_RUN
    assert V.classify("c", None, ok) == V.PASSING
    assert V.classify("c", bad, ok) == V.PROVEN
    assert V.classify("c", ok, ok) == V.VACUOUS
    assert V.classify("c", bad, bad) == V.FAILING and V.classify("c", ok, bad) == V.FAILING
    assert V.classify("c", None, None) == V.FAILING
    assert V.counts_as_done(V.VACUOUS) and not V.counts_as_done(V.VACUOUS, strict=True)
    assert not V.counts_as_done(V.FAILING) and not V.counts_as_done(V.NOT_RUN)


# ---------------- implement --verify ----------------

TASKS = (f"- [ ] T001 Make the flag check: `{FLAG}`\n"
         f"- [ ] T002 Always green check: `{PASS}`\n"
         f"- [ ] T003 Broken check: `{FAIL}`\n"
         "- [ ] T004 No check\n")


def _fake_agent(monkeypatch, feature: Path, tick: list[str], make_flag: bool = True):
    """The agent ticks `tick` and (optionally) writes the file the red check waits for."""
    def do_skill(cfg, skill, args, rid, h, stream, dry, feature=None, step_name=None):
        if make_flag:
            (cfg.root / "flag.txt").write_text("x", encoding="utf-8")
        path = feat_dir / "tasks.md"
        text = path.read_text(encoding="utf-8")
        for i in tick:
            text = text.replace(f"- [ ] {i} ", f"- [x] {i} ")
        path.write_text(text, encoding="utf-8")
        return StepResult(step=step_name, kind="implement", ok=True, exit_code=0, duration_s=1.0, cost=1.0)

    feat_dir = feature
    monkeypatch.setattr(S, "do_skill", do_skill)


def _entries(cfg: Config, rid: str, feature: Path) -> dict:
    return json.loads((cfg.runs_dir / rid / "artifacts" / f"verify-{feature.name}" / "verify.json")
                      .read_text(encoding="utf-8"))["tasks"]


def test_verify_untick_prove_and_flag_vacuous(tmp_path, monkeypatch):
    feat = _feature(tmp_path, TASKS)
    cfg = _cfg(tmp_path, verify=True, verify_timeout=60)
    _fake_agent(monkeypatch, feat, ["T001", "T002", "T003", "T004"])
    res = flow.do_implement_chunk(cfg, feat, "rid", NS(name="fake"), chunk=0)
    tasks = {t["id"]: t for t in W.parse_tasks(feat / "tasks.md")}
    assert tasks["T001"]["done"] and tasks["T002"]["done"] and tasks["T004"]["done"]
    assert not tasks["T003"]["done"], "a ticked task whose check fails is unticked"
    e = _entries(cfg, "rid", feat)
    assert e["T001"]["state"] == V.PROVEN and e["T002"]["state"] == V.VACUOUS and e["T003"]["state"] == V.FAILING
    assert "T004" not in e
    assert res.ok and "T003 failing" in res.verdict and "unticked T003" in res.verdict
    assert res.tasks_done == 3
    folder = cfg.runs_dir / "rid" / "artifacts" / "verify-001-a"
    assert (folder / "T001.before.log").exists() and (folder / "T001.after.log").exists()
    assert "exit 1" in (folder / "T003.after.log").read_text(encoding="utf-8")
    # the unticked task is only that one checkbox: the rest of the file is untouched
    assert (feat / "tasks.md").read_text(encoding="utf-8").count("- [x]") == 3


def test_unticking_every_task_goes_round_again_instead_of_failing_the_chunk(tmp_path, monkeypatch):
    feat = _feature(tmp_path, f"- [ ] T001 Broken check: `{FAIL}`\n")
    cfg = _cfg(tmp_path, verify=True, verify_timeout=60)
    _fake_agent(monkeypatch, feat, ["T001"], make_flag=False)
    res = flow.do_implement_chunk(cfg, feat, "rid", NS(name="fake"), chunk=0)
    assert res.ok and "unticked T001" in res.verdict
    out = flow.implement_loop(cfg, feat, "rid2", NS(name="fake"), chunk=0)
    assert out["stopped"] == "implement" and "ticked nothing" in out["reason"]     # the stall rule ends it


def test_strict_makes_a_vacuous_check_fail(tmp_path, monkeypatch):
    feat = _feature(tmp_path, f"- [ ] T001 Green already check: `{PASS}`\n")
    cfg = _cfg(tmp_path, verify=True, verify_timeout=60, verify_strict=True)
    _fake_agent(monkeypatch, feat, ["T001"], make_flag=False)
    res = flow.do_implement_chunk(cfg, feat, "rid", NS(name="fake"), chunk=0)
    assert "unticked T001" in res.verdict and not W.parse_tasks(feat / "tasks.md")[0]["done"]


def test_verify_off_runs_no_command_and_changes_nothing(tmp_path, monkeypatch):
    marker = tmp_path / "ran.txt"
    cmd = py("open('ran.txt', 'w').write('x'); import sys; sys.exit(1)")
    feat = _feature(tmp_path, f"- [ ] T001 Would fail check: `{cmd}`\n")
    _fake_agent(monkeypatch, feat, ["T001"], make_flag=False)
    res = flow.do_implement_chunk(_cfg(tmp_path), feat, "rid", NS(name="fake"), chunk=0)
    assert not marker.exists() and res.ok
    assert W.parse_tasks(feat / "tasks.md")[0]["done"] and "verify" not in res.verdict
    assert not (tmp_path / ".speckfish" / "runs" / "rid" / "artifacts" / "verify-001-a").exists()


def test_the_cli_flags_turn_verify_on(tmp_path, monkeypatch):
    feat = _feature(tmp_path, f"- [ ] T001 Broken check: `{FAIL}`\n")
    seen = {}

    def loop(cfg, feature, rid, h, **k):
        seen["verify"], seen["strict"] = cfg.verify, cfg.verify_strict
        return {"name": feature.name, "steps": [], "stopped": None, "reason": "", "switched": []}

    monkeypatch.setattr(flow, "implement_loop", loop)
    monkeypatch.setattr(C, "get_harness", lambda *a, **k: NS(name="fake"))
    assert C.main(["--root", str(tmp_path), "implement", "--yes", "--verify"]) == 0
    assert seen == {"verify": True, "strict": False}
    assert C.main(["--root", str(tmp_path), "implement", "--yes"]) == 0
    assert seen == {"verify": False, "strict": False}
    assert C.main(["--root", str(tmp_path), "implement", "--yes", "--strict"]) == 0
    assert seen == {"verify": True, "strict": True}
    assert feat.exists()


def test_config_keys(tmp_path):
    assert Config.load(tmp_path).verify is False and Config.load(tmp_path).verify_timeout == 300
    assert C.main(["--root", str(tmp_path), "config", "verify=true"]) == C.EXIT_OK
    assert C.main(["--root", str(tmp_path), "config", "verify_timeout=45"]) == C.EXIT_OK
    assert C.main(["--root", str(tmp_path), "config", "verify_timeout=soon"]) == C.EXIT_ENV
    cfg = Config.load(tmp_path)
    assert cfg.verify is True and cfg.verify_timeout == 45


# ---------------- speckfish verify ----------------

def _verify(tmp_path, *extra) -> int:
    return C.main(["--root", str(tmp_path), "--json", "verify", "--yes", *extra])


def _record(tmp_path) -> Path:
    return next((tmp_path / ".speckfish" / "runs").glob("*/artifacts/verify-*"))


def test_verify_exit_0_and_writes_the_record(tmp_path, capsys):
    _feature(tmp_path, f"- [x] T001 [US1] Green check: `{PASS}`\n- [x] T002 No check\n"
                       "- [ ] T003 Not done check: `speckfish-no-such-command-xyz`\n- [ ] T004 [MANUAL] Phone\n")
    assert _verify(tmp_path) == 0
    out = json.loads(capsys.readouterr().out)
    assert out["counts"] == {"passing": 1, "not-run": 1} and out["manual"] == ["T004"]
    rec = _record(tmp_path)
    md = (rec / "verification.md").read_text(encoding="utf-8")
    assert "T001" in md and "passing" in md and "Marked [MANUAL] (for a person): T004" in md
    assert "No check (not-run): T002" in md
    assert (rec / "T001.after.log").exists()
    data = json.loads((rec / "verify.json").read_text(encoding="utf-8"))
    assert data["tasks"]["T001"]["state"] == "passing" and "T003" not in data["tasks"]


def test_verify_exit_1_when_a_ticked_task_fails(tmp_path, capsys):
    _feature(tmp_path, f"- [x] T001 Red check: `{FAIL}`\n- [x] T002 Green check: `{PASS}`\n")
    assert _verify(tmp_path) == 1
    assert json.loads(capsys.readouterr().out)["failing"] == ["T001"]
    # `verify` is a closing record, it never edits tasks.md
    assert (tmp_path / "specs" / "001-a" / "tasks.md").read_text(encoding="utf-8").count("- [x]") == 2


def test_verify_without_tasks_md_is_exit_2(tmp_path):
    d = tmp_path / "specs" / "001-a"
    d.mkdir(parents=True)
    (d / "spec.md").write_text("# s", encoding="utf-8")
    assert _verify(tmp_path) == 2
    assert C.main(["--root", str(tmp_path / "empty"), "--json", "verify"]) == 2


def test_verify_timeout_comes_from_config(tmp_path):
    _feature(tmp_path, f"- [x] T001 Slow check: `{py('import time; time.sleep(60)')}`\n")
    cfg = Config(root=tmp_path.resolve(), verify_timeout=1)
    cfg.save()
    t0 = time.monotonic()
    assert _verify(tmp_path) == 1 and time.monotonic() - t0 < 30


def test_verify_strict_fails_on_nothing_vacuous_but_a_standalone_run_has_no_before(tmp_path):
    _feature(tmp_path, f"- [x] T001 Green check: `{PASS}`\n")
    assert _verify(tmp_path, "--strict") == 0          # no measurement before: passing, not vacuous


def test_strict_is_a_failure_for_vacuous_entries():
    vac = {"T001": {"state": V.VACUOUS}}
    md = V.render_markdown("001-a", [{"id": "T001"}], vac, [], None, strict=True)
    assert "Vacuous (a failure with --strict)" in md


# ---------------- traceability ----------------

SPEC = """# Spec
## User Story 1 - Login (P1)
- **FR-001**: users can log in
- **FR-002**: wrong passwords are refused
## User Story 2 - Logout
- **SC-001**: login takes under 2 s
"""


def test_spec_ids_and_trace_report(tmp_path):
    assert trace.spec_ids(SPEC) == ["US1", "FR-001", "FR-002", "US2", "SC-001"]
    feat = _feature(tmp_path, "- [ ] T001 [US1] Login (FR-001)\n- [ ] T002 [US2] [SC-1] Logout\n- [ ] T003 Setup\n",
                    spec=SPEC)
    rep = trace.trace(feat, W.parse_tasks(feat / "tasks.md"))
    assert rep["uncovered"] == ["FR-002"] and rep["orphans"] == ["T003"]
    assert rep["covered"] == ["US1", "FR-001", "US2", "SC-001"]
    assert any("FR-002" in ln for ln in trace.render_lines(rep))


def test_trace_never_blocks_verify(tmp_path, capsys):
    _feature(tmp_path, f"- [x] T001 [US1] Login check: `{PASS}`\n", spec=SPEC)
    assert _verify(tmp_path) == 0
    assert json.loads(capsys.readouterr().out)["trace"]["uncovered"] == ["FR-001", "FR-002", "US2", "SC-001"]
    assert "Traceability" in (_record(tmp_path) / "verification.md").read_text(encoding="utf-8")


def test_trace_with_no_spec_ids_says_so(tmp_path):
    feat = _feature(tmp_path, "- [ ] T001 One\n")
    assert trace.trace(feat, W.parse_tasks(feat / "tasks.md"))["spec_ids"] == []
    assert "nothing to trace" in trace.render_lines({"spec_ids": []})[0]
