"""Per-step execution policy: a shell is a capability granted by the person, not by a cloned repository."""
from __future__ import annotations

import sys

from .config import Config

# These steps run Spec Kit scripts on disk. They need an explicit shell grant. Read-only review/drift do not.
SHELL_STEPS = frozenset({
    "specify", "constitution", "plan", "tasks", "analyze", "checklist", "clarify", "converge",
    "revise", "reconcile", "brainstorm", "draft",
})
FULL_CHAIN = ("specify", "plan", "tasks", "analyze", "revise")
CODEX_CHAIN = tuple(dict.fromkeys((*FULL_CHAIN, "constitution", "split", "clarify", "checklist",
                                   "review", "reconcile", "fix", "drift", "converge", "brainstorm", "draft")))


class ShellPolicyError(SystemExit):
    """Exit 3 before an agent is launched when a step needs a shell without consent."""

    def __init__(self, kind: str | list[str]):
        super().__init__(3)
        self.kinds = [kind] if isinstance(kind, str) else list(kind)
        requested = ",".join(self.kinds)
        subject = f"`{self.kinds[0]}`" if len(self.kinds) == 1 else "This command"
        self.message = (
            f"{subject} needs shell access for this step, but it is opt-in. "
            f"Run with `--allow-shell {requested}` for this execution, or "
            f"`speckfish config allow_shell={requested}` "
            "to save the exact step kind in ~/.speckfish/shell.json. A repository cannot enable it."
        )

    def __str__(self) -> str:
        return self.message


def requires_shell(kind: str) -> bool:
    return kind in SHELL_STEPS


def requires_shell_access(kind: str, harness_name: str | None = None) -> bool:
    """Whether this harness and kind need an explicit shell grant.

    Spec Kit's script steps need a shell for every harness. Codex also runs its own commands through
    the selected OS sandbox on every non-implement step, so those steps remain opt-in even when the
    step's output is otherwise read-only.
    """
    if kind == "implement":
        return False
    return harness_name == "codex" or requires_shell(kind)


def command_shell_kinds(harness_name: str | None = None) -> tuple[str, ...]:
    """All kinds a command may need, so go/next ask once instead of one step at a time."""
    return CODEX_CHAIN if harness_name == "codex" else FULL_CHAIN


def permission_source(cfg: Config) -> str:
    return str(getattr(cfg, "permission_source", None) or getattr(cfg, "permissions_source", "auto"))


def shell_allowed(cfg: Config, kind: str) -> bool:
    if kind == "implement":
        return True
    if cfg.permissions == "open" and permission_source(cfg) == "user":
        return True
    return kind in getattr(cfg, "allowed_shell", frozenset())


def _ask(prompt: str) -> str:
    """Show a prompt on stderr before blocking on stdin, so redraws cannot hide it until Enter."""
    print(prompt, end="", file=sys.stderr, flush=True)
    return input()


def require_shell(cfg: Config, kind: str, harness_name: str | None = None) -> bool:
    """Return True when this step may use a shell; prompt interactively, otherwise fail closed."""
    needed = requires_shell_access(kind, harness_name)
    if not needed or shell_allowed(cfg, kind):
        return needed
    if sys.stdin.isatty() and sys.stderr.isatty():
        if harness_name == "codex":
            print(f"`{kind}` needs shell access for Codex. Codex runs commands inside its selected "
                  "sandbox, but shell commands are opt-in even there.", file=sys.stderr)
        else:
            print(f"`{kind}` needs a shell for its Spec Kit scripts. It will run with the shell outside "
                  "its sandbox; this is not a sandboxed execution.", file=sys.stderr)
        try:
            answer = _ask(f"Allow shell for `{kind}` for this run? [y/N] ").strip().lower()
        except EOFError:
            answer = ""
        if answer in ("y", "yes", "s", "si", "sí"):
            cfg.allowed_shell = frozenset(set(cfg.allowed_shell) | {kind})
            return True
    raise ShellPolicyError(kind)


def require_command_shell(cfg: Config, kinds: tuple[str, ...] = FULL_CHAIN,
                          harness_name: str | None = None) -> None:
    """Preflight the whole chain once, so go/next do not discover each missing kind one by one."""
    missing = [kind for kind in kinds if not shell_allowed(cfg, kind)]
    if not missing:
        return
    requested = ",".join(missing)
    if sys.stdin.isatty() and sys.stderr.isatty():
        detail = ("Codex runs these commands inside its selected sandbox, but shell access is opt-in."
                  if harness_name == "codex" else "It runs outside a sandbox.")
        print(f"This command needs shell access for: {requested}. {detail}", file=sys.stderr)
        try:
            answer = _ask(f"Allow these step kinds for this run (`--allow-shell {requested}`)? [y/N] ")
        except EOFError:
            answer = ""
        if answer.strip().lower() in ("y", "yes", "s", "si", "sí"):
            cfg.allowed_shell = frozenset(set(cfg.allowed_shell) | set(missing))
            return
    raise ShellPolicyError(missing)


def shell_grant_line(kind: str, harness_name: str | None = None) -> str:
    if harness_name == "codex":
        return (f"shell enabled for `{kind}` (Codex commands still run inside its OS sandbox). "
                "Only the project and the current run artifacts are intended to be used.")
    return (f"shell enabled for `{kind}` (Spec Kit scripts; no sandbox). "
            "Only the project and the current run artifacts are intended to be used.")
