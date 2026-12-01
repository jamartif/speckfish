"""How risky a change is, decided by the change itself and never by the agent (PLAN.md, phase 5.1).

    0  only docs and text            no review
    1  ordinary code                 one fresh-context review of the chunk (5.4)
    2  auth, payments, migrations,   a review AND a `blocking` entry in the decision queue:
       CI, secrets, deployment       a person approves

The tier comes from the paths a change touched and the lines it added. Nothing the prompt, the task text or
the agent says can lower it; `config risk_paths` can only add tier-2 patterns. Tables are short on purpose:
a table that flags everything is a table nobody reads.
"""
from __future__ import annotations

import difflib
import fnmatch
import re
import subprocess as sp
from dataclasses import dataclass, field
from pathlib import Path, PurePosixPath

DOC, CODE, SENSITIVE = 0, 1, 2

_DOC_SUFFIXES = {".md", ".markdown", ".txt", ".rst"}
_DOC_DIRS = {"docs", "doc"}

# Words that make a path sensitive when they are a whole word of a folder or file name:
# `auth_service.py`, `AuthService.cs`, `src/payments/x.ts`; never `author.py` or `authority.go`.
_SENSITIVE_WORDS = {
    "auth": {"auth", "authn", "authz", "authentication", "authorization", "login", "logout", "signin",
             "signup", "session", "sessions", "password", "passwords", "passwd", "oauth", "oidc", "saml",
             "jwt", "sso"},
    "payments": {"payment", "payments", "billing", "checkout", "stripe", "paypal", "braintree",
                 "invoice", "invoices"},
    "migrations": {"migration", "migrations", "migrate", "alembic"},
    "secrets": {"secret", "secrets", "credential", "credentials"},
    "deployment": {"deploy", "deployment", "deployments", "terraform", "helm", "kubernetes", "k8s"},
}
# whole-path patterns (matched against the lower-case posix path)
_SENSITIVE_GLOBS = {
    "ci": [".github/workflows/*", ".github/actions/*", ".gitlab-ci.yml", ".circleci/*", ".travis.yml",
           "jenkinsfile", "azure-pipelines*.yml", ".buildkite/*", "bitbucket-pipelines.yml"],
    "secrets": [".env", ".env.*", "*.pem", "*.key", "*.p12", "*.pfx", "id_rsa", "id_ed25519"],
    "deployment": ["dockerfile", "dockerfile.*", "docker-compose*.y*ml", "compose.y*ml", "procfile",
                   "serverless.y*ml", "*.tf"],
}
_TEMPLATE_ENV = re.compile(r"\.(example|sample|template|dist)$", re.I)

# lines a change added that make it sensitive wherever they are written
_CONTENT = [
    ("password hashing", re.compile(
        r"\b(bcrypt|argon2|scrypt|pbkdf2\w*|hashpw|make_password|check_password\w*|generate_password_hash"
        r"|check_password_hash)\b", re.I)),
    ("session cookie", re.compile(r"set[-_]?cookie|session[-_]?cookie|\bhttponly\b|\bsamesite\b", re.I)),
    ("token signing", re.compile(r"\bjwt\.(encode|decode)\b|\bjsonwebtoken\b|\bsign_?jwt\b", re.I)),
    ("secret assigned", re.compile(
        r"\b(api[_-]?key|secret([_-]?key)?|client[_-]?secret|private[_-]?key|access[_-]?token"
        r"|auth[_-]?token|password)\b[\"']?\s*[:=]\s*[\"'][^\"'\s]{8,}[\"']", re.I)),
    ("key material", re.compile(
        r"AKIA[0-9A-Z]{16}|-----BEGIN [A-Z ]*PRIVATE KEY-----|\bghp_[A-Za-z0-9]{20,}|\bsk-[A-Za-z0-9]{20,}")),
    ("schema change", re.compile(r"\b(alter|drop)\s+table\b", re.I)),
]
_WORD = re.compile(r"[A-Z]+(?![a-z])|[A-Z]?[a-z]+|\d+")
_MAX_FILE = 400_000


@dataclass
class Risk:
    tier: int = DOC
    reasons: list[dict] = field(default_factory=list)       # [{path, why, tier}], the ones that raised it

    def to_dict(self) -> dict:
        return {"tier": self.tier, "label": LABELS[self.tier], "reasons": self.reasons}


LABELS = {DOC: "docs only", CODE: "code", SENSITIVE: "sensitive"}


def _posix(path: str) -> str:
    p = path.replace("\\", "/")
    return p[2:] if p.startswith("./") else p


def is_doc(path: str) -> bool:
    p = PurePosixPath(_posix(path))
    return p.suffix.lower() in _DOC_SUFFIXES or any(part.lower() in _DOC_DIRS for part in p.parts[:-1])


def is_test(path: str) -> bool:
    """Tests change what is checked, not what runs in production: tier 1 whatever they are named after."""
    p = PurePosixPath(_posix(path))
    name = p.name.lower()
    return (any(part.lower() in ("tests", "test", "__tests__") for part in p.parts[:-1])
            or name.startswith("test_") or ".test." in name or ".spec." in name
            or p.stem.lower().endswith(("_test", "_spec", "tests")))


def _words(part: str) -> set[str]:
    stem = part.rsplit(".", 1)[0] if "." in part.strip(".") else part
    return {w.lower() for w in _WORD.findall(stem)} | {w.lower() for w in re.split(r"[^A-Za-z0-9]+", stem) if w}


def path_reason(path: str, extra: tuple[str, ...] = ()) -> str | None:
    """Why a path alone is tier 2 (None: it is not). `extra` are the project's own `risk_paths`."""
    p = _posix(path)
    low = p.lower()
    name = PurePosixPath(low).name
    for pat in extra:
        pat = pat.strip().lower()
        if not pat:
            continue
        if (pat.endswith("/") and (low.startswith(pat) or f"/{pat}" in f"/{low}")) \
                or fnmatch.fnmatchcase(low, pat) or ("/" not in pat and fnmatch.fnmatchcase(name, pat)):
            return f"matches risk_paths `{pat}`"
    if is_doc(p):
        return None
    if is_test(p):
        return None
    for kind, globs in _SENSITIVE_GLOBS.items():
        for g in globs:
            if fnmatch.fnmatchcase(low, g) or fnmatch.fnmatchcase(name, g):
                if kind == "secrets" and _TEMPLATE_ENV.search(name):
                    continue                             # .env.example holds no secret
                return {"ci": "CI configuration", "secrets": "secrets or .env",
                        "deployment": "deployment"}[kind]
    for part in PurePosixPath(p).parts:
        words = _words(part)
        for kind, vocab in _SENSITIVE_WORDS.items():
            hit = words & vocab
            if hit:
                return f"{kind}: `{sorted(hit)[0]}` in the path"
    return None


def content_reason(path: str, added: list[str]) -> str | None:
    """Why the lines a change added are tier 2 wherever they live (docs and tests are exempt)."""
    if is_doc(path) or is_test(path):
        return None
    for line in added:
        for label, rx in _CONTENT:
            if rx.search(line):
                return f"{label} in added lines"
    return None


def classify(changes: dict[str, list[str]], extra: tuple[str, ...] = ()) -> Risk:
    """{path: added lines} -> Risk. An empty change is tier 0: there is nothing to review."""
    risk = Risk()
    for path, added in sorted(changes.items()):
        why = path_reason(path, extra) or content_reason(path, added)
        if why:
            risk.reasons.append({"path": path, "why": why, "tier": SENSITIVE})
            risk.tier = SENSITIVE
        elif not is_doc(path):
            risk.tier = max(risk.tier, CODE)
    return risk


def extra_patterns(cfg) -> tuple[str, ...]:
    return tuple(x.strip() for x in (getattr(cfg, "risk_paths", "") or "").split(",") if x.strip())


# ---------------- what changed: contents compared with a point in the past ----------------

def _git(root: Path, *args: str) -> str | None:
    from .config import find_git
    try:
        p = sp.run([find_git(), *args], cwd=str(root), capture_output=True, timeout=60)
    except (OSError, sp.SubprocessError, SystemExit):
        return None
    return p.stdout.decode("utf-8", errors="replace") if p.returncode == 0 else None


def _head(root: Path) -> str | None:
    out = _git(root, "rev-parse", "--verify", "-q", "HEAD")
    return out.strip() if out else None


def _show(root: Path, ref: str | None, path: str) -> str:
    if not ref:
        return ""
    return _git(root, "show", f"{ref}:{path}") or ""


def _read(root: Path, path: str) -> str:
    try:
        data = (Path(root) / path).read_bytes()
    except OSError:
        return ""
    if b"\0" in data[:8000] or len(data) > _MAX_FILE:
        return ""                                        # binary or huge: not reviewable as text
    return data.decode("utf-8", errors="replace")


def _dirty_paths(root: Path) -> list[str] | None:
    from .workspace import _git_porcelain, _porcelain_path
    if _git(root, "rev-parse", "--is-inside-work-tree") is None:
        return None                                      # not a repository: "nothing changed" would be a guess
    lines = _git_porcelain(root)
    return None if lines is None else sorted({_porcelain_path(ln) for ln in lines})


@dataclass
class Baseline:
    """The tree before a chunk: HEAD and the text of every file that was already modified.

    The chunk's own diff is what changed against this, so work that was already in the tree is not
    reviewed (or blamed) as if the chunk had written it.
    """
    root: Path
    head: str | None
    dirty: dict[str, str]
    snapshot: dict | None


def capture(root: Path) -> Baseline | None:
    from .workspace import git_snapshot
    paths = _dirty_paths(root)
    if paths is None:
        return None
    return Baseline(Path(root), _head(root), {p: _read(root, p) for p in paths}, git_snapshot(root))


def _unified(path: str, old: str, new: str) -> tuple[str, list[str]]:
    lines = list(difflib.unified_diff(old.splitlines(keepends=True), new.splitlines(keepends=True),
                                      f"a/{path}", f"b/{path}", n=3))
    added = [ln[1:].rstrip("\r\n") for ln in lines if ln.startswith("+") and not ln.startswith("+++")]
    text = "".join(ln if ln.endswith("\n") else ln + "\n" for ln in lines)
    return text, added


def diff_since(base: Baseline) -> dict[str, dict] | None:
    """{path: {"diff": unified diff, "added": [added lines]}} for what changed since `base` (None: unknown)."""
    from .workspace import _porcelain_path, git_snapshot
    root = base.root
    now = git_snapshot(root)
    if now is None:
        return None
    before = base.snapshot or {}
    paths = {_porcelain_path(k) for k, v in now.items() if before.get(k, "~") != v}
    paths |= {_porcelain_path(k) for k in before if k not in now}         # reverted or committed since
    head = _head(root)
    if head and head != base.head:
        out = _git(root, "diff", "--name-only", base.head, head) if base.head else ""
        paths |= {p.strip() for p in (out or "").splitlines() if p.strip()}
    result: dict[str, dict] = {}
    for p in sorted(paths):
        old = base.dirty[p] if p in base.dirty else _show(root, base.head, p)
        new = _read(root, p)
        if old == new:
            continue
        text, added = _unified(p, old, new)
        result[p] = {"diff": text, "added": added}
    return result


def diff_against(root: Path, ref: str | None) -> dict[str, dict] | None:
    """The working tree against `ref` (default HEAD): committed-after-ref changes and uncommitted ones."""
    root = Path(root)
    ref = ref or _head(root)
    paths = _dirty_paths(root)
    if paths is None:
        return None
    if ref:
        if _git(root, "rev-parse", "--verify", "-q", f"{ref}^{{commit}}") is None:
            raise SystemExit(f"unknown git ref: {ref}")
        out = _git(root, "diff", "--name-only", ref) or ""
        paths = sorted(set(paths) | {p.strip() for p in out.splitlines() if p.strip()})
    result: dict[str, dict] = {}
    for p in paths:
        old, new = _show(root, ref, p), _read(root, p)
        if old == new:
            continue
        text, added = _unified(p, old, new)
        result[p] = {"diff": text, "added": added}
    return result


def classify_diff(changes: dict[str, dict], extra: tuple[str, ...] = ()) -> Risk:
    return classify({p: c["added"] for p, c in changes.items()}, extra)


def render(risk: Risk) -> str:
    lines = [f"risk tier {risk.tier} ({LABELS[risk.tier]})"]
    lines += [f"  {r['path']}: {r['why']}" for r in risk.reasons]
    return "\n".join(lines)


__all__ = ["CODE", "DOC", "SENSITIVE", "Baseline", "Risk", "capture", "classify", "classify_diff",
           "content_reason", "diff_against", "diff_since", "extra_patterns", "is_doc", "is_test",
           "path_reason", "render"]
