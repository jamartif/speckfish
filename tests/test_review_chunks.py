"""implement --review-chunks: a fresh-context review per chunk, scaled by risk (PLAN.md, phase 5.4)."""
from __future__ import annotations

import os
import subprocess
import time
from pathlib import Path
from types import SimpleNamespace as NS

from speckfish import cli as C
from speckfish import decisions as D
from speckfish import flow, prompts
from speckfish import ledger as L
from speckfish import steps as S
from speckfish import workspace as W
from speckfish.config import Config
from speckfish.runner import StepResult

TASKS = "# Tasks\n- [ ] T001 Add the greeting [US1]\n- [ ] T002 Add the farewell [US1]\n"
FINDING_A = "src/app.py:3 greet() crashes when the name is empty, so the first request fails"
FINDING_A2 = "src/app.py greet() still crashes when the name is empty so the first request fails"
FINDING_B = "src/app.py:9 farewell() prints the secret flag, which is behaviour no requirement asked for"


def _git(root: Path, *args: str) -> None:
    subprocess.run(["git", *args], cwd=root, check=True, capture_output=True)


def _project(tmp_path: Path, tasks: str = TASKS) -> tuple[Config, Path]:
    _git(tmp_path, "init", "-q")
    _git(tmp_path, "config", "user.email", "t@example.com")
    _git(tmp_path, "config", "user.name", "t")
    d = tmp_path / "specs" / "001-a"
    d.mkdir(parents=True)
    for name, body in (("spec.md", "# Spec\nFR-001 greet the user\n"), ("plan.md", "# p"), ("tasks.md", tasks)):
        (d / name).write_text(body, encoding="utf-8")
        os.utime(d / name, (time.time() - 10_000,) * 2)
    (tmp_path / "src").mkdir()
    (tmp_path / "src" / "app.py").write_text("x = 1\n", encoding="utf-8")
    _git(tmp_path, "add", "-A")
    _git(tmp_path, "commit", "-q", "-m", "init")
    cfg = Config(root=tmp_path.resolve())
    cfg.review_chunks = True
    return cfg, d


class Agents:
    """Fake implement / review / fix steps; every prompt they receive is kept."""

    def __init__(self, monkeypatch, feat: Path, code: dict[str, str], reviews: list[list[str]],
                 tick: tuple[str, ...] = ("T001",)):
        self.feat, self.code, self.reviews, self.tick = feat, code, list(reviews), tick
        self.review_prompts: list[str] = []
        self.fix_prompts: list[str] = []
        self.kinds: list[str] = []
        self.budgets: list[float | None] = []
        self.root = feat.parent.parent
        monkeypatch.setattr(S, "do_skill", self.implement)
        monkeypatch.setattr(flow, "run_step", self.run_step)

    def implement(self, cfg, skill, args, rid, h, stream, dry, feature=None, step_name=None,
                  budget=None):
        self.budgets.append(budget)
        for rel, text in self.code.items():
            p = self.root / rel
            p.parent.mkdir(parents=True, exist_ok=True)
            p.write_text(text, encoding="utf-8")
        path = self.feat / "tasks.md"
        body = path.read_text(encoding="utf-8")
        for t in self.tick:
            body = body.replace(f"- [ ] {t} ", f"- [x] {t} ")
        path.write_text(body, encoding="utf-8")
        return StepResult(step=step_name, kind="implement", ok=True, exit_code=0, duration_s=1.0, cost=1.0)

    def run_step(self, cfg, h, label, prompt, cwd, rid, egm, **k):
        kind = k.get("kind")
        self.kinds.append(kind)
        self.budgets.append(k.get("budget"))
        if kind == "review":
            self.review_prompts.append(prompt)
            blockers = self.reviews.pop(0) if self.reviews else []
            return StepResult(step=label, kind="review", ok=True, exit_code=0, duration_s=1.0, cost=0.5,
                              blockers=blockers)
        if kind == "fix":
            self.fix_prompts.append(prompt)
            with (self.root / "src" / "app.py").open("a", encoding="utf-8") as f:
                f.write(f"fixed_line_{len(self.fix_prompts)} = 1\n")
            return StepResult(step=label, kind="fix", ok=True, exit_code=0, duration_s=1.0, cost=0.25)
        return StepResult(step=label, kind=kind or "reconcile", ok=True, exit_code=0, duration_s=1.0)


def _run(cfg, feat, chunk=1):
    return flow.do_implement_chunk(cfg, feat, "rid", NS(name="fake"), chunk=chunk)


# ---------------- by tier ----------------

def test_a_docs_only_chunk_is_not_reviewed(tmp_path, monkeypatch):
    cfg, feat = _project(tmp_path)
    ag = Agents(monkeypatch, feat, {"README.md": "# changed\n"}, [])
    res = _run(cfg, feat)
    assert res.ok and "risk 0" in res.verdict and "review" not in ag.kinds
    assert not (cfg.runs_dir / "rid" / "artifacts" / "chunks-001-a").exists()


def test_tier_1_gets_one_review_of_the_diff_file_and_nothing_else(tmp_path, monkeypatch):
    cfg, feat = _project(tmp_path)
    ag = Agents(monkeypatch, feat, {"src/app.py": "x = 1\ndef greet(name):\n    return 'hi ' + name\n"}, [[]])
    res = _run(cfg, feat)
    assert res.ok and "risk 1" in res.verdict and "converged" in res.verdict
    assert ag.kinds.count("review") == 1 and "fix" not in ag.kinds
    folder = cfg.runs_dir / "rid" / "artifacts" / "chunks-001-a"
    diff = (folder / "chunk-1.diff").read_text(encoding="utf-8")
    assert "+def greet(name):" in diff and "src/app.py" in diff
    prompt = ag.review_prompts[0]
    assert "chunk-1.diff" in prompt and "spec.md" in prompt and "chunk-1.brief.md" in prompt
    assert "def greet" not in prompt, "the diff is a file, never part of the prompt"
    brief = (folder / "chunk-1.brief.md").read_text(encoding="utf-8")
    assert "T001 Add the greeting" in brief and "T002" not in brief          # the tasks of this chunk only
    assert not D.read(feat), "tier 1 asks nobody"
    assert res.cost == 1.5
    assert [r["type"] for r in L.read(cfg.root)] == ["round"]


def test_chunk_review_gets_only_the_budget_still_left(tmp_path, monkeypatch):
    cfg, feat = _project(tmp_path)
    ag = Agents(monkeypatch, feat, {"src/app.py": "x = 1\ndef greet(name):\n    return name\n"}, [[]])
    res = flow.do_implement_chunk(cfg, feat, "rid", NS(name="fake"), chunk=1, budget=3.0)
    assert res.ok
    assert ag.budgets == [3.0, 2.0]


def test_an_exact_budget_does_not_launch_the_chunk_review(tmp_path, monkeypatch):
    cfg, feat = _project(tmp_path)
    ag = Agents(monkeypatch, feat, {"src/app.py": "x = 1\ndef greet(name):\n    return name\n"}, [[]])
    res = flow.do_implement_chunk(cfg, feat, "rid", NS(name="fake"), chunk=1, budget=1.0)
    assert ag.budgets == [1.0]                 # implement only; review never starts
    assert ag.kinds == []
    assert res.ok is False and res.error_kind == "budget" and "chunk review" in res.error


def test_tier_2_reviews_and_parks_the_chunk_for_a_person(tmp_path, monkeypatch):
    cfg, feat = _project(tmp_path)
    ag = Agents(monkeypatch, feat, {"src/auth/login.py": "def login(): ...\n"}, [[]])
    res = _run(cfg, feat)
    assert res.ok and "risk 2" in res.verdict and "parked as Q1" in res.verdict
    assert ag.kinds.count("review") == 1
    (q,) = D.open_entries(feat, D.BLOCKING)
    assert q.tasks == ["T001"] and "src/auth/login.py" in q.text and "[001-a/rid/chunk-1]" in q.scope
    assert "chunk-1.diff" in q.text


def test_the_loop_goes_on_with_the_independent_chunk_after_a_tier_2_chunk(tmp_path, monkeypatch):
    cfg, feat = _project(tmp_path)
    sent: list[str] = []
    ag = Agents(monkeypatch, feat, {}, [[], []])
    base_impl = ag.implement

    def implement(cfg_, skill, args, rid, h, stream, dry, feature=None, step_name=None):
        which = "T001" if "- T001 " in args else "T002"
        sent.append(which)
        ag.code = {"src/auth/login.py": "def login(): ...\n"} if which == "T001" else {"src/util.py": "y = 2\n"}
        ag.tick = (which,)
        return base_impl(cfg_, skill, args, rid, h, stream, dry, feature, step_name)

    monkeypatch.setattr(S, "do_skill", implement)
    out = flow.implement_loop(cfg, feat, "rid", NS(name="fake"), chunk=1)
    assert sent == ["T001", "T002"] and out["stopped"] is None
    assert [t["done"] for t in W.parse_tasks(feat / "tasks.md")] == [True, True]
    assert [e.tasks for e in D.open_entries(feat, D.BLOCKING)] == [["T001"]]


# ---------------- the review loop ----------------

def test_the_fixer_gets_only_findings_not_sent_before_and_round_two_reviews_the_new_diff(tmp_path, monkeypatch):
    cfg, feat = _project(tmp_path)
    ag = Agents(monkeypatch, feat, {"src/app.py": "x = 1\ndef feature_code():\n    return 1\n"},
                [[FINDING_A, FINDING_B], [FINDING_A2, "src/app.py:20 no test covers farewell, so a regression "
                                                     "would pass unnoticed"], []])
    res = _run(cfg, feat)
    assert res.ok and "converged" in res.verdict and "round 3: 0 blocker(s)" in res.verdict
    assert len(ag.fix_prompts) == 2
    assert FINDING_A in ag.fix_prompts[0] and FINDING_B in ag.fix_prompts[0]
    assert FINDING_A not in ag.fix_prompts[1] and FINDING_A2 not in ag.fix_prompts[1]
    assert "no test covers farewell" in ag.fix_prompts[1]
    folder = cfg.runs_dir / "rid" / "artifacts" / "chunks-001-a"
    r2 = (folder / "chunk-1-r2.diff").read_text(encoding="utf-8")
    added = [ln for ln in r2.splitlines() if ln.startswith("+") and not ln.startswith("+++")]
    assert added == ["+fixed_line_1 = 1"], "round 2 reviews only what the fix changed, not the whole chunk again"
    assert "chunk-1-r2.diff" in ag.review_prompts[1]
    assert not D.open_entries(feat, D.BLOCKING)
    outs = {i: o["outcome"] for i, o in L.outcomes(L.read(cfg.root)).items()}
    assert set(outs.values()) == {"fixed"} and len(outs) >= 2


def test_three_rounds_without_convergence_park_the_chunk(tmp_path, monkeypatch):
    cfg, feat = _project(tmp_path)
    ag = Agents(monkeypatch, feat, {"src/app.py": "x = 1\ndef feature_code():\n    return 1\n"},
                [[FINDING_A], [FINDING_A2, FINDING_B], [FINDING_B], [FINDING_B]])
    res = _run(cfg, feat)
    assert res.ok and "parked as Q1" in res.verdict
    assert ag.kinds.count("review") == 3 and ag.kinds.count("fix") == 2, "no fourth review, no third fix"
    (q,) = D.open_entries(feat, D.BLOCKING)
    assert q.tasks == ["T001"] and "did not converge" in q.text and q.scope == "T001 [001-a/rid/chunk-1]"


def test_a_fix_pass_that_changes_nothing_parks_the_chunk(tmp_path, monkeypatch):
    cfg, feat = _project(tmp_path)
    Agents(monkeypatch, feat, {"src/app.py": "x = 2\n"}, [])

    def lazy(cfg_, h, label, prompt, cwd, rid, egm, **k):
        kind = k.get("kind")
        return StepResult(step=label, kind=kind, ok=True, exit_code=0, duration_s=1.0,
                          blockers=[FINDING_A] if kind == "review" else [])

    monkeypatch.setattr(flow, "run_step", lazy)
    res = _run(cfg, feat)
    assert "parked as Q1" in res.verdict and "changed nothing" in D.open_entries(feat, D.BLOCKING)[0].text


def test_a_review_that_fails_to_run_is_noted_and_never_blocks_the_chunk(tmp_path, monkeypatch):
    cfg, feat = _project(tmp_path)
    Agents(monkeypatch, feat, {"src/app.py": "x = 2\n"}, [])
    monkeypatch.setattr(flow, "run_step", lambda cfg_, h, label, prompt, cwd, rid, egm, **k: StepResult(
        step=label, kind="review", ok=False, exit_code=1, duration_s=1.0, error="out of quota"))
    res = _run(cfg, feat)
    assert res.ok and "review failed" in res.verdict
    (e,) = D.open_entries(feat, D.REVIEW_AFTER)
    assert "did not run" in e.text and "out of quota" in e.text


def test_not_a_git_repository_says_so(tmp_path, monkeypatch):
    cfg, feat = _project(tmp_path)
    Agents(monkeypatch, feat, {"src/app.py": "x = 2\n"}, [])
    monkeypatch.setattr("speckfish.risk.capture", lambda root: None)
    res = _run(cfg, feat)
    assert res.ok and "not a git repository" in res.verdict


# ---------------- the reviewer's brief ----------------

def test_the_brief_asks_missing_extra_misunderstood_and_quality_and_never_what_to_skip(tmp_path):
    tasks = [{"id": "T001", "text": "Add the greeting [US1]", "check": "pytest -q"}]
    brief = prompts.chunk_brief(tmp_path / "spec.md", tmp_path / "chunk-1.diff", tasks)
    low = brief.lower()
    for word in ("missing", "extra", "misunderstood", "code quality"):
        assert word in low
    assert "no requirement or task asked for" in low and "every instance is a finding" in low
    assert "check: `pytest -q`" in brief and "T001" in brief
    full = brief + prompts.chunk_review_prompt("codex", False, tmp_path / "d.diff", tmp_path / "spec.md",
                                               tmp_path / "b.md", tmp_path / "art", tmp_path)
    full += prompts.chunk_review_prompt("claude", True, tmp_path / "d.diff", tmp_path / "spec.md",
                                        tmp_path / "b.md", tmp_path / "art", tmp_path)
    for banned in ("do not flag", "don't flag", "do not report", "ignore", "skip", "intentional", "on purpose",
                   "out of scope", "not a problem", "already decided", "because", "justif", "no need to"):
        assert banned not in full.lower(), banned
    assert "/egm:egm-review" in full and "chunk" in full.lower()


def test_the_fix_prompt_carries_the_findings_and_forbids_weakening_tests(tmp_path):
    text = prompts.chunk_fix_prompt([{"id": "T001", "text": "greet"}], [FINDING_A], tmp_path / "chunk-1.diff")
    assert FINDING_A in text and "never delete, skip or weaken a test" in text and "T001" in text


# ---------------- off by default ----------------

def test_off_nothing_changes_at_all(tmp_path, monkeypatch):
    (tmp_path / "a").mkdir()
    (tmp_path / "b").mkdir()
    on_cfg, on_feat = _project(tmp_path / "a")
    off_cfg, off_feat = _project(tmp_path / "b")
    off_cfg.review_chunks = False
    on_cfg.review_chunks = False
    ag_a = Agents(monkeypatch, on_feat, {"src/auth/login.py": "def login(): ...\n"}, [[FINDING_A]])
    reference = flow._implement_chunk(on_cfg, on_feat, "rid", NS(name="fake"), chunk=1, stream=True, dry_run=False,
                                      skip=frozenset())
    ag_b = Agents(monkeypatch, off_feat, {"src/auth/login.py": "def login(): ...\n"}, [[FINDING_A]])
    res = flow.do_implement_chunk(off_cfg, off_feat, "rid", NS(name="fake"), chunk=1)
    assert res.to_dict() == reference.to_dict()
    assert ag_a.kinds == [] and ag_b.kinds == [], "no review, no fix, no reconcile: only the implement step ran"
    for cfg, feat in ((on_cfg, on_feat), (off_cfg, off_feat)):
        assert not (feat / "decision-queue.md").exists()
        assert not L.ledger_path(cfg.root).exists()
        assert not (cfg.runs_dir / "rid" / "artifacts").exists()


def test_the_flag_turns_it_on_and_nothing_else_does(tmp_path, monkeypatch):
    seen = {}

    def loop(cfg, feature, rid, h, **k):
        seen["on"] = cfg.review_chunks
        return {"name": feature.name, "steps": [], "stopped": None, "reason": "", "switched": []}

    _project(tmp_path)
    monkeypatch.setattr(flow, "implement_loop", loop)
    monkeypatch.setattr(C, "get_harness", lambda *a, **k: NS(name="fake"))
    assert C.main(["--root", str(tmp_path), "implement", "--yes"]) == 0 and seen["on"] is False
    assert C.main(["--root", str(tmp_path), "implement", "--yes", "--review-chunks"]) == 0 and seen["on"] is True
    parser = C.build_parser()
    for cmd in ("go", "next"):
        assert parser.parse_args([cmd, "--review-chunks"]).review_chunks is True
        assert parser.parse_args([cmd]).review_chunks is False
    assert "review_chunks" not in Config(root=tmp_path).save().read_text(encoding="utf-8")


def test_egm_is_required_up_front_for_slash_agents(tmp_path, monkeypatch):
    import pytest
    cfg, feat = _project(tmp_path)
    Agents(monkeypatch, feat, {"src/app.py": "x = 2\n"}, [])
    with pytest.raises(SystemExit, match="needs EGM"):
        flow.do_implement_chunk(cfg, feat, "rid", NS(name="claude", slash_commands=True), chunk=1)
    assert [t["done"] for t in W.parse_tasks(feat / "tasks.md")] == [False, False]      # nothing was started
