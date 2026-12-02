"""Smoke tests: no network, no agent CLI is executed."""
from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace

from speckfish.config import Config
from speckfish.harnesses import CodexHarness

FIX = Path(__file__).parent / "fixtures" / "consolidated_review_report.md"


def _cfg(tmp_path: Path) -> Config:
    cfg = Config(root=tmp_path)
    cfg.egm_root = str(tmp_path / "egm")
    return cfg

# ---------- reading the report in the terminal ----------
def _fake_review_run(tmp_path, body=None, run_id="20260101-120000"):
    art = tmp_path / ".speckfish" / "runs" / run_id / "artifacts" / "review"
    art.mkdir(parents=True)
    (art / "consolidated_review_report.md").write_text(body or "# Report\n" + "line\n" * 60,
                                                      encoding="utf-8")
    return tmp_path


def test_report_prints_the_consolidated_report(tmp_path, capsys):
    from speckfish import cli as C
    _fake_review_run(tmp_path)
    assert C.main(["--root", str(tmp_path), "report", "--lines", "5"]) == 0
    out = capsys.readouterr().out
    assert out.startswith("# Report")
    assert "use `speckfish report --full`" in out        # tells you how to see the rest


def test_report_full_prints_everything(tmp_path, capsys):
    from speckfish import cli as C
    _fake_review_run(tmp_path)
    assert C.main(["--root", str(tmp_path), "report", "--full"]) == 0
    out = capsys.readouterr().out
    assert out.count("line") == 60 and "more line(s)" not in out


def test_report_without_runs_fails_clearly(tmp_path, capsys):
    from speckfish import cli as C
    assert C.main(["--root", str(tmp_path), "report"]) == 2
    assert "no report found" in capsys.readouterr().err


# ---------- failures must be readable too ----------
QUOTA_JSON = (
    '{"duration_api_ms":792,"session_id":"x","permission_denials":[],"is_error":true,'
    '"num_turns":1,"api_error_status":429,"api_error_origin":"first_party",'
    '"api_error":"usage_limit_reached","result":"You\'ve hit your weekly limit \u00b7 resets 8pm '
    '(Europe/Madrid)","type":"result","subagent_stats":{"spawned":0}}'
)


def test_quota_failure_is_reported_as_a_sentence():
    from speckfish.runner import error_kind, human_error
    assert error_kind(QUOTA_JSON, "") == "quota"
    msg = human_error(QUOTA_JSON, "", 1)
    assert "ran out of quota" in msg and "weekly limit" in msg
    assert "{" not in msg and "subagent_stats" not in msg


def test_quota_failure_exits_as_environment():
    from speckfish.cli import summarize
    res = {"step": "review", "ok": False, "exit_code": 1, "duration_s": 6.0,
           "error": "the agent ran out of quota (HTTP 429): weekly limit",
           "error_kind": "quota"}
    out = summarize(res, "C:/repo")
    assert "ERROR" in out and "--harness copilot" in out     # tells you what to do
    assert "{" not in out


def test_auth_failure_is_classified():
    from speckfish.runner import error_kind, human_error
    raw = '{"is_error":true,"api_error_status":401,"api_error":"authentication_error"}'
    assert error_kind(raw, "") == "auth"
    assert "credentials" in human_error(raw, "", 1)


def test_plain_text_failure_keeps_a_short_tail():
    from speckfish.runner import human_error
    err = "l1\nl2\nl3\ncache miss is old\nboom: cannot start\nsecond line"
    msg = human_error("", err, 7)
    assert msg.startswith("exit 7:") and "boom: cannot start" in msg
    assert "cache miss" not in msg            # only the last useful lines


def test_error_without_output_says_so():
    from speckfish.runner import human_error
    assert human_error("", "", 1) == "exit 1 with no output"


# ---------- live progress while the agent works ----------
def _stream_events():
    """Real shape of claude --output-format stream-json events."""
    return [
        '{"type":"system","subtype":"init","tools":["Agent","Read"]}',
        '{"type":"assistant","message":{"content":[{"type":"tool_use","name":"Read",'
        '"input":{"file_path":"specs/002/spec.md"}}]}}',
        '{"type":"assistant","message":{"content":[{"type":"tool_use","name":"Agent",'
        '"input":{"subagent_type":"egm:egm-zoom-out"}}]}}',
        '{"type":"assistant","message":{"content":[{"type":"tool_use","name":"Agent",'
        '"input":{"subagent_type":"egm:egm-comprehension"}}]}}',
        '{"type":"result","subtype":"success","total_cost_usd":0.5,"num_turns":4,'
        '"structured_output":{"verdict":"ok","meets_standard":true,"blockers":[],"majors":0,'
        '"nits":0,"reports":[]},"usage":{"input_tokens":10,"output_tokens":5}}',
    ]


def test_progress_shows_subagents_and_elapsed_time():
    import io

    from speckfish.progress import Progress
    buf = io.StringIO()
    p = Progress("review", enabled=True, stream=buf, plain_every=0)
    for line in _stream_events():
        p.feed(line)
    status = p.status()
    assert status.startswith("[review] ")
    assert "subagents 2" in status
    assert "egm:egm-comprehension" in status          # tells you where it is
    assert "tools 3" in status
    p.stop()


def test_progress_never_breaks_a_run_on_garbage():
    import io

    from speckfish.progress import Progress
    buf = io.StringIO()
    p = Progress("plan", enabled=True, stream=buf, plain_every=0)
    for junk in ("", "not json", "{broken", "[]", '{"type":"weird"}', None):
        p.feed(junk)
    assert p.status().startswith("[plan]")
    p.stop()


def test_progress_prints_a_line_without_a_tty():
    import io

    from speckfish.progress import Progress
    buf = io.StringIO()
    p = Progress("review", enabled=True, stream=buf, plain_every=0)
    p.feed(_stream_events()[3])
    p._draw()
    assert "[review] 00:0" in buf.getvalue()


def test_progress_can_be_switched_off_globally():
    import io

    from speckfish import progress as P
    buf = io.StringIO()
    old, P.ENABLED = P.ENABLED, False
    try:
        p = P.Progress("review", enabled=True, stream=buf, plain_every=0)
        assert p.enabled is False
        p.feed(_stream_events()[3])
        p.start()
        p.stop()
        assert buf.getvalue() == ""
    finally:
        P.ENABLED = old


def test_claude_parses_stream_json_events():
    from speckfish.harnesses import ClaudeHarness
    out = "\n".join(_stream_events()) + "\n"
    parsed = ClaudeHarness.parse_output(None, out, "", 0)
    assert parsed["cost_usd"] == 0.5
    assert parsed["structured"]["verdict"] == "ok"
    assert parsed["model"] is None or isinstance(parsed["model"], str)


def test_real_claude_stream_quota_fixture(tmp_path):
    """A captured stream-json run that hit the weekly limit (fixture, not invented)."""
    from speckfish.runner import error_kind, human_error
    raw = (Path(__file__).parent / "fixtures" / "claude_quota_stream.jsonl").read_text(encoding="utf-8")
    assert error_kind(raw, "") == "quota"
    msg = human_error(raw, "", 1)
    assert "ran out of quota" in msg and "429" in msg
    assert "reopens at" in msg                      # tells you when to retry
    assert "rate_limit_event" not in msg and '"type"' not in msg


def test_progress_notices_a_rate_limit():
    import io

    from speckfish.progress import Progress
    buf = io.StringIO()
    p = Progress("review", enabled=True, stream=buf, plain_every=0)
    raw = (Path(__file__).parent / "fixtures" / "claude_quota_stream.jsonl").read_text(encoding="utf-8")
    for line in raw.splitlines():
        p.feed(line)
    assert p.status().startswith("[review]")
    p.stop()


# ---------- codex adapter: what a real run taught us ----------
def test_codex_bypasses_sandbox_or_it_cannot_write(tmp_path):
    cfg = _cfg(tmp_path)
    argv = CodexHarness(cfg).build("implement", "p", tmp_path, tmp_path, None,
                                   None, 60, None).argv
    assert "--dangerously-bypass-approvals-and-sandbox" in argv


def test_designated_spec_is_verified_not_assumed(tmp_path):
    """A step that says ok but writes no spec.md is a failure (codex read-only sandbox did this)."""
    from speckfish.runner import StepResult, postprocess
    res = StepResult(step="specify", ok=True, exit_code=0, duration_s=70.0)
    postprocess(res, "specify", tmp_path / "art", tmp_path)
    assert res.ok is False
    assert "wrote no spec.md" in res.error


def test_specification_that_exists_passes_the_check(tmp_path):
    from speckfish.runner import StepResult, postprocess
    (tmp_path / "specs" / "001-x").mkdir(parents=True)
    (tmp_path / "specs" / "001-x" / "spec.md").write_text("# s", encoding="utf-8")
    res = StepResult(step="specify", ok=True, exit_code=0, duration_s=10.0)
    postprocess(res, "specify", tmp_path / "art", tmp_path)
    assert res.ok is True and res.error == ""


def test_node_entry_finds_a_bin_js_package(tmp_path, monkeypatch):
    """codex ships bin/codex.js, not index.js: the shim prefix must still resolve."""
    from speckfish import config as C
    binjs = tmp_path / "node_modules" / "@openai" / "codex" / "bin" / "codex.js"
    binjs.parent.mkdir(parents=True)
    binjs.write_text("// entry", encoding="utf-8")
    shim = tmp_path / "codex"
    shim.write_text("", encoding="utf-8")
    monkeypatch.setattr(C.shutil, "which", lambda n: str(shim) if n == "codex" else None)
    assert C.node_entry("codex") == str(binjs)


def test_doctor_never_raises_when_the_binary_is_broken(tmp_path, monkeypatch):
    from speckfish import harnesses as H
    cfg = _cfg(tmp_path)

    def boom(*_a, **_k):
        raise OSError(193, "not a valid Win32 application")

    monkeypatch.setattr(H, "run_cmd", boom)
    monkeypatch.setattr(H.CodexHarness, "binary", lambda self: "C:/fake/codex")
    info = H.CodexHarness(cfg).doctor()
    assert info["installed"] is True
    assert info["version_exit"] == 1          # reported, not raised


# ---------- split inventory on harnesses without --json-schema ----------
def test_inventory_json_is_recovered_from_prose_log(tmp_path):
    """codex/copilot answer in prose; the log also carries a schema that must not win."""
    from speckfish.steps import json_object_with
    log = ('noise\n'
           '{"type":"object","properties":{"features":{"type":"array"}}}\n'
           '{"features":[{"title":"short name"}]}\n'
           'the plan:\n{"features":[{"title":"A","description":"da","why":"wa"},'
           '{"title":"B","description":"db","why":"wb"}],"notes":"two"}')
    found = json_object_with(log, "features")
    assert [f["title"] for f in found["features"]] == ["A", "B"]
    assert found["notes"] == "two"


def test_inventory_payload_reads_the_struct_log(tmp_path):
    from speckfish.config import Config
    from speckfish.runner import StepResult
    from speckfish.steps import inventory_payload
    log = tmp_path / "split.log"
    log.write_text('{"features":[{"title":"X","description":"d"}]}', encoding="utf-8")
    res = StepResult(step="specify-split", ok=True, exit_code=0, duration_s=1.0,
                     log=str(log), structured=None)
    payload = inventory_payload(res, Config(root=tmp_path))
    assert payload["features"][0]["title"] == "X"


# ---------- one step over every feature ----------
def test_feature_batch_stops_at_the_first_failure(tmp_path, monkeypatch):
    from speckfish import steps as S
    from speckfish.runner import StepResult
    for n in ("001-a", "002-b", "003-c"):
        d = tmp_path / "specs" / n
        d.mkdir(parents=True)
        (d / "spec.md").write_text("# s", encoding="utf-8")
    cfg = Config(root=tmp_path)
    seen = []

    def fake_plan(cfg_, stack, run_id=None, harness=None, stream=True, dry_run=False, feature=None,
                  step_name=None):
        seen.append(feature)
        ok = feature != "002-b"                      # the middle one breaks
        return StepResult(step="plan", ok=ok, exit_code=0 if ok else 2, duration_s=1.0,
                          error="" if ok else "boom", cost=0.5, cost_unit="usd")

    monkeypatch.setattr(S, "do_plan", fake_plan)
    feats = S.features_with_spec(cfg)
    batch = S.do_feature_batch(cfg, "plan", feats, harness=SimpleNamespace(name="fake"))
    assert seen == ["001-a", "002-b"]                # 003 never ran
    assert batch["stopped_at"] == "002-b"
    assert batch["done"] is False
    assert batch["total_cost"] == 1.0


def test_batch_summary_says_where_it_stopped():
    from speckfish.cli import batch_summary
    text = batch_summary({"action": "tasks", "run_id": "r1", "order": ["001-a", "002-b"],
                          "steps": {"001-a": {"ok": True, "duration_s": 61.0},
                                    "002-b": {"ok": False, "duration_s": 12.0, "error": "boom"}},
                          "stopped_at": "002-b", "total_cost": 0.0})
    assert "OK     001-a" in text and "FAILED 002-b" in text
    assert "stopped at 002-b" in text and "boom" in text


def test_all_features_reaches_every_feature(tmp_path, monkeypatch):
    from speckfish import cli as C
    from speckfish import steps as S
    from speckfish.runner import StepResult
    for n in ("001-a", "002-b"):
        d = tmp_path / "specs" / n
        d.mkdir(parents=True)
        (d / "spec.md").write_text("# s", encoding="utf-8")
    calls = []
    monkeypatch.setattr(S, "do_plan", lambda cfg, stack, rid=None, h=None, stream=True,
                        dry_run=False, feature=None, step_name=None: (calls.append(feature),
                                                      StepResult(step="plan", ok=True,
                                                                 exit_code=0, duration_s=1.0))[1])
    monkeypatch.setattr(C, "get_harness", lambda *a, **k: SimpleNamespace(name="fake"))
    monkeypatch.setattr(S, "get_harness", lambda cfg: SimpleNamespace(name="fake"))
    assert C.main(["--root", str(tmp_path), "plan", "x", "--all-features"]) == 0
    assert calls == ["001-a", "002-b"]


def test_progress_still_shows_when_the_agent_echoes_prose():
    """codex prints prose to the same terminal: the clock and stage must still appear."""
    import io

    from speckfish.progress import Progress

    class TTY(io.StringIO):
        def isatty(self):
            return True

    buf = TTY()
    p = Progress("constitution", enabled=True, stream=buf, plain_only=True, plain_every=0)
    p.start()
    p.feed(_stream_events()[2])
    p._draw()
    p.stop()
    out = buf.getvalue()
    assert "[constitution]" in out
    assert "subagents 1" in out       # the stage, not just a clock
    assert "\r" not in out            # standalone lines, never a carriage-return redraw


def test_split_generates_one_spec_per_recovered_feature(tmp_path, monkeypatch):
    """A harness without --json-schema must still produce N specs (regression: it aborted)."""
    from speckfish import steps as S
    from speckfish.runner import StepResult
    cfg = Config(root=tmp_path)
    cfg.egm_root = str(tmp_path)
    log = tmp_path / "split.log"
    log.write_text('{"features":[{"title":"A","description":"da"},'
                   '{"title":"B","description":"db"}],"notes":"n"}', encoding="utf-8")
    specs_made = []

    def fake_run_step(cfg_, h, step, prompt, cwd, rid, egm, **kw):
        if step == "specify-split":
            return StepResult(step=step, ok=True, exit_code=0, duration_s=1.0,
                              log=str(log), structured=None)
        specs_made.append(step)
        d = tmp_path / "specs" / f"00{len(specs_made)}-x"
        d.mkdir(parents=True, exist_ok=True)
        (d / "spec.md").write_text("# s", encoding="utf-8")
        return StepResult(step=step, ok=True, exit_code=0, duration_s=1.0,
                          structured={"feature_dir": str(d)})

    monkeypatch.setattr(S, "run_step", fake_run_step)
    out = S.do_specify_split(cfg, "brief", None, harness=SimpleNamespace(name="codex"))
    assert out["features"] == ["A", "B"]
    assert specs_made == ["specify-1", "specify-2"]        # both features were specified
    assert "error" not in out


# ---------- the console says the outcome, not the transcript ----------
def test_json_lines_are_never_echoed_to_the_console():
    """codex prints the inventory JSON on stdout; that belongs in the log, not the terminal."""
    from speckfish.runner import is_noise_line
    assert is_noise_line('{"features":[{"title":"A","description":"' + "x" * 300 + '"}]}')
    assert is_noise_line("y" * 2000)
    assert not is_noise_line("Reading the specification now")
    assert not is_noise_line("{")


def test_split_summary_states_what_was_created_and_where(tmp_path):
    from speckfish.cli import split_summary
    specs = []
    for n in ("001-a", "002-b", "003-c"):
        p = tmp_path / "specs" / n / "spec.md"
        p.parent.mkdir(parents=True)
        p.write_text("# s", encoding="utf-8")
        specs.append({"path": str(p)})
    out = {"run_id": "20261114-125940", "features": ["a", "b", "c"], "specs": specs,
           "steps": {"split": {"duration_s": 80.0}, "specify-1": {"duration_s": 250.0}}}
    text = split_summary(out, str(tmp_path))
    assert text.startswith("3 spec(s) generated")
    assert "specs/001-a/spec.md" in text
    assert str(tmp_path) not in text                  # relative paths only
    assert "{" not in text and "description" not in text
    assert "2m05s" in text or "5m30s" in text


def test_split_summary_for_inventory_only_points_at_features_json():
    from speckfish.cli import split_summary
    text = split_summary({"run_id": "r", "features": ["a", "b"], "inventory_only": True,
                          "steps": {"split": {"duration_s": 75.0}}}, "C:/repo")
    assert "2 feature(s) proposed" in text
    assert "specs/features.json" in text
    assert "nothing generated yet" in text


def test_split_summary_warns_when_a_feature_wrote_nothing():
    from speckfish.cli import split_summary
    text = split_summary({"run_id": "r", "features": ["a", "b", "c"],
                          "specs": [{"path": "specs/001-a/spec.md"}], "steps": {}}, "C:/repo")
    assert "WARNING: 2 feature(s) produced no spec.md" in text


