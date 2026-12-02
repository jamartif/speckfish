"""C9: speckfish-owned files are private from creation on POSIX; Windows uses ACLs."""
from __future__ import annotations

import os
import stat
from pathlib import Path
from types import SimpleNamespace as NS

import pytest

from speckfish import runner as R
from speckfish import store
from speckfish import verify as V
from speckfish.config import Config


def _mode(path: Path) -> int:
    return stat.S_IMODE(path.stat().st_mode) & 0o777


@pytest.mark.skipif(os.name == "nt", reason="Windows uses its owner ACL, not POSIX mode bits")
def test_runs_logs_evidence_and_json_are_private_even_with_a_permissive_umask(tmp_path):
    old_umask = os.umask(0)
    try:
        cfg = Config(root=tmp_path.resolve())
        run_dir = R.run_dir_for(cfg, "rid")
        state = cfg.runs_dir / "rid" / "state.json"
        store.write_json_atomic(state, {"ok": True})
        with store.secure_open(run_dir / "logs" / "plan.log") as handle:
            handle.write("log")
        evidence = V.evidence_dir(cfg.runs_dir, "rid", "001-a")
        V.write_log(evidence, "T001", "after", V.CheckResult(cmd="true", ok=True, exit_code=0))
        V.write_entries(evidence, "001-a", {})

        assert _mode(cfg.root / ".speckfish") == 0o700
        assert _mode(cfg.runs_dir / "rid") == 0o700
        assert _mode(run_dir / "logs") == 0o700
        assert _mode(evidence) == 0o700
        for path in (state, run_dir / "logs" / "plan.log", evidence / "T001.after.log",
                     evidence / "verify.json"):
            assert _mode(path) == 0o600, path
    finally:
        os.umask(old_umask)


@pytest.mark.skipif(os.name == "nt", reason="Windows uses its owner ACL, not POSIX mode bits")
def test_atomic_temporary_is_created_0600_and_an_existing_wide_file_is_narrowed(tmp_path, monkeypatch):
    target = tmp_path / ".speckfish" / "runs" / "rid" / "state.json"
    target.parent.mkdir(parents=True)
    target.write_text("old", encoding="utf-8")
    os.chmod(target, 0o644)
    seen = []
    real_replace = store.os.replace

    def inspect(source, destination):
        seen.append(_mode(Path(source)))
        real_replace(source, destination)

    monkeypatch.setattr(store.os, "replace", inspect)
    store.write_json_atomic(target, {"new": True})
    assert seen == [0o600]
    assert _mode(target) == 0o600


def test_prompt_file_is_private_while_alive_and_removed(tmp_path):
    prompt = tmp_path / ".speckfish" / "runs" / "rid" / "artifacts" / "prompt.txt"
    inv = NS(prompt_file=str(prompt), prompt_file_text="secret prompt")
    with R._private_prompt_file(inv):
        assert prompt.read_text(encoding="utf-8") == "secret prompt"
        if os.name != "nt":
            assert _mode(prompt) == 0o600
    assert not prompt.exists()


def test_project_files_keep_their_public_mode(tmp_path):
    path = tmp_path / "tasks.md"
    path.write_text("old", encoding="utf-8")
    if os.name != "nt":
        os.chmod(path, 0o644)
    store.write_text_atomic(path, "new")
    if os.name != "nt":
        assert _mode(path) == 0o644
