# Security

## Reporting a vulnerability

Please report it privately through GitHub: **Security → Report a vulnerability** on
<https://github.com/jamartif/speckfish/security/advisories/new>. Do not open a public issue for it.
Include the version (`speckfish --version`), the agent CLI you use and the smallest input that reproduces it.

## What speckfish is, from a security point of view

speckfish launches **agent CLIs** (Claude Code, Copilot CLI, Codex) as subprocesses, hands them text, and
reads back files. The agent is what can do harm: it reads your repository and anything you give it, and it can
run commands and write files with *your* permissions. speckfish's job is to give it as little as the step needs
and to avoid feeding it things you did not choose. It is not a sandbox.

**Assume that any text the agent reads can contain instructions** (a pasted issue, a README of a dependency,
a spec written by someone else). That is prompt injection, and no tool can fully prevent it; the defences below
limit what an injected instruction can do.

## What it does

| Risk | Defence | Where |
|---|---|---|
| A non-implement step runs commands | The Claude adapter **denies** `Bash` and `PowerShell` with `--disallowedTools` for `review`, `drift` and every Spec Kit step unless the person granted that exact kind. Codex always needs that grant outside `implement`, even though its commands remain inside the `read-only` or `workspace-write` OS sandbox. `review` and `drift` use `workspace-write` because they must write their reports. A grant is `--allow-shell kind[,kind]` for one run or `config allow_shell=...` in `~/.speckfish/shell.json`; without it the step fails with exit 3 before launching. A repository value is ignored | `execution_policy.py`, `harnesses.py`, `runner.py` |
| A cloned repository chooses the agent, fallback or permissions | `harness`, `fallback` and `permissions` in `.speckfish/config.json` are ignored with a visible note. They are chosen with `--harness`/`--fallback`/`--permissions` for one run, or saved per project under `~/.speckfish`; `Config.save()` never writes them into the repository | `config.py`, `cli.py`, `shell.py` |
| An agent with no sandbox | Only Codex `implement` runs with the sandbox and approvals off; it is **refused** until you accept it: `config unsafe=true` (kept per project in `~/.speckfish/unsafe.json`, never in the repository: an `unsafe` in `.speckfish/config.json` is ignored), `--unsafe` for one run, or `SPECKFISH_UNSAFE=1`. Read-only and design steps keep `-s read-only`/`-s workspace-write` | `runner.run_step`, `runner.run_interactive`, `harnesses.CodexHarness` |
| A repository ships its own EGM plugin (`vendor/egm`, or `egm_root` in `.speckfish/config.json`) | EGM is loaded as a plugin with the agent's permissions, so it must be **trusted**: its content hash has to be in `~/.speckfish/trusted.json`. `init` records the pinned checkout it verified; `speckfish trust` records one you read. Any changed byte revokes it | `trust.py` |
| EGM upstream changes under you | `init` checks out a pinned tag and **verifies its commit**; a moved tag is refused. `init --egm-ref` changes it on purpose | `steps.install_egm` |
| Secrets in the environment reach the agent | Opt-in allowlist (`config env_allowlist=NAME,PREFIX_*` or `SPECKFISH_ENV_ALLOWLIST`): the agent then gets only the basics, its own provider's variables and what you list | `config.agent_env` |
| A `check:` command reads cloud or CI secrets | `verify` starts each check with only system basics and the names in `verify_env_allowlist`; `AWS_*`, `GITHUB_TOKEN`, `SSH_AUTH_SOCK` and provider keys are absent unless the person explicitly allows them. The list is saved in `~/.speckfish/verify-env.json`, never read from the clone. Output is capped at 200 KB and shown commands are stripped of terminal control sequences | `config.verify_env`, `verify.run_check` |
| A repository changes the checks after they were accepted | Consent stores the hash of the exact ordered `check:` list. A changed or added check asks again; `--yes` accepts that run only and does not update the hash. An agent that edits a check outside the current chunk fails the step before measurement | `config.verify_consent`, `verify.ensure_consent`, `flow._implement_chunk` |
| The reviewed agent changes the findings ledger or closes a finding | `.speckfish/ledger.jsonl` is snapshotted before every agent step and restored if it changed; the step fails if restoration cannot be verified. Human outcomes live in `~/.speckfish/ledger-decisions.json` (mode `0600`) and are accepted only from a confirmed TTY session. `by: human` in the repository ledger is ignored | `ledger.snapshot`, `ledger.restore_if_changed`, `cli._confirm_human_decision` |
| The agent edits the human journal or an interactive decision queue | `ledger-decisions.json` is snapshotted around both `run_step` and `run_interactive`; the latter also snapshots every `decision-queue.md`. Any edit is restored, and the step fails with a clear error. The shared journal uses an OS-owned `flock`/`msvcrt.locking` lock across projects | `ledger.decisions_lock`, `ledger.decisions_snapshot`, `ledger.restore_decisions_if_changed`, `runner.run_step`, `runner.run_interactive` |
| `@file` sends a file you did not mean to | `@file` only reads inside the project (symlinks resolved); `--allow-outside-root` overrides it. The content is fenced with a random delimiter and labelled as data | `prompts.read_input` |
| The prompt is visible to other users (`ps`) | Claude takes the prompt on **stdin**, not in argv | `harnesses.ClaudeHarness` |
| Run logs hold full transcripts and end up in git | `init` adds `.speckfish/` (and `vendor/egm/`) to `.gitignore`; `doctor` warns when it is not ignored | `steps.ensure_gitignore` |
| Run logs, prompts and evidence are readable by other local users | On POSIX, `.speckfish` and its run folders are created `0700`; logs, prompts, state, result, metadata, evidence and atomic temporaries are opened `0600` before writing. Windows has no POSIX mode bits: it relies on the owner ACL of the directories and files | `store.secure_dir`, `store.secure_open`, `store.write_json_atomic`, `runner.execute` |
| A pasted description runs in a shell (VS Code tasks) | The generated tasks use `"type": "process"`: each argument is passed untouched | `editors.tasks_json` |
| Supply chain of the project itself | GitHub Actions pinned to commit SHAs, least-privilege `permissions`, Dependabot, and build provenance attestations on releases | `.github/` |

## What it does not do

- **`--allow-shell` is not a sandbox.** `implement` has the shell it needs to build and test code. Other
  Spec Kit steps require the exact-kind opt-in described above; once granted, the scripts run as your user
  with your filesystem and network, outside an isolation layer. Codex is the exception: its commands still
  run inside `-s read-only` or `-s workspace-write`. A native/container sandbox for Claude's scripts is future
  work, not something this flag pretends to provide.
- **Copilot is limited to `implement`.** Its CLI always runs with `--allow-all-tools --allow-all-paths`,
  so `review`, `drift`, `split` and other non-implement steps reject it with exit 3; a fallback to Copilot in
  one of those steps is rejected too. Codex can run those steps, but each non-`implement` kind needs an exact
  shell grant and stays inside its read-only or workspace-write OS sandbox.
- **The allow-list is not a restriction.** Verified with the real Claude CLI: `--allowedTools` only
  pre-approves; what actually removes a tool is a deny rule. Do not rely on narrowing `Bash(...)` patterns.
- It does not inspect what the agent writes. Review the diff of `implement` like any other change.

## Running it in CI or on code you do not trust

1. Use a **disposable container or VM** with no credentials other than the agent's own API key.
2. Do not give the job a `GITHUB_TOKEN` with write access, deploy keys or cloud credentials. If an agent step
   needs the token, scope it to that job.
3. Set `SPECKFISH_ENV_ALLOWLIST` so the agent inherits only what it needs, and `SPECKFISH_UNSAFE=1` only if
   you really use Codex `implement`.
4. `speckfish trust` in the job *after* you have pinned or reviewed the EGM you want, or let `speckfish init`
   install the pinned one. `SPECKFISH_TRUST_ALL=1` switches the check off and is meant for that same disposable
   container.
5. Never run `speckfish` with `--allow-outside-root` on input you did not write.
6. Keep `permissions=scoped` (the default).

## Supported versions

Only the latest release receives fixes.
