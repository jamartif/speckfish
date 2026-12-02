"""Smoke tests: no network, no agent CLI is executed."""
from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace

import pytest

from speckfish.config import Config

FIX = Path(__file__).parent / "fixtures" / "consolidated_review_report.md"

# ---------- uniform resume: --feature / --only / --from-feature everywhere ----------
def _proj(tmp_path, n=4):
    for i in range(1, n + 1):
        d = tmp_path / "specs" / f"00{i}-f{i}"
        d.mkdir(parents=True, exist_ok=True)
        (d / "spec.md").write_text("# s", encoding="utf-8")
    return Config(root=tmp_path)


def test_only_selects_features_by_position(tmp_path):
    from types import SimpleNamespace as NS

    from speckfish.cli import select_features
    cfg = _proj(tmp_path)
    got = select_features(cfg, NS(feature=None, only="2,4", from_feature=None))
    assert [f.name for f in got] == ["002-f2", "004-f4"]


def test_from_feature_selects_the_rest(tmp_path):
    from types import SimpleNamespace as NS

    from speckfish.cli import select_features
    cfg = _proj(tmp_path)
    got = select_features(cfg, NS(feature=None, only=None, from_feature=3))
    assert [f.name for f in got] == ["003-f3", "004-f4"]


def test_feature_wins_over_only(tmp_path):
    from types import SimpleNamespace as NS

    from speckfish.cli import select_features
    cfg = _proj(tmp_path)
    got = select_features(cfg, NS(feature="002", only="4", from_feature=1))
    assert [f.name for f in got] == ["002-f2"]


def test_only_rejects_junk():
    from types import SimpleNamespace as NS

    from speckfish.cli import select_features
    with pytest.raises(SystemExit):
        select_features(Config(root=Path(".")), NS(feature=None, only="2,x", from_feature=None))


def test_review_respects_only(tmp_path, monkeypatch):
    from speckfish import cli as C
    from speckfish import steps as S
    _proj(tmp_path)
    seen = []

    def fake_review_batch(cfg_, feats, *a, **k):
        seen.extend(f.name for f in feats)
        return {"run_id": "r", "action": "review", "steps": {}, "order": seen, "done": True}

    monkeypatch.setattr(S, "do_review_batch", fake_review_batch)
    monkeypatch.setattr(C, "get_harness", lambda *a, **k: SimpleNamespace(name="fake"))
    assert C.main(["--root", str(tmp_path), "review", "--only", "1,3"]) == 0
    assert seen == ["001-f1", "003-f3"]


def test_every_feature_step_exposes_the_same_flags():
    from speckfish.cli import build_parser
    p = build_parser()
    for cmd, subs in p._subparsers._group_actions[0].choices.items():
        # not feature-oriented: setup, inspection, exploration over a material, or split by task
        if cmd in ("init", "doctor", "config", "features", "runs", "show", "report",
                   "editors", "pipeline", "specify", "constitution", "brainstorm", "draft",
                       "go", "next", "revise", "status", "shell", "trust", "verify", "risk", "findings", "decide",
                       "slash"):
            continue
        opts = {a.dest for a in subs._actions}
        assert {"all_features", "only", "from_feature", "skip_existing"} <= opts, cmd


def test_tasks_being_done_does_not_skip_analyze(tmp_path, monkeypatch):
    """analyze owns no file: using tasks.md as its marker made it skip every feature."""
    from speckfish import steps as S
    from speckfish.runner import StepResult
    d = tmp_path / "specs" / "001-a"
    d.mkdir(parents=True)
    (d / "spec.md").write_text("# s", encoding="utf-8")
    (d / "tasks.md").write_text("# t", encoding="utf-8")     # tasks already ran
    cfg = Config(root=tmp_path)
    ran = []
    monkeypatch.setattr(S, "do_skill", lambda cfg_, name, *a, **k: ran.append(name) or StepResult(
        step=name, ok=True, exit_code=0, duration_s=1.0))
    from speckfish.cli import STEP_ARTIFACT
    assert STEP_ARTIFACT["analyze"] is None
    S.do_feature_batch(cfg, "analyze", S.features_with_spec(cfg),
                       harness=SimpleNamespace(name="fake"),
                       skip_existing=STEP_ARTIFACT["analyze"])
    assert ran == ["analyze"]                                # it ran despite tasks.md


def test_batch_gives_each_feature_its_own_artifact_folder(tmp_path, monkeypatch):
    """clarify --all-features wrote one questions.md for 7 features: the last one won."""
    from speckfish import steps as S
    from speckfish.runner import StepResult
    for n in ("001-a", "002-b"):
        d = tmp_path / "specs" / n
        d.mkdir(parents=True)
        (d / "spec.md").write_text("# s", encoding="utf-8")
    cfg = Config(root=tmp_path)
    dirs = []

    def fake_skill(cfg_, skill, args="", run_id=None, harness=None, stream=True, dry_run=False,
                   feature=None, step_name=None):
        dirs.append(step_name)
        return StepResult(step=skill, ok=True, exit_code=0, duration_s=1.0,
                          artifact_dir=str(cfg_.runs_dir / str(run_id) / "artifacts" / str(step_name)))

    monkeypatch.setattr(S, "do_skill", fake_skill)
    batch = S.do_feature_batch(cfg, "clarify", S.features_with_spec(cfg),
                               harness=SimpleNamespace(name="fake"))
    assert dirs == ["clarify-001-a", "clarify-002-b"]
    a = batch["steps"]["001-a"]["artifact_dir"]
    b = batch["steps"]["002-b"]["artifact_dir"]
    assert a != b and a.endswith("clarify-001-a") and b.endswith("clarify-002-b")


def test_step_log_is_named_after_the_feature(tmp_path):
    """A batch kept one log for all features, so there was nothing to watch while it ran."""
    from types import SimpleNamespace as NS

    from speckfish import runner as R
    from speckfish.config import Config as Cfg

    cfg = Cfg(root=tmp_path)
    rid = "20260101-000000"
    (tmp_path / ".speckfish" / "runs" / rid).mkdir(parents=True)
    inv = NS(argv=["cmd", "/c", "echo ok"], env={})
    h = NS(name="fake", build=lambda **k: inv)
    monkeypatch_h = None  # noqa: F841  (kept for readability of the stub above)
    res = R.run_step(cfg, h, "clarify", "p", tmp_path, rid, None, dry_run=True,
                     artifact_name="clarify-001-a")
    # dry-run reports the argv, but the artifact folder already proves the label reached run_step
    assert Path(res.artifact_dir).name == "clarify-001-a"


def test_a_feature_label_keeps_the_step_timeout(tmp_path):
    """`review-001-foo` fell through to the generic 600 s instead of review's own budget."""
    from speckfish.config import Config as Cfg
    from speckfish.runner import _base_step

    cfg = Cfg(root=tmp_path)
    assert cfg.timeouts["review"] >= 1800
    assert _base_step(cfg, "review-001-api-base-v1-security") == "review"
    assert _base_step(cfg, "tasks-007-whatever") == "tasks"
    assert _base_step(cfg, "plan") == "plan"
    assert _base_step(cfg, "unknown-step") == "unknown-step"


def test_review_skip_existing_does_not_rebuy_finished_features(tmp_path):
    """After a quota stop, re-running the batch must not pay again for reviews already done."""
    from types import SimpleNamespace as NS

    from speckfish import steps as S
    from speckfish.runner import StepResult
    d = tmp_path / "specs" / "001-a"
    d.mkdir(parents=True)
    (d / "spec.md").write_text("# s", encoding="utf-8")
    d2 = tmp_path / "specs" / "002-b"
    d2.mkdir(parents=True)
    (d2 / "spec.md").write_text("# s", encoding="utf-8")
    cfg = Config(root=tmp_path)
    old = cfg.runs_dir / "20260101-000000"
    old.mkdir(parents=True)
    (old / "batch-review.json").write_text(json.dumps({
        "steps": {"001-a": {"ok": True}}}), encoding="utf-8")
    assert S.review_already_done(cfg, "001-a") is True
    assert S.review_already_done(cfg, "002-b") is False

    ran = []
    monkeypatch_target = S.do_review
    S.do_review = lambda cfg_, target, *a, **k: ran.append(Path(target).parent.name) or StepResult(
        step="review", ok=True, exit_code=0, duration_s=1.0)
    try:
        batch = S.do_review_batch(cfg, S.features_with_spec(cfg),
                                  harness=NS(name="fake"), skip_existing=True)
    finally:
        S.do_review = monkeypatch_target
    assert ran == ["002-b"]              # 001 already paid for
    assert batch["skipped"] == ["001-a"]


def test_a_quota_failure_switches_to_the_fallback_harness(tmp_path):
    """The user's rule: if Copilot runs out, finish the night with codex."""
    from types import SimpleNamespace as NS

    from speckfish import steps as S
    from speckfish.runner import StepResult
    d = tmp_path / "specs" / "001-a"
    d.mkdir(parents=True)
    (d / "spec.md").write_text("# s", encoding="utf-8")
    (d / "plan.md").write_text("# p", encoding="utf-8")
    cfg = Config(root=tmp_path)
    used = []

    def fake_review(cfg_, target, run_id=None, harness=None, **k):
        used.append(harness.name)
        if harness.name == "copilot":
            return StepResult(step="review", ok=False, exit_code=3, duration_s=5.0,
                              error_kind="quota", error="ran out of quota")
        return StepResult(step="review", ok=True, exit_code=0, duration_s=5.0, majors=1)

    # CI has no agent installed, so the fallback harness must be stubbed too
    orig_review, orig_h = S.do_review, S.get_harness
    S.do_review = fake_review
    S.get_harness = lambda cfg_, name=None: NS(name=name or "copilot")
    try:
        batch = S.do_review_batch(cfg, S.features_with_spec(cfg),
                                  harness=NS(name="copilot"), fallback="claude")
    finally:
        S.do_review, S.get_harness = orig_review, orig_h
    assert used == ["copilot", "claude"]
    assert batch["done"] is True
    assert batch["switched"] == ["001-a -> claude"]


def test_a_real_error_does_not_switch_harness(tmp_path):
    """Only quota/auth switches: a broken spec would fail on the other harness too."""
    from types import SimpleNamespace as NS

    from speckfish import steps as S
    from speckfish.runner import StepResult
    d = tmp_path / "specs" / "001-a"
    d.mkdir(parents=True)
    (d / "spec.md").write_text("# s", encoding="utf-8")
    cfg = Config(root=tmp_path)
    used = []
    orig, orig_h = S.do_review, S.get_harness
    S.do_review = lambda cfg_, t, run_id=None, harness=None, **k: (
        used.append(harness.name) or StepResult(step="review", ok=False, exit_code=2,
                                                duration_s=1.0, error_kind="agent"))
    S.get_harness = lambda cfg_, name=None: NS(name=name or "copilot")
    try:
        batch = S.do_review_batch(cfg, S.features_with_spec(cfg),
                                  harness=NS(name="copilot"), fallback="claude")
    finally:
        S.do_review, S.get_harness = orig, orig_h
    assert used == ["copilot"]          # no retry
    assert batch["switched"] == []
    assert batch["done"] is False


def test_fallback_flag_works_after_the_subcommand():
    """Global flags may come after the verb; --fallback has to be moved there like --harness."""
    from speckfish.cli import build_parser, normalize_argv
    argv = normalize_argv(["review", "--all-features", "--fallback", "codex"])
    assert argv[:2] == ["--fallback", "codex"]
    args = build_parser().parse_args(argv)
    assert args.fallback == "codex"


def test_a_dry_run_batch_does_not_count_as_done(tmp_path):
    """--dry-run batches wrote ok=True, so --skip-existing skipped reviews that never ran."""
    from speckfish import steps as S
    cfg = Config(root=tmp_path)
    old = cfg.runs_dir / "20260101-000000"
    old.mkdir(parents=True)
    (old / "batch-review.json").write_text(json.dumps({"steps": {
        "001-a": {"ok": True, "error": "dry-run"},
        "002-b": {"ok": True, "error": ""},
    }}), encoding="utf-8")
    assert S.review_already_done(cfg, "001-a") is False     # dry-run, not really reviewed
    assert S.review_already_done(cfg, "002-b") is True      # real run


def test_a_quota_stop_exits_3_not_2():
    """429 is an environment problem: CI must be able to tell it from a failed step."""
    from speckfish.cli import batch_exit_code
    assert batch_exit_code({"stopped_at": "003-x",
                            "steps": {"003-x": {"error_kind": "quota"}}}) == 3
    assert batch_exit_code({"stopped_at": "003-x",
                            "steps": {"003-x": {"error_kind": "agent"}}}) == 2
    assert batch_exit_code({"stopped_at": None, "steps": {}}) == 0


def test_batch_sums_credits_too(tmp_path, monkeypatch):
    """Copilot bills in credits; total_cost was only summing dollars, so it always read 0.0."""
    from types import SimpleNamespace as NS

    from speckfish import steps as S
    from speckfish.runner import StepResult
    for n in ("001-a", "002-b"):
        d = tmp_path / "specs" / n
        d.mkdir(parents=True)
        (d / "spec.md").write_text("# s", encoding="utf-8")
    cfg = Config(root=tmp_path)
    orig = S.do_skill
    S.do_skill = lambda *a, **k: StepResult(step="tasks", ok=True, exit_code=0, duration_s=1.0,
                                            cost=17.1, cost_unit="credits")
    try:
        batch = S.do_feature_batch(cfg, "tasks", S.features_with_spec(cfg),
                                   harness=NS(name="fake"))
    finally:
        S.do_skill = orig
    assert round(batch["total_cost"], 1) == 34.2


def test_an_agent_that_finishes_but_never_exits_is_closed_by_inactivity(tmp_path, monkeypatch):
    """EGM's last pass writes its reports and then keeps the process alive forever."""
    import sys
    from types import SimpleNamespace as NS

    from speckfish import runner as R
    from speckfish.config import Config as Cfg

    monkeypatch.setenv("SPECKFISH_IDLE_SECONDS", "2")
    cfg = Cfg(root=tmp_path)
    rid = "20260101-000000"
    art = tmp_path / ".speckfish" / "runs" / rid / "artifacts" / "review-001-a"
    art.mkdir(parents=True)
    (art / "consolidated_review_report.md").write_text("# ok", encoding="utf-8")
    # writes nothing, then sleeps far longer than the idle limit
    script = "import time; time.sleep(40)"
    h = NS(name="fake", parse_output=lambda out, err, code: {},
           build=lambda **k: NS(argv=[sys.executable, "-c", script], env={}))
    res = R.run_step(cfg, h, "review", "p", tmp_path, rid, None, progress=False,
                     artifact_name="review-001-a")
    assert res.ok is True                       # the report exists: the work is done
    assert res.duration_s < 30                  # not waiting for the 600 s default
    assert "stayed alive" in res.error          # and it says why


def test_implement_that_writes_nothing_is_not_ok(tmp_path, monkeypatch):
    """The agent answered "preparation finished" and wrote no code: that is a failure."""
    import subprocess as sp

    from speckfish import runner as R
    art = tmp_path / "art"
    art.mkdir()

    class _Out:
        stdout = ""            # clean tree: nothing changed

    monkeypatch.setattr(sp, "run", lambda *a, **k: _Out())
    res = R.StepResult(step="implement", ok=True, exit_code=0, duration_s=120.0)
    R.postprocess(res, "implement", art, tmp_path)
    assert res.ok is False
    assert "wrote no code" in res.error


def test_implement_that_changes_files_is_ok(tmp_path, monkeypatch):
    import subprocess as sp

    from speckfish import runner as R
    art = tmp_path / "art"
    art.mkdir()

    class _Out:
        stdout = " M src/Program.cs\n?? tests/Unit.cs\n"

    monkeypatch.setattr(sp, "run", lambda *a, **k: _Out())
    res = R.StepResult(step="implement", ok=True, exit_code=0, duration_s=120.0)
    R.postprocess(res, "implement", art, tmp_path)
    assert res.ok is True


def test_the_feature_is_named_in_prompts_for_copilot(tmp_path):
    """Without the feature dir the agent follows .specify/feature.json and does the wrong one."""
    from speckfish import prompts as P
    fdir = tmp_path / "specs" / "001-api-base-v1-security"
    fdir.mkdir(parents=True)
    text = P.skill_prompt_for("copilot", "implement", "", tmp_path / "art", tmp_path,
                              tmp_path, feature_dir=fdir)
    assert "001-api-base-v1-security" in text
    assert "Work ONLY on the feature" in text
    assert "write the code" in text.lower()


def test_build_output_does_not_count_as_implementing(tmp_path, monkeypatch):
    """dotnet build only touches obj/: that is not the feature being implemented."""
    import subprocess as sp

    from speckfish import runner as R

    class _Out:
        stdout = (" M src/Api/obj/Debug/net10.0/Api.AssemblyInfo.cs\n"
                  " M src/Api/bin/Debug/net10.0/Api.dll\n")
    monkeypatch.setattr(sp, "run", lambda *a, **k: _Out())
    assert R._git_dirty(tmp_path) is False

    class _Real:
        stdout = " M src/Api/Program.cs\n"
    monkeypatch.setattr(sp, "run", lambda *a, **k: _Real())
    assert R._git_dirty(tmp_path) is True


def _feat_with_tasks(root, done=0, pending=5):
    d = root / "specs" / "001-a"
    d.mkdir(parents=True, exist_ok=True)
    lines = ["# Tasks"] + [f"- [x] T{i:03d}" for i in range(done)]
    lines += [f"- [ ] T{i:03d}" for i in range(done, done + pending)]
    (d / "tasks.md").write_text("\n".join(lines), encoding="utf-8")
    (root / ".specify").mkdir(exist_ok=True)
    (root / ".specify" / "feature.json").write_text(
        json.dumps({"feature_directory": "specs/001-a"}), encoding="utf-8")
    return d


def test_task_progress_reads_the_active_feature(tmp_path):
    from speckfish.runner import task_progress
    _feat_with_tasks(tmp_path, done=3, pending=7)
    assert task_progress(tmp_path) == (3, 10)


def test_implement_that_ticks_no_task_is_not_ok(tmp_path, monkeypatch):
    """871 tasks were pending after four implements that all reported OK."""
    import subprocess as sp

    from speckfish import runner as R
    _feat_with_tasks(tmp_path, done=0, pending=5)
    art = tmp_path / "art"

    class _Out:
        stdout = " M src/Program.cs\n"          # something changed, so _git_dirty passes

    monkeypatch.setattr(sp, "run", lambda *a, **k: _Out())
    res = R.StepResult(step="implement", ok=True, exit_code=0, duration_s=600.0)
    R.postprocess(res, "implement", art, tmp_path, before=(0, 5))
    assert res.ok is False
    assert "without ticking a single task" in res.error
    assert (res.tasks_done, res.tasks_total) == (0, 5)


def test_implement_that_ticks_tasks_reports_progress(tmp_path, monkeypatch):
    import subprocess as sp

    from speckfish import runner as R
    d = _feat_with_tasks(tmp_path, done=0, pending=5)
    art = tmp_path / "art"

    class _Out:
        stdout = " M src/Program.cs\n"

    monkeypatch.setattr(sp, "run", lambda *a, **k: _Out())
    (d / "tasks.md").write_text("\n".join(["# Tasks"] + [f"- [x] T{i:03d}" for i in range(5)]),
                                encoding="utf-8")
    res = R.StepResult(step="implement", ok=True, exit_code=0, duration_s=600.0)
    R.postprocess(res, "implement", art, tmp_path, before=(0, 5))
    assert res.ok is True
    assert res.verdict == "5/5 tasks done"


def test_implement_prompt_demands_ticking_the_checkbox(tmp_path):
    """Ten tasks were done in the repo and none ticked, so the next run would redo them."""
    from speckfish import prompts as P
    text = P.SKILL_SPECS["implement"]["headless_note"].lower()
    assert "checkbox" in text and "- [x]" in text


def test_old_copilot_prompt_files_are_replaced_by_skills(tmp_path):
    """Copilot's newer runtime asks to migrate `.github/prompts/spfish-*.prompt.md`: they are removed, yours stay."""
    from speckfish.editors import generate
    prompts = tmp_path / ".github" / "prompts"
    prompts.mkdir(parents=True)
    (prompts / "spfish-review.prompt.md").write_text("old", encoding="utf-8")
    (prompts / "mine.prompt.md").write_text("user file", encoding="utf-8")
    out = generate(Config(root=tmp_path), ["copilot"], "speckfish", None, force=True)
    assert not (prompts / "spfish-review.prompt.md").exists() and (prompts / "mine.prompt.md").exists()
    assert (tmp_path / ".github" / "skills" / "spfish-review" / "SKILL.md").exists()
    assert any("spfish-review.prompt.md" in r for r in out["removed"])
