"""Per-step execution policy: a shell is a capability granted by the person, not by a cloned repository."""
from __future__ import annotations

import sys

from .config import Config

# These steps run Spec Kit scripts on disk. They need an explicit shell grant. Read-only review/drift do not.
SHELL_STEPS = frozenset({
    "specify", "constitution", "plan", "tasks", "analyze", "checklist", "clarify", "converge",
    "revise", "reconcile", "brainstorm", "draft",
})


class ShellPolicyError(SystemExit):
    """Exit 3 before an agent is launched when a step needs a shell without consent."""

    def __init__(self, kind: str):
        super().__init__(3)
        self.kind = kind
        self.message = (
            f"`{kind}` needs a shell for its Spec Kit scripts, but shell access is opt-in. "
            f"Run with `--allow-shell {kind}` for this execution, or `speckfish config allow_shell={kind}` "
            "to save the exact step kind in ~/.speckfish/shell.json. A repository cannot enable it."
        )

    def __str__(self) -> str:
        return self.message


def requires_shell(kind: str) -> bool:
    return kind in SHELL_STEPS


def permission_source(cfg: Config) -> str:
    return str(getattr(cfg, "permission_source", None) or getattr(cfg, "permissions_source", "auto"))


def shell_allowed(cfg: Config, kind: str) -> bool:
    if kind == "implement":
        return True
    if cfg.permissions == "open" and permission_source(cfg) == "user":
        return True
    return kind in getattr(cfg, "allowed_shell", frozenset())


def require_shell(cfg: Config, kind: str) -> bool:
    """Return True when this step may use a shell; prompt interactively, otherwise fail closed."""
    if not requires_shell(kind) or shell_allowed(cfg, kind):
        return requires_shell(kind)
    if sys.stdin.isatty() and sys.stderr.isatty():
        print(f"`{kind}` needs a shell for its Spec Kit scripts. It will run with the shell outside "
              "its sandbox; this is not a sandboxed execution.", file=sys.stderr)
        try:
            answer = input(f"Allow shell for `{kind}` for this run? [y/N] ").strip().lower()
        except EOFError:
            answer = ""
        if answer in ("y", "yes", "s", "si", "sí"):
            cfg.allowed_shell = frozenset(set(cfg.allowed_shell) | {kind})
            return True
    raise ShellPolicyError(kind)


def shell_grant_line(kind: str) -> str:
    return (f"shell enabled for `{kind}` (Spec Kit scripts; no sandbox). "
            "Only the project and the current run artifacts are intended to be used.")
