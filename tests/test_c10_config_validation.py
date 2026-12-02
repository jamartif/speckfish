"""C10: malformed project config is an environment error, never a traceback."""
from __future__ import annotations

import json

import pytest

from speckfish.config import Config


@pytest.mark.parametrize("data", [
    {"schema": "x"}, {"timeouts": []}, {"budgets": "x"}, {"fullscreen": "yes"},
    {"keep_runs": True}, {"timeouts": None},
])
def test_bad_config_raises_a_clean_system_exit(tmp_path, data):
    (tmp_path / ".speckfish").mkdir()
    (tmp_path / ".speckfish" / "config.json").write_text(json.dumps(data), encoding="utf-8")
    with pytest.raises(SystemExit) as error:
        Config.load(tmp_path)
    assert "config.json" in str(error.value)
