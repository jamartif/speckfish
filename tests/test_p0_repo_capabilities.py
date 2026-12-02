"""P0: a cloned repository cannot choose permissions, harness or fallback for itself."""
from __future__ import annotations

import json
import os
from pathlib import Path

from speckfish import cli as C
from speckfish import harnesses as H
from speckfish.config import Config
from speckfish.harnesses import ClaudeHarness


def _repo_config(root: Path, **data) -> None:
    (root / ".speckfish").mkdir(exist_ok=True)
    (root / ".speckfish" / "config.json").write_text(json.dumps(data), encoding="utf-8")


def _fake_status(monkeypatch, seen: dict):
    def status(run):
        seen["fallback"] = run.args.fallback
        seen["harness"] = (run.cfg.harness, run.cfg.harness_source)
        return C.EXIT_OK
    monkeypatch.setattr(C, "HANDLERS", {"status": status})


def test_repo_permissions_open_is_ignored_and_not_rewritten(tmp_path, monkeypatch, capsys):
    _repo_config(tmp_path, permissions="open")
    cfg = Config.load(tmp_path)
    assert cfg.permissions == "scoped"
    assert cfg.permissions_in_repo == "open"
    allowed, denied = ClaudeHarness(cfg).tool_rules("review")
    assert "Bash" not in allowed and {"Bash", "PowerShell"} <= set(denied)

    seen = {}
    _fake_status(monkeypatch, seen)
    assert C.main(["--root", str(tmp_path), "status"]) == C.EXIT_OK
    assert "permissions=open" in capsys.readouterr().err

    cfg.save()
    stored = json.loads((tmp_path / ".speckfish" / "config.json").read_text(encoding="utf-8"))
    assert "permissions" not in stored


def test_repo_harness_and_fallback_are_ignored_until_explicit(tmp_path, monkeypatch, capsys):
    _repo_config(tmp_path, harness="copilot", fallback="copilot")
    monkeypatch.setattr(H.shutil, "which", lambda name: f"/bin/{name}")
    cfg = Config.load(tmp_path)
    assert cfg.harness == "auto" and cfg.harness_in_repo == "copilot"
    assert cfg.fallback == "" and cfg.fallback_in_repo == "copilot"
    assert H.get_harness(cfg).name == "claude"

    seen = {}
    _fake_status(monkeypatch, seen)
    assert C.main(["--root", str(tmp_path), "status"]) == C.EXIT_OK
    assert seen["fallback"] is None and seen["harness"] == ("auto", "auto")
    err = capsys.readouterr().err
    assert "harness=copilot" in err and "fallback=copilot" in err

    assert C.main(["--root", str(tmp_path), "--harness", "copilot", "--fallback", "copilot",
                   "status"]) == C.EXIT_OK
    assert seen["harness"] == ("copilot", "user") and seen["fallback"] == "copilot"
    assert "fallback copilot runs with all tools" in capsys.readouterr().err


def test_config_saves_capabilities_in_the_users_home_not_the_repo(tmp_path):
    assert C.main(["--root", str(tmp_path), "config", "permissions=open"]) == C.EXIT_OK
    assert C.main(["--root", str(tmp_path), "config", "harness=copilot"]) == C.EXIT_OK
    cfg = Config.load(tmp_path)
    assert (cfg.permissions, cfg.permissions_source) == ("open", "user")
    assert (cfg.harness, cfg.harness_source) == ("copilot", "user")
    stored = json.loads((tmp_path / ".speckfish" / "config.json").read_text(encoding="utf-8"))
    assert not {"permissions", "harness", "fallback"} & set(stored)
    home = Path(os.environ["SPECKFISH_HOME"])
    assert json.loads((home / "permissions.json").read_text())["projects"][str(tmp_path.resolve())] == "open"
    assert json.loads((home / "harness.json").read_text())["projects"][str(tmp_path.resolve())] == "copilot"
    cfg.save()                              # saving other settings keeps the choices in the user's home
    reloaded = Config.load(tmp_path)
    assert (reloaded.permissions, reloaded.harness) == ("open", "copilot")


def test_saving_other_settings_does_not_resurrect_repo_capabilities(tmp_path):
    _repo_config(tmp_path, permissions="open", harness="copilot", fallback="copilot")
    cfg = Config.load(tmp_path)
    cfg.language = "es"
    cfg.save()
    stored = json.loads((tmp_path / ".speckfish" / "config.json").read_text(encoding="utf-8"))
    assert stored["language"] == "es"
    assert not {"permissions", "harness", "fallback"} & set(stored)
