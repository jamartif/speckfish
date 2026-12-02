"""C9: speckfish-owned run files are private on POSIX; Windows uses ACL semantics."""
from __future__ import annotations

import os
import stat

from speckfish import runner as R
from speckfish.config import Config


def test_run_and_evidence_permissions_are_private_on_posix(tmp_path):
    cfg = Config(root=tmp_path.resolve())
    run_dir = R.run_dir_for(cfg, "rid")
    if os.name != "nt":
        assert stat.S_IMODE((cfg.root / ".speckfish").stat().st_mode) & 0o777 == 0o700
        assert stat.S_IMODE((cfg.runs_dir / "rid").stat().st_mode) & 0o777 == 0o700
        assert stat.S_IMODE((run_dir / "logs").stat().st_mode) & 0o777 == 0o700


def test_config_file_is_private_on_posix(tmp_path):
    cfg = Config(root=tmp_path.resolve())
    path = cfg.save()
    if os.name != "nt":
        assert stat.S_IMODE(path.stat().st_mode) & 0o777 == 0o600
