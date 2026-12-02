"""Fase 3: --fallback covers specify/split and stays selected for the rest of go."""
from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace as NS

from speckfish import flow
from speckfish import steps as S
from speckfish.config import Config
from speckfish.runner import StepResult


def _result(ok: bool, kind: str = "specify", error_kind: str = "") -> StepResult:
    return StepResult(step=kind, kind=kind, ok=ok, exit_code=0 if ok else 1, duration_s=0.1,
                      error_kind=error_kind, error="" if ok else "quota")


def _feature(root: Path) -> Path:
    feature = root / "specs" / "001-a"
    feature.mkdir(parents=True)
    (feature / "spec.md").write_text("# spec\n", encoding="utf-8")
    (feature / "plan.md").write_text("# plan\n", encoding="utf-8")
    (feature / "tasks.md").write_text("# tasks\n", encoding="utf-8")
    return feature


def test_go_uses_fallback_for_specify_and_reuses_it_for_advance(tmp_path, monkeypatch):
    cfg = Config(root=tmp_path)
    feature = _feature(tmp_path)
    main, alt = NS(name="main"), NS(name="alt")
    features: list[Path] = []
    calls: list[str] = []
    advanced: list[str] = []

    def specify(cfg_, idea, rid, harness, stream, dry_run, **kwargs):
        calls.append(harness.name)
        if harness.name == "alt":
            features.append(feature)
            return _result(True)
        return _result(False, error_kind="quota")

    def advance(cfg_, feature_, rid, harness, **kwargs):
        advanced.append(harness.name)
        return {"name": feature_.name, "steps": [], "stopped": None, "reason": "", "switched": []}

    monkeypatch.setattr(S, "do_specify", specify)
    monkeypatch.setattr(S, "features_with_spec", lambda _cfg: list(features))
    monkeypatch.setattr(S, "_fallback_for", lambda _cfg, _fallback: alt)
    monkeypatch.setattr(flow, "advance", advance)
    out = flow.do_go(cfg, "an idea", harness=main, fallback="alt", init=False)
    assert calls == ["main", "alt"]
    assert advanced == ["alt"]
    assert any("specify" in item and "main -> alt" in item for item in out["switched"])


def test_go_uses_fallback_for_the_split_inventory_and_reuses_it(tmp_path, monkeypatch):
    cfg = Config(root=tmp_path)
    feature = _feature(tmp_path)
    main, alt = NS(name="main"), NS(name="alt")
    features: list[Path] = []
    calls: list[str] = []
    advanced: list[str] = []

    def split(cfg_, idea, rid, harness, stream, dry_run, max_features, **kwargs):
        calls.append(harness.name)
        if harness.name == "alt":
            features.append(feature)
            return {"ok": True, "steps": {}, "features": ["A"], "specs": []}
        return {"ok": False, "error_kind": "quota", "steps": {}, "features": []}

    def advance(cfg_, feature_, rid, harness, **kwargs):
        advanced.append(harness.name)
        return {"name": feature_.name, "steps": [], "stopped": None, "reason": "", "switched": []}

    monkeypatch.setattr(flow, "_split_wanted", lambda *_args: True)
    monkeypatch.setattr(S, "do_specify_split", split)
    monkeypatch.setattr(S, "features_with_spec", lambda _cfg: list(features))
    monkeypatch.setattr(S, "_fallback_for", lambda _cfg, _fallback: alt)
    monkeypatch.setattr(flow, "advance", advance)
    out = flow.do_go(cfg, "a large brief", harness=main, fallback="alt", init=False)
    assert calls == ["main", "alt"]
    assert advanced == ["alt"]
    assert any("split" in item and "main -> alt" in item for item in out["switched"])


def test_real_split_inventory_exposes_its_quota_kind(tmp_path, monkeypatch):
    cfg = Config(root=tmp_path)
    main, alt = NS(name="main"), NS(name="alt")
    calls: list[tuple[str, str]] = []

    def run_step(cfg_, harness, step, prompt, cwd, rid, egm, **kwargs):
        calls.append((step, harness.name))
        if harness.name == "main":
            return StepResult(step=step, kind="split", ok=False, exit_code=3, duration_s=0.1,
                              error_kind="quota", error="quota")
        if step == "specify-split":
            return StepResult(step=step, kind="split", ok=True, exit_code=0, duration_s=0.1,
                              structured={"features": [{"title": "A", "description": "one feature"}]})
        feature = tmp_path / "specs" / "001-a"
        feature.mkdir(parents=True, exist_ok=True)
        spec = feature / "spec.md"
        spec.write_text("# spec\n", encoding="utf-8")
        return StepResult(step=step, kind="specify", ok=True, exit_code=0, duration_s=0.1,
                          structured={"spec_path": str(spec)})

    monkeypatch.setattr(S, "run_step", run_step)
    monkeypatch.setattr(S, "_fallback_for", lambda _cfg, _fallback: alt)
    sticky: dict = {}
    out, switched = flow._split_with_fallback(
        cfg, "alt", main,
        lambda hh: S.do_specify_split(cfg, "brief", "rid", hh, False, False, 3), sticky)
    assert switched == "main -> alt"
    assert out["harness"] == "alt" and out["specs"]
    assert calls[0] == ("specify-split", "main") and calls[1] == ("specify-split", "alt")
