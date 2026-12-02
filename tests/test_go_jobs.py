"""Fase 3: go can advance independent features with a bounded number of workers."""
from __future__ import annotations

import threading
import time
from pathlib import Path
from types import SimpleNamespace as NS

import pytest

from speckfish import cli as C
from speckfish import flow
from speckfish import steps as S
from speckfish.config import Config


def _features(root: Path) -> list[Path]:
    out = []
    for name in ("001-a", "002-b"):
        feature = root / "specs" / name
        feature.mkdir(parents=True)
        (feature / "spec.md").write_text("# spec\n", encoding="utf-8")
        out.append(feature)
    return out


def test_jobs_runs_features_in_parallel(tmp_path, monkeypatch):
    cfg = Config(root=tmp_path)
    features = _features(tmp_path)
    lock = threading.Lock()
    active = maximum = 0

    def advance(cfg_, feature, rid, harness, **kwargs):
        nonlocal active, maximum
        with lock:
            active += 1
            maximum = max(maximum, active)
        time.sleep(0.08)
        with lock:
            active -= 1
        return {"name": feature.name, "steps": [], "stopped": None, "reason": "", "switched": []}

    monkeypatch.setattr(S, "features_with_spec", lambda _cfg: features)
    monkeypatch.setattr(flow, "advance", advance)
    out = flow.do_go(cfg, "", harness=NS(name="fake", budget_unit="usd"), init=False, jobs=2)
    assert maximum == 2
    assert list(out["features"]) == ["001-a", "002-b"]
    assert out["ok"] is True


def test_jobs_defaults_to_one_and_zero_is_refused():
    assert C.build_parser().parse_args(["go", "idea"]).jobs == 1
    with pytest.raises(SystemExit):
        C.build_parser().parse_args(["go", "idea", "--jobs", "0"])


def test_implement_forces_jobs_to_one(tmp_path, monkeypatch):
    cfg = Config(root=tmp_path)
    features = _features(tmp_path)
    active = maximum = 0
    lock = threading.Lock()

    def advance(cfg_, feature, rid, harness, **kwargs):
        nonlocal active, maximum
        with lock:
            active += 1
            maximum = max(maximum, active)
        time.sleep(0.05)
        with lock:
            active -= 1
        return {"name": feature.name, "steps": [], "stopped": None, "reason": "", "switched": []}

    monkeypatch.setattr(S, "features_with_spec", lambda _cfg: features)
    monkeypatch.setattr(flow, "advance", advance)
    flow.do_go(cfg, "", harness=NS(name="fake", budget_unit="usd"), init=False, jobs=2, implement=True)
    assert maximum == 1


def test_budget_additions_are_thread_safe():
    meter = flow.Budget(None)
    threads = [threading.Thread(target=lambda: [meter.add_cost(0.01, "usd") for _ in range(100)])
               for _ in range(8)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    assert meter.spent == pytest.approx(8.0)
