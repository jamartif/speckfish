"""Smoke tests: no network, no agent CLI is executed."""
from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace

import pytest

from speckfish.config import Config
from speckfish.harnesses import ClaudeHarness

FIX = Path(__file__).parent / "fixtures" / "consolidated_review_report.md"

# ---------- specify --split (a big brief into independent features) ----------
def test_split_prompt_asks_for_json_and_expands_files(tmp_path):
    from speckfish.prompts import split_prompt
    f = tmp_path / "brief.md"
    f.write_text("# Brief\n- exportar CSV\n- etiquetas\n", encoding="utf-8")
    p = split_prompt("@brief.md", 4, tmp_path)
    assert "exportar CSV" in p
    assert "Answer ONLY with JSON" in p
    assert "at most 4 features" in p


def test_extract_features_from_structured_and_from_raw_text():
    from speckfish.runner import StepResult
    from speckfish.steps import extract_features

    structured = StepResult(step="split", ok=True, exit_code=0, duration_s=1.0,
                            structured={"features": [{"title": "A", "description": "aa"},
                                                     {"title": "B", "description": "bb"}]})
    assert [f["title"] for f in extract_features(structured)] == ["A", "B"]

    # Copilot/Codex: no --json-schema, the JSON arrives as prose
    raw = StepResult(step="split", ok=True, exit_code=0, duration_s=1.0,
                     raw_tail='Here you go:\n{"features":[{"title":"X","description":"xx"}]}\nDone')
    assert [f["title"] for f in extract_features(raw)] == ["X"]

    empty = StepResult(step="split", ok=True, exit_code=0, duration_s=1.0, raw_tail="no json here")
    assert extract_features(empty) == []


def test_truncated_split_inventory_does_not_invent_the_prompt_example(tmp_path, monkeypatch):
    from speckfish import steps as S
    from speckfish.runner import StepResult

    cfg = Config(root=tmp_path)
    placeholder = json.dumps({"features": [{
        "title": "short name",
        "description": "self-contained description of the feature",
        "why": "one line on why it is separate",
    }]})
    truncated = (placeholder + "\nThe real answer follows:\n"
                 '{"features": [{"title": "Alpha", "description": "unterminated')

    def fake_run_step(*_args, **_kwargs):
        return StepResult(step="specify-split", ok=True, exit_code=0, duration_s=1.0,
                          raw_tail=truncated)

    monkeypatch.setattr(S, "run_step", fake_run_step)
    out = S.do_specify_split(cfg, "a brief", harness=SimpleNamespace(name="codex"), stream=False)
    assert out["features"] == [] and out["specs"] == []
    assert "incomplete or invalid" in out["error"]
    assert not (tmp_path / "specs" / "001-short-name").exists()


def test_mixed_split_inventory_rejects_the_whole_cut(tmp_path, monkeypatch):
    from speckfish import steps as S
    from speckfish.runner import StepResult

    cfg = Config(root=tmp_path)
    payload = {"features": [
        {"title": "Real feature", "description": "A complete feature description."},
        {"title": "short name", "description": "self-contained description of the feature"},
    ]}

    def fake_run_step(*_args, **_kwargs):
        return StepResult(step="specify-split", ok=True, exit_code=0, duration_s=1.0,
                          structured=payload)

    specified = []
    monkeypatch.setattr(S, "run_step", fake_run_step)
    monkeypatch.setattr(S, "_specify_each", lambda *_args, **_kwargs: specified.append(True) or {})
    out = S.do_specify_split(cfg, "a brief", harness=SimpleNamespace(name="codex"), stream=False)
    assert out["features"] == [] and out["specs"] == []
    assert "invalid or placeholder" in out["error"]
    assert specified == []
    assert not (tmp_path / "specs" / "features.json").exists()


def test_split_creates_one_spec_per_feature(tmp_path, monkeypatch):
    from speckfish import steps as S
    from speckfish.runner import StepResult

    cfg = Config(root=tmp_path)
    cfg.egm_root = str(tmp_path)
    cfg.allowed_shell = frozenset({"plan"})
    calls = []

    def fake_run_step(cfg_, h, step, prompt, cwd, rid, egm, **kw):
        calls.append(step)
        if step == "specify-split":
            return StepResult(step=step, ok=True, exit_code=0, duration_s=1.0,
                              structured={"features": [{"title": "one", "description": "d1"},
                                                       {"title": "two", "description": "d2"},
                                                       {"title": "three", "description": "d3"}]})
        assert "/speckit-specify" in prompt
        return StepResult(step=step, ok=True, exit_code=0, duration_s=1.0)

    monkeypatch.setattr(S, "run_step", fake_run_step)
    out = S.do_specify_split(cfg, "brief", None, harness=ClaudeHarness(cfg))
    assert out["features"] == ["one", "two", "three"]
    assert calls == ["specify-split", "specify-1", "specify-2", "specify-3"]
    assert (tmp_path / ".speckfish" / "runs" / out["run_id"] / "split.json").exists()


def test_split_dry_run_calls_the_agent_once(tmp_path, monkeypatch):
    from speckfish import steps as S

    cfg = Config(root=tmp_path)
    cfg.egm_root = str(tmp_path)
    out = S.do_specify_split(cfg, "brief", "rid", harness=ClaudeHarness(cfg), dry_run=True)
    assert out["dry_run"] is True
    assert list(out["steps"]) == ["split"]
    assert out["steps"]["split"]["error"] == "dry-run"


# ---------- EGM right after specifying ----------
def test_split_review_runs_egm_per_spec(tmp_path, monkeypatch):
    from speckfish import steps as S
    from speckfish.runner import StepResult

    cfg = Config(root=tmp_path)
    cfg.egm_root = str(tmp_path)
    feat_dir = tmp_path / "specs" / "001-x"
    feat_dir.mkdir(parents=True)
    (feat_dir / "spec.md").write_text("# spec", encoding="utf-8")
    reviewed = []

    def fake_run_step(cfg_, h, step, prompt, cwd, rid, egm, **kw):
        if step == "specify-split":
            return StepResult(step=step, ok=True, exit_code=0, duration_s=1.0,
                              structured={"features": [{"title": "one", "description": "d"}]})
        return StepResult(step=step, ok=True, exit_code=0, duration_s=1.0,
                          structured={"feature_dir": str(feat_dir)})

    def fake_review(cfg_, target=None, run_id=None, harness=None, profile=None, stage=None,
                    stream=True, dry_run=False, default_file="plan.md", interactive=False,
                    step_name="review"):
        reviewed.append(target)
        return StepResult(step="review", ok=True, exit_code=0, duration_s=1.0)

    monkeypatch.setattr(S, "run_step", fake_run_step)
    monkeypatch.setattr(S, "do_review", fake_review)

    out = S.do_specify_split(cfg, "brief", None, harness=ClaudeHarness(cfg), review=True)
    assert reviewed == [str(feat_dir / "spec.md")]      # EGM reviewed the spec it just wrote
    assert "review-1" in out["steps"]


def test_permission_denials_are_reported_in_the_summary():
    from speckfish.cli import summarize
    out = summarize({"step": "specify", "ok": True, "exit_code": 0, "duration_s": 1.0,
                     "denials": [{"tool_name": "PowerShell"}]})
    assert "permission denial" in out and "PowerShell" in out


# ---------- feature selection ----------
def _project(tmp_path, names=("002-open-remember-repos", "003-safe-staging-commit")):
    specs = tmp_path / "specs"
    for n in names:
        d = specs / n
        d.mkdir(parents=True)
        (d / "spec.md").write_text("# s", encoding="utf-8")
    return tmp_path


def test_list_and_active_feature(tmp_path):
    from speckfish.steps import active_feature, list_features, set_active_feature
    _project(tmp_path)
    cfg = Config(root=tmp_path)
    assert active_feature(cfg) is None
    rows = list_features(cfg)
    assert [r["name"] for r in rows] == ["002-open-remember-repos", "003-safe-staging-commit"]
    assert rows[0]["spec"] and not rows[0]["plan"]

    set_active_feature(cfg, tmp_path / "specs" / "003-safe-staging-commit")
    assert active_feature(cfg).name == "003-safe-staging-commit"
    assert json.loads((tmp_path / ".specify" / "feature.json").read_text(encoding="utf-8"))[
        "feature_directory"] == "specs/003-safe-staging-commit"
    assert [r["name"] for r in list_features(cfg) if r["active"]] == ["003-safe-staging-commit"]


def test_find_feature_by_number_name_and_path(tmp_path):
    from speckfish.steps import find_feature
    _project(tmp_path)
    cfg = Config(root=tmp_path)
    assert find_feature(cfg, "002").name == "002-open-remember-repos"
    assert find_feature(cfg, "002-open").name == "002-open-remember-repos"
    assert find_feature(cfg, "specs/003-safe-staging-commit").name == "003-safe-staging-commit"
    with pytest.raises(SystemExit):
        find_feature(cfg, "099")


def test_plan_feature_flag_sets_active_and_names_it_in_the_prompt(tmp_path):
    from speckfish import steps as S
    _project(tmp_path)
    (tmp_path / "vendor").mkdir()
    cfg = Config(root=tmp_path)
    cfg.egm_root = str(tmp_path)
    cfg.allowed_shell = frozenset({"plan"})
    res = S.do_plan(cfg, "Swift 6", None, harness=ClaudeHarness(cfg), dry_run=True,
                    feature="002")
    assert "002-open-remember-repos" in res.log
    assert json.loads((tmp_path / ".specify" / "feature.json").read_text(encoding="utf-8"))[
        "feature_directory"] == "specs/002-open-remember-repos"


def test_msys_style_root_is_understood_on_windows():
    from speckfish.config import _native, is_windows
    if not is_windows():
        pytest.skip("Windows only")
    assert _native("/c/Users/x/repo") == Path("C:/Users/x/repo")


# ---------- output language ----------
def test_language_line_defaults_to_english():
    from speckfish.prompts import language_line
    assert "in English" in language_line("en")
    assert "in Spanish" in language_line("es")
    assert language_line("") == ""
    assert "in Klingon" in language_line("klingon")     # unknown code still works


def test_prompts_carry_the_language_instruction(tmp_path):
    from speckfish import steps as S
    cfg = Config(root=tmp_path)
    assert cfg.language == "en"                          # English by default
    out = S.with_language("do the thing", cfg)
    assert out.startswith("do the thing") and "in English" in out
    assert S.with_language(out, cfg).count("in English") == 1   # never twice

    cfg.language = "es"
    assert "in Spanish" in S.with_language("do the thing", cfg)
    cfg.language = ""
    assert S.with_language("do the thing", cfg) == "do the thing"


def test_language_is_a_config_key(tmp_path):
    from speckfish import cli as C
    (tmp_path / ".speckfish").mkdir(parents=True)
    assert C.main(["--root", str(tmp_path), "config", "language=es"]) == 0
    stored = (tmp_path / ".speckfish" / "config.json").read_text(encoding="utf-8")
    assert '"language": "es"' in stored


