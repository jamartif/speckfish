"""A second review (of 0.4.0 to 0.4.2): each point was checked against the code, then fixed or answered."""
from __future__ import annotations

import sys
import threading
import time
from types import SimpleNamespace as NS

import pytest

from speckfish import cli as C
from speckfish import flow, proctree, prompts, toolchain
from speckfish import runner as R
from speckfish import shell as SH
from speckfish import workspace as W
from speckfish.config import Config
from speckfish.runner import StepResult

# ---------------- the exit watchdog ----------------

def _exec(tmp_path, script, timeout=600):
    cfg = Config(root=tmp_path.resolve())
    run_dir = R.run_dir_for(cfg, "rid")
    inv = NS(argv=[sys.executable, "-c", script], env=None, stdin=None)
    return R.execute(NS(echo_stdout=False), inv, "implement", tmp_path, run_dir, timeout, progress=False)


def _watchdogs():
    return [t for t in threading.enumerate() if t.name == "speckfish-exit-watchdog" and t.is_alive()]


@pytest.mark.skipif(sys.platform == "win32", reason="checks the pid with signal 0")
def test_an_unexpected_error_stops_the_agent_and_the_watchdog(tmp_path, monkeypatch):
    import os
    pidfile = tmp_path / "agent.pid"
    monkeypatch.setenv("SPECKFISH_POLL_SECONDS", "0.05")

    def boom(self):
        raise RuntimeError("the loop broke")

    monkeypatch.setattr(proctree.ConsoleGuard, "tick", boom)
    monkeypatch.setattr(proctree.ConsoleGuard, "__init__", lambda self, **k: setattr(self, "enabled", True))
    monkeypatch.setattr(proctree.ConsoleGuard, "__enter__", lambda self: self)
    monkeypatch.setattr(proctree.ConsoleGuard, "__exit__", lambda self, *a: None)
    before = len(_watchdogs())
    script = f"import os, time; open({str(pidfile)!r}, 'w').write(str(os.getpid())); time.sleep(60)"
    with pytest.raises(RuntimeError):
        _exec(tmp_path, script)
    assert pidfile.exists()
    pid = int(pidfile.read_text())
    deadline = time.time() + 5
    alive = True
    while alive and time.time() < deadline:
        try:
            os.kill(pid, 0)
            time.sleep(0.05)
        except ProcessLookupError:
            alive = False
    assert alive is False, "the agent was left running after the error"
    assert len(_watchdogs()) <= before


def test_the_default_watchdog_waits_for_the_grace_the_person_set(monkeypatch):
    monkeypatch.delenv("SPECKFISH_EXIT_WATCHDOG", raising=False)
    monkeypatch.delenv("SPECKFISH_RESULT_GRACE", raising=False)
    assert R._watchdog_limit() == 120.0
    monkeypatch.setenv("SPECKFISH_RESULT_GRACE", "300")
    assert R._watchdog_limit() == 360.0               # grace + 60: never before the loop's own rule
    monkeypatch.setenv("SPECKFISH_EXIT_WATCHDOG", "30")
    assert R._watchdog_limit() == 30.0                # a value set for the watchdog itself is taken as given
    monkeypatch.setenv("SPECKFISH_EXIT_WATCHDOG", "0")
    assert R._watchdog_limit() == 0.0


def test_a_step_the_watchdog_closed_counts_as_closed_not_failed(tmp_path, monkeypatch):
    monkeypatch.setenv("SPECKFISH_RESULT_GRACE", "9999")
    monkeypatch.setenv("SPECKFISH_IDLE_SECONDS", "9999")
    monkeypatch.setenv("SPECKFISH_EXIT_WATCHDOG", "2")
    script = "import time; print('{\"type\":\"result\",\"result\":\"done\"}', flush=True); time.sleep(120)"
    cfg = Config(root=tmp_path.resolve())
    run_dir = R.run_dir_for(cfg, "rid")
    inv = NS(argv=[sys.executable, "-c", script], env=None, stdin=None)
    from speckfish import harnesses as H
    h = H.ClaudeHarness(cfg)
    *_rest, timed_out, idle_closed = R.execute(h, inv, "implement", tmp_path, run_dir, 600,
                                                               progress=False)
    assert idle_closed is True and timed_out is False


def test_the_job_can_be_ended_from_two_threads_without_touching_a_closed_handle():
    calls = []

    class K:
        def __getattr__(self, name):
            return lambda *a: calls.append(name) or 1

    job = proctree.Job(K())
    job.handle = 7
    job.close()
    assert job.terminate() is False                   # closed: nothing is terminated
    job.close()
    assert calls == ["CloseHandle"]


# ---------------- implement: blocked tasks are not sent again ----------------

TASKS = "# T\n- [ ] T001 a\n- [ ] T002 needs the phone\n- [ ] T003 c\n"


def _feature(root):
    d = root / "specs" / "001-a"
    d.mkdir(parents=True)
    (d / "tasks.md").write_text(TASKS, encoding="utf-8")
    return d


def test_blocked_ids_and_the_skip_list():
    assert W.blocked_ids(["T002 - needs the phone", "**T7** - x", "no id here"]) == {"T002", "T7"}
    chunk = W.next_chunk([{"id": "T001", "done": False}, {"id": "T002", "done": False}], 5, {"T001"})
    assert [t["id"] for t in chunk] == ["T002"]


def test_the_loop_does_not_send_a_blocked_task_again(tmp_path, monkeypatch):
    feat = _feature(tmp_path)
    sent = []
    calls = {"n": 0}

    def chunk(cfg, feature, rid, h, chunk=5, stream=True, dry_run=False, skip=frozenset()):
        calls["n"] += 1
        todo = [t["id"] for t in W.next_chunk(W.parse_tasks(feature / "tasks.md"), chunk, skip)]
        sent.append(todo)
        text = (feature / "tasks.md").read_text(encoding="utf-8")
        if calls["n"] == 1:                           # ticks T001, reports T002 as blocked
            text = text.replace("- [ ] T001", "- [x] T001")
            (feature / "tasks.md").write_text(text, encoding="utf-8")
            return StepResult(step="x", kind="implement", ok=True, exit_code=0, duration_s=1.0,
                              blocked=["T002 - needs the phone"])
        (feature / "tasks.md").write_text(text.replace("- [ ] T003", "- [x] T003"), encoding="utf-8")
        return StepResult(step="x", kind="implement", ok=True, exit_code=0, duration_s=1.0)

    monkeypatch.setattr(flow, "do_implement_chunk", chunk)
    out = flow.implement_loop(Config(root=tmp_path), feat, "rid", NS(name="fake"), chunk=2)
    assert sent == [["T001", "T002"], ["T003"]]       # T002 is never offered a second time
    assert out["stopped"] == "blocked" and "T002" in out["reason"]


def test_an_echoed_template_is_not_a_blocker():
    assert W.parse_blocked("BLOCKED: <task id> - <the reason>") == []
    assert W.parse_blocked("BLOCKED: T001 - no JDK") == ["T001 - no JDK"]


# ---------------- the tool check ----------------

def test_more_dotnet_markers(tmp_path):
    (tmp_path / "App.slnx").write_text("x")
    assert "dotnet" in toolchain.needed(tmp_path)
    other = tmp_path / "o"
    (other / "src" / "App").mkdir(parents=True)
    (other / "src" / "App" / "App.csproj").write_text("x")
    assert "dotnet" in toolchain.needed(other)
    third = tmp_path / "t"
    third.mkdir()
    (third / "global.json").write_text("{}")
    assert "dotnet" in toolchain.needed(third)


def test_the_microsoft_store_python_stub_is_not_python(monkeypatch):
    monkeypatch.setattr(toolchain.shutil, "which",
                        lambda t, path=None: r"C:\Users\x\AppData\Local\Microsoft\WindowsApps\python.exe"
                        if t == "python" else None)
    assert toolchain._have("python") is False
    monkeypatch.setattr(toolchain.shutil, "which", lambda t, path=None: "/usr/bin/python3" if t == "python3" else None)
    assert toolchain._have("python") is True


def test_a_false_positive_can_be_skipped_per_project(tmp_path, monkeypatch):
    monkeypatch.delenv("SPECKFISH_SKIP_TOOL_CHECK", raising=False)
    monkeypatch.setattr(toolchain.shutil, "which", lambda t, path=None: None)
    (tmp_path / "package.json").write_text("{}")                 # only for the docs tooling
    assert toolchain.missing(tmp_path) != []
    assert toolchain.missing(tmp_path, "", None, "node, npm") == []
    assert C.main(["--root", str(tmp_path), "config", "skip_tools=node,npm"]) == C.EXIT_OK
    assert Config.load(tmp_path).skip_tools == "node,npm"
    assert C.main(["--root", str(tmp_path), "config", "require_tools=java"]) == C.EXIT_OK


# ---------------- prompts and the console ----------------

def test_the_agent_is_told_not_to_weaken_tests_and_to_list_what_it_touched():
    text = flow.chunk_args([{"id": "T001", "text": "x"}])
    assert "Never delete, skip or weaken a test" in text and "list every file you changed" in text
    assert "never delete, skip or weaken a test" in prompts.SKILL_SPECS["implement"]["headless_note"]


def test_the_editor_commands_never_put_the_users_text_on_a_command_line():
    from speckfish import editors as E
    for text in (E.copilot_prompt("review", E.STEPS["review"], "speckfish"),
                 E.claude_command("review", E.STEPS["review"], "speckfish"),
                 E.codex_prompt("review", E.STEPS["review"], "speckfish")):
        assert "@.speckfish/input.md" in text and "Never put the user's text on" in text
        assert "single-quoted" not in text


def test_installing_skills_is_not_the_default_answer(tmp_path, monkeypatch):
    monkeypatch.delenv("SPECKFISH_SKIP_SKILL_CHECK", raising=False)
    (tmp_path / ".specify").mkdir()
    asked = []
    shell = SH.Shell(tmp_path, input_fn=lambda p="": (asked.append(p), "")[1], out=__import__("io").StringIO(),
                     main=lambda argv: 0)
    shell.confirm = lambda q, default=True: asked.append(default) or default
    shell.offer_skills("copilot")
    assert asked == [False]


def test_only_a_task_that_was_sent_can_be_marked_blocked(tmp_path, monkeypatch):
    feat = _feature(tmp_path)
    sent_to_agent = []

    def chunk(cfg, feature, rid, h, chunk=5, stream=True, dry_run=False, skip=frozenset()):
        todo = [t["id"] for t in W.next_chunk(W.parse_tasks(feature / "tasks.md"), chunk, skip)]
        sent_to_agent.append(todo)
        text = (feature / "tasks.md").read_text(encoding="utf-8")
        for t in todo:
            text = text.replace(f"- [ ] {t} ", f"- [x] {t} ")
        (feature / "tasks.md").write_text(text, encoding="utf-8")
        # T009 does not exist here, JDK17 is not a task id of the block, t002 is the same task in lower case
        return StepResult(step="x", kind="implement", ok=True, exit_code=0, duration_s=1.0,
                          blocked=["T009 - depends on T002", "JDK17 not installed"])

    monkeypatch.setattr(flow, "do_implement_chunk", chunk)
    flow.implement_loop(Config(root=tmp_path), feat, "rid", NS(name="fake"), chunk=1)
    assert sent_to_agent == [["T001"], ["T002"], ["T003"]]        # nothing was skipped on the agent's say-so


def test_blocked_ids_ignore_case():
    assert W.blocked_ids(["t002 - needs the phone"]) == {"T002"}
    assert [t["id"] for t in W.next_chunk([{"id": "T002", "done": False}], 5, {"T002"})] == []


def test_blocked_and_manual_tasks_are_both_named(tmp_path):
    feat = _feature(tmp_path)
    (feat / "tasks.md").write_text("# T\n- [ ] T001 a\n- [ ] T002 [MANUAL] phone\n", encoding="utf-8")
    # T001 was reported blocked in this run: only T001 (blocked) and T002 (yours) remain
    import speckfish.flow as F
    calls = {"n": 0}

    def chunk(cfg, feature, rid, h, chunk=5, stream=True, dry_run=False, skip=frozenset()):
        calls["n"] += 1
        return StepResult(step="x", kind="implement", ok=True, exit_code=0, duration_s=1.0, blocked=["T001 - no JDK"])

    orig = F.do_implement_chunk
    F.do_implement_chunk = chunk
    try:
        out = F.implement_loop(Config(root=tmp_path), feat, "rid", NS(name="fake"))
    finally:
        F.do_implement_chunk = orig
    assert out["stopped"] == "blocked" and "T001" in out["reason"] and "[MANUAL] are for you: T002" in out["reason"]


def test_a_store_python_that_works_counts_and_the_stub_does_not(monkeypatch):
    store = r"C:\Users\x\AppData\Local\Microsoft\WindowsApps\python.exe"
    calls = []

    class Done:
        def __init__(self, code):
            self.returncode = code

    monkeypatch.setattr(toolchain.shutil, "which", lambda t, path=None: store if t == "python" else None)
    monkeypatch.setattr(toolchain.subprocess, "run", lambda *a, **k: calls.append(a[0]) or Done(0))
    assert toolchain._have("python") is True and calls == [[store, "-c", "import sys"]]
    monkeypatch.setattr(toolchain.subprocess, "run", lambda *a, **k: Done(9009))     # the stub: opens the Store
    assert toolchain._have("python") is False
    # other tools in WindowsApps are real, and nothing is run to find out
    monkeypatch.setattr(toolchain.shutil, "which", lambda t, path=None: r"C:\x\WindowsApps\winget.exe")
    monkeypatch.setattr(toolchain.subprocess, "run", lambda *a, **k: pytest.fail("must not run"))
    assert toolchain._have("winget") is True


def test_the_text_file_argument_is_read_from_inside_the_project(tmp_path):
    (tmp_path / ".speckfish").mkdir()
    (tmp_path / ".speckfish" / "input.md").write_text("build a 'quoted' $(thing) & more", encoding="utf-8")
    text, source = prompts.read_input("@.speckfish/input.md", tmp_path)
    assert "build a 'quoted' $(thing) & more" in text and "data to work from" in text and source is not None
