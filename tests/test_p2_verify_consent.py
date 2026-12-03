"""P2: verify consent is bound to the exact ordered list of checks that the person approved."""
from __future__ import annotations

import io
import json
import os
import sys
from pathlib import Path
from types import SimpleNamespace as NS

from test_verify import FAIL, PASS

from speckfish import cli as C
from speckfish import flow
from speckfish import verify as V
from speckfish.config import Config
from speckfish.runner import StepResult


def _feature(root: Path, tasks: str) -> Path:
    d = root / "specs" / "001-a"
    d.mkdir(parents=True, exist_ok=True)
    for name, body in (("spec.md", "# s"), ("plan.md", "# p"), ("tasks.md", tasks)):
        (d / name).write_text(body, encoding="utf-8")
    return d


def _consent_hash(root: Path) -> str | None:
    path = Path(os.environ["SPECKFISH_HOME"]) / "verify.json"
    if not path.exists():
        return None
    entry = json.loads(path.read_text(encoding="utf-8"))["projects"].get(str(root.resolve()))
    hash_value = entry.get("checks_sha256") if isinstance(entry, dict) else None
    return hash_value if isinstance(hash_value, str) else None


def test_rewriting_an_accepted_check_asks_again_and_yes_does_not_update_the_hash(tmp_path, capsys):
    feat = _feature(tmp_path, f"- [x] T001 First check: `{PASS}`\n")
    assert C.main(["--root", str(tmp_path), "config", "verify=true"]) == C.EXIT_OK
    accepted = _consent_hash(tmp_path)
    assert accepted
    (feat / "tasks.md").write_text(f"- [x] T001 First check: `{FAIL}`\n", encoding="utf-8")
    capsys.readouterr()

    assert C.main(["--root", str(tmp_path), "--json", "verify"]) == C.EXIT_ENV
    assert json.loads(capsys.readouterr().out)["error"].startswith("speckfish runs")
    assert _consent_hash(tmp_path) == accepted

    assert C.main(["--root", str(tmp_path), "--json", "verify", "--yes"]) == C.EXIT_BLOCKERS
    assert _consent_hash(tmp_path) == accepted


def test_a_pull_that_adds_a_check_does_not_inherit_consent(tmp_path, capsys):
    feat = _feature(tmp_path, f"- [x] T001 First check: `{PASS}`\n")
    assert C.main(["--root", str(tmp_path), "config", "verify=true"]) == C.EXIT_OK
    accepted = _consent_hash(tmp_path)
    (feat / "tasks.md").write_text(
        f"- [x] T001 First check: `{PASS}`\n- [x] T002 Second check: `{PASS}`\n", encoding="utf-8")
    capsys.readouterr()
    assert C.main(["--root", str(tmp_path), "--json", "verify"]) == C.EXIT_ENV
    assert "commands" in json.loads(capsys.readouterr().out)
    assert _consent_hash(tmp_path) == accepted


def test_an_unchanged_check_list_does_not_ask(tmp_path, monkeypatch):
    _feature(tmp_path, f"- [x] T001 First check: `{PASS}`\n")
    assert C.main(["--root", str(tmp_path), "config", "verify=true"]) == C.EXIT_OK
    monkeypatch.setattr("builtins.input", lambda prompt="": (_ for _ in ()).throw(AssertionError("asked")))
    assert C.main(["--root", str(tmp_path), "--json", "verify"]) == C.EXIT_OK


def test_yes_accepts_one_run_without_persisting_consent(tmp_path, monkeypatch, capsys):
    _feature(tmp_path, f"- [x] T001 First check: `{PASS}`\n")
    assert _consent_hash(tmp_path) is None
    assert C.main(["--root", str(tmp_path), "--json", "verify", "--yes"]) == C.EXIT_OK
    assert _consent_hash(tmp_path) is None
    capsys.readouterr()
    assert C.main(["--root", str(tmp_path), "--json", "verify"]) == C.EXIT_ENV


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


def test_accepting_a_new_list_in_a_terminal_updates_the_hash(tmp_path, monkeypatch):
    _feature(tmp_path, f"- [x] T001 First check: `{PASS}`\n")
    monkeypatch.setattr(sys, "stdin", NS(isatty=lambda: True))
    monkeypatch.setattr(sys, "stderr", _TTYErr())
    monkeypatch.setattr("builtins.input", lambda prompt="": "y")
    assert C.main(["--root", str(tmp_path), "--json", "verify"]) == C.EXIT_OK
    accepted = _consent_hash(tmp_path)
    assert accepted
    monkeypatch.setattr("builtins.input", lambda prompt="": (_ for _ in ()).throw(AssertionError("asked")))
    assert C.main(["--root", str(tmp_path), "--json", "verify"]) == C.EXIT_OK


def test_verify_prompt_is_flushed_to_stderr_before_input(tmp_path, monkeypatch):
    _feature(tmp_path, f"- [x] T001 First check: `{PASS}`\n")
    err = _TTYErr()
    monkeypatch.setattr(sys, "stdin", NS(isatty=lambda: True))
    monkeypatch.setattr(sys, "stderr", err)

    def answer():
        err.events.append(("input", ""))
        return "y"

    monkeypatch.setattr("builtins.input", answer)
    assert C.main(["--root", str(tmp_path), "--json", "verify"]) == C.EXIT_OK
    input_at = next(i for i, (event, _text) in enumerate(err.events) if event == "input")
    assert err.events[input_at - 1][0] == "flush"
    assert any("Run them? [y/N]" in text for _event, text in err.events[:input_at])


def test_an_agent_cannot_change_a_check_outside_the_current_chunk(tmp_path, monkeypatch):
    feat = _feature(tmp_path, f"- [ ] T001 First check: `{PASS}`\n- [ ] T002 Second check: `{FAIL}`\n")
    cfg = Config(root=tmp_path.resolve(), verify=True, verify_timeout=60)
    ran = []
    real_run = V.run_check

    def recording(cmd, *args, **kwargs):
        ran.append(cmd)
        return real_run(cmd, *args, **kwargs)

    def fake_skill(cfg_, skill, args, rid, h, stream, dry, feature=None, step_name=None):
        path = feat / "tasks.md"
        text = path.read_text(encoding="utf-8")
        text = text.replace(f"`{FAIL}`", f"`{PASS}`").replace("- [ ] T001", "- [x] T001")
        path.write_text(text, encoding="utf-8")
        return StepResult(step=step_name, kind="implement", ok=True, exit_code=0, duration_s=0.1)

    monkeypatch.setattr(V, "run_check", recording)
    monkeypatch.setattr("speckfish.steps.do_skill", fake_skill)
    res = flow.do_implement_chunk(cfg, feat, "rid", NS(name="fake"), chunk=1)
    assert not res.ok and "outside this chunk" in res.error
    assert ran == [PASS]
