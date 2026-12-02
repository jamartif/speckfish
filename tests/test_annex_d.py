"""Final security audit: protect human state, secret paths and concurrent journals."""
from __future__ import annotations

import contextlib
import json
import os
import subprocess
import sys
import threading
import time
from pathlib import Path
from types import SimpleNamespace as NS

import pytest

from speckfish import ledger as L
from speckfish import risk
from speckfish import runner as R
from speckfish.config import Config


def _journal(root: Path) -> Path:
    return Path(os.environ["SPECKFISH_HOME"]) / "ledger-decisions.json"


def _human_script(root: Path, outcome: str = "false") -> str:
    key = str(root.resolve())
    entry = json.dumps({"findings": {"F1": {"outcome": outcome}}})
    return (f"import json, pathlib; p = pathlib.Path({str(_journal(root))!r}); "
            f"data = json.loads(p.read_text()) if p.exists() else {{'projects': {{}}}}; "
            f"data.setdefault('projects', {{}})[{key!r}] = "
            f"{entry!r}; p.write_text(json.dumps(data))")


def _queue_script(root: Path) -> str:
    queue = root / "specs" / "001-a" / "decision-queue.md"
    return (f"p = __import__('pathlib').Path({str(queue)!r}); p.parent.mkdir(parents=True, exist_ok=True); "
            "p.write_text('- [approved] Q1 — changed by the agent\\n')")


def _step_harness(script: str) -> NS:
    return NS(name="fake", parse_output=lambda out, err, code: {},
              build=lambda **kwargs: NS(argv=[sys.executable, "-c", script], env={}))


class _Interactive:
    name = "claude"

    def __init__(self, script: str):
        self.script = script

    def build_interactive(self, **kwargs):
        return NS(argv=[sys.executable, "-c", self.script], env={})


def test_run_step_restores_the_human_decision_journal(tmp_path):
    root = tmp_path.resolve()
    res = R.run_step(Config(root=root), _step_harness(_human_script(root)), "plan", "p", root,
                     "rid", None, kind="plan", stream=False, progress=False)
    assert res.ok is False and "human decision journal" in res.error
    assert not _journal(root).exists()


def test_run_interactive_restores_the_human_decision_journal(tmp_path):
    root = tmp_path.resolve()
    res = R.run_interactive(Config(root=root), _Interactive(_human_script(root)), "review", "p", root, "rid")
    assert res.ok is False and "human decision journal" in res.error
    assert not _journal(root).exists()


def test_run_interactive_restores_the_decision_queue(tmp_path):
    root = tmp_path.resolve()
    feature = root / "specs" / "001-a"
    feature.mkdir(parents=True)
    queue = feature / "decision-queue.md"
    original = "- [blocking] Q1 — approve it\n"
    queue.write_text(original, encoding="utf-8")
    res = R.run_interactive(Config(root=root), _Interactive(_queue_script(root)), "review", "p", root, "rid")
    assert res.ok is False and "decision queue" in res.error
    assert queue.read_text(encoding="utf-8") == original


def test_other_projects_keep_decisions_written_while_agent_a_runs(tmp_path):
    root_a = tmp_path.resolve() / "a"
    root_b = tmp_path.resolve() / "b"
    for root in (root_a, root_b):
        (root / ".speckfish").mkdir(parents=True)
        L.append(root, [{"type": "finding", "id": "F1", "scope": "x", "text": "src/a.py:1 fails",
                         "at": L._now()}])
    writer = threading.Thread(target=lambda: (time.sleep(0.05), L.set_outcome(root_b, "F1", "false")))
    writer.start()
    res = R.run_step(Config(root=root_a), _step_harness("import time; time.sleep(0.2)"), "plan", "p",
                     root_a, "rid", None, kind="plan", stream=False, progress=False)
    writer.join(timeout=5)
    assert res.ok is True
    assert L._decisions(root_b)["findings"]["F1"]["outcome"] == "false"


def test_agent_a_manipulation_is_reverted_but_project_b_survives(tmp_path):
    root_a = tmp_path.resolve() / "a"
    root_b = tmp_path.resolve() / "b"
    for root, outcome in ((root_a, "false"), (root_b, "false")):
        (root / ".speckfish").mkdir(parents=True)
        L.append(root, [{"type": "finding", "id": "F1", "scope": "x", "text": "src/a.py:1 fails",
                         "at": L._now()}])
        L.set_outcome(root, "F1", outcome)
    res = R.run_step(Config(root=root_a), _step_harness(_human_script(root_a, "intentional")),
                     "plan", "p", root_a, "rid", None, kind="plan", stream=False, progress=False)
    assert res.ok is False and "human decision journal" in res.error
    assert L._decisions(root_a)["findings"]["F1"]["outcome"] == "false"
    assert L._decisions(root_b)["findings"]["F1"]["outcome"] == "false"


def test_agent_a_editing_project_b_is_reverted(tmp_path):
    root_a = tmp_path.resolve() / "a"
    root_b = tmp_path.resolve() / "b"
    for root in (root_a, root_b):
        (root / ".speckfish").mkdir(parents=True)
        L.append(root, [{"type": "finding", "id": "F1", "scope": "x", "text": "src/a.py:1 fails",
                         "at": L._now()}])
        L.set_outcome(root, "F1", "false")
    res = R.run_step(Config(root=root_a), _step_harness(_human_script(root_b, "intentional")),
                     "plan", "p", root_a, "rid", None, kind="plan", stream=False, progress=False)
    assert res.ok is False and "human decision journal" in res.error
    assert L._decisions(root_b)["findings"]["F1"]["outcome"] == "false"


def test_secrets_under_docs_and_tests_are_sensitive_before_doc_exemption():
    for path in ("docs/.env", "tests/.env", "docs/id_rsa", "docs/secret.key"):
        assert risk.path_reason(path) == "secrets or .env"
        assert risk.classify({path: ["DOC-CANARY"]}).tier == risk.SENSITIVE


def _worker(root: str) -> None:
    L.set_outcome(Path(root), "F1", "false")


def test_concurrent_set_outcome_keeps_both_projects(tmp_path):
    root_a = tmp_path / "a"
    root_b = tmp_path / "b"
    for root in (root_a, root_b):
        (root / ".speckfish").mkdir(parents=True)
        L.append(root, [{"type": "finding", "id": "F1", "scope": "x", "text": "src/a.py:1 fails",
                         "at": L._now()}])
    script = ("from pathlib import Path; import sys; from speckfish import ledger as L; "
              "L.set_outcome(Path(sys.argv[1]), 'F1', 'false')")
    for _ in range(8):
        processes = [subprocess.Popen([sys.executable, "-c", script, str(root)], env=os.environ.copy())
                     for root in (root_a, root_b)]
        for process in processes:
            process.wait(timeout=30)
            assert process.returncode == 0
    data = json.loads(_journal(root_a).read_text(encoding="utf-8"))
    assert set(data["projects"]) >= {str(root_a.resolve()), str(root_b.resolve())}


def test_chunk_scope_documentation_uses_the_run_id():
    readme = (Path(__file__).parents[1] / "README.md").read_text(encoding="utf-8")
    source = (Path(__file__).parents[1] / "src" / "speckfish" / "ledger.py").read_text(encoding="utf-8")
    assert "<feature>/<run>/chunk-<n>" in readme
    assert "<feature>/<rid>/chunk-<n>" in source


def test_os_lock_cannot_be_stolen_when_mtime_is_two_hours_old(tmp_path):
    root = tmp_path / "a"
    (root / ".speckfish").mkdir(parents=True)
    with L.decisions_lock(root) as held:
        assert held is True
        lock = _journal(root).with_name(_journal(root).name + ".lock")
        old = time.time() - 7200
        os.utime(lock, (old, old))
        result: list[bool] = []

        def contender():
            with L.decisions_lock(root, timeout=2) as acquired:
                result.append(acquired)

        thread = threading.Thread(target=contender)
        thread.start()
        time.sleep(0.15)
        assert result == []
    thread.join(timeout=5)
    assert result == [True]


def test_failed_journal_lock_does_not_start_the_agent(tmp_path, monkeypatch):
    root = tmp_path / "a"
    (root / ".speckfish").mkdir(parents=True)
    marker = root / "agent-started"
    script = f"open({str(marker)!r}, 'w').write('started')"

    @contextlib.contextmanager
    def no_lock(_root):
        yield False

    monkeypatch.setattr(L, "decisions_lock", no_lock)
    with pytest.raises(SystemExit, match="human decision journal lock"):
        R.run_step(Config(root=root), _step_harness(script), "plan", "p", root, "rid", None,
                   kind="plan", stream=False, progress=False)
    assert not marker.exists()
