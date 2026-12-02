"""C8/C11: restores are atomic and honest, and chunk scopes are isolated per run."""
from __future__ import annotations

import sys
from pathlib import Path
from types import SimpleNamespace as NS

import pytest

from speckfish import decisions as D
from speckfish import editors as E
from speckfish import flow, store
from speckfish import ledger as L
from speckfish import runner as R
from speckfish.config import Config


def _queue(root: Path) -> Path:
    feat = root / "specs" / "001-a"
    feat.mkdir(parents=True)
    path = feat / D.QUEUE
    path.write_bytes("- [blocking] Q1 — approve it\r\n".encode())
    return path


def _agent(script: str) -> NS:
    return NS(name="fake", parse_output=lambda out, err, code: {},
              build=lambda **kwargs: NS(argv=[sys.executable, "-c", script], env={}))


def test_restore_preserves_exact_bytes_and_removes_a_new_queue(tmp_path):
    path = _queue(tmp_path)
    before = D.snapshot(tmp_path)
    path.write_bytes(b"changed")
    changed, failures = D.restore_changed(tmp_path, before)
    assert changed and not failures and path.read_bytes() == "- [blocking] Q1 — approve it\r\n".encode()
    new = tmp_path / "specs" / "002-b" / D.QUEUE
    new.parent.mkdir()
    new.write_text("new", encoding="utf-8")
    changed, failures = D.restore_changed(tmp_path, before)
    assert changed and not failures and not new.exists()


def test_run_step_reports_a_restore_failure_without_claiming_success(tmp_path, monkeypatch):
    path = _queue(tmp_path)
    script = f"open({str(path)!r}, 'w', encoding='utf-8').write('changed')"

    def fail(*args, **kwargs):
        raise OSError("disk full")

    monkeypatch.setattr("speckfish.decisions.write_bytes_atomic", fail)
    res = R.run_step(Config(root=tmp_path.resolve()), _agent(script), "plan", "p", tmp_path,
                     "rid", None, stream=False, progress=False, kind="plan")
    assert res.ok is False
    assert "could not restore" in res.error and path.as_posix() in res.error
    assert "put back" not in res.error


def test_interrupt_during_restore_never_truncates_the_queue(tmp_path, monkeypatch):
    path = _queue(tmp_path)
    original = path.read_bytes()

    def interrupt(*args, **kwargs):
        raise KeyboardInterrupt

    monkeypatch.setattr(store.os, "replace", interrupt)
    with pytest.raises(KeyboardInterrupt):
        store.write_bytes_atomic(path, b"replacement")
    assert path.read_bytes() == original
    assert not list(path.parent.glob(".decision-queue.md.*.tmp"))


def test_editor_put_uses_atomic_writer(monkeypatch, tmp_path):
    def fail(*args, **kwargs):
        raise OSError("boom")

    monkeypatch.setattr("speckfish.editors.write_text_atomic", fail)
    cfg = Config(root=tmp_path)
    with pytest.raises(OSError):
        E.generate(cfg, ["claude"], "speckfish", None, force=True)
    assert not (tmp_path / ".claude" / "commands" / "spfish-review.md").exists()


def test_two_runs_get_distinct_chunk_scopes():
    assert flow.chunk_scope("001-a", "ridA", 1) == "001-a/ridA/chunk-1"
    assert flow.chunk_scope("001-a", "ridB", 1) == "001-a/ridB/chunk-1"
    assert flow.chunk_scope("001-a", "ridA", 1) != flow.chunk_scope("001-a", "ridB", 1)


def test_two_runs_do_not_share_chunk_rounds_findings_or_parking(tmp_path):
    root = tmp_path.resolve()
    first_scope = flow.chunk_scope("001-a", "ridA", 1)
    second_scope = flow.chunk_scope("001-a", "ridB", 1)
    finding = "src/auth.py:42 when the token is blank the session accepts it"

    first_run = []
    for n in range(1, 4):
        first_run.append(L.record_round(root, first_scope, [finding], f"ridA/review-{n}"))
    assert [r["round"] for r in first_run] == [1, 2, 3]
    assert first_run[-1]["parked"] is True
    assert L.rounds_used(L.read(root), first_scope) == L.MAX_ROUNDS

    second_run = L.record_round(root, second_scope, [finding], "ridB/review-1")
    assert second_run["round"] == 1
    assert second_run["parked"] is False and second_run["repeats"] == [] and len(second_run["new"]) == 1
    assert L.rounds_used(L.read(root), second_scope) == 1
    first_findings = L.findings(L.read(root), first_scope)
    second_findings = L.findings(L.read(root), second_scope)
    assert first_findings and second_findings
    assert {f["scope"] for f in first_findings} == {first_scope}
    assert {f["scope"] for f in second_findings} == {second_scope}
