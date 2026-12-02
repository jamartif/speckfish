"""C8: queue restoration is atomic and errors are reported honestly."""
from __future__ import annotations

from pathlib import Path

import pytest

from speckfish import decisions as D
from speckfish import editors as E
from speckfish.config import Config


def _queue(root: Path) -> Path:
    feat = root / "specs" / "001-a"
    feat.mkdir(parents=True)
    path = feat / D.QUEUE
    path.write_bytes("- [blocking] Q1 — approve it\r\n".encode())
    return path


def test_restore_preserves_exact_bytes_and_removes_a_new_queue(tmp_path):
    path = _queue(tmp_path)
    before = D.snapshot(tmp_path)
    path.write_bytes(b"changed")
    changed, failures = D.restore_changed(tmp_path, before)
    assert changed and not failures and path.read_bytes() == "- [blocking] Q1 — approve it\r\n".encode()
    new = tmp_path / "specs" / "002-b" / D.QUEUE
    new.parent.mkdir()
    new.write_text("new")
    changed, failures = D.restore_changed(tmp_path, before)
    assert changed and not failures and not new.exists()


def test_a_restore_failure_is_not_reported_as_put_back(tmp_path, monkeypatch):
    path = _queue(tmp_path)
    before = D.snapshot(tmp_path)
    path.write_bytes(b"changed")
    monkeypatch.setattr("speckfish.decisions.write_bytes_atomic", lambda *a, **k: (_ for _ in ()).throw(OSError("boom")))
    changed, failures = D.restore_changed(tmp_path, before)
    assert changed and failures
    assert path.read_bytes() == b"changed"


def test_editor_put_uses_atomic_writer(monkeypatch, tmp_path):
    def fail(*args, **kwargs):
        raise OSError("boom")

    monkeypatch.setattr("speckfish.editors.write_text_atomic", fail)
    cfg = Config(root=tmp_path)
    with pytest.raises(OSError):
        E.generate(cfg, ["claude"], "speckfish", None, force=True)
    assert not (tmp_path / ".claude" / "commands" / "spfish-review.md").exists()
