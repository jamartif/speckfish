# speckfish 🐟

**Headless orchestrator for [Spec Kit](https://github.com/github/spec-kit) + [Elephant-Goldfish Model (EGM)](https://github.com/google/elephant-goldfish-model) over agent CLIs.**

[![tests](https://github.com/jamartif/speckfish/actions/workflows/tests.yml/badge.svg)](https://github.com/jamartif/speckfish/actions/workflows/tests.yml)
[![release](https://github.com/jamartif/speckfish/actions/workflows/release.yml/badge.svg)](https://github.com/jamartif/speckfish/releases)
[![python](https://img.shields.io/badge/python-3.10%2B-blue)](pyproject.toml)
[![license](https://img.shields.io/badge/license-MIT-green)](LICENSE)

`speckfish` turns the "specify, plan, review with Goldfish" loop into commands you can run from a
terminal or from CI. One agent subprocess per step, per-run artifacts, a machine-readable verdict and
exit codes you can automate against.

![speckfish flow](docs/flow.svg)

```bash
speckfish go "a task CLI in Python" --stack "stdlib only"
```

## Contents

- [Quick start](#quick-start)
- [The flow at a glance](#the-flow-at-a-glance)
- [Install](#install)
- [Usage](#usage)
- [Security](#security)
- [Development](#development)
- [License](#license)
- [Full command reference](docs/commands.md)

## Why it exists

- **Spec Kit** produces `spec.md` and `plan.md`, but nobody reviews them with a critical eye.
- **EGM** reviews with clean-context "goldfish" subagents, but its flow is interactive.
- `speckfish` joins both and runs them non-interactively, keeping every artifact the agent writes.

It also remembers what ran, what it cost, which tasks are proven and what still needs a person.
Claude Code is verified end-to-end; Copilot CLI is supported for `implement`; Codex runs with a sandbox
profile chosen per step.

## Quick start

```bash
uv tool install "speckfish[tui] @ git+https://github.com/jamartif/speckfish"
cd my-project
speckfish go "a task CLI in Python" --stack "stdlib only"
```

`speckfish` on its own opens a full-screen console: it offers to set the project up (git, Spec Kit and
EGM), asks which agent CLI to use, and then accepts every command from the CLI plus a few shortcuts.
The first run looks like this:

![The setup wizard lists the installed agent CLIs and asks for a fallback agent](docs/screenshots/01-wizard.png)

In a pipe or in CI, `speckfish` prints the usage instead, so scripts keep working. The full console
guide, including the editor, the live progress line and the pickers, is in
[docs/commands.md](docs/commands.md#running-and-watching-a-step).

## The flow at a glance

1. **`init`** prepares git, `.specify/` and EGM in `vendor/`.
2. **`constitution`** writes the project principles to `.specify/memory/constitution.md`.
3. **`specify`** turns an idea or a brief into `specs/NNN-slug/spec.md`.
4. **`plan`** writes `plan.md`, `research.md`, `data-model.md` and `contracts/`.
5. **`tasks`** turns the plan into `tasks.md`.
6. **`review`** runs the Goldfish review and records the verdict.
7. **`implement`** writes code and tests, one feature at a time.
8. **`drift`** compares the documents with the code that now exists.
9. **`report`** prints the findings in the terminal.

`clarify` is optional and sits before `plan`; `analyze`, `checklist` and `converge` are optional
consistency checks after `tasks`; `brainstorm` and `draft` are optional before `specify`, when the input
is a vague idea. `go` runs or resumes the whole chain.

| Step | Needs | Why it is there |
|---|---|---|
| `clarify` | `spec.md` | Headless it cannot answer, so it writes `questions.md` with each question and the default it assumed. Read it before planning. |
| `tasks` | `plan.md` | Run it before the review: the reviewer can judge whether the plan's promises have tasks. |
| `review` | `plan.md` (+ `tasks.md`) | The plan is where technical decisions exist to be criticised. |
| `implement` | `tasks.md` | Writes code, one feature at a time, gated behind `--yes`. |
| `drift` | documents and code | It compares what the documents promise with what exists. After implement, never before. |

Every step runs as its own subprocess, so the agent never drags context from the previous step. A review
that finds blockers can be fixed and reviewed again; a review only counts while the design has not
changed since it ran.

## Install

```bash
# with uv (recommended). The [tui] extra adds the / menu, completion and the arrow-key pickers
uv tool install "speckfish[tui] @ git+https://github.com/jamartif/speckfish"

# or with pipx
pipx install "speckfish[tui] @ git+https://github.com/jamartif/speckfish"

# or from a clone
git clone https://github.com/jamartif/speckfish && cd speckfish
uv venv && uv pip install -e ".[tui]"
```

Without `[tui]` everything still works with plain numbered prompts. To update, run the same command again
with `--force`. Prebuilt wheels and sdists are attached to every release on
[GitHub](https://github.com/jamartif/speckfish/releases).

Requirements: Python 3.10 or newer, plus the agent CLI you intend to use:

| Harness | Install | Login |
|---|---|---|
| Claude Code | `npm i -g @anthropic-ai/claude-code` | `claude` (once) |
| Copilot CLI | `npm i -g @github/copilot` | `copilot login` |
| Codex CLI | `npm i -g @openai/codex` | `codex login` |

Spec Kit is discovered automatically: `specify` is used when it works and, if a Windows policy blocks
it, `speckfish` falls back to `uv tool run --from specify-cli specify`. If a managed Windows machine
blocks the unsigned `speckfish.exe` launcher, see
[Windows launcher blocked by Device Guard](docs/commands.md#windows-launcher-blocked-by-device-guard).

`speckfish init` installs Spec Kit skills for every installed agent CLI. EGM is independent: it is one
plugin mounted from `vendor/egm`, so the review works with any harness.

## Usage

### The short way: `go`

```bash
speckfish go "a task CLI in Python" --stack "stdlib only"   # idea -> specs -> plans -> tasks -> review/revise
speckfish go @brief.md --budget 30                           # long briefs are split into features
speckfish go --implement --yes                               # resume, write the code and check drift
speckfish go --feature 002                                   # advance only that existing feature
speckfish status                                             # where every feature stands and what is next
speckfish next                                               # run only the one step the current feature needs
speckfish revise --max-rounds 2                              # review -> fix blockers -> review again
```

`go` is resumable: it works out what is missing from `specs/` and from earlier runs, so the same command
starts a project and continues it later. With `--implement` it implements in chunks (default 5 tasks),
checks drift and converges if the code diverged. `--jobs N` advances up to N independent design features
concurrently; `--jobs` above 1 is refused with `--implement` or `--review-chunks` because their risk
snapshot covers the whole repository.

`go --feature 002` accepts a number, directory name or path and runs the chain only for that existing
feature, leaving the other folders under `specs/` untouched. It cannot be combined with a new
description. Exit codes: `0` clean, `1` blockers left after the rounds, `2` a step failed, `3` quota,
credentials or budget.

### Interactive console

`speckfish` with no arguments opens the console (`speckfish shell` does the same). Every `/command` is
the same subcommand you would type in the shell, so the menu and completion are generated from the CLI's
own parser.

| In the console | What it does |
|---|---|
| `/go` - `/specify` - `/plan` - `/tasks` - `/constitution` | Spec Kit steps; `/go` takes an idea to a reviewed design |
| `/go --feature 002` | advance only one existing feature |
| `/use [feature]` | show or switch the active feature |
| `/implement --all` | implement every pending feature in order |
| `/review` - `/revise` - `/drift` - `/analyze` - `/clarify` | verify the design and the code |
| `/feature [NAME]` | choose the active feature with a picker or by name/number |
| `/harness [NAME]` - `/model [NAME]` - `/verbose [on\|off]` | agent, model and progress detail |
| `/status` - `/features` - `/runs` - `/report` - `/doctor` - `/config` | inspection |
| `/clear` - `/help` - `/exit` | housekeeping (`Ctrl+D` also leaves) |

A line that does not start with `/` is treated as an idea and offered as `/go <idea>`. `Ctrl+C` stops
the running step. `/harness` and `/model` last for the session unless you add `--save`.

### Brownfield projects

For a repository that already exists, initialise it once, write the principles, and let `go` work from
there:

```bash
cd existing-project
speckfish init
speckfish constitution @docs/constitution.md
speckfish go
```

`speckfish go` without a description resumes the features already under `specs/`. If they were created
by Spec Kit directly, `speckfish go --feature 003` limits the run to that feature. `speckfish use`
shows the list and changes the active feature without running a step.

### Step by step

```bash
speckfish doctor                    # environment, harness, specify and EGM
speckfish init                      # git init + specify init + clone EGM into vendor/egm
speckfish constitution "tests first, no hidden state"
speckfish specify "a JSON task CLI"
speckfish plan "Python 3.12, stdlib only"
speckfish tasks
speckfish analyze
speckfish clarify
speckfish review
speckfish implement --yes           # destructive: writes code and tests
speckfish drift
speckfish report
```

`implement` is the only destructive step: it refuses to run without `--yes`. Every Spec Kit skill is a
subcommand, and a step that fails reports one sentence you can act on instead of the agent's raw output.

### Choose the active feature

Spec Kit works on one feature at a time: the one in `.specify/feature.json`. `plan`, `tasks`, `analyze`,
`checklist`, `converge` and `implement` act on that feature by default.

```bash
speckfish features        # list them, with artifacts and the active one marked
speckfish use 002         # switch the active feature
speckfish use             # list and choose in a terminal (Enter cancels)
speckfish plan "Swift 6" --feature 002
speckfish implement --yes --feature 002
```

`use` with no argument shows a numbered list and marks the active feature. In a terminal it offers a
picker; without a TTY, or with `--json`, it returns the list and the active feature without blocking.
`--feature` accepts a number, a directory name or a path and updates `.specify/feature.json`; a missing
feature fails with the list of what exists.

### Implement every pending feature

```bash
speckfish implement --all --yes
speckfish implement --all --yes --verify --review-chunks
```

`implement --all` walks `specs/` in ascending order, skips features whose tasks are all ticked, warns
about missing or empty `tasks.md`, and stops at the first failure or blocking decision. The summary
shows what was completed before the stop. In the console the command is `/implement --all`.

### Verification, risk and decisions

- A ticked `- [x]` only says the agent believes it is done. A task can carry `check: <command>` and
  `speckfish implement --verify` runs it before and after the chunk, unticking a task whose check fails.
  `speckfish verify` records the checks of every ticked task in `verification.md` and `verify.json`.
- `speckfish risk` classifies a change without an agent: tier 0 docs, tier 1 ordinary code, tier 2 auth,
  payments, migrations, CI, secrets or deployment.
- Every blocker goes to `.speckfish/ledger.jsonl`, an append-only findings ledger with at most three
  review rounds and no repeated finding. Per-scope ids look like `<feature>/<run>/chunk-<n>`.
- `specs/<feature>/decision-queue.md` holds what needs a person. A `blocking` entry parks its tasks;
  only `speckfish decide Q3 --approve|--reject` closes it.
- `implement --review-chunks` reviews each chunk's diff in a clean context, by risk tier, and records
  tier-2 chunks as blocking decisions.

The full mechanics, including the exact verification environment and the ledger rules, are in
[docs/commands.md](docs/commands.md).

### Agent sandboxes

| Harness | What it may do |
|---|---|
| Claude Code | Verified end-to-end. Shell is denied outside `implement` unless that exact step kind is granted with `--allow-shell`. |
| Copilot CLI | Supported for `implement`; other steps reject it because its CLI cannot be scoped per step. |
| Codex CLI | Read-only steps (`analyze`, `audit`, `split`) use `-s read-only`; `review`, `drift`, design and other writing steps use `-s workspace-write`. Every non-`implement` step needs an exact `--allow-shell` grant. Only `implement` uses the no-sandbox bypass, behind `--unsafe` or `config unsafe=true`. |

This is the current Codex policy: `-s read-only` and `-s workspace-write` keep the OS sandbox and
approvals, while `--dangerously-bypass-approvals-and-sandbox` is limited to `implement`. A repository
cannot choose the harness or permissions; those live in `~/.speckfish/`.

### Full reference

The complete command reference, global flags, feature-selection flags, settings, environment variables,
exit codes and worked examples are in **[docs/commands.md](docs/commands.md)**.

## Security

`speckfish` runs agent CLIs that can read your repository and run commands as you, so it limits what they
get and what reaches them. The short version (full model in [SECURITY.md](SECURITY.md)):

- **Shell is opt-in outside `implement`.** Spec Kit steps run with `Bash` and `PowerShell` denied unless
  that exact kind is granted with `--allow-shell` for one run or `config allow_shell=...` in
  `~/.speckfish/shell.json`. A repository's value is ignored.
- **Codex is sandboxed outside `implement`.** Read-only and writing steps keep `-s read-only` or
  `-s workspace-write`; only `implement` needs the explicit unsafe consent.
- **EGM is pinned and trusted by hash.** An EGM that comes with a repository is not loaded until you run
  `speckfish trust`.
- **`@file` stays inside the project** unless you pass `--allow-outside-root`.
- **Secrets stay opt-in.** `config env_allowlist=NAME,PREFIX_*` limits what the agent inherits, and
  `check:` commands get their own minimal allowlist.
- **Logs stay out of git.** `init` adds `.speckfish/` to `.gitignore`, and run artifacts are created with
  restricted permissions on POSIX.
- **The prompt stays out of argv.** Claude and Codex read it from stdin; Copilot reads a `0600` file that
  is removed when the step ends.

For CI or code you do not trust, use a disposable container with no credentials but the agent's own key.

## Development

```bash
uv venv && uv pip install -e ".[dev]"      # pytest, pytest-cov, ruff, mypy, prompt_toolkit, pyyaml
python -m pytest -q --cov=speckfish        # CI requires 80 % coverage
ruff check src tests && mypy
```

The suite is hermetic: no network and no agent CLI is invoked. CI runs it on Ubuntu and Windows, Python
3.10 and 3.12, on every push. `tests/test_e2e_fake_harness.py` runs `go` and `next` through the real CLI,
runner and validators with a fake harness that writes the expected artifacts.

The README screenshots are regenerated with `python docs/screenshots/capture.py` (needs `pyte`, Node with
Playwright, `uv`, `git` and network; the script header explains what is real and what is scripted).

Branch -> pull request -> checks -> squash merge. Details, including how a release is cut, are in
[CONTRIBUTING.md](CONTRIBUTING.md).

## License

MIT. Spec Kit is GitHub's, EGM is Google's (Apache-2.0); this orchestrator does not modify them, it only
invokes them.
