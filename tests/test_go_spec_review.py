"""Fase 3: an optional light feature_spec review before planning inside go."""
from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace as NS

from speckfish import cli as C
from speckfish import flow
from speckfish import steps as S
from speckfish.config import Config
from speckfish.runner import StepResult


def _feature(root: Path) -> Path:
    feature = root / "specs" / "001-a"
    feature.mkdir(parents=True)
    (feature / "spec.md").write_text("# spec\n", encoding="utf-8")
    return feature


def test_go_reviews_the_spec_with_feature_spec_before_planning(tmp_path, monkeypatch):
    cfg = Config(root=tmp_path)
    feature = _feature(tmp_path)
    stages: list[str] = []
    advanced: list[str] = []

    def review(cfg_, target, rid, harness, stage, **kwargs):
        stages.append(stage)
        return StepResult(step="review", kind="review", ok=True, exit_code=0, duration_s=0.1)

    def advance(cfg_, feature_, rid, harness, **kwargs):
        advanced.append(feature_.name)
        return {"name": feature_.name, "steps": [], "stopped": None, "reason": "", "switched": []}

    monkeypatch.setattr(S, "features_with_spec", lambda _cfg: [feature])
    monkeypatch.setattr(S, "do_review", review)
    monkeypatch.setattr(flow, "advance", advance)
    out = flow.do_go(cfg, "", harness=NS(name="claude", budget_unit="usd"), init=False,
                     review_spec=True)
    assert stages == ["feature_spec"]
    assert advanced == ["001-a"]
    assert out["steps"]["review-spec-001-a"]["ok"] is True


def test_a_spec_review_with_blockers_stops_before_planning(tmp_path, monkeypatch):
    cfg = Config(root=tmp_path)
    feature = _feature(tmp_path)
    advanced: list[str] = []

    def review(*args, **kwargs):
        return StepResult(step="review", kind="review", ok=True, exit_code=0, duration_s=0.1,
                          blockers=["src/spec.md:1 when this happens it fails"])

    monkeypatch.setattr(S, "features_with_spec", lambda _cfg: [feature])
    monkeypatch.setattr(S, "do_review", review)
    monkeypatch.setattr(flow, "advance", lambda *a, **k: advanced.append("called"))
    out = flow.do_go(cfg, "", harness=NS(name="claude", budget_unit="usd"), init=False,
                     review_spec=True)
    assert out["ok"] is False and out["stopped_at"] == "001-a:review-spec"
    assert "1 blocker" in out["error"] and advanced == []


def test_go_stage_feature_spec_is_an_alias():
    args = C.build_parser().parse_args(["go", "an idea", "--stage", "feature_spec"])
    assert args.stage == "feature_spec"
