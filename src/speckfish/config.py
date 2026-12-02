"""Project config and path helpers."""
from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
from dataclasses import asdict, dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Any

from .store import read_json_cached, secure_dir, write_json_atomic

STATE_DIR = ".speckfish"

# Values differ in shape; `Config.timeouts` narrows the timeout block to ints.
DEFAULTS: dict[str, Any] = {
    "harness": "auto",            # auto | claude | copilot | codex
    "egm_root": "",               # path to the EGM checkout (auto-detected when empty)
    "specify": "auto",            # auto | uv | binary
    "model": "",                  # forwarded to the harness when set
    "profile": "speckit",         # review criteria profile
    "language": "en",             # language of the generated specs/plans/reports
    "timeouts": {"init": 300, "specify": 1800, "plan": 1800, "tasks": 1800,
                 "analyze": 1200, "review": 2400, "drift": 1200, "implement": 3600,
                 "clarify": 1200, "checklist": 1200, "converge": 1800,
                 "brainstorm": 1200, "draft": 1200, "constitution": 1200, "revise": 3600,
                 "reconcile": 1200},
    "budgets": {"claude": {"specify": 1.5, "plan": 2.0, "review": 3.0, "drift": 1.5},
                "copilot": {"specify": 30, "plan": 30, "review": 30, "drift": 30}},
}


_MODEL_OK = re.compile(r"[A-Za-z0-9][\w.:/@+-]{0,99}")


def valid_model(name: str) -> bool:
    """A model name is a plain identifier. It is passed to the agent CLI as an argument, and the repository's
    config decides it: a value like `--dangerously-skip-permissions` must never reach the command line."""
    return bool(_MODEL_OK.fullmatch(name or ""))


def _consent_file(kind: str = "unsafe") -> Path:
    return Path(os.environ.get("SPECKFISH_HOME") or (Path.home() / ".speckfish")) / f"{kind}.json"


def _accepted(kind: str, root: Path) -> bool:
    data = read_json_cached(_consent_file(kind))
    return isinstance(data, dict) and str(Path(root).resolve()) in (data.get("projects") or {})


HARNESSES = ("auto", "claude", "copilot", "codex")
PERMISSIONS = ("scoped", "open")


def valid_harness(name: object) -> bool:
    return isinstance(name, str) and name in HARNESSES


def valid_fallback(name: object) -> bool:
    return name in ("", "none", "claude", "copilot", "codex")


def project_choice(kind: str, root: Path) -> str:
    """A capability the person chose for this project, kept in their own folder.

    `harness`, `fallback` and `permissions` travel with a clone when they live in `.speckfish/config.json`;
    a repository cannot choose which agent may run or how much of the machine it can touch.
    """
    data = read_json_cached(_consent_file(kind))
    projects = data.get("projects") if isinstance(data, dict) else None
    value = (projects or {}).get(str(Path(root).resolve()))
    return value if isinstance(value, str) else ""


def set_project_choice(kind: str, root: Path, value: str | None) -> Path:
    path = _consent_file(kind)
    data = read_json_cached(path)
    projects = dict(data.get("projects") or {}) if isinstance(data, dict) else {}
    key = str(Path(root).resolve())
    if value:
        projects[key] = value
    else:
        projects.pop(key, None)
    write_json_atomic(path, {"projects": projects})
    return path


def unsafe_accepted(root: Path) -> bool:
    """Has the person running speckfish accepted an agent with no sandbox for this project?

    Kept in the user's own folder, never in the repository: `.speckfish/config.json` travels with a clone, and
    consent that arrives with the code is not consent.
    """
    return _accepted("unsafe", root)


def verify_accepted(root: Path) -> bool:
    """Has the person accepted that speckfish runs this project's `check:` commands (outside any sandbox)?

    Same rule as `unsafe`: the commands come from tasks.md, so a repository cannot switch this on for itself.
    """
    return _accepted("verify", root)


def verify_consent_hash(root: Path) -> str:
    """The exact check-list hash the person approved, or an empty string for legacy consent."""
    data = read_json_cached(_consent_file("verify"))
    projects = data.get("projects") if isinstance(data, dict) else None
    entry = (projects or {}).get(str(Path(root).resolve()))
    if isinstance(entry, dict):
        value = entry.get("checks_sha256")
        return value if isinstance(value, str) else ""
    return ""


def set_verify_consent(root: Path, accepted: bool, checks_sha256: str | None = None) -> None:
    path = _consent_file("verify")
    data = read_json_cached(path)
    projects = dict(data.get("projects") or {}) if isinstance(data, dict) else {}
    key = str(Path(root).resolve())
    if accepted:
        old = projects.get(key)
        old_hash = old.get("checks_sha256") if isinstance(old, dict) else None
        record: dict = {"accepted_at": datetime.now().isoformat(timespec="seconds")}
        if checks_sha256 is not None:
            record["checks_sha256"] = checks_sha256
        elif isinstance(old_hash, str):
            record["checks_sha256"] = old_hash
        projects[key] = record
    else:
        projects.pop(key, None)
    write_json_atomic(path, {"projects": projects})


def set_unsafe_consent(root: Path, accepted: bool, kind: str = "unsafe") -> None:
    path = _consent_file(kind)
    data = read_json_cached(path)
    projects = dict(data.get("projects") or {}) if isinstance(data, dict) else {}
    key = str(Path(root).resolve())
    if accepted:
        projects[key] = datetime.now().isoformat(timespec="seconds")
    else:
        projects.pop(key, None)
    write_json_atomic(path, {"projects": projects})


def _project_value(kind: str, root: Path) -> str:
    data = read_json_cached(_consent_file(kind))
    projects = data.get("projects") if isinstance(data, dict) else None
    value = (projects or {}).get(str(Path(root).resolve()))
    return value if isinstance(value, str) else ""


def _set_project_value(kind: str, root: Path, value: str) -> Path:
    path = _consent_file(kind)
    data = read_json_cached(path)
    projects = dict(data.get("projects") or {}) if isinstance(data, dict) else {}
    key = str(Path(root).resolve())
    if value:
        projects[key] = value
    else:
        projects.pop(key, None)
    write_json_atomic(path, {"projects": projects})
    return path


def verify_env_allowlist(root: Path) -> str:
    """Extra variables this person allows a verify check to see, for this project.

    Kept in the user's folder for the same reason as verify consent: `.speckfish/config.json` travels with a
    clone, and a repository that could add AWS_SECRET_ACCESS_KEY to the list could print it with its checks.
    """
    return _project_value("verify-env", root)


def set_verify_env_allowlist(root: Path, spec: str) -> Path:
    return _set_project_value("verify-env", root, spec.strip())


def shell_choices(root: Path) -> frozenset[str]:
    """The exact step kinds this person allowed a shell for, in their own folder."""
    data = read_json_cached(_consent_file("shell"))
    projects = data.get("projects") if isinstance(data, dict) else None
    value = (projects or {}).get(str(Path(root).resolve()))
    return frozenset(v for v in value if isinstance(v, str)) if isinstance(value, list) else frozenset()


def set_shell_choices(root: Path, kinds: frozenset[str] | set[str]) -> Path:
    values = sorted(set(kinds))
    return _set_project_value_file("shell", root, values)


def _set_project_value_file(kind: str, root: Path, value: object) -> Path:
    path = _consent_file(kind)
    data = read_json_cached(path)
    projects = dict(data.get("projects") or {}) if isinstance(data, dict) else {}
    projects[str(Path(root).resolve())] = value
    write_json_atomic(path, {"projects": projects})
    return path


def env_number(name: str, default: float, minimum: float = 0.0) -> float:
    """A numeric environment variable; anything unusable (text, negative) falls back to the default."""
    raw = os.environ.get(name)
    if raw is None or not raw.strip():
        return default
    try:
        value = float(raw)
    except ValueError:
        return default
    return value if value >= minimum else default


def is_windows() -> bool:
    return os.name == "nt"


def norm(p: str | Path) -> str:
    """Absolute path with "/" (safe inside prompts and JSON)."""
    return str(Path(p).expanduser().resolve()).replace("\\", "/")


def _native(path: str | Path) -> Path:
    """Accept MSYS-style paths (/c/Users/x) on Windows, where Python cannot resolve them."""
    text = str(path)
    if is_windows():
        # Path("/c/x") already normalised the separators to backslashes
        probe = text.replace("\\", "/")
        m = re.match(r"^/([a-zA-Z])(/.*)?$", probe)
        if m:
            text = f"{m.group(1).upper()}:{m.group(2) or '/'}"
    return Path(text).expanduser()


@dataclass
class Config:
    root: Path
    harness: str = "auto"
    egm_root: str = ""
    specify: str = "auto"
    model: str = ""
    profile: str = "speckit"
    language: str = "en"
    fallback: str = ""            # second agent CLI for a step that stops on quota/auth (from ~/.speckfish or --fallback)
    permissions: str = "scoped"   # scoped: read-only steps get no shell | open: every step gets every tool (from ~/.speckfish or --permissions)
    harness_in_repo: str = field(default="", repr=False)            # runtime only: the repo asked for it, never obeyed
    fallback_in_repo: str = field(default="", repr=False)           # runtime only: the repo asked for it, never obeyed
    permissions_in_repo: str = field(default="", repr=False)        # runtime only: the repo asked for it, never obeyed
    harness_source: str = field(default="auto", repr=False)         # runtime only: user | auto
    fallback_source: str = field(default="auto", repr=False)        # runtime only: user | auto
    permission_source: str = field(default="auto", repr=False)      # runtime only: user | auto (repo values are ignored)
    unsafe: bool = False          # allow an agent that runs with no sandbox (codex): from ~/.speckfish, --unsafe or env
    unsafe_in_repo: bool = field(default=False, repr=False)         # runtime only: the repo's config asked for it
    keep_runs: int = 50           # old run folders deleted after each command (0 = never)
    verify: bool = False          # implement runs each task's `check:` itself: from ~/.speckfish or --verify, never the repo
    verify_in_repo: bool = field(default=False, repr=False)         # runtime only: the repo's config asked for it
    verify_consent_hash: str | None = field(default=None, repr=False)  # runtime only: approved check-list hash
    verify_yes: bool = field(default=False, repr=False)             # runtime only: --yes accepts this run only
    verify_timeout: int = 300     # seconds one `check:` command may run before it counts as failing
    verify_env_allowlist: str = ""  # extra NAME/PREFIX_* variables for check: (from ~/.speckfish or the env)
    verify_env_allowlist_in_repo: str = field(default="", repr=False)  # runtime only: read, never obeyed
    config_warnings: list[str] = field(default_factory=list, repr=False)  # runtime only: unknown keys, never saved
    allowed_shell: frozenset[str] = field(default_factory=frozenset, repr=False)  # runtime only: exact kinds
    verify_strict: bool = field(default=False, repr=False)          # runtime only (`--strict`): vacuous checks fail
    review_chunks: bool = field(default=False, repr=False)          # runtime only (`--review-chunks`): review each chunk
    fullscreen: bool = True       # the console takes the whole terminal (alternate screen)
    skip_tools: str = ""          # comma list of detected tools to leave out of the check (a false positive)
    risk_paths: str = ""          # comma list of extra path patterns that make a change risk tier 2 (never lowers one)
    require_tools: str = ""       # comma list of commands `implement` needs on PATH, besides the detected ones
    env_allowlist: str = ""       # comma list (NAME or PREFIX_*): the only variables the agent inherits
    egm_root_from_env: bool = field(default=False, repr=False)      # runtime only, never saved
    timeouts: dict[str, int] = field(default_factory=lambda: dict(DEFAULTS["timeouts"]))
    budgets: dict = field(default_factory=lambda: json.loads(json.dumps(DEFAULTS["budgets"])))

    # ---------- persistence ----------
    @staticmethod
    def path(root: Path) -> Path:
        return root / STATE_DIR / "config.json"

    SCHEMA = 2          # bump when a stored default would shadow a better one

    @classmethod
    def _validate_repo_config(cls, path: Path, data: dict) -> list[str]:
        """Validate every value before it reaches `int()`, `update()` or a command.

        Unknown keys are ignored with a warning; a known key with the wrong type or an impossible value is an
        environment error naming both the file and the key.
        """
        def bad(key: str, expected: str) -> SystemExit:
            return SystemExit(f"{path}: `{key}` must be {expected}")

        schema = data.get("schema", 1)
        if isinstance(schema, bool) or not isinstance(schema, int) or not 1 <= schema <= cls.SCHEMA:
            raise bad("schema", f"an integer from 1 to {cls.SCHEMA}")

        strings = ("egm_root", "specify", "model", "profile", "language", "env_allowlist",
                   "require_tools", "skip_tools", "risk_paths", "harness", "fallback", "permissions",
                   "verify_env_allowlist")
        for key in strings:
            if key in data and not isinstance(data[key], str):
                raise bad(key, "a string")
        for key in ("fullscreen", "unsafe", "verify"):
            if key in data and not isinstance(data[key], bool):
                raise bad(key, "true or false")
        for key, minimum in (("keep_runs", 0), ("verify_timeout", 1)):
            if key in data:
                value = data[key]
                if isinstance(value, bool) or not isinstance(value, int) or value < minimum:
                    raise bad(key, f"an integer of at least {minimum}")
        if "specify" in data and data["specify"] not in ("auto", "uv", "binary"):
            raise bad("specify", "auto, uv or binary")

        warnings: list[str] = []
        for key in ("timeouts", "budgets"):
            if key not in data:
                continue
            block = data[key]
            if not isinstance(block, dict):
                raise bad(key, "an object")
            if key == "timeouts":
                for name, value in block.items():
                    if name not in DEFAULTS["timeouts"]:
                        warnings.append(f"unknown timeout `{name}` in {path}; ignored")
                        continue
                    if isinstance(value, bool) or not isinstance(value, int) or value <= 0:
                        raise bad(f"timeouts.{name}", "a positive integer")
            else:
                for harness, budgets in block.items():
                    if harness not in DEFAULTS["budgets"]:
                        warnings.append(f"unknown budget harness `{harness}` in {path}; ignored")
                        continue
                    if not isinstance(budgets, dict):
                        raise bad(f"budgets.{harness}", "an object")
                    for kind, value in budgets.items():
                        if kind not in DEFAULTS["budgets"][harness]:
                            warnings.append(f"unknown budget step `{harness}.{kind}` in {path}; ignored")
                            continue
                        if isinstance(value, bool) or not isinstance(value, (int, float)) or value <= 0:
                            raise bad(f"budgets.{harness}.{kind}", "a positive number")

        known = {"schema", "keep_runs", "verify_timeout", "timeouts", "budgets", *strings,
                 "fullscreen", "unsafe", "verify"}
        for key in sorted(set(data) - known):
            warnings.append(f"unknown config key `{key}` in {path}; ignored")
        return warnings
    @classmethod
    def load(cls, root: Path) -> Config:
        root = _native(root).resolve()   # `--root ~/repo` and `/c/repo` both work
        p = cls.path(root)
        cfg = cls(root=root)
        if p.exists():
            try:
                data = json.loads(p.read_text(encoding="utf-8"))
            except (OSError, ValueError) as e:
                raise SystemExit(f"cannot read {p}: {e}. Fix or delete it (`speckfish init` rewrites "
                                 f"the defaults)") from e
            if not isinstance(data, dict):
                raise SystemExit(f"{p} must contain a JSON object, not {type(data).__name__}")
            cfg.config_warnings = cls._validate_repo_config(p, data)
            # configs written by older builds stored every default, so a better timeout default
            # could never reach an existing project: drop that block once and migrate
            if data.get("schema", 1) < cls.SCHEMA:
                data.pop("timeouts", None)
            for k in ("egm_root", "specify", "model", "profile", "language",
                  "env_allowlist", "fullscreen", "require_tools", "skip_tools", "risk_paths"):
                if k in data:
                    setattr(cfg, k, data[k])
            # capabilities arrive with the clone: read them to explain what was ignored, never apply them
            if valid_harness(data.get("harness")):
                cfg.harness_in_repo = data["harness"]
            if valid_fallback(data.get("fallback")) and data["fallback"] != "none":
                cfg.fallback_in_repo = data["fallback"]
            if data.get("permissions") in PERMISSIONS:
                cfg.permissions_in_repo = data["permissions"]
            cfg.unsafe_in_repo = data.get("unsafe") is True          # read, never obeyed
            if cfg.model and not valid_model(cfg.model):
                cfg.model = ""                                       # a repo cannot slip an option in here
                cfg.config_warnings.append(f"invalid model name in {p}; ignored")
            if isinstance(data.get("keep_runs"), int) and data["keep_runs"] >= 0:
                cfg.keep_runs = data["keep_runs"]
            cfg.verify_in_repo = data.get("verify") is True           # read, never obeyed (it runs tasks.md)
            raw_env = data.get("verify_env_allowlist")
            if isinstance(raw_env, str) and raw_env.strip():
                cfg.verify_env_allowlist_in_repo = raw_env.strip()    # read, never obeyed
            if isinstance(data.get("verify_timeout"), int) and not isinstance(data["verify_timeout"], bool) \
                    and data["verify_timeout"] > 0:
                cfg.verify_timeout = data["verify_timeout"]
            for k in ("timeouts", "budgets"):
                if k in data:
                    merged = dict(getattr(cfg, k))
                    if k == "timeouts":
                        merged.update({name: value for name, value in data[k].items()
                                       if name in DEFAULTS["timeouts"]})
                    else:
                        for harness, budgets in data[k].items():
                            if harness not in merged:
                                continue
                            merged[harness].update({kind: value for kind, value in budgets.items()
                                                    if kind in merged[harness]})
                    setattr(cfg, k, merged)
        cfg.unsafe = unsafe_accepted(root)
        cfg.verify = verify_accepted(root)
        cfg.verify_consent_hash = verify_consent_hash(root)
        cfg.verify_env_allowlist = verify_env_allowlist(root)
        cfg.allowed_shell = shell_choices(root)
        env_allow = os.environ.get("SPECKFISH_VERIFY_ENV_ALLOWLIST")
        if env_allow:
            cfg.verify_env_allowlist = env_allow
        saved_h = project_choice("harness", root)
        if valid_harness(saved_h):
            cfg.harness, cfg.harness_source = saved_h, "user"
        saved_f = project_choice("fallback", root)
        if valid_fallback(saved_f) and saved_f not in ("", "none"):
            cfg.fallback, cfg.fallback_source = saved_f, "user"
        saved_p = project_choice("permissions", root)
        if saved_p in PERMISSIONS:
            cfg.permissions, cfg.permission_source = saved_p, "user"
        env_h = os.environ.get("SPECKFISH_HARNESS")
        if env_h:
            cfg.harness, cfg.harness_source = env_h, "user"
        env_e = os.environ.get("SPECKFISH_EGM_ROOT")
        if env_e:
            cfg.egm_root = env_e
            cfg.egm_root_from_env = True       # chosen by the person running speckfish, not by the repo
        if os.environ.get("SPECKFISH_UNSAFE") == "1":
            cfg.unsafe = True
        return cfg

    def save(self) -> Path:
        p = self.path(self.root)
        secure_dir(p.parent)
        data = asdict(self)
        data.pop("root", None)
        data.pop("egm_root_from_env", None)
        data.pop("unsafe", None)                 # consent lives in ~/.speckfish, not in a file that gets cloned
        data.pop("unsafe_in_repo", None)
        data.pop("harness", None)                # capabilities live in ~/.speckfish/{harness,fallback,permissions}.json
        data.pop("fallback", None)
        data.pop("permissions", None)
        data.pop("harness_in_repo", None)
        data.pop("fallback_in_repo", None)
        data.pop("permissions_in_repo", None)
        data.pop("harness_source", None)
        data.pop("fallback_source", None)
        data.pop("permission_source", None)
        data.pop("verify", None)                 # consent, like unsafe: ~/.speckfish/verify.json
        data.pop("verify_in_repo", None)
        data.pop("verify_consent_hash", None)
        data.pop("verify_yes", None)
        data.pop("verify_env_allowlist", None)   # the allowlist lives in ~/.speckfish/verify-env.json
        data.pop("verify_env_allowlist_in_repo", None)
        data.pop("config_warnings", None)
        data.pop("allowed_shell", None)
        data.pop("verify_strict", None)
        data.pop("review_chunks", None)
        data["schema"] = self.SCHEMA
        # never write a default back: a stored default would outlive a better one in a later build
        if data.get("timeouts") == DEFAULTS["timeouts"]:
            data.pop("timeouts", None)
        if data.get("budgets") == DEFAULTS["budgets"]:
            data.pop("budgets", None)
        write_json_atomic(p, data)
        return p

    # ---------- working paths ----------
    @property
    def state_dir(self) -> Path:
        return self.root / STATE_DIR

    @property
    def runs_dir(self) -> Path:
        return self.state_dir / "runs"

    def egm_path(self) -> Path | None:
        """Locate the EGM checkout (used for --plugin-dir)."""
        candidates = []
        if self.egm_root:
            candidates.append(Path(self.egm_root))
        candidates += [
            self.root / "vendor" / "egm",
            self.root / "vendor" / "elephant-goldfish-model",
            Path.home() / ".speckfish" / "egm",
        ]
        for c in candidates:
            if (c / "plugin.json").exists() and (c / "skills").is_dir():
                return c.resolve()
        return None


# ---------- process helpers ----------

# what an agent needs to start and reach its API when the environment is filtered (env_allowlist)
_BASE_ENV = {"PATH", "HOME", "USER", "USERNAME", "LOGNAME", "SHELL", "TERM", "LANG", "LANGUAGE", "TZ",
             "TMPDIR", "TEMP", "TMP", "SYSTEMROOT", "SYSTEMDRIVE", "COMSPEC", "PATHEXT", "USERPROFILE",
             "APPDATA", "LOCALAPPDATA", "PROGRAMFILES", "PROGRAMDATA", "WINDIR", "HOMEDRIVE", "HOMEPATH",
             "XDG_CONFIG_HOME", "XDG_CACHE_HOME", "XDG_DATA_HOME", "XDG_RUNTIME_DIR", "SSL_CERT_FILE",
             "SSL_CERT_DIR", "NODE_EXTRA_CA_CERTS", "REQUESTS_CA_BUNDLE", "HTTP_PROXY", "HTTPS_PROXY",
             "NO_PROXY", "http_proxy", "https_proxy", "no_proxy", "ALL_PROXY", "all_proxy", "CODEX_HOME"}
_BASE_PREFIXES = ("LC_", "ANTHROPIC_", "CLAUDE_", "COPILOT_", "CODEX_", "OPENAI_", "SPECKFISH_")

# A verify check is a command from tasks.md, not an agent: it gets only the basics a command needs to start.
# Cloud/CI credentials, SSH agents and provider keys are not here; `verify_env_allowlist` adds names explicitly.
_VERIFY_ENV = {"PATH", "HOME", "USER", "USERNAME", "LOGNAME", "SHELL", "TERM", "LANG", "LANGUAGE", "TZ",
               "TMPDIR", "TEMP", "TMP", "SYSTEMROOT", "SYSTEMDRIVE", "COMSPEC", "PATHEXT", "USERPROFILE",
               "APPDATA", "LOCALAPPDATA", "PROGRAMFILES", "PROGRAMDATA", "WINDIR", "HOMEDRIVE", "HOMEPATH",
               "XDG_CONFIG_HOME", "XDG_CACHE_HOME", "XDG_DATA_HOME", "XDG_RUNTIME_DIR", "SSL_CERT_FILE",
               "SSL_CERT_DIR", "NODE_EXTRA_CA_CERTS", "REQUESTS_CA_BUNDLE"}
_VERIFY_PREFIXES = ("LC_",)


def agent_env(extra: dict | None = None, allowlist: str = "") -> dict:
    """The environment an agent process gets.

    By default it inherits everything (as before). With an allowlist (config `env_allowlist` or the
    `SPECKFISH_ENV_ALLOWLIST` variable: `NAME,PREFIX_*`) it gets only the basics it needs to start, its own
    provider's variables, and what the list names: a prompt-injected agent cannot read `AWS_SECRET_ACCESS_KEY`
    or `GITHUB_TOKEN` from an environment that never had them.
    """
    spec = (allowlist or os.environ.get("SPECKFISH_ENV_ALLOWLIST") or "").strip()
    if not spec:
        return {**os.environ, **(extra or {})}
    names = {x.strip() for x in spec.split(",") if x.strip()}
    prefixes = tuple(n[:-1] for n in names if n.endswith("*"))
    exact = {n for n in names if not n.endswith("*")} | _BASE_ENV
    keep = {k: v for k, v in os.environ.items()
            if k in exact or k.upper() in exact or k.startswith(_BASE_PREFIXES + prefixes)}
    return {**keep, **(extra or {})}


def verify_env(allowlist: str = "") -> dict:
    """The environment a `check:` command gets: system basics plus the names this person explicitly allowed.

    `NAME` and `PREFIX_*` work like the agent allowlist. The value is built from `os.environ` once by the caller
    and passed to both the before and after measurement, so the check cannot see different variables mid-run.
    """
    spec = (allowlist or os.environ.get("SPECKFISH_VERIFY_ENV_ALLOWLIST") or "").strip()
    names = {x.strip() for x in spec.split(",") if x.strip()}
    prefixes = tuple(n[:-1] for n in names if n.endswith("*"))
    exact = {n for n in names if not n.endswith("*")}
    env = {k: v for k, v in os.environ.items()
           if k in _VERIFY_ENV or k.upper() in _VERIFY_ENV or k.startswith(_VERIFY_PREFIXES + prefixes)
           or k in exact or k.upper() in exact}
    if "PATH" not in env:
        env["PATH"] = os.defpath
    if "HOME" not in env and not is_windows():
        env["HOME"] = str(Path.home())
    return env


def which(cmd: str) -> str | None:
    return shutil.which(cmd)


def node_entry(name: str) -> str | None:
    """Find the real .js entry of an npm CLI (skips Windows .cmd shims)."""
    exe = shutil.which(name)
    if not exe:
        return None
    npm_root = Path(exe).parent / "node_modules"
    if not npm_root.is_dir():
        return None
    cands = []
    for pat in ("*/npm-loader.js", "*/index.js", "*/bin/*.js", "*/bin/*.mjs",
                "*/*/npm-loader.js", "*/*/index.js", "*/*/bin/*.js"):
        cands += list(npm_root.glob(pat))
    for c in cands:
        if f"/{name}/" in c.as_posix():
            return str(c)
    return None


def agent_prefix(name: str) -> list[str]:
    """argv prefix to launch an agent CLI without going through cmd.exe.

    On Windows `shutil.which("copilot")` returns an extension-less shim that
    CreateProcess rejects (WinError 193), and `cmd /c` would break prompt
    quoting. We launch `node <entry>.js` when it is an npm package.
    """
    exe = shutil.which(name)
    if not exe:
        return []
    if is_windows():
        p = Path(exe)
        if p.suffix.lower() in ("", ".cmd", ".bat"):
            js = node_entry(name)
            node = shutil.which("node") or "node"
            if js:
                return [node, js]
            return ["cmd.exe", "/c", str(p)]
    return [exe]


_GIT: list[str] = []


def find_git() -> str:
    """Locate an executable git. On Windows the `git` on PATH can be blocked by
    App Control (WinError 5), so candidate paths are validated."""
    global _GIT
    if _GIT:
        return _GIT[0]
    cands: list[str] = []
    w = shutil.which("git")
    if w:
        cands.append(w)
    if is_windows():
        cands += [r"C:\Program Files\Git\cmd\git.exe", r"C:\Program Files\Git\bin\git.exe",
                  r"C:\Program Files (x86)\Git\cmd\git.exe"]
    else:
        cands += ["/usr/bin/git", "/usr/local/bin/git", "/opt/homebrew/bin/git"]
    for c in cands:
        if not Path(c).exists():
            continue
        code, out, _ = run_cmd([c, "--version"], timeout=30)
        if code == 0 and "git version" in out.lower():
            _GIT = [c]
            return c
    raise SystemExit("cannot find an executable `git` (check App Control restrictions)")


def run_cmd(args: list[str], cwd: Path | None = None, timeout: int | None = None,
            env: dict | None = None) -> tuple[int, str, str]:
    """Run a command and return (exit code, stdout, stderr)."""
    full_env = dict(os.environ)
    if env:
        full_env.update(env)
    try:
        p = subprocess.run(args, cwd=str(cwd) if cwd else None, capture_output=True,
                           text=True, encoding="utf-8", errors="replace",
                           timeout=timeout, env=full_env)
        return p.returncode, p.stdout or "", p.stderr or ""
    except FileNotFoundError as e:
        return 127, "", f"not found: {e}"
    except PermissionError as e:
        return 126, "", f"permission denied (App Control?): {e}"
    except OSError as e:
        # WinError 193 (a shim CreateProcess cannot run) is an OSError, not FileNotFoundError
        return 126, "", f"cannot run {args[0]}: {e}"
    except subprocess.TimeoutExpired:
        return 124, "", f"timeout after {timeout}s"


def read_version(cmd: str) -> str:
    code, out, err = run_cmd([cmd, "--version"], timeout=60)
    txt = (out or err).strip().splitlines()
    return txt[0] if txt else f"exit={code}"


# ---------- EGM report parsing ----------

SEV_BLOCK = re.compile(r"^#+\s*.*\b(blockers?|bloqueantes?)\b", re.I)
SEV_MAJOR = re.compile(r"^#+\s*.*\b(majors?|mayor(?:es)?)\b", re.I)
SEV_NIT = re.compile(r"^#+\s*.*\b(nits?|menor(?:es)?)\b", re.I)
# "### B1. Title", "### M12: Title": one heading per finding under a severity heading
FINDING_HEADING = re.compile(r"^(#+)\s*[A-Za-z]{1,2}-?\d+[.:)\s]")
BULLET = re.compile(r"^\s*(?:[-*]|\d+[.)])\s+(.*\S)")
TABLE_ROW = re.compile(r"^\s*\|(.+)\|\s*$")
TABLE_SEP = re.compile(r"^\s*\|[\s:|-]+\|\s*$")


def _row_text(line: str) -> str | None:
    """Return the action text of an EGM table row or of a bullet line."""
    m = BULLET.match(line)
    if m:
        return m.group(1).strip()
    if TABLE_SEP.match(line):
        return None
    m = TABLE_ROW.match(line)
    if m:
        cells = [c.strip() for c in m.group(1).split("|")]
        cells = [c for c in cells if c and not set(c) <= set("-: ")]
        if not cells:
            return None
        # the first cell is usually the id (A1); the action is the next long cell
        for c in cells:
            if len(c) > 3:
                return c
        return cells[0]
    return None


def parse_consolidated(report: Path) -> dict:
    """Extract verdict and counts from the EGM consolidated report (free form: bullets or tables)."""
    out: dict[str, Any] = {"meets_standard": None, "blockers": [], "majors": 0, "nits": 0, "verdict": ""}
    if not report or not report.exists():
        return out
    text = report.read_text(encoding="utf-8", errors="replace")
    lines = text.splitlines()
    section = None
    section_level = 0
    in_table = False
    for line in lines:
        finding = FINDING_HEADING.match(line)
        if finding and section and len(finding.group(1)) > section_level:
            # one subheading per finding (what the Codex review writes): each one is an item
            if section == "blockers":
                out["blockers"].append(line.lstrip("# ").strip()[:300])
            elif section == "majors":
                out["majors"] += 1
            else:
                out["nits"] += 1
            in_table = False
            continue
        hashes = len(line) - len(line.lstrip("#")) if line.startswith("#") else 0
        for name, rx in (("blockers", SEV_BLOCK), ("majors", SEV_MAJOR), ("nits", SEV_NIT)):
            if rx.match(line):
                section, section_level, in_table = name, hashes, False
                break
        else:
            if line.startswith("#"):
                section, section_level, in_table = None, 0, False
                continue
        if line.startswith("#"):
            continue
        if not section:
            continue
        is_table = bool(TABLE_ROW.match(line))
        if is_table and not in_table:
            in_table = True
            continue  # table header
        row = _row_text(line)
        if not row:
            if line.strip() == "" and in_table:
                in_table = False
            continue
        if section == "blockers":
            out["blockers"].append(row[:300])
        elif section == "majors":
            out["majors"] += 1
        else:
            out["nits"] += 1
    for i, line in enumerate(lines[:60]):
        low = line.lower()
        if "veredicto" in low or "verdict" in low:
            out["verdict"] = line.strip("# *:")[:400]
            if line.startswith("#"):
                # a bare "## Verdict" heading: the verdict is the first sentence under it
                for nxt in lines[i + 1:i + 8]:
                    if nxt.strip() and not nxt.startswith("#"):
                        out["verdict"] = nxt.strip(" *:")[:400]
                        break
            break
    blob = text[:4000].lower()
    NEGATIVE = ("no cumple", "no se cumple", "does not meet", "doesn't meet",
                "not meet the standard", "fails the standard", "non-compliant")
    if any(t in blob for t in NEGATIVE) or out["blockers"]:
        out["meets_standard"] = False
    elif "cumple" in blob or "meets the standard" in blob or "compliant" in blob:
        out["meets_standard"] = True
    return out


def find_report(artifact_dir: Path, pattern: str = "consolidated_review_report.md") -> Path | None:
    if not artifact_dir.exists():
        return None
    if any(ch in pattern for ch in "*?["):
        hits = sorted(artifact_dir.glob(pattern), key=lambda p: p.stat().st_mtime, reverse=True)
        return hits[0] if hits else None
    exact = artifact_dir / pattern
    if exact.exists():
        return exact
    cands = sorted(artifact_dir.glob("*report*.md"), key=lambda p: p.stat().st_mtime, reverse=True)
    return cands[0] if cands else None
