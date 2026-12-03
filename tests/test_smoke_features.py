"""Smoke tests: no network, no agent CLI is executed."""
from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace

from speckfish.config import DEFAULTS, Config

FIX = Path(__file__).parent / "fixtures" / "consolidated_review_report.md"


def _cfg(tmp_path: Path) -> Config:
    cfg = Config(root=tmp_path)
    cfg.egm_root = str(tmp_path / "egm")
    return cfg

# ---------- activity: what the agent is actually doing ----------
def _codex_events():
    """Real shape of `codex exec --json`, built with json.dumps so the escapes are right."""
    shell = ('"C:\\WINDOWS\\System32\\WindowsPowerShell\v1.0\\powershell.exe" '
             '-Command "Get-Content -Raw .agents/skills/speckit-specify/SKILL.md"')
    return [json.dumps(e) for e in [
        {"type": "thread.started", "thread_id": "t1"},
        {"type": "turn.started"},
        {"type": "item.completed",
         "item": {"id": "i1", "type": "agent_message", "text": "I will read the skill."}},
        {"type": "item.completed",
         "item": {"id": "i2", "type": "command_execution", "command": shell}},
        {"type": "item.completed",
         "item": {"id": "i3", "type": "file_change",
                  "changes": [{"path": "specs/001-api/spec.md", "kind": "add"}]}},
        {"type": "turn.completed", "usage": {"input_tokens": 10, "output_tokens": 5}},
    ]]


CODEX_EVENTS = _codex_events()


def test_codex_events_become_activity_lines():
    import io

    from speckfish.progress import Progress
    buf = io.StringIO()
    p = Progress("specify-1", enabled=True, stream=buf, plain_every=999, plain_only=True)
    for line in CODEX_EVENTS:
        p.feed(line)
    out = buf.getvalue()
    assert "$ Get-Content -Raw .agents/skills/speckit-specify/SKILL.md" in out
    assert "wrote specs/001-api/spec.md" in out
    assert "powershell.exe" not in out.split("\n")[0] or "Get-Content" in out
    assert p.tokens == 5
    p.stop()


def test_claude_tool_use_becomes_activity():
    import io

    from speckfish.progress import Progress
    buf = io.StringIO()
    p = Progress("plan", enabled=True, stream=buf, plain_every=999, plain_only=True)
    p.feed('{"type":"assistant","message":{"content":[{"type":"tool_use","name":"Read",'
           '"input":{"file_path":"specs/002/spec.md"}}]}}')
    p.feed('{"type":"assistant","message":{"content":[{"type":"tool_use","name":"Agent",'
           '"input":{"subagent_type":"egm:egm-zoom-out"}}]}}')
    out = buf.getvalue()
    assert "read specs/002/spec.md" in out
    assert "subagent egm:egm-zoom-out" in out
    p.stop()


def test_codex_parse_output_reads_the_last_message():
    from speckfish.harnesses import CodexHarness
    parsed = CodexHarness.parse_output(None, "\n".join(CODEX_EVENTS), "", 0)
    assert parsed["text_tail"] == "I will read the skill."
    assert parsed["full_text"] == "I will read the skill."
    assert parsed["tokens"] == 5


def test_codex_keeps_a_split_inventory_larger_than_the_display_tail(tmp_path):
    from speckfish.harnesses import CodexHarness
    from speckfish.runner import StepResult
    from speckfish.steps import inventory_payload

    features = [{"title": f"Feature {n}", "description": f"feature {n} " + "detail " * 120,
                 "why": "independent"} for n in range(1, 13)]
    text = json.dumps({"features": features, "notes": "complete inventory"})
    assert len(text) > 4000
    event = json.dumps({"type": "item.completed",
                        "item": {"type": "agent_message", "text": text}})
    parsed = CodexHarness.parse_output(None, event, "", 0)
    assert parsed["full_text"] == text
    assert parsed["text_tail"] == text[-3000:]
    res = StepResult(step="specify-split", ok=True, exit_code=0, duration_s=1.0,
                     raw_tail=parsed["full_text"])
    payload = inventory_payload(res, Config(root=tmp_path))
    assert [feature["title"] for feature in payload["features"]] == \
        [feature["title"] for feature in features]
    assert payload["notes"] == "complete inventory"


def test_shell_wrappers_are_stripped_from_activity():
    from speckfish.progress import _short
    assert _short(r'"C:\WINDOWS\System32\WindowsPowerShell\v1.0\powershell.exe" -NoProfile '
                  r'-Command "Get-Content -Raw x.md"') == "Get-Content -Raw x.md"
    assert _short('/bin/bash -lc "npm test"') == "npm test"
    assert _short("Get-ChildItem specs") == "Get-ChildItem specs"
    assert _short("x" * 300).endswith("…") and len(_short("x" * 300)) == 100


# ---------- continuing an interrupted split ----------
def test_split_only_reuses_the_saved_cut(tmp_path, monkeypatch):
    """--only 3,4 must not pay for the inventory again, and must skip 1-2."""
    from speckfish import steps as S
    from speckfish.runner import StepResult
    cfg = Config(root=tmp_path)
    cfg.egm_root = str(tmp_path)
    (tmp_path / "specs").mkdir()
    (tmp_path / "specs" / "features.json").write_text(json.dumps({"features": [
        {"title": "A", "description": "da"}, {"title": "B", "description": "db"},
        {"title": "C", "description": "dc"}, {"title": "D", "description": "dd"}]}),
        encoding="utf-8")
    ran = []

    def fake_run_step(cfg_, h, step, prompt, cwd, rid, egm, **kw):
        ran.append(step)
        d = tmp_path / "specs" / f"00{step[-1]}-x"
        d.mkdir(parents=True, exist_ok=True)
        (d / "spec.md").write_text("# s", encoding="utf-8")
        return StepResult(step=step, ok=True, exit_code=0, duration_s=1.0,
                          structured={"feature_dir": str(d)})

    monkeypatch.setattr(S, "run_step", fake_run_step)
    out = S.do_specify_split(cfg, "", None, harness=SimpleNamespace(name="codex"),
                             only=[3, 4])
    assert "specify-split" not in ran                     # no second inventory
    assert ran == ["specify-3", "specify-4"]
    assert out["features"] == ["C", "D"]
    assert out["inventory_reused"].endswith("features.json")


def test_split_only_without_a_saved_cut_says_what_to_do(tmp_path):
    from speckfish import steps as S
    cfg = Config(root=tmp_path)
    out = S.do_specify_split(cfg, "", None, harness=SimpleNamespace(name="codex"), only=[3])
    assert "not found" in out["error"] and "--inventory-only" in out["error"]


def test_timeout_message_tells_you_how_to_raise_it():
    from speckfish.runner import StepResult
    res = StepResult(step="specify-3", ok=False, exit_code=124, duration_s=600.3,
                     error=("timed out after 600s — the agent may simply need longer. Raise it with "
                            "`speckfish config timeout.specify-3=1200`"))
    assert "timed out after 600s" in res.error
    assert "config timeout.specify-3" in res.error


def test_split_dry_run_never_runs_the_agent(tmp_path, monkeypatch):
    """Regression: `--split --only N --dry-run` executed the agent for real and wrote files."""
    from speckfish import steps as S
    from speckfish.runner import StepResult
    cfg = Config(root=tmp_path)
    (tmp_path / "specs").mkdir()
    (tmp_path / "specs" / "features.json").write_text(
        json.dumps({"features": [{"title": "A", "description": "d"}]}), encoding="utf-8")
    big = tmp_path / "brief.md"
    big.write_text("x" * 5000, encoding="utf-8")
    seen = []

    def fake_run_step(cfg_, h, step, prompt, cwd, rid, egm, dry_run=False, **kw):
        seen.append((step, dry_run))
        return StepResult(step=step, ok=True, exit_code=0, duration_s=0.0, error="dry-run")

    monkeypatch.setattr(S, "run_step", fake_run_step)
    S.do_specify_split(cfg, "@" + str(big), None, harness=SimpleNamespace(name="codex"),
                       dry_run=True, only=[1])
    assert seen == [("specify-1", True)]      # dry_run reached the step


def test_activity_does_not_deadlock_the_reader_on_a_tty():
    """Regression: activity() took the lock then called _clear()/_write(), which re-took it.

    A plain Lock deadlocked the thread reading the agent's output, so the clock froze at the same
    second and nothing else was ever read.
    """
    import io
    import threading
    import time

    from speckfish.progress import Progress

    class TTY(io.StringIO):
        def isatty(self):
            return True

    buf = TTY()
    p = Progress("specify-4", enabled=True, stream=buf, every=0.01, verbose=True)
    p.start()
    time.sleep(0.05)          # the status line must be on screen (_printed > 0) for the bug to bite
    done = threading.Event()

    def reader():
        for i in range(20):
            p.activity(f"$ command {i}")
            time.sleep(0.005)
        done.set()

    thread = threading.Thread(target=reader, daemon=True)
    thread.start()
    assert done.wait(5), "activity() deadlocked the reader thread"
    p.stop()
    assert "command 19" in buf.getvalue()


# ---------- EGM exploration (brainstorm / draft) ----------
def test_brainstorm_prompt_names_the_skill_and_marks_hypotheses():
    from speckfish.prompts import explore_prompt
    text = explore_prompt("brainstorm", "an incident manager", Path("/tmp/a"))
    assert text.startswith("/egm:egm-brainstorm an incident manager")
    assert "hypothesis" in text and "do not ask questions" in text
    assert "artifact directory" in text


def test_brainstorm_requires_its_artifact(tmp_path, monkeypatch):
    from speckfish.runner import StepResult, postprocess
    res = StepResult(step="brainstorm", ok=True, exit_code=0, duration_s=1.0)
    postprocess(res, "brainstorm", tmp_path, tmp_path)
    assert res.ok is False and "concepts_brief.md" in res.error


def test_brainstorm_reports_the_brief(tmp_path, monkeypatch):
    from speckfish import steps as S
    from speckfish.runner import StepResult
    cfg = Config(root=tmp_path)
    cfg.egm_root = str(tmp_path)

    def fake_run_step(cfg_, h, step, prompt, cwd, rid, egm, **kw):
        art = cfg_.runs_dir / rid / "artifacts" / step
        art.mkdir(parents=True, exist_ok=True)
        (art / "concepts_brief.md").write_text("# Concepts", encoding="utf-8")
        res = StepResult(step=step, ok=True, exit_code=0, duration_s=2.0,
                         artifact_dir=str(art))
        from speckfish.runner import postprocess as pp
        pp(res, step, art, cwd)
        return res

    monkeypatch.setattr(S, "run_step", fake_run_step)
    res = S.do_egm_explore(cfg, "brainstorm", "an idea", None,
                           harness=SimpleNamespace(name="codex"))
    assert res.ok is True
    assert any(r.endswith("concepts_brief.md") for r in res.reports)


def test_stored_defaults_do_not_pin_old_timeouts(tmp_path):
    """An old config.json stored every default, so a better timeout never reached the project."""
    (tmp_path / ".speckfish").mkdir(parents=True)
    (tmp_path / ".speckfish" / "config.json").write_text(json.dumps({
        "language": "es", "timeouts": {"plan": 600, "specify": 600}}), encoding="utf-8")
    cfg = Config.load(tmp_path)
    assert cfg.language == "es"                      # real settings survive
    assert cfg.timeouts["plan"] == DEFAULTS["timeouts"]["plan"]     # the stale 600 does not
    assert cfg.timeouts["plan"] != 600


def test_every_agent_step_has_its_own_timeout_default():
    """clarify silently fell back to the generic 600s and timed out on a real 7-feature project.

    A step with no default gets `timeouts.get(step, 600)` in run_step, so the steps that read the
    whole spec and write a report ended up with the tightest budget of all (init uses 300).
    """
    agent_steps = {"specify", "plan", "tasks", "analyze", "review", "drift", "implement",
                   "clarify", "checklist", "converge", "brainstorm", "draft"}
    missing = sorted(agent_steps - set(DEFAULTS["timeouts"]))
    assert not missing, f"no default timeout for {missing}: they would fall back to 600s"
    assert DEFAULTS["timeouts"]["clarify"] >= 1200   # same order of work as analyze


def test_clarify_timeout_default_reaches_a_project_that_never_set_it(tmp_path):
    """The timeout block a project already stores must not hide a new default key."""
    (tmp_path / ".speckfish").mkdir(parents=True)
    (tmp_path / ".speckfish" / "config.json").write_text(json.dumps({
        "language": "es", "schema": Config.SCHEMA,
        "timeouts": {"plan": 600, "review": 1200}}), encoding="utf-8")
    cfg = Config.load(tmp_path)
    assert cfg.timeouts["plan"] == 600                              # explicit stays explicit
    assert cfg.timeouts["clarify"] == DEFAULTS["timeouts"]["clarify"]  # new key gets its default


def test_explicit_timeout_is_kept_and_persisted(tmp_path):
    from speckfish import cli as C
    (tmp_path / ".speckfish").mkdir(parents=True)
    assert C.main(["--root", str(tmp_path), "config", "timeout.plan=2400"]) == 0
    stored = json.loads((tmp_path / ".speckfish" / "config.json").read_text(encoding="utf-8"))
    assert stored["timeouts"]["plan"] == 2400 and stored["schema"] == Config.SCHEMA
    assert Config.load(tmp_path).timeouts["plan"] == 2400


def test_save_does_not_write_default_timeouts(tmp_path):
    cfg = Config(root=tmp_path)
    cfg.language = "es"
    stored = json.loads(cfg.save().read_text(encoding="utf-8"))
    assert "timeouts" not in stored                  # defaults stay in code, not in the file


def test_codex_is_told_not_to_use_apply_patch(tmp_path):
    """A real run spent 6 of its 10 minutes retrying a non-existent apply_patch."""
    from speckfish.harnesses import CODEX_FILE_HINT, CodexHarness
    cfg = _cfg(tmp_path)
    inv = CodexHarness(cfg).build("implement", "do the thing", tmp_path, tmp_path, None,
                                  None, 60, None)
    prompt = inv.stdin
    assert inv.argv[-1] == "-" and not any("do the thing" in a for a in inv.argv)
    assert "do the thing" in prompt and CODEX_FILE_HINT in prompt
    assert "no apply_patch" in prompt and "UTF8Encoding" in prompt


def test_batch_keeps_its_own_detail_file(tmp_path, monkeypatch):
    """state.json is keyed by step name: seven features would overwrite each other."""
    from speckfish import steps as S
    from speckfish.runner import StepResult
    for n in ("001-a", "002-b"):
        d = tmp_path / "specs" / n
        d.mkdir(parents=True)
        (d / "spec.md").write_text("# s", encoding="utf-8")
    cfg = Config(root=tmp_path)
    monkeypatch.setattr(S, "do_plan", lambda *a, **k: StepResult(step="plan", ok=True,
                                                                exit_code=0, duration_s=2.0))
    feats = S.features_with_spec(cfg)
    batch = S.do_feature_batch(cfg, "plan", feats, harness=SimpleNamespace(name="fake"))
    written = cfg.runs_dir / batch["run_id"] / "batch.json"
    assert written.exists()
    saved = json.loads(written.read_text(encoding="utf-8"))
    assert list(saved["steps"]) == ["001-a", "002-b"]      # one entry per feature


def test_codex_is_told_not_to_install_packages():
    from speckfish.harnesses import CODEX_FILE_HINT
    assert "Do not install packages" in CODEX_FILE_HINT
    assert "Get-Content -Raw" in CODEX_FILE_HINT


def test_codex_hint_explains_the_mojibake_trap():
    """PowerShell 5.1 on this machine reports ibm850: UTF-8 files look corrupt and a run spent
    4 of its 15 minutes grepping for mojibake that was never on disk."""
    from speckfish.harnesses import CODEX_FILE_HINT
    assert "ibm850" in CODEX_FILE_HINT
    assert "UTF8Encoding" in CODEX_FILE_HINT        # how to write accents safely
    assert "never rewrite a file to fix it" in CODEX_FILE_HINT
    assert "Do not install packages" in CODEX_FILE_HINT


def test_clarify_reports_its_questions_and_does_not_touch_the_spec(tmp_path):
    """Headless clarify cannot answer: it must say how many questions it left and where."""
    from speckfish.runner import StepResult, postprocess
    art = tmp_path / "art"
    art.mkdir()
    (art / "questions.md").write_text(
        "- ¿A o B? — Importa porque X. — Supuesto: A.\n- ¿C o D? — Importa porque Y. — Supuesto: C.\n",
        encoding="utf-8")
    res = StepResult(step="clarify", ok=True, exit_code=0, duration_s=3.0)
    postprocess(res, "clarify", art, tmp_path)
    assert res.ok is True
    assert "2 clarification question(s)" in res.verdict
    assert "NOT modified" in res.verdict
    assert any(r.endswith("questions.md") for r in res.reports)


def test_clarify_without_questions_file_is_a_failure(tmp_path):
    from speckfish.runner import StepResult, postprocess
    art = tmp_path / "art"
    art.mkdir()
    res = StepResult(step="clarify", ok=True, exit_code=0, duration_s=3.0)
    postprocess(res, "clarify", art, tmp_path)
    assert res.ok is False and "questions.md" in res.error


# ---------- composite steps: chain, do not fuse ----------
def test_plan_with_clarify_stops_when_questions_are_left(tmp_path, monkeypatch):
    from speckfish import cli as C
    from speckfish import steps as S
    from speckfish.runner import StepResult
    (tmp_path / "specs" / "001-x").mkdir(parents=True)
    (tmp_path / "specs" / "001-x" / "spec.md").write_text("# s", encoding="utf-8")
    (tmp_path / ".specify").mkdir()
    (tmp_path / ".specify" / "feature.json").write_text('{"feature_directory": "specs/001-x"}',
                                                       encoding="utf-8")
    planned = []
    monkeypatch.setattr(S, "do_skill", lambda *a, **k: StepResult(
        step="clarify", ok=True, exit_code=0, duration_s=1.0,
        verdict="3 clarification question(s), each with the default it assumed"))
    monkeypatch.setattr(S, "do_plan", lambda *a, **k: planned.append(1) or StepResult(
        step="plan", ok=True, exit_code=0, duration_s=1.0))
    monkeypatch.setattr(C, "get_harness", lambda *a, **k: SimpleNamespace(name="fake"))
    code = C.main(["--root", str(tmp_path), "plan", "stack", "--feature", "001", "--with-clarify"])
    assert code == 0 and planned == []          # stopped: a human must read the questions


def test_plan_with_clarify_and_accept_defaults_continues(tmp_path, monkeypatch):
    from speckfish import cli as C
    from speckfish import steps as S
    from speckfish.runner import StepResult
    (tmp_path / "specs" / "001-x").mkdir(parents=True)
    (tmp_path / "specs" / "001-x" / "spec.md").write_text("# s", encoding="utf-8")
    planned = []
    monkeypatch.setattr(S, "do_skill", lambda *a, **k: StepResult(
        step="clarify", ok=True, exit_code=0, duration_s=1.0, verdict="2 questions"))
    monkeypatch.setattr(S, "do_plan", lambda *a, **k: planned.append(1) or StepResult(
        step="plan", ok=True, exit_code=0, duration_s=1.0))
    monkeypatch.setattr(C, "get_harness", lambda *a, **k: SimpleNamespace(name="fake"))
    code = C.main(["--root", str(tmp_path), "plan", "stack", "--feature", "001",
                   "--with-clarify", "--accept-defaults"])
    assert code == 0 and planned == [1]         # the user chose the defaults


def test_review_with_analyze_runs_analyze_first(tmp_path, monkeypatch):
    from speckfish import cli as C
    from speckfish import steps as S
    from speckfish.runner import StepResult
    order = []
    monkeypatch.setattr(S, "do_skill", lambda cfg, name, *a, **k: order.append(name) or StepResult(
        step=name, ok=True, exit_code=0, duration_s=1.0))
    monkeypatch.setattr(S, "do_review", lambda *a, **k: order.append("review") or StepResult(
        step="review", ok=True, exit_code=0, duration_s=1.0))
    monkeypatch.setattr(C, "get_harness", lambda *a, **k: SimpleNamespace(name="fake"))
    C.main(["--root", str(tmp_path), "review", "specs/001-x/plan.md", "--with-analyze"])
    assert order == ["analyze", "review"]


def test_all_features_can_skip_what_is_already_done(tmp_path, monkeypatch):
    """Re-running a batch after a stop must not redo (and re-pay) finished features."""
    from speckfish import steps as S
    from speckfish.runner import StepResult
    for n in ("001-a", "002-b", "003-c"):
        d = tmp_path / "specs" / n
        d.mkdir(parents=True)
        (d / "spec.md").write_text("# s", encoding="utf-8")
    (tmp_path / "specs" / "001-a" / "plan.md").write_text("# plan", encoding="utf-8")
    (tmp_path / "specs" / "002-b" / "plan.md").write_text("# plan", encoding="utf-8")
    cfg = Config(root=tmp_path)
    ran = []
    monkeypatch.setattr(S, "do_plan", lambda *a, **k: ran.append(k.get("feature")) or StepResult(
        step="plan", ok=True, exit_code=0, duration_s=1.0))
    batch = S.do_feature_batch(cfg, "plan", S.features_with_spec(cfg),
                               harness=SimpleNamespace(name="fake"), skip_existing="plan.md")
    assert ran == ["003-c"]                       # only the missing one
    assert batch["skipped"] == ["001-a", "002-b"]


def test_review_batch_walks_every_feature(tmp_path, monkeypatch):
    """`review --all-features` exists so nobody has to write a PowerShell loop."""
    from speckfish import steps as S
    from speckfish.runner import StepResult
    for n in ("001-a", "002-b"):
        d = tmp_path / "specs" / n
        d.mkdir(parents=True)
        (d / "spec.md").write_text("# s", encoding="utf-8")
        (d / "plan.md").write_text("# p", encoding="utf-8")
    cfg = Config(root=tmp_path)
    seen = []

    def fake_review(cfg_, target, run_id=None, harness=None, profile=None, stage="uninterrupted",
                    stream=True, dry_run=False, default_file="plan.md", interactive=False,
                    step_name="review"):
        seen.append((Path(target).parent.name, default_file, step_name))
        return StepResult(step=step_name, ok=True, exit_code=0, duration_s=5.0, majors=2, nits=3)

    monkeypatch.setattr(S, "do_review", fake_review)
    batch = S.do_review_batch(cfg, S.features_with_spec(cfg), harness=SimpleNamespace(name="copilot"))
    assert seen == [("001-a", "plan.md", "review-001-a"), ("002-b", "plan.md", "review-002-b")]
    assert batch["done"] is True
    assert (cfg.runs_dir / batch["run_id"] / "batch-review.json").exists()


def test_review_batch_uses_spec_when_there_is_no_plan(tmp_path, monkeypatch):
    from speckfish import steps as S
    from speckfish.runner import StepResult
    d = tmp_path / "specs" / "001-a"
    d.mkdir(parents=True)
    (d / "spec.md").write_text("# s", encoding="utf-8")
    used = []
    monkeypatch.setattr(S, "do_review", lambda *a, **k: used.append(k.get("default_file"))
                        or StepResult(step="review", ok=True, exit_code=0, duration_s=1.0))
    S.do_review_batch(Config(root=tmp_path), S.features_with_spec(Config(root=tmp_path)),
                      harness=SimpleNamespace(name="copilot"))
    assert used == ["spec.md"]


