"""Smoke tests: no network, no agent CLI is executed."""
from __future__ import annotations

from pathlib import Path

import pytest

from speckfish.cli import build_parser
from speckfish.config import Config
from speckfish.harnesses import ClaudeHarness

FIX = Path(__file__).parent / "fixtures" / "consolidated_review_report.md"

# ---------- pipeline composition ----------
def test_pipeline_dry_run_lists_all_steps(tmp_path, monkeypatch):
    from speckfish import steps as S
    # hermetic: CI has no agent CLI installed, so inject the adapter instead of detecting one
    monkeypatch.setattr(S, "get_harness", lambda cfg=None, name=None: ClaudeHarness(cfg))
    egm = tmp_path / "egm"
    (egm / "skills" / "egm-review").mkdir(parents=True)
    (egm / "plugin.json").write_text('{"version": "0.0.0"}', encoding="utf-8")
    cfg = Config(root=tmp_path)
    cfg.egm_root = str(egm)
    cfg.allowed_shell = frozenset({"specify", "plan", "tasks", "analyze"})
    (tmp_path / "specs" / "001-x").mkdir(parents=True)
    (tmp_path / "specs" / "001-x" / "spec.md").write_text("# s", encoding="utf-8")
    (tmp_path / "specs" / "001-x" / "plan.md").write_text("# p", encoding="utf-8")
    out = S.do_pipeline(cfg, "idea", "stack", None, gate=False, with_drift=True,
                        stream=False, dry_run=True)
    assert list(out["steps"]) == ["specify", "plan", "review", "drift"]
    assert out["steps"]["drift"]["error"] == "dry-run"


def test_pipeline_gate_skips_drift_when_stopped(tmp_path, monkeypatch):
    from speckfish import steps as S
    cfg = Config(root=tmp_path)

    class Boom:
        name = "claude"

    def failing(*a, **k):
        from speckfish.runner import StepResult
        return StepResult(step="plan", ok=False, exit_code=2, duration_s=0.0, error="boom")

    monkeypatch.setattr(S, "do_specify", failing)
    monkeypatch.setattr(S, "get_harness", lambda cfg=None, name=None: Boom())
    out = S.do_pipeline(cfg, "idea", "stack", None, gate=True, with_drift=True,
                        stream=False, dry_run=True)
    assert out.get("stopped_at") == "specify"
    assert "drift" not in out["steps"]
    assert "gate stopped at" in out.get("drift_skipped", "")


# ---------- editor entry points ----------
def test_tasks_json_structure():
    from speckfish.editors import STEPS, tasks_json
    data = tasks_json("python -m speckfish")
    assert data["version"] == "2.0.0"
    assert len(data["tasks"]) == len(STEPS)
    labels = [t["label"] for t in data["tasks"]]
    assert "spfish: review" in labels and "spfish: review-interactive" in labels
    assert {i["id"] for i in data["inputs"]} >= {"idea", "stack", "principles"}
    for t in data["tasks"]:
        assert t["command"] == "python" and t["args"][:2] == ["-m", "speckfish"]
        assert t["type"] == "process" and t["problemMatcher"] == []


def test_copilot_prompt_frontmatter():
    from speckfish.editors import STEPS, copilot_prompt
    txt = copilot_prompt("review", STEPS["review"], "speckfish")
    assert txt.startswith("---\n")
    assert "name: 'spfish-review'" in txt          # short prefix, does not blur into /speckit-*
    assert "disable-model-invocation: true" in txt and "agent:" not in txt
    assert "speckfish review" in txt


def test_claude_command_only_takes_arguments_when_useful():
    from speckfish.editors import STEPS, claude_command
    with_args = claude_command("review", STEPS["review"], "speckfish")
    no_args = claude_command("doctor", STEPS["doctor"], "speckfish")
    assert "$ARGUMENTS" in with_args
    assert "$ARGUMENTS" not in no_args
    assert "allowed-tools" in with_args


def test_generate_writes_every_target(tmp_path):
    from speckfish.editors import generate
    codex_home = tmp_path / "codexhome"
    cfg = Config(root=tmp_path)
    out = generate(cfg, ["vscode", "copilot", "claude", "codex"], "speckfish",
                   str(codex_home), force=True)
    assert (tmp_path / ".vscode" / "tasks.json").exists()
    assert (tmp_path / ".github" / "skills" / "spfish-review" / "SKILL.md").exists()
    assert (tmp_path / ".claude" / "commands" / "spfish-review.md").exists()
    assert (codex_home / "prompts" / "spfish-review.md").exists()
    from speckfish.editors import STEPS as EDITOR_STEPS
    assert len(out["written"]) == 1 + 3 * len(EDITOR_STEPS)
    assert out["command"] == "speckfish"

    # --no-force keeps user edits
    (tmp_path / ".vscode" / "tasks.json").write_text("{}", encoding="utf-8")
    out2 = generate(cfg, ["vscode"], "speckfish", None, force=False)
    assert out2["written"] == [] and out2["skipped"]
    assert (tmp_path / ".vscode" / "tasks.json").read_text(encoding="utf-8") == "{}"


def test_custom_prefix_renames_every_command(tmp_path):
    from speckfish.editors import generate, tasks_json
    cfg = Config(root=tmp_path)
    out = generate(cfg, ["vscode", "copilot", "claude", "codex"], "speckfish", None,
                   force=True, prefix="xyz")
    assert out["prefix"] == "xyz"
    assert (tmp_path / ".github" / "skills" / "xyz-review" / "SKILL.md").exists()
    assert (tmp_path / ".claude" / "commands" / "xyz-drift.md").exists()
    assert not list((tmp_path / ".claude" / "commands").glob("spfish-*"))
    assert tasks_json("speckfish", prefix="xyz")["tasks"][0]["label"].startswith("xyz: ")


def test_generate_subset_of_targets(tmp_path):
    from speckfish.editors import generate
    cfg = Config(root=tmp_path)
    out = generate(cfg, ["claude"], "speckfish", None, force=True)
    assert all(".claude/commands" in p.replace("\\", "/") for p in out["written"])
    assert not (tmp_path / ".vscode").exists()


# ---------- remaining Spec Kit skills ----------
def test_every_speckit_skill_has_a_command():
    from speckfish.prompts import SKILL_SPECS
    assert set(SKILL_SPECS) == {"constitution", "tasks", "analyze", "checklist",
                                "clarify", "implement", "converge"}
    parser = build_parser()
    for skill in SKILL_SPECS:
        ns = parser.parse_args([skill])
        assert ns.cmd == skill


def test_skill_prompt_shapes():
    from speckfish import prompts as P
    con = P.skill_prompt("constitution", "quality first", Path("/tmp/a"))
    assert con.startswith("/speckit-constitution quality first")
    assert "nobody can answer questions" in con.lower()

    auto = P.skill_prompt("constitution", "", Path("/tmp/a"))
    assert "propose a short, concrete constitution" in auto   # no principles given

    cl = P.skill_prompt("clarify", "", Path("/tmp/a"))
    assert "questions.md" in cl and "do NOT ask questions" in cl

    cop = P.skill_prompt_for("copilot", "tasks", "", Path("/tmp/a"), Path("/egm"))
    assert "speckit-tasks" in cop and not cop.startswith("/speckit-tasks")   # no slash command


def test_implement_requires_confirmation(tmp_path):
    from speckfish import cli as C
    (tmp_path / ".speckfish").mkdir()
    (tmp_path / ".speckfish" / "config.json").write_text("{}", encoding="utf-8")
    code = C.main(["--root", str(tmp_path), "--json", "implement"])
    assert code == 3                                   # refused, nothing written
    assert not (tmp_path / ".speckfish" / "runs").exists()


# ---------- markdown input files ----------
def test_read_input_inlines_small_files(tmp_path):
    from speckfish.prompts import read_input
    f = tmp_path / "plantilla.md"
    f.write_text("# Principios\n1. tests primero\n", encoding="utf-8")
    text, src = read_input("@plantilla.md", tmp_path)
    assert "tests primero" in text and "source material" in text
    assert src == f
    assert str(f).replace("\\", "/") in text


def test_read_input_accepts_bare_relative_path(tmp_path):
    from speckfish.prompts import read_input
    (tmp_path / "docs").mkdir()
    f = tmp_path / "docs" / "constitucion.md"
    f.write_text("calidad\n", encoding="utf-8")
    text, src = read_input("docs/constitucion.md", tmp_path)
    assert "calidad" in text and src is not None


def test_read_input_leaves_normal_text_alone():
    from speckfish.prompts import read_input
    text, src = read_input("a JSON task CLI", None)
    assert text == "a JSON task CLI" and src is None


def test_read_input_references_big_files(tmp_path):
    from speckfish.prompts import INLINE_LIMIT, read_input
    f = tmp_path / "grande.md"
    f.write_text("x" * (INLINE_LIMIT + 100), encoding="utf-8")
    text, _src = read_input("@grande.md", tmp_path)
    assert "read that file" in text and "x" * 50 not in text


def test_missing_input_file_fails_loudly(tmp_path):
    from speckfish.prompts import read_input
    with pytest.raises(SystemExit):
        read_input("@no-existe.md", tmp_path)


def test_constitution_uses_markdown_template(tmp_path):
    from speckfish.prompts import skill_prompt
    f = tmp_path / "constitution-template.md"
    f.write_text("# Constitution\n- No external dependencies\n", encoding="utf-8")
    p = skill_prompt("constitution", "@constitution-template.md", tmp_path / "art", tmp_path)
    assert "No external dependencies" in p
    assert p.startswith("/speckit-constitution")


# ---------- CLI surface: version, config, runs ----------
def test_version_flag(capsys):
    with pytest.raises(SystemExit) as exc:
        build_parser().parse_args(["--version"])
    assert exc.value.code == 0
    assert "speckfish" in capsys.readouterr().out


def test_config_roundtrip(tmp_path):
    from speckfish import cli as C
    (tmp_path / ".speckfish").mkdir(parents=True)
    assert C.main(["--root", str(tmp_path), "config", "profile=none"]) == 0
    stored = (tmp_path / ".speckfish" / "config.json").read_text(encoding="utf-8")
    assert '"profile": "none"' in stored
    assert C.main(["--root", str(tmp_path), "config", "nope=1"]) == 3      # unknown key
    assert C.main(["--root", str(tmp_path), "config", "no-equals"]) == 3


def test_run_totals_sums_cost_and_flags_mixed_units():
    from speckfish.steps import run_totals
    steps = {"a": {"cost": 0.5, "cost_unit": "usd", "duration_s": 10.0},
             "b": {"cost": 1.25, "cost_unit": "usd", "duration_s": 5.5}}
    out = run_totals(steps)
    assert out["cost"] == 1.75 and out["duration_s"] == 15.5 and "cost_note" not in out

    mixed = run_totals({"a": {"cost": 0.5, "cost_unit": "usd", "duration_s": 1.0},
                        "b": {"cost": 2.0, "cost_unit": "credits", "duration_s": 1.0}})
    assert "mixed units" in mixed["cost_note"]


def test_clean_runs_keeps_newest(tmp_path):
    from speckfish.steps import clean_runs
    cfg = Config(root=tmp_path)
    for name in ("20260101-000001", "20260102-000001", "20260103-000001"):
        (cfg.runs_dir / name).mkdir(parents=True)
        (cfg.runs_dir / name / "state.json").write_text("{}", encoding="utf-8")
    out = clean_runs(cfg, keep=2)
    assert out["removed"] == ["20260101-000001"]
    assert sorted(p.name for p in cfg.runs_dir.iterdir()) == ["20260102-000001", "20260103-000001"]


def test_pipeline_with_tasks_and_analyze(tmp_path, monkeypatch):
    from speckfish import steps as S
    monkeypatch.setattr(S, "get_harness", lambda cfg=None, name=None: ClaudeHarness(cfg))
    egm = tmp_path / "egm"
    (egm / "skills" / "x").mkdir(parents=True)
    (egm / "plugin.json").write_text('{"version": "0"}', encoding="utf-8")
    cfg = Config(root=tmp_path)
    cfg.egm_root = str(egm)
    cfg.allowed_shell = frozenset({"specify", "plan", "tasks", "analyze"})
    (tmp_path / "specs" / "001-x").mkdir(parents=True)
    for f in ("spec.md", "plan.md"):
        (tmp_path / "specs" / "001-x" / f).write_text("# x", encoding="utf-8")
    out = S.do_pipeline(cfg, "idea", "stack", None, gate=False, with_drift=False,
                        with_tasks=True, with_analyze=True, stream=False, dry_run=True)
    assert list(out["steps"]) == ["specify", "plan", "tasks", "analyze", "review"]


def test_generate_removes_commands_from_the_old_prefix(tmp_path):
    from speckfish.editors import generate
    cfg = Config(root=tmp_path)
    prompts = tmp_path / ".github" / "prompts"
    cmds = tmp_path / ".claude" / "commands"
    prompts.mkdir(parents=True)
    cmds.mkdir(parents=True)
    (prompts / "speckfish-review.prompt.md").write_text("old", encoding="utf-8")
    (cmds / "speckfish-review.md").write_text("old", encoding="utf-8")
    (cmds / "mine.md").write_text("user file", encoding="utf-8")   # not ours: never touched

    out = generate(cfg, ["copilot", "claude"], "speckfish", None, force=True)
    assert len(out["removed"]) == 2
    assert not (prompts / "speckfish-review.prompt.md").exists()
    assert (cmds / "mine.md").exists()
    assert (cmds / "spfish-review.md").exists()


