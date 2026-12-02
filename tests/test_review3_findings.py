"""Regression tests for the review of #66 and of `--verify` (#68): each one names the finding it covers."""
from __future__ import annotations

import json
import subprocess
from pathlib import Path
from types import SimpleNamespace as NS

import pytest
from test_verify import FAIL, FLAG, PASS, _cfg, _entries, _feature, py

from speckfish import cli as C
from speckfish import editors as E
from speckfish import flow, toolchain, trace
from speckfish import steps as S
from speckfish import verify as V
from speckfish import workspace as W
from speckfish.config import Config
from speckfish.runner import StepResult


def _agent(monkeypatch, feature: Path, edit):
    """A fake implement agent: `edit(text) -> text` is what it does to tasks.md."""
    def do_skill(cfg, skill, args, rid, h, stream, dry, feature=None, step_name=None):
        path = feat / "tasks.md"
        path.write_text(edit(path.read_text(encoding="utf-8")), encoding="utf-8")
        return StepResult(step=step_name, kind="implement", ok=True, exit_code=0, duration_s=1.0)

    feat = feature
    monkeypatch.setattr(S, "do_skill", do_skill)


# ---------------- the agent rewrites the check ----------------

def test_a_check_the_agent_rewrote_to_true_does_not_prove_the_task(tmp_path, monkeypatch):
    feat = _feature(tmp_path, f"- [ ] T001 Make the flag check: `{FLAG}`\n")
    cfg = _cfg(tmp_path, verify=True, verify_timeout=60)
    # it never makes the flag: it ticks the box and swaps the check for one that always passes
    _agent(monkeypatch, feat, lambda t: t.replace("- [ ]", "- [x]").replace(FLAG, PASS))
    res = flow.do_implement_chunk(cfg, feat, "rid", NS(name="fake"), chunk=0)
    assert not W.parse_tasks(feat / "tasks.md")[0]["done"], "the rewritten check must not tick the task"
    assert _entries(cfg, "rid", feat)["T001"]["state"] == V.CHECK_CHANGED
    assert "check-changed" in res.verdict and "unticked T001" in res.verdict


def test_a_check_the_agent_added_during_the_chunk_does_not_count(tmp_path, monkeypatch):
    feat = _feature(tmp_path, "- [ ] T001 No check yet\n")
    cfg = _cfg(tmp_path, verify=True, verify_timeout=60)
    _agent(monkeypatch, feat, lambda t: t.replace("- [ ] T001 No check yet", f"- [x] T001 No check yet check: `{PASS}`"))
    flow.do_implement_chunk(cfg, feat, "rid", NS(name="fake"), chunk=0)
    assert not W.parse_tasks(feat / "tasks.md")[0]["done"]
    assert _entries(cfg, "rid", feat)["T001"]["state"] == V.CHECK_CHANGED


def test_the_after_measurement_runs_the_original_command(tmp_path, monkeypatch):
    feat = _feature(tmp_path, f"- [ ] T001 Broken check: `{FAIL}`\n")
    cfg = _cfg(tmp_path, verify=True, verify_timeout=60)
    ran = []
    real = V.run_check
    monkeypatch.setattr(V, "run_check", lambda cmd, *a, **k: (ran.append(cmd), real(cmd, *a, **k))[1])
    _agent(monkeypatch, feat, lambda t: t.replace("- [ ]", "- [x]"))
    flow.do_implement_chunk(cfg, feat, "rid", NS(name="fake"), chunk=0)
    assert ran == [FAIL, FAIL]


def test_a_task_without_t_number_whose_text_changed_is_reported_not_skipped_silently(tmp_path, monkeypatch):
    feat = _feature(tmp_path, f"- [ ] Make it work check: `{PASS}`\n")
    cfg = _cfg(tmp_path, verify=True, verify_timeout=60)
    _agent(monkeypatch, feat, lambda t: t.replace("- [ ] Make it work", "- [x] Made it work"))
    res = flow.do_implement_chunk(cfg, feat, "rid", NS(name="fake"), chunk=0)
    assert "not found after the agent" in res.verdict and "make it work" in res.verdict


# ---------------- verify consent comes from the person, not the repository ----------------

def test_a_repository_cannot_turn_verify_on_for_itself(tmp_path, capsys):
    (tmp_path / ".speckfish").mkdir()
    (tmp_path / ".speckfish" / "config.json").write_text(json.dumps({"verify": True}), encoding="utf-8")
    cfg = Config.load(tmp_path)
    assert cfg.verify is False and cfg.verify_in_repo is True


def test_config_verify_is_stored_outside_the_repository(tmp_path):
    assert C.main(["--root", str(tmp_path), "config", "verify=true"]) == C.EXIT_OK
    assert Config.load(tmp_path).verify is True
    stored = tmp_path / ".speckfish" / "config.json"
    assert not stored.exists() or "verify\"" not in stored.read_text(encoding="utf-8").replace("verify_timeout", "")
    cfg = Config.load(tmp_path)
    cfg.save()                          # a later save must not write the consent into the repository either
    assert '"verify":' not in (tmp_path / ".speckfish" / "config.json").read_text(encoding="utf-8")
    assert C.main(["--root", str(tmp_path), "config", "verify=false"]) == C.EXIT_OK
    assert Config.load(tmp_path).verify is False


def test_speckfish_verify_without_a_terminal_needs_yes_and_runs_nothing(tmp_path, monkeypatch):
    marker = tmp_path / "ran.txt"
    cmd = py("open('ran.txt', 'w').write('x')")
    _feature(tmp_path, f"- [x] T001 Done check: `{cmd}`\n")
    monkeypatch.setattr("sys.stdin", NS(isatty=lambda: False))
    assert C.main(["--root", str(tmp_path), "--json", "verify"]) == C.EXIT_ENV
    assert not marker.exists()
    assert C.main(["--root", str(tmp_path), "--json", "verify", "--yes"]) == C.EXIT_OK
    assert marker.exists()


def test_speckfish_verify_runs_without_yes_once_the_person_accepted_it(tmp_path, monkeypatch):
    _feature(tmp_path, f"- [x] T001 Done check: `{PASS}`\n")
    monkeypatch.setattr("sys.stdin", NS(isatty=lambda: False))
    assert C.main(["--root", str(tmp_path), "config", "verify=true"]) == C.EXIT_OK
    assert C.main(["--root", str(tmp_path), "--json", "verify"]) == C.EXIT_OK


# ---------------- Ctrl+C during a check ----------------

def test_ctrl_c_during_a_check_kills_its_process_tree(tmp_path, monkeypatch):
    killed = []
    monkeypatch.setattr(V.proctree, "kill_tree", lambda proc, job=None, **k: (killed.append(proc), proc.kill()))

    def interrupted(self, *a, **k):
        raise KeyboardInterrupt

    monkeypatch.setattr(subprocess.Popen, "wait", interrupted)
    with pytest.raises(KeyboardInterrupt):
        V.run_check(py("import time; time.sleep(30)"), tmp_path, timeout=60, echo=False)
    assert len(killed) == 1


# ---------------- set_task_marks ----------------

def test_set_task_marks_leaves_a_file_that_is_not_utf8_alone(tmp_path):
    path = tmp_path / "tasks.md"
    raw = b"- [x] T001 caf\xe9 (latin-1)\n- [ ] T002 two\n"
    path.write_bytes(raw)
    assert W.set_task_marks(path, {"T001": False}) == []
    assert path.read_bytes() == raw


def test_set_task_marks_writes_atomically_and_byte_for_byte(tmp_path, monkeypatch):
    path = tmp_path / "tasks.md"
    path.write_bytes("- [x] T001 café\r\n- [ ] T002 two\r\n".encode())
    seen = []
    import speckfish.store as store
    real = store.write_bytes_atomic
    monkeypatch.setattr(store, "write_bytes_atomic", lambda p, d: (seen.append(p), real(p, d))[1])
    assert W.set_task_marks(path, {"T002": True}) == ["T002"]
    assert seen == [path] and path.read_bytes() == "- [x] T001 café\r\n- [x] T002 two\r\n".encode()


# ---------------- task refs and trace read ids the same way ----------------

def test_task_refs_and_trace_read_the_same_ids():
    assert W.task_refs("T005 [us2] covers User Story 3 and fr-1, SC-02") == ["US2", "US3", "FR-001", "SC-002"]
    assert trace.spec_ids("**User Story 2** ... FR-001 ... us3") == ["US2", "FR-001", "US3"]


def test_a_task_citing_user_story_is_not_an_orphan(tmp_path):
    feat = _feature(tmp_path, "- [x] T001 Login for User Story 2\n", spec="## User Story 2\n- FR-1 log in\n")
    report = trace.trace(feat, W.parse_tasks(feat / "tasks.md"))
    assert report["orphans"] == [] and report["covered"] == ["US2"] and report["uncovered"] == ["FR-001"]


# ---------------- #66: the user's text fence and the permission rule ----------------

def test_the_user_text_fence_has_a_random_suffix_that_a_paste_cannot_close():
    one = E.claude_command("specify", E.STEPS["specify"], "speckfish")
    two = E.claude_command("specify", E.STEPS["specify"], "speckfish")
    tag = one[one.rindex("<user_text-") + 1:].split(">")[0]
    assert len(tag) > len("user_text-") + 8 and f"</{tag}>" in one
    assert one != two, "a new fence every time"
    assert "<user_text>" not in one and "Only the last" in one


def test_generate_uses_one_fence_for_every_file(tmp_path):
    cfg = Config(root=tmp_path)
    E.generate(cfg, ["claude"], cmd="speckfish")
    tags = {p.read_text(encoding="utf-8").split("<user_text-")[1].split(">")[0]
            for p in (tmp_path / ".claude" / "commands").glob("*.md") if "<user_text-" in p.read_text(encoding="utf-8")}
    assert len(tags) == 1


@pytest.mark.parametrize("cmd, expected", [
    ("python -m speckfish", "python -m speckfish"),
    ("uvx speckfish", "uvx speckfish"),
    (r"C:\Tools\speckfish.exe", "C:/Tools/speckfish.exe"),
])
def test_the_permission_rule_is_written_in_a_form_bash_keeps(cmd, expected, monkeypatch):
    monkeypatch.setattr(E.shutil, "which", lambda name: None)
    text = E.claude_command("review", E.STEPS["review"], cmd)
    assert f"allowed-tools: Bash({expected} slash review:*)" in text
    assert f"`{expected} slash review" in text
    assert "\\" not in text.split("---")[1]


def test_a_speckfish_path_with_spaces_is_reported_or_replaced_by_the_name_on_path(tmp_path, monkeypatch):
    exe = tmp_path / "Program Files" / "speckfish"
    exe.parent.mkdir()
    exe.write_text("", encoding="utf-8")
    monkeypatch.setattr(E.shutil, "which", lambda name: None)
    form, warn = E.permission_command(str(exe))
    assert form == str(exe).replace("\\", "/") and "spaces" in warn
    monkeypatch.setattr(E.shutil, "which", lambda name: str(exe))
    assert E.permission_command(str(exe)) == ("speckfish", "")


# ---------------- #66: BLOCKED with no task ids, and the _real cache ----------------

def test_blocked_lines_from_a_step_that_never_ran_are_reported(tmp_path, monkeypatch, capsys):
    feat = _feature(tmp_path, "- [ ] T001 One\n")
    cfg = _cfg(tmp_path)
    res = StepResult(step="implement", kind="implement", ok=False, exit_code=2, duration_s=0.0,
                     error="could not start", blocked=["T001 - no device"])
    monkeypatch.setattr(flow, "run_with_fallback", lambda *a, **k: (res, ""))
    monkeypatch.setattr(flow.toolchain, "missing", lambda *a, **k: [])
    flow.implement_loop(cfg, feat, "rid", NS(name="fake"), chunk=0)
    assert "task ids are unknown" in capsys.readouterr().err


def test_a_timeout_probing_the_store_python_is_not_cached(monkeypatch):
    toolchain._REAL.clear()
    calls = []

    def run(argv, **k):
        calls.append(argv)
        if len(calls) == 1:
            raise subprocess.TimeoutExpired(argv, 5)
        return NS(returncode=0)

    monkeypatch.setattr(toolchain.subprocess, "run", run)
    path = r"C:\Users\x\AppData\Local\Microsoft\WindowsApps\python.exe"
    assert toolchain._real("python", path) is False          # the slow first start
    assert toolchain._real("python", path) is True           # asked again, not remembered as missing
    assert toolchain._real("python", path) is True and len(calls) == 2      # a definite answer is cached
    toolchain._REAL.clear()

