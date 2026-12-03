"""Pipeline steps: init, specify, plan, review, drift, doctor."""
from __future__ import annotations

import json
import re
from datetime import datetime
from pathlib import Path

from . import decisions, prompts, toolchain
from .config import STATE_DIR, Config, find_git, norm, run_cmd, which
from .harnesses import (
    REGISTRY,
    CopilotPolicyError,
    Harness,
    copilot_allowed,
    get_harness,
)
from .runner import StepResult, new_run_id, run_dir_for, run_interactive, run_step
from .store import read_json_cached, write_json_atomic

# ---------------- infrastructura ----------------

SPECIFY_VIA_UV = ["uv", "tool", "run", "--from", "specify-cli", "specify"]

# Spec Kit prints an ASCII-art banner; these characters never appear in real output we want.
BANNER_CHARS = set("█▓▒░▄▀■□▪▫╔╗╚╝║═╠╣╦╩╬╭╮╯╰─│┌┐└┘├┤┬┴┼")


def banner_free_tail(text: str, keep: int = 2) -> list[str]:
    """Drop the block-character banner from a CLI output, keeping the last useful lines."""
    lines = []
    for raw in (text or "").splitlines():
        line = raw.strip()
        if not line:
            continue
        if sum(ch in BANNER_CHARS for ch in line) > 3:
            continue
        lines.append(line)
    return lines[-keep:]


def parse_specify_version(text: str) -> str:
    """Pull a readable version out of `specify version` output."""
    blob = text or ""
    m = re.search(r"CLI\s*Version\s*([\w.\-]+)", blob, re.I)
    version = m.group(1) if m else ""
    if not version:
        m = re.search(r"specify-cli\s+v?([\w.\-]+)", blob, re.I)
        version = m.group(1) if m else ""
    if not version:
        m = re.search(r"\bv?(\d+\.\d+\.\d+)\b", blob)
        version = m.group(1) if m else ""
    py = re.search(r"Python\s*([\w.\-]+)", blob, re.I)
    parts = [f"specify-cli {version}" if version else "specify-cli (unknown version)"]
    if py:
        parts.append(f"Python {py.group(1)}")
    return " · ".join(parts)


def specify_argv(cfg: Config) -> list[str]:
    """Return the `specify` invocation that works on this machine."""
    if cfg.specify == "uv":
        return list(SPECIFY_VIA_UV)
    if cfg.specify == "binary":
        return ["specify"]
    exe = which("specify")
    if exe:
        code, out, _err = run_cmd([exe, "version"], timeout=120)
        if code == 0 and ("Specify" in out or "Version" in out):
            return [exe]
    if which("uv"):
        return list(SPECIFY_VIA_UV)
    raise SystemExit("cannot find `specify` or `uv` to run Spec Kit")


def run_specify(cfg: Config, args: list[str], cwd: Path, timeout: int = 600) -> tuple[int, str, str]:
    base = specify_argv(cfg)
    return run_cmd(base + args, cwd=cwd, timeout=timeout)


def latest_feature(root: Path) -> Path | None:
    specs = root / "specs"
    if not specs.is_dir():
        return None
    cands = [p for p in specs.iterdir() if p.is_dir() and (p / "spec.md").exists()]
    return max(cands, key=lambda p: p.stat().st_mtime) if cands else None


def ensure_run(cfg: Config, run_id: str | None) -> str:
    rid = run_id or new_run_id(cfg)
    run_dir_for(cfg, rid)
    return rid


# ---------------- init / doctor ----------------

SUPPORTED_INTEGRATIONS = ["claude", "copilot", "codex"]


def resolve_integrations(spec: str | None) -> list[str]:
    """Turn the --integration value into the list of Spec Kit integrations to install.

    "all" installs every supported integration; "auto" (default) picks every agent CLI
    that is actually installed, falling back to the detected harness.
    Comma-separated values are honoured: "claude,copilot".
    """
    raw = (spec or "auto").strip().lower()
    if raw in ("all", "*"):
        return list(SUPPORTED_INTEGRATIONS)
    if raw != "auto":
        items = [x.strip() for x in raw.split(",") if x.strip()]
        unknown = [x for x in items if x not in SUPPORTED_INTEGRATIONS]
        if unknown:
            raise SystemExit(f"unknown integration(s): {', '.join(unknown)} "
                             f"(supported: {', '.join(SUPPORTED_INTEGRATIONS)} or 'all')")
        return items
    installed = [name for name in SUPPORTED_INTEGRATIONS if which(name)]
    return installed or ["claude"]


def harness_for_integration(cfg: Config, integration: str) -> Harness:
    try:
        return get_harness(cfg, integration)
    except SystemExit:
        # the adapter exists even when its CLI is not installed: used only for its metadata
        from .harnesses import REGISTRY
        return REGISTRY[integration](cfg)


def do_init(cfg: Config, integration: str | None, force_git: bool = True,
            skip_egm: bool = False, editors: bool = True,
            editor_prefix: str = "spfish", egm_ref: str | None = None) -> dict:
    root = cfg.root
    out: dict = {"root": norm(root), "actions": []}
    if not (root / ".git").exists() and force_git:
        code, o, e = run_cmd([find_git(), "init"], cwd=root, timeout=120)
        out["actions"].append({"git_init": code == 0, "detail": (o or e)[-300:]})
    integrations = resolve_integrations(integration)
    for name in integrations:
        h = harness_for_integration(cfg, name)
        sk_integration, extra = h.spec_kit_integration()
        args = ["init", "--here", "--force", "--non-interactive",
                "--integration", sk_integration, *extra]
        if not which(name):
            # Spec Kit aborts when the agent CLI is missing; the skills are still useful
            args.append("--ignore-agent-tools")
        code, o, e = run_specify(cfg, args, root, timeout=300)
        out["actions"].append({"integration": name, "specify_init": code == 0,
                               "argv": specify_argv(cfg) + args,
                               "detail": banner_free_tail(o or e, keep=2)})
    if not skip_egm and (egm_ref or not cfg.egm_path()):
        out["actions"].append(install_egm(cfg, ref=egm_ref))
    # the run logs are full agent transcripts (command output, file contents): they must not reach git
    ignore = [f"{STATE_DIR}/"]
    if any(a.get("egm") in ("cloned", "updated", "already_present") and a.get("path", "").endswith("vendor/egm")
           for a in out["actions"]):
        ignore.append("vendor/egm/")
    added = ensure_gitignore(root, ignore)
    if added:
        out["actions"].append({"gitignore": added})
    egm = cfg.egm_path()
    out["egm_root"] = norm(egm) if egm else None
    out["integrations"] = integrations
    out["installed"] = [a["integration"] for a in out["actions"]
                        if a.get("specify_init") and a.get("integration")]
    out["harness"] = integrations[0] if integrations else None
    if editors:
        from .editors import generate
        out["editors"] = generate(cfg, prefix=editor_prefix)
    out["config"] = norm(cfg.save())
    out["note"] = ("Spec Kit keeps only the last integration in .specify/integration.json; "
                   "the skills of the others stay on disk. Re-run `speckfish init` to repair.")
    write_json_atomic(cfg.state_dir / "init.json", out)
    return out


# EGM is loaded as an agent plugin with the agent's full permissions, so it is pinned: the tag is the
# human-readable name, the commit is what is verified (a tag can be moved). Bump both on purpose with
# `speckfish init --egm-ref <tag|sha>` after reading what changed upstream.
EGM_REPO = "google/elephant-goldfish-model"
EGM_REF = "v0.1.1"
EGM_COMMIT = "dea7761de06ce5b51c177ebb9bba0469f24af5a4"


def egm_commit(path: Path) -> str:
    """The commit a checkout is on ('' when it is not a git checkout)."""
    code, out, _ = run_cmd([find_git(), "-C", str(path), "rev-parse", "HEAD"], timeout=30)
    return out.strip() if code == 0 else ""


def _checkout_ref(dest: Path, ref: str) -> tuple[bool, str]:
    """Fetch exactly `ref` (tag, branch or commit) at depth 1 and check it out."""
    git = find_git()
    code, o, e = run_cmd([git, "-C", str(dest), "fetch", "--depth", "1", "origin", ref], timeout=300)
    if code != 0:
        return False, (e or o)[-300:]
    code, o, e = run_cmd([git, "-C", str(dest), "checkout", "--quiet", "FETCH_HEAD"], timeout=120)
    return code == 0, (e or o)[-300:]


def install_egm(cfg: Config, repo: str = EGM_REPO, ref: str | None = None) -> dict:
    """Put EGM in vendor/egm at a pinned version (leaves the user global config untouched).

    Without `ref` an existing checkout is left alone and a fresh one gets EGM_REF, whose commit must be
    EGM_COMMIT. An explicit `ref` is the user choosing another version: it is checked out and reported,
    not compared with the default pin.
    """
    dest = cfg.root / "vendor" / "egm"
    present = (dest / "plugin.json").exists()
    if present and ref is None:
        return {"egm": "already_present", "path": norm(dest), "commit": egm_commit(dest)}
    git = find_git()
    if not present:
        dest.mkdir(parents=True, exist_ok=True)
        code, o, e = run_cmd([git, "-C", str(dest), "init", "--quiet"], timeout=60)
        if code == 0:
            code, o, e = run_cmd([git, "-C", str(dest), "remote", "add", "origin",
                                  f"https://github.com/{repo}"], timeout=60)
        if code != 0:
            return {"egm": "failed", "path": norm(dest), "detail": (e or o)[-400:]}
    wanted = ref or EGM_REF
    ok, detail = _checkout_ref(dest, wanted)
    commit = egm_commit(dest) if ok else ""
    if ok and ref is None and commit != EGM_COMMIT:
        # the tag points somewhere else than when it was pinned: do not trust it silently
        return {"egm": "failed", "path": norm(dest), "commit": commit,
                "detail": f"{wanted} is at {commit[:12]}, expected {EGM_COMMIT[:12]}: refusing to use it. "
                          f"Check upstream, then `speckfish init --egm-ref {wanted}` to accept it."}
    ok = ok and (dest / "plugin.json").exists()
    if ok:
        # the pin was verified (or the person chose this ref on purpose): that is the consent
        from . import trust
        trust.record(dest, commit)
    return {"egm": ("updated" if present else "cloned") if ok else "failed", "path": norm(dest),
            "ref": wanted, "commit": commit, "detail": detail}


GITIGNORE_BLOCK = "# speckfish: run logs hold the agents' full transcripts; EGM is a pinned checkout"


def ensure_gitignore(root: Path, entries: list[str]) -> list[str]:
    """Add `entries` to the project's .gitignore if they are not there yet; returns what was added."""
    path = root / ".gitignore"
    try:
        text = path.read_text(encoding="utf-8") if path.exists() else ""
    except OSError:
        return []
    have = {ln.strip().rstrip("/") for ln in text.splitlines()}
    missing = [e for e in entries if e.rstrip("/") not in have and e.strip("/") not in have]
    if not missing:
        return []
    block = ("" if not text or text.endswith("\n") else "\n") + \
        ("\n" if text else "") + GITIGNORE_BLOCK + "\n" + "\n".join(missing) + "\n"
    try:
        path.write_text(text + block, encoding="utf-8")
    except OSError:
        return []
    return missing


def is_git_ignored(root: Path, rel: str) -> bool | None:
    """Does git ignore this path? None when it cannot tell (no repo, no git)."""
    if not (root / ".git").exists():
        return None
    # a path *inside* the folder: a `dir/` pattern only matches a directory that already exists
    probe = rel.rstrip("/") + "/.probe"
    code, _o, _e = run_cmd([find_git(), "-C", str(root), "check-ignore", "-q", probe], timeout=30)
    return {0: True, 1: False}.get(code)


def do_doctor(cfg: Config) -> dict:
    info: dict = {"root": norm(cfg.root), "tools": {}, "harness": None,
                  "egm": None, "specify": None, "project": {}}
    for tool in ("git", "uv", "node"):
        info["tools"][tool] = {"installed": bool(which(tool))}
    # harness
    try:
        h = get_harness(cfg)
        info["harness"] = h.doctor()
    except SystemExit as e:
        info["harness"] = {"error": str(e)}
    # specify
    try:
        argv = specify_argv(cfg)
    except SystemExit as e:
        info["specify"] = {"error": str(e)}
        argv = None
    if argv:
        code, o, e = run_cmd([*argv, "version"], timeout=180)
        out = o or e
        info["specify"] = {"argv": argv, "ok": code == 0,
                           "version": parse_specify_version(out),
                           "detail": banner_free_tail(out)}
    # egm
    egm = cfg.egm_path()
    info["egm"] = {"path": norm(egm) if egm else None, "present": bool(egm)}
    if egm:
        info["egm"]["version"] = json.loads(
            (egm / "plugin.json").read_text(encoding="utf-8")).get("version")
        info["egm"]["skills"] = sorted(p.name for p in (egm / "skills").iterdir() if p.is_dir())
        info["egm"]["commit"] = egm_commit(egm)
        info["egm"]["pinned"] = info["egm"]["commit"] == EGM_COMMIT
        from . import trust
        info["egm"]["trusted"], info["egm"]["trust_note"] = trust.status(cfg, egm)
        copilot = which("copilot")
        # `binary` is absent when no agent is installed: None == None must not look like "this is copilot"
        if copilot and info["harness"] and info["harness"].get("binary") == copilot:
            code, o, e = run_cmd([copilot, "--plugin-dir", norm(egm),
                                  "plugin", "list"], timeout=120,
                                 env={"COPILOT_OFFLINE": "true"})
            info["egm"]["copilot_registration"] = (o or e).strip()[-400:]
    # proyecto
    info["project"] = {
        "has_git": (cfg.root / ".git").exists(),
        "has_specify": (cfg.root / ".specify").exists(),
        "has_claude_skills": (cfg.root / ".claude" / "skills").is_dir(),
        "state_ignored": is_git_ignored(cfg.root, STATE_DIR),
        "skills": {name: cls(cfg).has_skill(cfg.root, "speckit-specify")
                   for name, cls in REGISTRY.items() if cls.skill_dirs},
        "build_tools_missing": toolchain.missing(cfg.root, cfg.require_tools, None, cfg.skip_tools),
        "feature": norm(latest) if (latest := latest_feature(cfg.root)) else None,
    }
    return info



# ---------------- feature selection ----------------

def list_features(cfg: Config) -> list[dict]:
    """Every feature directory under specs/, with the artifacts it already has."""
    specs_dir = cfg.root / "specs"
    active = active_feature(cfg)
    rows = []
    if not specs_dir.is_dir():
        return rows
    for d in sorted(p for p in specs_dir.iterdir() if p.is_dir()):
        rows.append({
            "name": d.name,
            "path": norm(d),
            "spec": (d / "spec.md").exists(),
            "plan": (d / "plan.md").exists(),
            "tasks": (d / "tasks.md").exists(),
            "active": bool(active and active.name == d.name),
        })
    return rows


def active_feature(cfg: Config) -> Path | None:
    """The feature Spec Kit considers current (`.specify/feature.json`)."""
    from .workspace import feature_json_dir
    return feature_json_dir(cfg.root)


def current_feature(cfg: Config) -> Path | None:
    """The feature every step defaults to: the one Spec Kit points at, else the newest spec.

    review/drift used to take the newest by mtime while plan/tasks followed `.specify/feature.json`,
    so a review could land on a different feature than the one just planned.
    """
    active = active_feature(cfg)
    if active and (active / "spec.md").exists():
        return active
    return latest_feature(cfg.root)


def set_active_feature(cfg: Config, feature: Path) -> Path:
    """Point Spec Kit at this feature (writes `.specify/feature.json`)."""
    feature = feature.resolve()
    fdir = cfg.root / ".specify"
    fdir.mkdir(parents=True, exist_ok=True)
    try:
        rel = feature.relative_to(cfg.root.resolve()).as_posix()
    except ValueError:
        rel = str(feature)
    write_json_atomic(fdir / "feature.json", {"feature_directory": rel})
    return feature


def find_feature(cfg: Config, wanted: str) -> Path:
    """Resolve `--feature` by path, directory name, or number (002 / 002-open-remember-repos)."""
    raw = (wanted or "").strip().strip('"').strip("'")
    if not raw:
        raise SystemExit("empty --feature value")
    root = cfg.root.resolve()
    for cand in (Path(raw), cfg.root / raw):
        if cand.is_dir():
            try:
                target = cand.resolve()
                target.relative_to(root)
            except (OSError, ValueError) as exc:
                raise SystemExit(f"feature path is outside the project: {raw}") from exc
            return target
    specs_dir = cfg.root / "specs"
    if not specs_dir.is_dir():
        raise SystemExit("no specs/ directory here: run `speckfish specify` first")
    names = sorted(p.name for p in specs_dir.iterdir() if p.is_dir())
    for rule in (lambda n: n == raw,                              # exact name
                 lambda n: n.split("-")[0] == raw.zfill(3),       # its number: 2 -> 002-...
                 lambda n: n.startswith(raw)):                    # a prefix
        hits = [n for n in names if rule(n)]
        if len(hits) > 1:
            raise SystemExit(f"--feature {raw!r} matches {len(hits)} features ({', '.join(hits)}): "
                             f"use the full name or the number")
        if hits:
            target = (specs_dir / hits[0]).resolve()
            try:
                target.relative_to(root)
            except ValueError as exc:
                raise SystemExit(f"feature path is outside the project: {raw}") from exc
            return target
    raise SystemExit(f"feature not found: {raw}. Available: {', '.join(names) or 'none'}")


# ---------------- agent steps ----------------

def _slash(h: Harness) -> bool:
    """Does this agent CLI resolve `/speckit-*` and `/egm:*` commands inside a prompt?"""
    return bool(getattr(h, "slash_commands", False))


def with_language(prompt: str, cfg: Config) -> str:
    """Append the output-language instruction once, so every artifact uses the same language."""
    line = prompts.language_line(getattr(cfg, "language", "") or "")
    if line and line not in prompt:
        return prompt + "\n\n" + line
    return prompt


def _budget_left(budget: float | None, *costs: float | None) -> float | None:
    """What remains for later calls in the same chain after the calls already made."""
    if budget is None:
        return None
    return max(0.0, float(budget) - sum(float(c or 0) for c in costs))


def _budget_exhausted(budget: float | None) -> bool:
    return budget is not None and budget <= 0


def _budget_stop(step: str, kind: str, before: str) -> StepResult:
    return StepResult(step=step, kind=kind, ok=False, exit_code=2, duration_s=0.0,
                      error=f"budget reached before {before}", error_kind="budget")


BATCHABLE = ("plan", "tasks", "analyze")


def features_with_spec(cfg: Config) -> list[Path]:
    """Every feature that already has a spec.md, in name order (the order the user created them)."""
    specs_dir = cfg.root / "specs"
    if not specs_dir.is_dir():
        return []
    return [d for d in sorted(specs_dir.iterdir()) if d.is_dir() and (d / "spec.md").exists()]


def _fallback_for(cfg: Config, name: str | None) -> Harness | None:
    """A second agent CLI to finish the night with when the first one runs out of quota."""
    if not name:
        return None
    try:
        return get_harness(cfg, name)
    except SystemExit:
        return None


def _needs_fallback(res: StepResult) -> bool:
    return (not res.ok) and res.error_kind in ("quota", "auth")


def review_already_done(cfg: Config, feature: str, action: str = "review") -> bool:
    """True when an earlier run finished this step for that feature.

    Credits are the scarce resource: re-running a batch after a quota stop must not pay twice for the
    reviews that already succeeded, so look across every run, not just the current one.
    """
    batch_name = "batch-review.json" if action == "review" else "batch-drift.json"
    for batch in sorted(cfg.runs_dir.glob(f"*/{batch_name}")):
        try:
            data = json.loads(batch.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        entry = (data.get("steps") or {}).get(feature) or {}
        # a --dry-run batch records ok=True without spending a credit: never count it as done
        if entry.get("ok") and (entry.get("error") or "") != "dry-run":
            return True
    marker = "consolidated_review_report.md" if action == "review" else "drift_report.md"
    return bool(list(cfg.runs_dir.glob(f"*/artifacts/{action}-{feature}/{marker}")))


def run_batch(cfg: Config, action: str, features: list[Path], h: Harness, rid: str,
              run_one, fallback: str | None = None, skip=None,
              detail_file: str = "batch.json", prepare=None) -> dict:
    """Run one kind of step over many features, in order, stopping at the first failure.

    `run_one(harness, feature)` does the work for one feature and returns its StepResult; `skip(f)`
    says it is already done; `prepare(f)` runs just before (Spec Kit works on one active feature).
    On a quota/auth stop the same feature is retried once with the `fallback` harness.
    Spec Kit itself handles a single feature per invocation, so N features mean N agent runs.
    """
    alt = _fallback_for(cfg, fallback)
    if alt is not None and alt.name == "copilot" and not copilot_allowed(action):
        raise CopilotPolicyError(action)
    skipped = [f.name for f in features if skip and skip(f)]
    todo = [f for f in features if f.name not in skipped]
    out: dict = {"run_id": rid, "action": action, "harness": h.name, "steps": {},
                 "order": [f.name for f in todo], "skipped": skipped, "switched": [],
                 "stopped_at": None, "total_cost": 0.0}
    for f in todo:
        if prepare:
            prepare(f)
        res = run_one(h, f)
        if _needs_fallback(res) and alt is not None:
            out["switched"].append(f"{f.name} -> {alt.name}")
            res = run_one(alt, f)
        out["steps"][f.name] = res.to_dict()
        if res.cost:
            out["total_cost"] += float(res.cost)
        if not res.ok:
            out["stopped_at"] = f.name
            break
    out["done"] = out["stopped_at"] is None
    # state.json is keyed by label now, but a per-run batch file keeps the per-feature view in one place
    out["detail_file"] = detail_file
    write_json_atomic(cfg.runs_dir / rid / detail_file, out)
    return out


def _review_target(f: Path) -> Path:
    return f / "plan.md" if (f / "plan.md").exists() else f / "spec.md"


def do_review_batch(cfg: Config, features: list[Path], harness: Harness | None = None,
                    run_id: str | None = None, stream: bool = True, dry_run: bool = False,
                    profile: str | None = None, stage: str = "uninterrupted",
                    skip_existing: bool = False, fallback: str | None = None,
                    budget: float | None = None) -> dict:
    """EGM review per feature: plan.md when it exists, spec.md otherwise."""
    h = harness or get_harness(cfg)
    rid = ensure_run(cfg, run_id)
    features = [f for f in features if _review_target(f).exists()]
    left = [budget]

    def run_one(harness_: Harness, f: Path) -> StepResult:
        if _budget_exhausted(left[0]):
            return _budget_stop(f"review-{f.name}", "review", "the next feature review")
        target = _review_target(f)
        res = do_review(cfg, str(target), rid, harness_, profile=profile, stage=stage,
                        stream=stream, dry_run=dry_run, default_file=target.name,
                        step_name=f"review-{f.name}",
                        **(dict(budget=left[0]) if left[0] is not None else {}))
        left[0] = _budget_left(left[0], res.cost)
        return res

    return run_batch(cfg, "review", features, h, rid, run_one, fallback=fallback,
                     skip=(lambda f: review_already_done(cfg, f.name)) if skip_existing else None,
                     detail_file="batch-review.json")


def do_drift_batch(cfg: Config, features: list[Path], harness: Harness | None = None,
                   run_id: str | None = None, stream: bool = True,
                   dry_run: bool = False, skip_existing: bool = False,
                   fallback: str | None = None, budget: float | None = None) -> dict:
    """EGM drift per feature, over the feature directory itself."""
    h = harness or get_harness(cfg)
    rid = ensure_run(cfg, run_id)
    left = [budget]

    def run_one(harness_: Harness, f: Path) -> StepResult:
        if _budget_exhausted(left[0]):
            return _budget_stop(f"drift-{f.name}", "drift", "the next feature drift")
        res = do_drift(cfg, str(f), rid, harness_, stream=stream, dry_run=dry_run,
                       step_name=f"drift-{f.name}",
                       **(dict(budget=left[0]) if left[0] is not None else {}))
        left[0] = _budget_left(left[0], res.cost)
        return res

    return run_batch(cfg, "drift", features, h, rid, run_one, fallback=fallback,
                     skip=(lambda f: review_already_done(cfg, f.name, action="drift"))
                     if skip_existing else None, detail_file="batch-drift.json")


def do_feature_batch(cfg: Config, action: str, features: list[Path], harness: Harness | None = None,
                     run_id: str | None = None, stack: str = "", args: str = "",
                     stream: bool = True, dry_run: bool = False,
                     skip_existing: str | None = None, fallback: str | None = None,
                     budget: float | None = None) -> dict:
    """Run a Spec Kit step (plan, tasks, analyze, ...) over every feature, in order."""
    h = harness or get_harness(cfg)
    rid = ensure_run(cfg, run_id)
    left = [budget]

    def run_one(harness_: Harness, f: Path) -> StepResult:
        label = f"{action}-{f.name}"
        if _budget_exhausted(left[0]):
            return _budget_stop(label, action, f"the next {action} step")
        step_budget = dict(budget=left[0]) if left[0] is not None else {}
        if action == "plan":
            res = do_plan(cfg, stack, rid, harness_, stream, dry_run, feature=f.name,
                          step_name=label, **step_budget)
        else:
            res = do_skill(cfg, action, args, rid, harness_, stream, dry_run, feature=f.name,
                           step_name=label, **step_budget)
        left[0] = _budget_left(left[0], res.cost)
        return res

    return run_batch(cfg, action, features, h, rid, run_one, fallback=fallback,
                     skip=(lambda f: (f / skip_existing).exists()) if skip_existing else None,
                     prepare=lambda f: set_active_feature(cfg, f))


def specify_prompt_for(cfg: Config, h: Harness, idea: str) -> str:
    """The specify prompt for any harness: `@file` expanded and the output language applied."""
    if _slash(h):
        return with_language(prompts.specify_prompt(idea, cfg.root), cfg)
    body, _src = prompts.expand_input(idea, cfg.root)
    return with_language(
        f"{body}\n\n{prompts.NO_QUESTIONS}\n\nRun the Spec Kit specification flow "
        f"(speckit-specify skill) as defined in this project.", cfg)


def do_specify(cfg: Config, idea: str, run_id: str | None = None,
               harness: Harness | None = None, stream: bool = True,
               dry_run: bool = False, review: bool = False,
               budget: float | None = None) -> StepResult:
    h = harness or get_harness(cfg)
    rid = ensure_run(cfg, run_id)
    if _budget_exhausted(budget):
        return _budget_stop("specify", "specify", "the specification")
    prompt = specify_prompt_for(cfg, h, idea)
    res = run_step(cfg, h, "specify", prompt, cfg.root, rid, cfg.egm_path(), kind="specify",
                   schema=prompts.SCHEMAS["specify"], stream=stream, dry_run=dry_run,
                   budget=budget)
    if review and not dry_run and res.ok:
        spec = spec_path_from(res) or (latest_feature(cfg.root) or Path()) / "spec.md"
        if Path(spec).exists():
            review_budget = _budget_left(budget, res.cost)
            if _budget_exhausted(review_budget):
                res.ok, res.error_kind = False, "budget"
                res.error = "budget reached before the spec review"
                return res
            rev = do_review(cfg, str(spec), rid, h, stream=stream, default_file="spec.md",
                            **(dict(budget=review_budget) if review_budget is not None else {}))
            res.review = rev.to_dict()       # it used to be thrown away: blockers could not fail the run
    return res


def spec_path_from(res: StepResult) -> str | None:
    """The spec.md the agent says it wrote (from the structured result), if any."""
    data = res.structured or {}
    for key in ("spec_path", "feature_dir"):
        value = data.get(key)
        if not value:
            continue
        p = Path(value)
        if p.suffix == ".md":
            return str(p) if p.exists() else None
        candidate = p / "spec.md"
        if candidate.exists():
            return str(candidate)
    return None


def do_plan(cfg: Config, stack: str, run_id: str | None = None,
            harness: Harness | None = None, stream: bool = True,
            dry_run: bool = False, feature: str | None = None,
            step_name: str | None = None, budget: float | None = None) -> StepResult:
    h = harness or get_harness(cfg)
    rid = ensure_run(cfg, run_id)
    if _budget_exhausted(budget):
        return _budget_stop(step_name or "plan", "plan", "the plan")
    fdir = set_active_feature(cfg, find_feature(cfg, feature)) if feature else active_feature(cfg)
    if _slash(h):
        prompt = with_language(prompts.plan_prompt(stack, cfg.root, fdir), cfg)
    else:
        body, _src = prompts.expand_input((stack or "").strip(), cfg.root)
        prompt = with_language(
            f"Stack and constraints: {body}\n\n{prompts.NO_QUESTIONS}\n\n"
            f"Work on the feature in {norm(fdir) if fdir else 'the current feature'}."
            f"\n\nRun the Spec Kit planning flow (speckit-plan skill).", cfg)
    return run_step(cfg, h, "plan", prompt, cfg.root, rid, cfg.egm_path(), kind="plan",
                    schema=prompts.SCHEMAS["plan"], stream=stream, dry_run=dry_run,
                    artifact_name=step_name, budget=budget)


def resolve_target(cfg: Config, target: str | None, default_file: str = "plan.md") -> Path:
    if target:
        p = Path(target)
        if not p.is_absolute():
            p = cfg.root / p
        if not p.exists():
            raise SystemExit(f"target document does not exist: {p}")
        return p
    feat = current_feature(cfg)
    if not feat:
        raise SystemExit("no specs in this project; run `speckfish specify` first")
    p = feat / default_file
    if not p.exists():
        alt = feat / "spec.md"
        if alt.exists():
            return alt
        raise SystemExit(f"cannot find {default_file} or spec.md in {feat}")
    return p


def do_review(cfg: Config, target: str | None = None, run_id: str | None = None,
              harness: Harness | None = None, profile: str | None = None,
              stage: str = "uninterrupted", stream: bool = True,
              dry_run: bool = False, default_file: str = "plan.md",
              interactive: bool = False, step_name: str = "review",
              budget: float | None = None) -> StepResult:
    h = harness or get_harness(cfg)
    rid = ensure_run(cfg, run_id)
    if _budget_exhausted(budget):
        return _budget_stop(step_name, "review", "the review")
    doc = resolve_target(cfg, target, default_file)
    artifact = cfg.runs_dir / rid / "artifacts" / step_name
    egm = cfg.egm_path()
    if _slash(h):
        if not egm:
            raise SystemExit("EGM not found: run `speckfish init` or set egm_root in .speckfish/config.json")
        prompt = with_language(prompts.review_prompt(doc, artifact, profile or cfg.profile, stage,
                                                     interactive=interactive), cfg)
    else:
        prompt = with_language(prompts.egm_prompt_for(
            h.name, "review", str(doc), artifact, egm or cfg.root,
            profile or cfg.profile, stage, interactive=interactive), cfg)
    if interactive:
        # the agent takes over this terminal: it asks, the operator answers
        return run_interactive(cfg, h, step_name, prompt, cfg.root, rid, egm, dry_run=dry_run)
    return run_step(cfg, h, step_name, prompt, cfg.root, rid, egm, kind="review",
                    schema=prompts.SCHEMAS["review"], stream=stream, dry_run=dry_run,
                    budget=budget)


def do_skill(cfg: Config, skill: str, args: str = "", run_id: str | None = None,
             harness: Harness | None = None, stream: bool = True,
             dry_run: bool = False, feature: str | None = None,
             step_name: str | None = None, budget: float | None = None) -> StepResult:
    """Run any of the remaining Spec Kit skills (constitution, tasks, analyze, ...)."""
    h = harness or get_harness(cfg)
    rid = ensure_run(cfg, run_id)
    if _budget_exhausted(budget):
        return _budget_stop(step_name or skill, skill, f"the {skill} step")
    artifact = cfg.runs_dir / rid / "artifacts" / (step_name or skill)
    spec = prompts.SKILL_SPECS[skill]
    fdir = None
    if feature:
        fdir = set_active_feature(cfg, find_feature(cfg, feature))
    elif skill in ("tasks", "analyze", "checklist", "clarify", "converge", "implement"):
        fdir = active_feature(cfg)
    if _slash(h):
        prompt = with_language(prompts.skill_prompt(skill, args, artifact, cfg.root, fdir), cfg)
    else:
        prompt = with_language(prompts.skill_prompt_for(
            h.name, skill, args, artifact, cfg.egm_path() or cfg.root, cfg.root,
            feature_dir=fdir), cfg)
    res = run_step(cfg, h, skill, prompt, cfg.root, rid, cfg.egm_path(), kind=skill,
                   stream=stream, dry_run=dry_run, artifact_name=step_name, budget=budget)
    res.writes = spec.get("writes", "")  # type: ignore[attr-defined]
    if skill == "clarify" and fdir is not None and res.ok and not dry_run:
        # the defaults clarify assumed are decisions to look at again afterwards, not reasons to stop
        decisions.record_clarify(fdir, artifact / "questions.md", cfg.root)
    return res


def json_object_with(text: str, key: str) -> dict:
    """Best JSON object in `text` whose `key` is a non-empty list.

    Harnesses without `--json-schema` (codex, copilot) answer the inventory in prose, so the JSON
    arrives inside the transcript instead of `structured_output` — and the same log may also contain
    JSON *schemas* (with `properties`) or one-item examples, which must not win.

    Linear in the size of the text: decoding starts at an index (no copy of the rest of the text per
    brace) and a transcript that never mentions the key is rejected without decoding anything.
    """
    if f'"{key}"' not in text:
        return {}
    decoder = json.JSONDecoder()
    best: dict = {}
    best_len = 0
    idx = 0
    while True:
        start = text.find("{", idx)
        if start < 0:
            break
        idx = start + 1
        try:
            obj, end = decoder.raw_decode(text, start)
        except ValueError:
            continue
        if not isinstance(obj, dict) or "$schema" in obj or "properties" in obj:
            continue
        items = obj.get(key)
        if not isinstance(items, list) or not items:
            continue
        if not all(isinstance(i, dict) for i in items):
            continue
        score = len(items) + sum(1 for i in items if i.get("description") or i.get("why"))
        if score > best_len:
            best, best_len = obj, score
            idx = end                  # what was just accepted cannot contain a better candidate
    return best


_PLACEHOLDER_TITLES = frozenset({"short name", "feature title", "title", "name"})
_PLACEHOLDER_DESCRIPTIONS = (
    "self-contained description of the feature",
    "description of the feature",
)


def _split_feature(item: object) -> dict | None:
    """A real inventory feature: non-empty title and description, not the prompt's example placeholders."""
    if not isinstance(item, dict):
        return None
    title = str(item.get("title") or "").strip()
    description = str(item.get("description") or "").strip()
    normal_title = " ".join(title.casefold().split()).strip("<>[]: ")
    normal_description = " ".join(description.casefold().split())
    if not title or not description:
        return None
    if normal_title in _PLACEHOLDER_TITLES:
        return None
    if any(placeholder in normal_description for placeholder in _PLACEHOLDER_DESCRIPTIONS):
        return None
    feature = dict(item)
    feature["title"], feature["description"] = title, description
    return feature


def inventory_payload(res, cfg: Config) -> dict:
    """The split inventory, from structured output or recovered from the step log."""
    data = res.structured if isinstance(res.structured, dict) else {}
    if data.get("features"):
        return data
    # harnesses that keep the transcript in memory (raw_tail) before it is on disk
    tail = getattr(res, "raw_tail", "") or ""
    if tail:
        found = json_object_with(tail, "features")
        if found:
            return found
    for source in (res.log,):
        if not source:
            continue
        try:
            text = Path(source).read_text(encoding="utf-8", errors="replace")
        except OSError:
            continue
        found = json_object_with(text, "features")
        if found:
            return found
    return data


def do_specify_split(cfg: Config, material: str, run_id: str | None = None,
                     harness: Harness | None = None, stream: bool = True,
                     dry_run: bool = False, max_features: int = 6,
                     review: bool = False, inventory_only: bool = False,
                     only: list[int] | None = None,
                     budget: float | None = None) -> dict:
    """Split a big brief into independent features and specify each one.

    Two calls to the agent: an inventory (JSON) and then one `/speckit-specify` per feature. Spec Kit
    itself allows exactly one feature per invocation, so a brief with three ideas would otherwise land
    in a single mixed spec.
    """
    h = harness or get_harness(cfg)
    rid = ensure_run(cfg, run_id)
    out: dict = {"run_id": rid, "harness": h.name, "steps": {}, "features": [], "specs": [],
                 "started": datetime.now().isoformat(timespec="seconds")}
    if _budget_exhausted(budget):
        out.update(ok=False, stopped_at="specify", error="budget reached before the split",
                   error_kind="budget")
        return out

    if only:
        # continue a split that was interrupted: same cut, only the missing features
        cut = cfg.root / "specs" / "features.json"
        if not cut.exists():
            out["error"] = (f"{norm(cut)} not found: run --split --inventory-only first, "
                            f"or drop --only and split from scratch")
            return out
        payload = json.loads(cut.read_text(encoding="utf-8"))
        all_feats = payload.get("features") or []
        wanted = [(i, f) for i, f in enumerate(all_feats, start=1) if i in set(only)]
        if not wanted:
            out["error"] = (f"--only {sorted(only)} matches no feature in the saved cut "
                            f"(it has {len(all_feats)})")
            return out
        out["inventory_reused"] = norm(cut)
        out["features"] = [f.get("title", "") for _i, f in wanted]
        return _specify_each(cfg, h, rid, wanted, out, stream=stream, review=review,
                             dry_run=dry_run, budget=budget)

    inventory = run_step(cfg, h, "specify-split", with_language(prompts.split_prompt(material, max_features, cfg.root), cfg),
                         cfg.root, rid, cfg.egm_path(), schema=prompts.SPLIT_SCHEMA,
                         stream=stream, dry_run=dry_run, kind="split", budget=budget)
    out["steps"]["split"] = inventory.to_dict()
    if not inventory.ok:
        out["error_kind"] = inventory.error_kind
    payload = inventory_payload(inventory, cfg)
    raw_features = payload.get("features") or []
    features = []
    invalid = not isinstance(raw_features, list)
    if isinstance(raw_features, list):
        for item in raw_features:
            feature = _split_feature(item)
            if feature is None:
                invalid = True
            else:
                features.append(feature)
    out["features"] = [f.get("title", "") for f in features]
    if invalid:
        out["features"] = []
        out["error"] = ("the split inventory was incomplete or invalid: it contained an invalid or "
                        "placeholder feature; no features.json or specs were created")
        out["raw"] = (inventory.raw_tail or "")[:1500]
        return out
    # the inventory is the cheap, high-value half: let the user approve the cut before paying for N specs
    # never overwrite an approved cut with nothing: a --dry-run (or a failed inventory) has no features
    if features and not dry_run:
        (cfg.root / "specs").mkdir(parents=True, exist_ok=True)
        write_json_atomic(cfg.root / "specs" / "features.json", payload)
    if dry_run or inventory_only:
        out["inventory_only"] = bool(inventory_only)
        out["dry_run"] = bool(dry_run)
        return out

    if not features:
        out["error"] = ("the split inventory was incomplete or invalid: expected complete JSON with a "
                        "title and description for every feature; no specs were created")
        out["raw"] = (inventory.raw_tail or "")[:1500]
        return out

    return _specify_each(cfg, h, rid, list(enumerate(features, start=1)), out,
                         stream=stream, review=review, dry_run=dry_run,
                         budget=_budget_left(budget, inventory.cost))


def _specify_each(cfg: Config, h: Harness, rid: str, pairs: list[tuple[int, dict]],
                  out: dict, stream: bool = True, review: bool = False,
                  dry_run: bool = False, budget: float | None = None) -> dict:
    """One `/speckit-specify` per feature, stopping at the first failure."""
    out["dry_run"] = bool(dry_run)
    left = budget
    for i, feat in pairs:
        if _budget_exhausted(left):
            out.update(stopped_at=f"specify-{i}", error="budget reached before the next specify step",
                       error_kind="budget")
            break
        idea = f"{feat.get('title', '')}. {feat.get('description', '')}".strip()
        res = run_step(cfg, h, f"specify-{i}", specify_prompt_for(cfg, h, idea),
                       cfg.root, rid, cfg.egm_path(), schema=prompts.SCHEMAS["specify"],
                       stream=stream, dry_run=dry_run, kind="specify", budget=left)
        out["steps"][f"specify-{i}"] = res.to_dict()
        written = spec_path_from(res) or (latest_feature(cfg.root) or Path()) / "spec.md"
        if not dry_run and Path(written).exists():
            out["specs"].append({"feature": feat.get("title", ""), "path": norm(written)})
        if not res.ok:
            out["stopped_at"] = f"specify-{i}"
            out["error_kind"] = res.error_kind
            break
        if review:
            spec = spec_path_from(res) or (latest_feature(cfg.root) or Path()) / "spec.md"
            if Path(spec).exists():
                review_budget = _budget_left(left, res.cost)
                if _budget_exhausted(review_budget):
                    out.update(stopped_at=f"review-{i}", error="budget reached before the spec review",
                               error_kind="budget")
                    break
                rev = do_review(cfg, str(spec), rid, h, stream=stream, default_file="spec.md",
                                step_name=f"review-{i}",
                                **(dict(budget=review_budget) if review_budget is not None else {}))
                out["steps"][f"review-{i}"] = rev.to_dict()
                left = _budget_left(left, res.cost, rev.cost)
            else:
                left = _budget_left(left, res.cost)
        else:
            left = _budget_left(left, res.cost)
    out["ok"] = (not out.get("stopped_at") and bool(pairs)
                 and all(s.get("ok") for k, s in out["steps"].items() if k != "split"))
    write_json_atomic(cfg.runs_dir / rid / "split.json", out)
    return out


def extract_features(res, cfg: Config | None = None) -> list[dict]:
    """Pull [{title, description}] out of a split step, whatever the harness returned."""
    found = inventory_payload(res, cfg or Config(root=Path.cwd())).get("features") or []
    return [{"title": f["title"], "description": f["description"]}
            for item in found if (f := _split_feature(item)) is not None]


def do_egm_explore(cfg: Config, kind: str, material: str, run_id: str | None = None,
                   harness: Harness | None = None, stream: bool = True,
                   dry_run: bool = False, budget: float | None = None) -> StepResult:
    """`egm-brainstorm` / `egm-draft`: exploration before (or beside) a spec, never requirements."""
    h = harness or get_harness(cfg)
    rid = ensure_run(cfg, run_id)
    if _budget_exhausted(budget):
        return _budget_stop(kind, kind, "the exploration")
    egm = cfg.egm_path()
    if _slash(h) and not egm:
        raise SystemExit("EGM not found: run `speckfish init` or set egm_root in .speckfish/config.json")
    artifact = cfg.runs_dir / rid / "artifacts" / kind
    artifact.mkdir(parents=True, exist_ok=True)
    if _slash(h):
        prompt = with_language(prompts.explore_prompt(kind, material, artifact), cfg)
    else:
        prompt = with_language(prompts.egm_prompt_for(h.name, kind, material, artifact,
                                                      egm or cfg.root), cfg)
    return run_step(cfg, h, kind, prompt, cfg.root, rid, egm, kind=kind, stream=stream,
                    dry_run=dry_run, budget=budget)


def do_drift(cfg: Config, target: str | None = None, run_id: str | None = None,
             harness: Harness | None = None, stream: bool = True,
             dry_run: bool = False, step_name: str = "drift",
             budget: float | None = None) -> StepResult:
    h = harness or get_harness(cfg)
    rid = ensure_run(cfg, run_id)
    if _budget_exhausted(budget):
        return _budget_stop(step_name, "drift", "the drift check")
    if target:
        d = Path(target)
        if not d.is_absolute():
            d = cfg.root / d
    else:
        feat = current_feature(cfg)
        d = feat if feat else cfg.root / "specs"
    if not d.exists():
        raise SystemExit(f"target directory does not exist: {d}")
    # run_step looks for the report under the step's own label (drift-<feature> in a batch)
    artifact = cfg.runs_dir / rid / "artifacts" / step_name
    egm = cfg.egm_path()
    if _slash(h):
        if not egm:
            raise SystemExit("EGM not found: run `speckfish init`")
        prompt = with_language(prompts.drift_prompt(str(d), artifact), cfg)
    else:
        prompt = with_language(prompts.egm_prompt_for(h.name, "drift", str(d), artifact,
                                                      egm or cfg.root), cfg)
    return run_step(cfg, h, step_name, prompt, cfg.root, rid, egm, kind="drift",
                    schema=prompts.SCHEMAS["drift"], stream=stream, dry_run=dry_run,
                    budget=budget)


def do_pipeline(cfg: Config, idea: str, stack: str = "", target: str | None = None,
                gate: bool = False, with_drift: bool = False, with_tasks: bool = False,
                with_analyze: bool = False, stream: bool = True,
                dry_run: bool = False, budget: float | None = None) -> dict:
    """specify → plan → (tasks) → (analyze) → review → (drift), one run, with an optional gate."""
    h = get_harness(cfg)
    rid = ensure_run(cfg, None)
    results = {"run_id": rid, "harness": h.name, "steps": {}, "writes": {}}
    plan_of_steps: list[tuple[str, str]] = [("specify", "idea"), ("plan", "stack")]
    if with_tasks:
        plan_of_steps.append(("tasks", "tasks"))
    if with_analyze:
        plan_of_steps.append(("analyze", "analyze"))
    plan_of_steps.append(("review", "review"))

    left = budget
    for step, kind in plan_of_steps:
        if _budget_exhausted(left):
            results.update(ok=False, stopped_at=step, error="budget reached before the next pipeline step",
                           error_kind="budget")
            break
        if kind == "idea":
            res = do_specify(cfg, idea, rid, h, stream, dry_run, budget=left)
        elif kind == "stack":
            res = do_plan(cfg, stack, rid, h, stream, dry_run, budget=left)
        elif kind == "review":
            res = do_review(cfg, target, rid, h, stream=stream, dry_run=dry_run,
                            budget=left)
        else:
            res = do_skill(cfg, step, "", rid, h, stream, dry_run, budget=left)
        results["steps"][step] = res.to_dict()
        left = _budget_left(left, res.cost)
        blocked = bool(res.blockers) if step == "review" else False
        if gate and (not res.ok or blocked):
            results["stopped_at"] = step
            break

    if with_drift:
        if results.get("stopped_at"):
            # the gate already stopped the chain: auditing drift now would review a half-built story
            results["drift_skipped"] = f"gate stopped at {results['stopped_at']}"
        elif _budget_exhausted(left):
            results.update(ok=False, stopped_at="drift", error="budget reached before drift",
                           error_kind="budget")
        else:
            res = do_drift(cfg, run_id=rid, harness=h, stream=stream, dry_run=dry_run,
                           budget=left)
            results["steps"]["drift"] = res.to_dict()

    if "ok" not in results:
        results["ok"] = all(s.get("ok") for s in results["steps"].values())
    results.update(run_totals(results["steps"]))
    run_dir = cfg.runs_dir / rid
    write_json_atomic(run_dir / "pipeline.json", results)
    return results


def run_totals(steps: dict) -> dict:
    """Aggregate cost and duration for a run (costs are only summed when the unit matches)."""
    total_cost, unit = 0.0, None
    total_time = 0.0
    mixed = False
    for res in steps.values():
        cost = res.get("cost")
        if cost:
            if unit is None:
                unit = res.get("cost_unit")
            elif unit != res.get("cost_unit"):
                mixed = True
            total_cost += float(cost)
        total_time += float(res.get("duration_s") or 0)
    out = {"duration_s": round(total_time, 1)}
    if unit:
        out["cost"] = round(total_cost, 3)
        out["cost_unit"] = unit
        if mixed:
            out["cost_note"] = "mixed units (some steps reported a different currency/credit unit)"
    return out


def run_summary(cfg: Config, run_id: str) -> dict:
    """Read state.json for a run and add totals."""
    state_path = cfg.runs_dir / run_id / "state.json"
    if not state_path.exists():
        return {}
    cached = read_json_cached(state_path)
    if not isinstance(cached, dict):
        return {}                        # unreadable: show the run as having no steps, not a traceback
    state = dict(cached)                 # the cache is shared and read-only
    state.update(run_totals(state.get("steps") or {}))
    return state


def protected_runs(cfg: Config) -> set[str]:
    """Runs that hold the only copy of something a later command reads.

    `status` / `next` take a feature's last review, analyze and drift from the run that recorded them, and
    `report` prints the newest run's report: deleting that run would make a reviewed feature look
    "never reviewed" and cost a second review. Age alone must not decide.
    """
    from . import flow
    keep = {rec["run"] for rec in flow.run_index(cfg).records.values() if rec.get("run")}
    for run in sorted((p for p in cfg.runs_dir.iterdir() if p.is_dir()), reverse=True) \
            if cfg.runs_dir.exists() else []:
        if any((run / "artifacts").glob("*/*.md")):
            keep.add(run.name)                    # the newest run with a report
            break
    return keep


def clean_runs(cfg: Config, keep: int = 10) -> dict:
    """Delete old run directories, keeping the newest `keep` and any run something still depends on."""
    import shutil as _shutil
    runs = sorted([p for p in cfg.runs_dir.iterdir() if p.is_dir()]) if cfg.runs_dir.exists() else []
    keep = max(0, int(keep))             # `runs[:-(-1)]` would delete one run and mean nothing
    candidates = runs[:-keep] if keep > 0 else runs
    protected = protected_runs(cfg) if candidates else set()
    doomed = [p for p in candidates if p.name not in protected]
    removed = []
    for p in doomed:
        _shutil.rmtree(p, ignore_errors=True)
        removed.append(p.name)
    kept = [p.name for p in runs if p.name not in removed]
    return {"kept": kept, "removed": removed,
            "protected": [p.name for p in candidates if p.name in protected]}
