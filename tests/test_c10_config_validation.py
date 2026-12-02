"""C10: malformed project config is an environment error, never a traceback."""
from __future__ import annotations

import json
from pathlib import Path

import pytest

from speckfish import cli as C
from speckfish import runner as R
from speckfish.config import DEFAULTS, Config


def _config(root: Path, data: dict) -> None:
    (root / ".speckfish").mkdir(parents=True, exist_ok=True)
    (root / ".speckfish" / "config.json").write_text(json.dumps(data), encoding="utf-8")


@pytest.mark.parametrize("data", [
    {"schema": "x"}, {"schema": True}, {"schema": 0}, {"schema": 3},
    {"timeouts": []}, {"timeouts": None}, {"timeouts": {"clarify": "abc"}},
    {"timeouts": {"clarify": 0}}, {"budgets": "x"}, {"budgets": None},
    {"budgets": {"claude": {"review": "expensive"}}}, {"budgets": {"claude": {"review": 0}}},
    {"fullscreen": "yes"}, {"keep_runs": True}, {"keep_runs": -1},
    {"verify_timeout": "soon"}, {"verify_timeout": 0}, {"harness": 3},
])
def test_bad_config_is_a_clean_environment_error(tmp_path, data):
    _config(tmp_path, data)
    with pytest.raises(SystemExit) as error:
        Config.load(tmp_path)
    message = str(error.value)
    assert "config.json" in message and "must be" in message
    assert C.main(["--root", str(tmp_path), "status"]) == C.EXIT_ENV


def test_a_valid_schema_two_config_keeps_its_explicit_values(tmp_path):
    _config(tmp_path, {"schema": 2, "timeouts": {"clarify": 1500},
                       "budgets": {"claude": {"review": 4.5}}})
    cfg = Config.load(tmp_path)
    assert cfg.timeouts["clarify"] == 1500
    assert cfg.budgets["claude"]["review"] == 4.5


def test_unknown_keys_are_ignored_with_a_warning(tmp_path, capsys):
    _config(tmp_path, {"schema": 2, "mystery": 1, "timeouts": {"future-step": 10},
                       "budgets": {"future-agent": {"review": 2}}})
    cfg = Config.load(tmp_path)
    assert cfg.timeouts["clarify"] == DEFAULTS["timeouts"]["clarify"]
    assert "future-agent" not in cfg.budgets
    assert len(cfg.config_warnings) == 3
    assert C.main(["--root", str(tmp_path), "status"]) == C.EXIT_OK
    err = capsys.readouterr().err
    assert "unknown config key `mystery`" in err
    assert "unknown timeout `future-step`" in err
    assert "unknown budget harness `future-agent`" in err


def test_old_schema_still_gets_the_defaults_migration(tmp_path):
    _config(tmp_path, {"timeouts": {"clarify": 10}})
    assert Config.load(tmp_path).timeouts["clarify"] == DEFAULTS["timeouts"]["clarify"]


def test_run_step_never_raises_value_error_from_a_bad_timeout(tmp_path):
    _config(tmp_path, {"schema": 2, "timeouts": {"clarify": "abc"}})
    with pytest.raises(SystemExit, match=r"timeouts\.clarify"):
        cfg = Config.load(tmp_path)
        R.run_step(cfg, object(), "clarify", "prompt", tmp_path, "rid", None)
