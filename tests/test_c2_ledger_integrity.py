"""C2: the reviewed agent cannot close findings or rewrite the evidence ledger."""
from __future__ import annotations

import io
import json
import os
import stat
import sys
from pathlib import Path
from types import SimpleNamespace as NS

import pytest

from speckfish import cli as C
from speckfish import ledger as L
from speckfish import runner as R
from speckfish.config import Config

A = "src/auth.py:12 login accepts an empty password, so anyone can sign in when the field is blank"


def _feature(root: Path) -> Path:
    d = root / "specs" / "001-a"
    d.mkdir(parents=True)
    (d / "spec.md").write_text("# s", encoding="utf-8")
    (d / "plan.md").write_text("# p", encoding="utf-8")
    return d


def _agent(script: str) -> NS:
    return NS(name="fake", parse_output=lambda out, err, code: {},
              build=lambda **k: NS(argv=[sys.executable, "-c", script], env={}))


def _run(root: Path, script: str) -> object:
    return R.run_step(Config(root=root), _agent(script), "plan", "p", root, "rid", None,
                      stream=False, progress=False, kind="plan")


def _confirm(monkeypatch) -> None:
    class TTYErr(io.StringIO):
        def isatty(self):
            return True

    monkeypatch.setattr(sys, "stdin", NS(isatty=lambda: True))
    monkeypatch.setattr(sys, "stderr", TTYErr())
    monkeypatch.setattr("builtins.input", lambda prompt="": "y")


def _diary(root: Path) -> Path:
    return Path(os.environ["SPECKFISH_HOME"]) / "ledger-decisions.json"


def test_an_agent_cannot_append_a_human_outcome_and_it_is_restored(tmp_path):
    root = tmp_path.resolve()
    L.record_round(root, "001/doc", [A], "review-1")
    path = L.ledger_path(root)
    before = path.read_text(encoding="utf-8")
    line = json.dumps({"type": "outcome", "id": "F1", "outcome": "false", "by": "human"})
    res = _run(root, f"open(r'{path}', 'a').write({line!r} + '\\n')")
    assert not res.ok and "findings ledger" in res.error
    assert path.read_text(encoding="utf-8") == before
    assert "F1" not in L.outcomes(L.read(root), root)


@pytest.mark.parametrize("action", ["delete", "truncate", "create"])
def test_an_agent_cannot_delete_truncate_or_create_the_ledger(tmp_path, action):
    root = tmp_path.resolve()
    L.record_round(root, "001/doc", [A], "review-1")
    path = L.ledger_path(root)
    before = path.read_text(encoding="utf-8")
    if action == "delete":
        script = f"import os; os.remove(r'{path}')"
    elif action == "truncate":
        script = f"open(r'{path}', 'w').close()"
    else:
        path.unlink()
        script = f"open(r'{path}', 'w').write('{{injected}}')"
    res = _run(root, script)
    assert not res.ok
    if action == "create":
        assert not path.exists()
    else:
        assert path.read_text(encoding="utf-8") == before


def test_automatic_outcomes_still_work_outside_a_step(tmp_path):
    root = tmp_path.resolve()
    L.record_round(root, "001/doc", [A], "review-1")
    L.record_round(root, "001/doc", ["src/other.py:4 a different finding when this runs"], "review-2")
    assert L.outcomes(L.read(root), root)["F1"]["outcome"] == "fixed"


def test_a_human_outcome_lives_in_the_private_diary_not_the_ledger(tmp_path, monkeypatch):
    root = tmp_path.resolve()
    L.record_round(root, "001/doc", [A], "review-1")
    ledger_before = L.ledger_path(root).read_text(encoding="utf-8")
    assert L.set_outcome(root, "F1", "false") is None
    assert L.ledger_path(root).read_text(encoding="utf-8") == ledger_before
    diary = _diary(root)
    assert diary.exists()
    if os.name != "nt":
        assert stat.S_IMODE(diary.stat().st_mode) & 0o777 == 0o600
    data = json.loads(diary.read_text(encoding="utf-8"))
    entry = data["projects"][str(root)]["findings"]["F1"]
    assert entry["scope"] == "001/doc" and entry["entry_sha256"]


def test_findings_outcome_needs_a_tty_and_restart_keeps_the_normal_close(tmp_path, monkeypatch):
    root = tmp_path.resolve()
    _feature(root)
    L.record_round(root, "001-a/doc", [A], "review-1")
    ledger_before = L.ledger_path(root).read_text(encoding="utf-8")
    monkeypatch.setattr(sys, "stdin", NS(isatty=lambda: False))
    assert C.main(["--root", str(root), "findings", "outcome", "F1", "intentional"]) == C.EXIT_ENV
    assert not _diary(root).exists()

    _confirm(monkeypatch)
    assert C.main(["--root", str(root), "findings", "outcome", "F1", "intentional"]) == C.EXIT_OK
    assert L.ledger_path(root).read_text(encoding="utf-8") == ledger_before
    assert L.outcomes(L.read(root), root)["F1"]["outcome"] == "intentional"
    assert L.suppressed(root, "001-a/doc", [A]) == [A]


def test_injected_human_outcome_is_ignored_even_after_reload(tmp_path):
    root = tmp_path.resolve()
    L.record_round(root, "001-a/doc", [A], "review-1")
    with L.ledger_path(root).open("a", encoding="utf-8") as f:
        f.write(json.dumps({"type": "outcome", "id": "F1", "outcome": "false", "by": "human"}) + "\n")
    assert "F1" not in L.outcomes(L.read(root), root)
    assert L.view(root)[0]["state"] == "open"
    assert L.suppressed(root, "001-a/doc", [A]) == []


def test_a_failed_restore_is_reported_as_not_restored(tmp_path, monkeypatch):
    root = tmp_path.resolve()
    L.record_round(root, "001/doc", [A], "review-1")
    path = L.ledger_path(root)
    line = json.dumps({"type": "outcome", "id": "F1", "outcome": "false", "by": "human"})

    def fail(*args, **kwargs):
        raise OSError("replace failed")

    monkeypatch.setattr("speckfish.ledger.write_bytes_atomic", fail)
    res = _run(root, f"open(r'{path}', 'a').write({line!r} + '\\n')")
    assert not res.ok and "could not restore" in res.error
