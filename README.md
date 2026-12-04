# speckfish 🐟

**Headless orchestrator for [Spec Kit](https://github.com/github/spec-kit) + [Elephant-Goldfish Model (EGM)](https://github.com/google/elephant-goldfish-model) over agent CLIs.**

[![tests](https://github.com/jamartif/speckfish/actions/workflows/tests.yml/badge.svg)](https://github.com/jamartif/speckfish/actions/workflows/tests.yml)
[![release](https://github.com/jamartif/speckfish/actions/workflows/release.yml/badge.svg)](https://github.com/jamartif/speckfish/releases)
[![python](https://img.shields.io/badge/python-3.10%2B-blue)](pyproject.toml)
[![license](https://img.shields.io/badge/license-MIT-green)](LICENSE)

`speckfish` turns the "specify → plan → review with Goldfish" loop into commands you can run
from a terminal or from CI. One agent subprocess per step, per-run artifacts, a
machine-readable verdict and exit codes you can automate against.

![speckfish flow: discover (optional) → specify → verify with goldfish subagents → ship](docs/flow.svg)

```
speckfish pipeline "a task CLI in Python" --stack "stdlib only" --gate
```

## Quick start

```bash
uv tool install "speckfish[tui] @ git+https://github.com/jamartif/speckfish"
cd my-project
speckfish
```

`speckfish` on its own opens a **console that takes the whole terminal** (like `vim` or `less`: when you leave,
your terminal is exactly as it was). The first time it offers to set the project up (git, Spec Kit and EGM) and
asks which agent CLI to use:

![The setup wizard lists the installed agent CLIs and asks for a fallback agent](docs/screenshots/01-wizard.png)

When it is done the screen is cleared and you are at the prompt. Type `/` for the menu, or press Enter to run the
step speckfish suggests next. The bar at the bottom always shows where you are and what comes next:

![A clean console with the setup result and the status bar](docs/screenshots/02-ready.png)

![Typing / opens a menu of every command with a one-line description](docs/screenshots/03-menu.png)

> **About the screenshots.** They are real runs of speckfish in a real terminal (110×32): the wizard, `specify
> init`, the pinned EGM checkout, the menus and the result parsing are all the real code. The *agent* is a
> scripted stand-in that plays a short fixed session, so the images cost nothing, need no login and look the same
> every time. Regenerate them with `python docs/screenshots/capture.py`.

## The flow at a glance

```mermaid
flowchart LR
    O["(optional) brainstorm / draft<br/><small>only when the input is a vague idea</small>"] -.-> SPEC
    INIT["1 · init<br/><small>git · .specify · EGM in vendor/</small>"] --> CONST
    CONST["2 · constitution<br/><small>@template.md</small>"] --> SPEC["3 · specify<br/><small>--split · --inventory-only · --only</small>"]
    SPEC --> PLAN["4 · plan<br/><small>--feature · --all-features</small>"]
    PLAN --> TASKS["5 · tasks<br/><small>also analyze / checklist / clarify</small>"]
    TASKS --> REV{"6 · review<br/><small>goldfish review of the plan</small>"}
    REV -->|"blockers → exit 1"| FIX["fix the plan"] --> REV
    REV -->|"no blockers"| IMPL["7 · implement<br/><small>code + tests, one feature</small>"]
    IMPL --> DRIFT["8 · drift<br/><small>design vs the code that now exists</small>"]
    DRIFT --> REP["9 · report<br/><small>the findings, in the terminal</small>"]
    REP --> CI["CI gate<br/><small>exit 0 / 1 / 2 / 3</small>"]

    classDef step fill:#eff6ff,stroke:#1b6ef3,stroke-width:1.5px,color:#0f172a
    classDef gate fill:#fffbeb,stroke:#d97706,stroke-width:1.5px,color:#0f172a
    classDef out fill:#f0fdf4,stroke:#16a34a,stroke-width:1.5px,color:#0f172a
    classDef soft fill:#f1f5f9,stroke:#94a3b8,stroke-width:1.2px,stroke-dasharray:5 4,color:#0f172a
    class INIT,CONST,SPEC,PLAN,TASKS step
    class REV,FIX gate
    class IMPL,DRIFT,REP,CI out
    class O soft
```

Every step runs as its own subprocess, so the agent never drags context from the previous step:

```mermaid
sequenceDiagram
    autonumber
    participant CLI as speckfish
    participant SK as Spec Kit skills
    participant AG as agent CLI (claude / copilot / codex)
    participant GF as EGM goldfish subagents
    participant FS as .speckfish/runs/&lt;id&gt;/

    CLI->>AG: subprocess #1 with /speckit-specify
    AG->>SK: writes spec.md + checklists
    AG-->>FS: logs/specify.log, result JSON
    CLI->>AG: subprocess #2 with /speckit-plan
    AG->>SK: writes plan.md, research.md, contracts/
    CLI->>AG: subprocess #3 with /speckit-tasks
    AG->>SK: writes tasks.md
    CLI->>AG: subprocess #4 with /egm:egm-review
    AG->>GF: spawn reviewer (clean context, read-only tools)
    GF-->>AG: findings per stage
    AG-->>FS: artifacts/review/*.md + verdict
    CLI-->>CLI: parse verdict → blockers / majors / nits → exit code
    CLI-->>CLI: speckfish report prints the findings in the terminal
```

### What runs before what

The numbers in the diagram are the order, and two of them are not obvious:

| Step | Needs | Why it is there |
|---|---|---|
| 3b · `clarify` | `spec.md` | Optional, **before** `plan`: headless it cannot answer, so it writes `questions.md` with every question *and the default it assumed*, and leaves the spec untouched. Read it, accept or edit, then plan. |
| 5 · `tasks` | `plan.md` | Run it **before** the review: the reviewer can then judge coverage ("the plan promises X, no task builds X"). A review of a plan with no task list cannot catch missing work. |
| 6 · `review` | `plan.md` (+ `tasks.md`) | Reviewing the spec alone only yields "this is ambiguous"; the plan is where technical decisions exist to be criticised. |
| 7 · `implement` | `tasks.md` | Writes code. One feature at a time, gated behind `--yes`. |
| 8 · `drift` | documents **and code** | It compares what the documents promise with the code that exists. **After implement**, never before: with no code the honest answer is "nothing is implemented", a cheap but useless run. |

`clarify` is optional and sits **before** `plan`; `analyze`, `checklist` and `converge` are optional and
sit **after** `tasks` (they check spec ↔ plan ↔ tasks consistency); `brainstorm`/`draft` are the only
steps that come *before* `specify`, and only when the input is an idea rather than a document.

Two steps can be chained so you type less, without fusing them into one agent run:

```bash
speckfish plan "stack" --feature 001 --with-clarify     # clarify first, then STOP if it left questions
speckfish plan "stack" --feature 001 --with-clarify --accept-defaults   # plan anyway
speckfish review specs/001-*/plan.md --with-analyze     # cheap Spec Kit analyze before the EGM review
```

`--with-clarify` stopping is the point: planning on top of unreviewed assumed defaults is how a design
consolidates a misunderstanding. `--with-analyze` is the opposite case — `analyze` is cheap and catches
spec ↔ plan ↔ tasks gaps before you pay for a goldfish review.

## What it solves

- **Spec Kit** produces `spec.md` and `plan.md`, but nobody reviews them with a critical eye.
- **EGM** reviews with clean-context "goldfish" subagents, but its flow is interactive.
- `speckfish` joins both and runs them non-interactively, keeping every artifact the agent writes.

## Status (verified with real runs)

| Harness | Status | Evidence |
|---|---|---|
| **Claude Code** | ✅ Verified end-to-end | `specify` → `plan` → `egm-review` (7 subagents via `Agent`) → `egm-drift-report`; verdict through `--json-schema`; ~$0.85-1.04 per review |
| **GitHub Copilot CLI** | ✅ Verified for `implement` · ❌ rejected for other steps | Historical full review: **10 subagents**, 0 blockers with the `speckit` profile, 8 majors; 4.9 AI credits. The current policy allows Copilot only for `implement`, because its CLI cannot be scoped per step |
| **Codex CLI** | ✅ Step-specific sandbox profiles | Read-only steps (`analyze`, `audit`, `split`) use `-s read-only`; `review`, `drift`, design and other writing steps use `-s workspace-write` because they write reports or project files; `implement` keeps the sandbox bypass behind the existing `unsafe` consent. Every non-`implement` step still needs an exact `--allow-shell` grant because Codex runs commands inside its sandbox. |

`speckfish` counts the subagents launched by each run (Claude: `subagent_stats.spawned`;
Copilot: `subagent.started` events) and stores it in the step result. That is the evidence that
a review was a real Goldfish review and not a same-context review.

**Harness vs provider — two different things.** The *harness* is the agent CLI that runs a step
(`claude`, `copilot`, `codex`). The *provider* is where its model comes from. Running `codex` against
`nan.builders` is still `--harness codex`: nan only decides which model answers. Codex uses a read-only
sandbox for reviews/analysis, `workspace-write` for design steps, and the explicitly accepted bypass only
for `implement`.

EGM documents its Copilot adapter as **experimental** (reviewer isolation unverified by Google).
`speckfish` does not fix that: it records it.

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

Without the `[tui]` extra everything still works with plain prompts (numbered choices instead of arrows). To update,
run the same command again with `--force`. If `speckfish` runs an old version, `where.exe speckfish` (Windows) or
`which -a speckfish` shows which copy comes first on your `PATH`.

Prebuilt wheels and sdists are attached to every release:
see <https://github.com/jamartif/speckfish/releases>.

Requirements: Python ≥ 3.10, plus the agent CLI you intend to use:

| Harness | Install | Login |
|---|---|---|
| Claude Code | `npm i -g @anthropic-ai/claude-code` | `claude` (once) |
| Copilot CLI | `npm i -g @github/copilot` | `copilot login` |
| Codex CLI | `npm i -g @openai/codex` | `codex login` |

Spec Kit is discovered automatically: the `specify` binary is used when it works and, if it is
blocked by Windows policies, `speckfish` falls back to `uv tool run --from specify-cli specify`.

### If the `speckfish.exe` launcher is blocked (Windows Device Guard / App Control)

Some managed Windows machines block the unsigned console-script `.exe` that pip/uv generates
(`'speckfish.exe' has been blocked by your organization's Device Guard policy`), while `python.exe`
runs fine. `uv tool install` puts the package in its own isolated venv, so `python -m speckfish`
fails with a plain `python` on PATH ("No module named speckfish") — pick one of these:

```powershell
# A) no installation at all
uv tool run --from git+https://github.com/jamartif/speckfish python -m speckfish doctor

# B) the interpreter of the installed tool
& "$env:APPDATA\uv\tools\speckfish\Scripts\python.exe" -m speckfish doctor

# C) install into a regular interpreter once, then `python -m speckfish` works in any folder
py -3.12 -m pip install --user git+https://github.com/jamartif/speckfish
python -m speckfish doctor

# D) or drop docs/speckfish.bat in a folder on PATH and run the plain command
speckfish doctor
```

Two Windows details worth knowing:

- `PATHEXT` resolves `.EXE` before `.BAT`, so a `speckfish.bat` never wins over the blocked
  `speckfish.exe`. Either `uv tool uninstall speckfish` (removing the stub) or call the `.bat`
  by another name.
- The `--user` install also generates an `.exe`; it is harmless because you never call it —
  `python -m speckfish` bypasses it.

On macOS and Linux the regular `speckfish` command works.

### Which agents does `init` set up?

`specify init --integration X` writes the Spec Kit skills **for one agent only** and records it in
`.specify/integration.json`. By default `speckfish init` picks every agent CLI it finds installed
(`claude`, `copilot`, `codex`) and runs Spec Kit once per integration; the skills land in each
agent's own folder:

| Integration | Where the skills go |
|---|---|
| `claude` | `.claude/skills/speckit-*` |
| `copilot` | `.github/skills/speckit-*` |
| `codex` | `.agents/skills/speckit-*` |

```bash
speckfish init                       # auto: every installed agent CLI
speckfish init --integration all     # claude + copilot + codex, even if a CLI is missing
speckfish init --integration copilot,claude
```

Two caveats worth knowing, both measured on Spec Kit 1.3.2:

- `integration.json` keeps only the **last** integration that ran (`installed_integrations` shows
  one entry). The previously written skill folders stay on disk and keep working; re-run
  `speckfish init` if that file drifts.
- Passing `--integration` twice to `specify` in one call does not merge: the last one wins. That is
  why `speckfish` runs Spec Kit once per integration instead of a single combined call.
- If an agent CLI is not installed, `speckfish` adds `--ignore-agent-tools` so Spec Kit still writes
  its skills instead of aborting.

EGM is independent of this: it is a single plugin mounted with `--plugin-dir vendor/egm`, so the
review works with any of the three agents regardless of which Spec Kit integration you installed.

## Usage

### Interactive console

`speckfish` with no arguments in a terminal opens the console (`speckfish shell` does the same explicitly). In a
pipe or in CI it still prints the usage, so scripts do not change.

**Full screen.** The console uses the terminal's alternate screen: you do not see the commands you ran before,
and on exit the terminal comes back as it was. That screen has no scrollback of its own, so anything longer than
the window (`/help`, a long report) goes through a small pager (`Enter` for more, `q` to skip) and everything a step
does is also on disk under `.speckfish/runs/`. `/clear` redraws the screen. Turn it off with
`speckfish config fullscreen=false` or `SPECKFISH_FULLSCREEN=0`; it is also off when the terminal cannot take
escape codes.

**Free-text steps open an editor.** `/constitution`, `/specify`, `/plan`, `/go` and `/brainstorm` ask for their text
when you do not give it: type as many lines as you like, finish with an empty line, or give `@file.md` to import a
file (completion lists the files of the project). You get a preview before anything is sent:

![Writing the principles in the editor, then the preview and the Send / edit / cancel question](docs/screenshots/04-preview.png)

**You see what it is doing, in words.** While the agent works there is one live line that updates itself (clock,
step, what it is doing, how many actions), and only the milestones stay on screen. The step then ends with a
summary of the outcome:

![The live line while the agent works](docs/screenshots/05-running.png)

![The result of a step: what the agent did, the files it wrote, the log paths](docs/screenshots/06-done.png)

A review shows its verdict, the counts and every blocker, in colour when the terminal supports it:

![A review that found a blocker: verdict, counts, the blocker and the report to start with](docs/screenshots/07-review.png)

`OK` means the *step* ran; whether the document passes is the verdict line (`does NOT meet the standard`) and the
exit code (`1` with blockers in the command line).

**The commands.** Every `/command` is the same subcommand you would type in the shell, so nothing works differently
inside the console; the menu is generated from the CLI's own parser, so a new subcommand appears there by itself.

| In the console | What it does |
|---|---|
| `/constitution` · `/specify` · `/plan` · `/tasks` · `/go` | the Spec Kit steps; `/go` takes an idea all the way to a reviewed design |
| `/review` · `/revise` · `/drift` · `/analyze` · `/clarify` | verify the design and the code |
| `/implement` | writes code; asks first and shows what the agent will be allowed to do |
| `Enter` on an empty line | runs the step speckfish suggests next (it asks first) |
| `/feature [NAME]` | choose the active feature (a picker, or by name or number) |
| `/harness [NAME] [--save]` | choose the agent CLI: claude, copilot or codex |
| `/model [NAME] [--save]` | choose the model (see below) |
| `/verbose [on\|off]` | keep every action on screen, not only the milestones |
| `/status` · `/features` · `/runs` · `/report` · `/doctor` · `/config` | inspection |
| `/clear` · `/help` · `/exit` | housekeeping (`Ctrl+D` also leaves) |

Any line that does not start with `/` is treated as an idea and offered as `/go <idea>` (it asks first).
`Ctrl+C` stops the running step and returns to the prompt; `/harness` and `/model` last for the session unless you
add `--save`.

![/model lists what the chosen agent CLI lets speckfish discover, plus "default" and "another name"](docs/screenshots/08-model.png)

**Models.** None of the three CLIs has a command that lists its models, so nothing is invented: Claude offers the
aliases its own `--help` documents (`fable`, `opus`, `sonnet`), Copilot the `choices` its `--help` prints, Codex the
model set in `~/.codex/config.toml`; every picker also has `default` (the CLI's own choice) and *another name…*.

### The short way: `go`

```bash
speckfish go "a task CLI in Python" --stack "stdlib only"   # idea -> specs -> plans -> tasks -> analyze -> review/revise
speckfish go @brief.md --budget 30                           # long briefs are split into features automatically
speckfish go --implement --yes                               # resume, and also write the code and check drift
speckfish go --feature 002                                   # advance only that existing feature
speckfish status                                             # where every feature stands, what is next, what it cost
speckfish next                                               # run only the one step the current feature needs
speckfish revise --max-rounds 2                              # review -> fix the blockers -> review again
```

`go` works out what is missing from the files in `specs/` and from what earlier runs recorded, so it
is the same command to start and to resume. A review only counts while the design has not changed
since; `revise` hands the review report back to the agent, which fixes the Blockers (add `--majors`
for the Majors too) and the review runs again, up to `--max-rounds`. With `--implement` it also
implements in chunks of `--chunk` tasks (default 5, each ticked in `tasks.md`), checks drift and, if the code diverged, appends the missing work (`converge`) and
implements once more. `--budget` stops before the next step and passes the remainder to every agent call (for example `--max-budget-usd` to Claude). Exit codes:
`0` clean · `1` blockers left after the rounds · `2` a step failed · `3` quota, credentials or budget.

`go --feature 002` accepts the same number, directory name or path as `next --feature` and runs the
chain only for that existing feature, leaving the other projects under `specs/` untouched. It cannot be
combined with a new description.

When several independent design features remain, `--jobs N` advances up to N of them concurrently. The
default is one at a time; the shared budget is still accounted for across workers and `go.json` keeps
feature order. `--jobs > 1` is refused with `--implement` or `--review-chunks`, because their risk snapshot
covers the whole repository.

`--review-spec` (or `--stage feature_spec`) runs a light EGM review of each spec before its plan. It only
applies to features without `plan.md`; blockers stop the chain so the spec can be fixed first.

`--fallback <agent>` covers the whole `go` chain: `specify`, split inventory, planning, tasks, analyze,
review/revise, implementation and drift. After a quota or credential stop, the fallback stays selected for
the remaining steps and features of that run.

### Tasks only a person can do, and tasks the agent cannot finish

- Mark a task `[MANUAL]` in `tasks.md` (e.g. `- [ ] T002 [MANUAL] Measure on the phone`) and `implement` never hands it to the agent; when only those are left the loop ends and lists them as yours. `status` shows `(+N yours)`.
- The agent is asked to end with `BLOCKED: <task id> - <reason>` for any task it cannot finish. A chunk that ticks nothing and says so is reported as `blocked` (exit code 3) with the agent's words, and is not retried.
- Before `implement` starts, the project's build tools are checked (from the project's files and from the stack in the feature's `plan.md`: `gradlew`/Kotlin → java, `package.json` → node, `Cargo.toml` → cargo, `go.mod`, `*.csproj`, `pom.xml`…). Add your own with `speckfish config require_tools "java,adb"`; `config skip_tools=node` leaves out one it got wrong for the project; `SPECKFISH_SKIP_TOOL_CHECK=1` turns the check off.
- Each Spec Kit step checks that the agent in use has its skills in the project (`speckfish doctor` shows which agents do); if not, it tells you to run `speckfish init --integration <agent>`. `SPECKFISH_SKIP_SKILL_CHECK=1` turns the check off.
- If the project uses Spec Kit's editor context, `specs/<feature>/.spec-context.json` follows every step using Spec Kit Companion's schema: `currentStep` stays within `specify`, `clarify`, `plan`, `tasks`, `analyze`, `implement` and `converge`, `status` uses its lifecycle values, and `history` records `step`, `substep`, `kind`, `by` and `at`. Review, revise, drift and checklist are extra actions recorded as substeps of the valid current step. Speckfish never creates the file and ignores a corrupt one.

### Done means evidence: `check:` and `speckfish verify`

A ticked `- [x]` only says the agent believes it is done. A task can carry a command that proves it, on its line or on an indented line right below it:

```markdown
- [ ] T012 [P] [US1] Add the login route in src/auth.py check: `pytest tests/test_auth.py::test_login`
- [ ] T013 [US1] Reject a wrong password
  check: `pytest tests/test_auth.py::test_bad_password`
```

speckfish runs these itself (no agent), from the project root, and classifies each task:

| State | Meaning | Counts as done |
|---|---|---|
| `proven` | failed before the chunk, passes after it | yes |
| `passing` | passes now, nothing measured before (a stand-alone `verify`) | yes |
| `vacuous` | it already passed before the work: it proves nothing | warning (a failure with `--strict`) |
| `failing` | non-zero exit, timeout or a command that does not exist | no: the box is unticked |
| `not-run` | the task has no check | not verified |

- `speckfish implement --verify` (also `go --implement --verify`, or `config verify=true`) measures the checks before a chunk and after it, and unticks only the checkbox of a ticked task whose check fails; the loop sends it again and the usual stall detection stops it if nothing advances. The command run after the chunk is the one `tasks.md` had **before** the agent started: a check the agent rewrote or added during the chunk is `check-changed`, which fails. An agent that edits the check of a task outside the current chunk fails the step before the next measurement. It is opt-in because it runs commands written in `tasks.md`, outside the agent's sandbox: each one is printed before it runs, and `config verify=true` is stored in `~/.speckfish/verify.json`, never in the repository (a `verify` key in a cloned `.speckfish/config.json` is ignored, with a note). The saved consent includes the hash of the ordered check list: a changed or added check asks again, and `--yes` covers only that run. `config verify_timeout=<seconds>` (default 300) bounds each command. Each check gets a minimal environment (`PATH`, `HOME`, locale and Windows basics), plus `config verify_env_allowlist=NAME,PREFIX_*` stored in `~/.speckfish/verify-env.json`; cloud/CI tokens and `SSH_AUTH_SOCK` are not inherited unless named there. Output is capped at 200 KB and the command shown has terminal control sequences stripped; the evidence log keeps the original.
- `speckfish verify [--feature X] [--strict] [--yes]` asks before running anything (it lists the commands and the effective environment variable names); without a terminal it needs `--yes`, or `config verify=true` for the project. `--yes` skips the question for that run and does **not** update the accepted hash; it is **not** a sandbox. It runs the checks of every ticked task and writes `verification.md` and `verify.json` under `.speckfish/runs/<id>/artifacts/verify-<feature>/`, with one log per task, the `[MANUAL]` and `not-run` tasks and a traceability report (spec ids `FR-xxx`, `SC-xxx`, `User Story N` against the ids the tasks cite; it never blocks). It does not edit `tasks.md`. Exit `0` when nothing failed, `1` when a check failed (or was vacuous with `--strict`), `2` without a `tasks.md`.

### Risk, decided by the change

`speckfish risk [--base REF] [--json]` classifies what changed (the uncommitted work, or everything since `REF`) without asking an agent:

| Tier | What it touches | Consequence |
|---|---|---|
| 0 | only docs and text (`*.md`, `docs/`, `*.txt`) | no review |
| 1 | ordinary code | one fresh-context review of the chunk (`implement --review-chunks`) |
| 2 | auth, sessions, passwords, payments, migrations, CI (`.github/workflows`), secrets and `.env`, deployment | a review and a `blocking` entry in the decision queue |

The tier comes from the changed paths and from the added lines, so password hashing, session cookies, token signing or a secret assigned in `src/app.py` are tier 2 too. Names are matched as whole words (`auth_service.py` is auth, `author.py` is not) and test files are tier 1. Nothing the prompt or the agent says can lower a tier; `config risk_paths="src/legacy/*,ledger/"` (comma list) can only add tier-2 patterns.

Symlinks are not followed: the diff shows `symlink -> <target>` as text and the path is tier 2. Sensitive
ignored files such as `.env` are included and redacted as `<contenido redactado>` plus a SHA-256 before the
diff reaches the reviewer, including under `docs/` and `tests/`; ordinary ignored build output is left out.
Binary and large (>400 KB) changes
are opaque tier 2 changes represented by kind, size and SHA-256, not content. A hardlink to an external file
cannot be distinguished by `lstat` and remains outside this check.

### A review that converges: the findings ledger

Every blocker a design review reports is recorded in `.speckfish/ledger.jsonl` (append-only). Per scope (`<feature>/doc` for `revise`, `<feature>/<run>/chunk-<n>` for chunk reviews):
The agent cannot close a finding by editing the private `~/.speckfish/ledger-decisions.json` or an interactive
`decision-queue.md`; both are snapshotted and restored around the agent, and the step fails if that happens.

- **At most 3 review rounds.** The next one is refused and the scope is parked instead of iterating again. It replaces the loose counter `advance` used (`--max-rounds` still caps it lower).
- **No repeats.** A finding is the same as a registered one when it names the same file and shares at least 50 % of its words (Jaccard), or is of the same class and shares at least 20 %. A repeat is not sent to the agent that fixes again; if every blocker of a round is a repeat, nothing is sent and the scope stops.
- **Outcomes.** A finding that is gone in the next round is closed as `fixed` by itself. You can close others from a terminal: `speckfish findings outcome F3 false|intentional|irrelevant|fixed`; the confirmed decision goes to `~/.speckfish/ledger-decisions.json` (mode `0600`), not to the repository ledger. A finding closed that way is not a blocker any more when it comes back.
- **Unanchored blockers** (no `file:line`, or no failure scenario) are marked in the output of `review` and `findings`. This only informs: the exit code of `review` is unchanged.
- `speckfish findings [--feature X] [--stats]` lists them and measures the noise (repeats, false findings, rounds per scope).

### Park, do not block: the decision queue

`specs/<feature>/decision-queue.md` holds what needs a person, one line per entry (ids `Q1`, `Q2`... are never renumbered or reused):

```markdown
- [blocking] Q3 — <what has to be decided>, <evidence (path)>, <task or scope>
- [review-after] Q4 — <assumption taken>, <where it is recorded>, <task or scope>
```

- **`blocking`**: a design review that did not settle in 3 rounds, a task the agent reported as `BLOCKED:` and (with `implement --review-chunks`) a chunk of risk tier 2. Its tasks are parked: the implement loop skips them and carries on with the independent ones. A parked task is not sent again until the entry is closed.
- **`review-after`**: the defaults `clarify` assumed (its `questions.md`) and checks that were `vacuous`. They stop nothing; they show up in `status`, `report` and `verification.md`.
- Only a person closes an entry: `speckfish decide Q3 --approve|--reject ["note"] [--feature X]` rewrites the line as `[approved]` or `[rejected]` with the note and the date. `--approve` on a design that did not settle accepts the remaining findings; `--reject` gives it three fresh rounds and unticks the entry's ticked tasks so they are redone.
- An agent step that edits, creates or deletes a `decision-queue.md` fails and the file is put back (the files are compared before and after the step).
- An agent step that edits, creates, truncates or deletes `.speckfish/ledger.jsonl` fails and the exact ledger content is restored. Human `outcome`/`reset` entries from the repository are ignored; `speckfish findings outcome` and `speckfish decide` require a confirmed terminal session and write only the private decision journal.
- `speckfish verify` and `speckfish go` exit `1` while a `blocking` entry is open (`review-after` never changes an exit code).

### A fresh-context review of each chunk: `implement --review-chunks`

Off by default (with it off, `implement` behaves exactly as before). With it (also `go --implement --review-chunks` and `next`), each chunk is classified by what it changed (see Risk above) and then:

- **Tier 0** (docs only): no review.
- **Tier 1**: one EGM review with a clean context. The diff of the chunk is written to the run (`artifacts/chunks-<feature>/chunk-<n>.diff`, never pasted into the prompt) and reviewed against `spec.md` and the chunk's tasks and checks. The reviewer is asked for what is **missing**, what is **extra** (behaviour no requirement or task asked for is always a finding) and what was **misunderstood**, plus code quality; its brief never says what to leave out or why the code is the way it is.
- **Tier 2**: the same review, and a `blocking` entry in the decision queue that parks the chunk's tasks until you `decide`.

The blockers go to the findings ledger. If there are any, a fix pass gets only the ones not sent before and the next review covers only the new diff (`chunk-<n>-r2.diff`). After the third round without convergence the chunk is parked as a `blocking` entry. A review that cannot run (quota, error) is noted as a `review-after` entry and does not fail the chunk. The fix pass is not followed by a new `--verify` run: run `speckfish verify` after it.

### Step by step

```bash
speckfish doctor                    # environment, harness, specify and EGM
speckfish init                      # git init + specify init + clone EGM into vendor/egm
speckfish init --integration all    # install Spec Kit skills for claude, copilot and codex

# Spec Kit, step by step
speckfish constitution "tests first, no hidden state"   # project principles
speckfish specify "a JSON task CLI"
speckfish plan "Python 3.12, stdlib only"
speckfish tasks                     # tasks.md from the design
speckfish analyze                   # spec vs plan vs tasks consistency
speckfish checklist "error handling"
speckfish clarify                   # open questions (writes questions.md when headless)
speckfish implement --yes           # DESTRUCTIVE: writes code and tests
speckfish converge                  # append whatever the code still misses to tasks.md

# EGM review
speckfish review                    # reviews plan.md of the latest feature
speckfish review --profile none     # literal review against the EGM standard
speckfish review --interactive      # EGM asks, you answer
speckfish drift                     # drift between spec/code

speckfish pipeline "idea" --stack "..." --gate --with-drift
speckfish pipeline "idea" --stack "..." --with-tasks --with-analyze --gate

# housekeeping
speckfish --version
speckfish config                         # show project defaults
speckfish config harness=copilot         # store your choice in ~/.speckfish, not the repo
speckfish runs                           # steps, cost and duration per run
speckfish show                           # per-step table + run total
speckfish runs --clean --keep 5          # prune old runs
```

Every Spec Kit skill is a subcommand (the same nine `speckit-*` skills the integration installs).
`implement` is the only destructive one: it refuses to run without `--yes`.

Global flags (before or after the subcommand): `--root`, `--harness claude|copilot|codex`,
`--json`, `--quiet`, `--dry-run`.

When a step fails, the error is a sentence you can act on — never the agent's payload:

```
FAILED  review  ·  6s  ·  exit 1
  ERROR  the agent ran out of quota (HTTP 429): You've hit your weekly limit · resets 8pm (Europe/Madrid)
  fix: wait for the limit to reset, or run the same step with another agent (`--harness claude`).
       Nothing was lost: retry the same command.
```

Out of quota (HTTP 429) and bad credentials (401/403) exit with **3** (environment), so a script can
tell "the document has problems" apart from "the agent could not run". The agent's full output stays
in `.speckfish/runs/<id>/logs/`.

## Command reference

Global flags accepted by every command (before or after the subcommand):

| Flag | What it does |
|---|---|
| `--root <path>` | project root (default: cwd). `~` and `/c/…` are resolved on Windows |
| `--harness claude\|copilot\|codex` | which agent CLI runs the steps (default: the first installed). Copilot is limited to `implement`; Codex picks a sandbox profile per step and needs `--allow-shell` outside `implement` |
| `--model <name>` | forwarded to the agent CLI; otherwise the CLI picks its own |
| `--json` | machine-readable output on stdout |
| `--fallback <agent>` | if a step stops for quota or credentials, retry it once with this agent |
| `--allow-shell kind[,kind]` | opt in a shell for exact step kinds in this run; saved per project with `config allow_shell=...` |
| `--no-progress` / `--quiet` / `--dry-run` | silence the live line / the agent echo / run nothing, print the command |
| `--verbose` | keep every action the agent takes on screen, not only the milestones |
| `--unsafe` | accept an agent that runs with no sandbox (codex) for this run |
| `--allow-outside-root` | let `@file` read files outside the project folder |
| `--stream` | forward the agent's own output (on by default) |

**Setup and inspection**

| Command | Options | What it does |
|---|---|---|
| `init` | `--integration claude\|copilot\|codex\|all\|list` · `--no-egm` · `--egm-ref` · `--no-editors` · `--prefix` | git + `specify init` + EGM in `vendor/` + editor commands |
| `doctor` | — | versions of specify/EGM/harness, whether EGM is the pinned commit and trusted, project state |
| `trust` | `--path` · `--show` | trust the EGM checkout this project uses (it runs with the agent's permissions) |
| `shell` | — | the interactive console (what `speckfish` alone opens in a terminal) |
| `features` | — | every feature under `specs/`, its artifacts and which one is active |
| `use [feature]` | number, name or path | show the numbered feature list and, in a terminal, choose one; `use 002` switches the active feature directly |
| `config [key=value]` | e.g. `config timeout.revise=3600`; see [Settings](#settings-and-environment-variables) | show or store project defaults |
| `runs` / `show` | `runs --clean --keep N` | list runs / detail one run |
| `editors` | `--targets` · `--command` · `--prefix` · `--codex-home` · `--no-force` | VS Code tasks, Copilot prompts, Claude commands, Codex prompts |

**Explore (optional, EGM)**

| Command | Options | What it does |
|---|---|---|
| `brainstorm <idea\|@file>` | `--run-id` | `concepts_brief.md`: alternatives, risks, hypotheses |
| `draft <concept\|@file>` | `--run-id` | `design_draft.md`: design sketch (conversational) |

**Specify (Spec Kit)**

| Command | Options | What it does |
|---|---|---|
| `constitution [principles\|@file]` | `--feature` | `.specify/memory/constitution.md` |
| `specify <desc\|@file>` | `--split` · `--max-features N` · `--inventory-only` · `--only 4,5,6` · `--from-feature N` · `--review` | `specs/NNN-slug/spec.md`, one per feature with `--split` |
| `plan [stack\|@file]` | `--feature` · `--all-features` | `plan.md`, `research.md`, `data-model.md`, `contracts/` |
| `tasks` | `--feature` · `--all-features` | `tasks.md` |
| `analyze` · `checklist` · `clarify` · `converge` | `--feature` (`analyze` also `--all-features`) | cross-check, checklist, clarification questions, remaining work |

**Verify (EGM)**

| Command | Options | What it does |
|---|---|---|
| `review <doc>` | `--profile` · `--stage` · `--target-file` · `--interactive` | goldfish review → `consolidated_review_report.md` + verdict |
| `drift <dir>` | — | design vs code → `DRIFT_REPORT.md` |
| `report` | `--full` · `--lines N` | print the report in the terminal |
| `pipeline <desc>` | `--stack` · `--target` · `--gate` · `--with-tasks` · `--with-analyze` · `--with-drift` | the chain with one run id |

**Ship**

| Command | Options | What it does |
|---|---|---|
| `implement` | `--feature` · `--all` · `--yes` · `--verify` · `--strict` · `--review-chunks` | writes code and tests (one feature by default, gated on purpose); `--all` walks pending features in order; with `--verify` runs each task's `check:` and unticks the ones that fail; with `--review-chunks` reviews each chunk's diff by risk tier |
| `verify` | `--feature` · `--strict` · `--yes` | runs the `check:` of every ticked task, writes `verification.md` + `verify.json` (exit 0 clean, 1 failing, 2 no `tasks.md`) |
| `decide <Qn>` | `--approve` · `--reject` · `[note]` · `--feature` | closes an entry of the decision queue with your decision, note and the date |
| `findings` | `--feature` · `--stats` · `outcome <id> <outcome>` | the findings ledger: list, noise statistics, close a finding as `fixed`, `false`, `intentional` or `irrelevant` |
| `risk` | `--base REF` · `--json` | risk tier (0 docs, 1 code, 2 sensitive) of the change, with the paths that raise it; deterministic, no agent |

### A complete worked example

A 230-line requirements document with seven consolidated specs, run with Claude for the Spec Kit steps
(with the required shell opt-in) and Copilot for `implement`:

```bash
speckfish init --integration codex,copilot,claude
speckfish config language=es
speckfish config allow_shell=specify,plan,tasks

speckfish constitution @constitution-template.md --harness claude     # 2m27s → 195 lines, 15 principles
speckfish specify @requirements.md --split --max-features 7 \
        --inventory-only --harness claude                              # 75s → specs/features.json (7 features)
# read specs/features.json, drop or merge what you disagree with, then:
speckfish specify --split --only 4,5,6,7 --harness claude             # ~8 min per feature, resumable

speckfish plan "C# .NET 10, Minimal API, PostgreSQL, xUnit" \
        --all-features --harness claude                               # plan.md + research.md + data-model.md
speckfish tasks --all-features --harness claude                       # tasks.md (401 lines, 139 tasks measured)

speckfish review specs/001-*/plan.md --harness claude                 # review: Claude
speckfish report                                                      # verdict + counts + where the report is

speckfish implement --feature 001 --harness copilot --yes             # code + tests, one feature at a time
speckfish drift specs/001-* --harness claude
```

What the console shows while that runs, and what it ends with:

```
[specify-4] 00:13 | $ Get-Content -Raw .agents/skills/speckit-specify/SKILL.md
[specify-4] 02:04 | wrote specs/004-external-escalation-test-mode/spec.md

4 spec(s) generated
  specs/004-external-escalation-test-mode/spec.md
  …

  run 20261114-230243  ·  34m12s
```

### Watching it work

A three-minute silent subprocess looks like a hang, so while the agent runs there is **one live line** that
updates itself in place, cut to the width of your terminal so it never wraps. It describes what the agent is
doing in plain words instead of dumping its commands:

```
| constitution  00:21  ·  listing .specify  ·  7 actions
```

`[System.IO.File]::ReadAllText('C:\\Users\\me\\proj\\.agents\\skills\\speckit-constitution\\SKILL.md')` shows as
`reading .agents/skills/speckit-constitution/SKILL.md`, `git status --short; git log …` as `git status`,
`rg --files -g '*.csproj'` as `searching the project`.

Only the **milestones stay on screen**: files written or edited, subagents started, warnings. Reads, listings and
commands only move the live line. `--verbose` (or `SPECKFISH_VERBOSE=1`, or `/verbose` in the console) keeps every
action. The activity comes from the CLI's own events, so it is real: which command ran, which file was written,
which subagent started.

Without a terminal (CI, a pipe) there is no live line: every action is one plain line, easy to grep:

```
[specify-1] 00:13 | $ Get-Content -Raw .agents/skills/speckit-specify/SKILL.md
[specify-1] 00:21 | $ Get-ChildItem -Force -Recurse specs
[specify-1] 02:04 | wrote specs/001-api-v1-platform-foundation/spec.md
```

Agent JSON is never echoed: whole JSON lines and anything over 1200 characters stay in the log. When the step ends
the line is erased and the summary takes over, including what the agent did (`agent: 14 commands · wrote
.specify/memory/constitution.md · 2 subagents`). Everything the agent printed is in
`.speckfish/runs/<id>/logs/<step>.log`, and `<step>.meta.json` next to it records how the step was run (agent and
version, arguments without the prompt, the prompt's length and hash, permissions, EGM commit and trust, cost).
Turn the live line off with `--no-progress` (implied by `--quiet` and `--json`). Colour is only used on a terminal;
`NO_COLOR` turns it off.

**Sleep and standby.** If the computer is suspended while a step runs (sleep, hibernation, Modern Standby with the
lid closed) everything is frozen, agent included. speckfish notices the pause, does not count it as the agent being
silent or as part of the duration, and says so (`the computer was suspended for 4h 08m; that time is not counted`).
For a long run overnight keep the machine awake: sleeping is Windows' decision, not something speckfish can prevent.

**Ctrl+C.** It prints `Stopping the agent…`, stops the *whole* tree of processes the agent started, and checks
that it is gone; if it could not, it says so and prints the exact command to do it by hand. A second Ctrl+C
forces it.

### Reading the outcome

The console shows a summary, never the agent's raw JSON. For a review that is:

```
OK  review  ·  3m22s  ·  claude-sonnet-5-5  ·  $1.29
  Apto con cambios. No hay Blockers. Hay 9 acciones Major consolidadas y varios Nits.

  does NOT meet the standard  ·  0 blockers · 9 majors · 7 nits

  5 report(s):
    .speckfish/runs/20261113-211218/artifacts/review/consolidated_review_report.md   <- start here
    .speckfish/runs/20261113-211218/artifacts/review/comprehension_report.md
    ...

  artifacts: .speckfish/runs/20261113-211218/artifacts/review
  log:       .speckfish/runs/20261113-211218/logs/review.log
```

The verdict is the headline, the counts are one line, paths are relative to the project. To read the
report without leaving the terminal:

```bash
speckfish report              # consolidated report of the latest run (first 40 lines)
speckfish report --full       # the whole thing
speckfish report 20261113-211218 --lines 100
```

### Exploring before you specify (EGM brainstorm / draft)

Spec Kit turns a decided idea into requirements; it does not explore alternatives. That is what EGM's
two exploration skills are for, and they are exposed as commands:

```bash
speckfish brainstorm "an incident manager for small teams" --harness claude   # -> concepts_brief.md
speckfish draft @concepts_brief.md --harness claude                          # -> design_draft.md
```

EGM's own chain is `brainstorm → draft → review`, and it feeds a spec, not replaces it:

```
brainstorm (concepts_brief.md) → draft (design_draft.md) → specify (spec.md) → plan
```

- **Use them when the input is a vague idea.** With requirements already consolidated, exploring is
  wasted work: those decisions are taken.
- Both are **conversational by design** — `egm-draft` asks "how would you like to proceed?" between
  sections. Headless they still write the artifact, but every unconfirmed decision is marked as a
  hypothesis. Read it as a draft, never as a decision.
- `draft` overlaps with `plan`: Spec Kit's plan is the technical design that tasks are built from, and
  it is written for the implementation, not for exploration. Running both is duplicating.

### One feature at a time (or all of them)

Spec Kit works on **one feature at a time**: the one in `.specify/feature.json`. That means
`speckfish plan`, `tasks`, `analyze`, `checklist`, `converge` and `implement` all act on the *active*
feature — by default the last one you specified, not on every spec in the repo.

```bash
speckfish features                       # what exists, what each one has, which one is active
speckfish plan "Swift 6" --feature 002   # switch the active feature and plan that one
speckfish tasks --feature 002            # same idea for any other step
speckfish implement --yes --feature 002
```

```
$ speckfish features
  001-json-task-cli                  [++-]
  002-open-remember-repos            [+--]
  003-safe-staging-commit            [+--]
* 009-settings-preferences           [+--]

* active (Spec Kit will work on it)   [+spec +plan +tasks]
```

`--feature` accepts a number (`002`), a directory name (`002-open-remember-repos`) or a path, and it
**writes `.specify/feature.json`** — the same file Spec Kit reads — plus tells the agent in the prompt
which folder to work on. A missing feature fails with the list of what exists instead of guessing.

**Every feature-oriented step** (`plan`, `tasks`, `analyze`, `clarify`, `checklist`, `converge`,
`review`, `drift`) takes the same four flags, so resuming works the same everywhere:

| Flag | Meaning |
|---|---|
| `--feature 003` | just that one (number, name or path) |
| `--only 2,4,5` | these, by position in `specs/` |
| `--from-feature 4` | this one onwards |
| `--all-features` | every feature, in order |
| `--skip-existing` | skip the ones that already have this step's artifact |

```bash
speckfish tasks --only 2,4 --harness claude       # redo just these (with allow_shell)
speckfish tasks --from-feature 4 --skip-existing  # carry on where it stopped
speckfish review --only 1 --harness claude        # review one feature
```

To run a step over **every** feature, `plan`, `tasks` and `analyze` accept `--all-features`: they walk
`specs/*/` in creation order, share one run id, stop at the first failure and print where they stopped
(earlier features stay done, so a re-run only redoes what is missing):

```bash
speckfish plan "C# .NET 10" --all-features --harness claude
speckfish tasks --all-features --harness claude
```

```
plan  ·  7 feature(s)  ·  run 20261114-123556
  OK     001-api-v1-platform-foundation  ·  4m12s
  OK     002-catalog-configuration-permissions  ·  3m48s
  FAILED 003-capture-grouping-problems  ·  12s
         the agent ran out of quota (HTTP 429) ...
  stopped at 003-capture-grouping-problems: fix it and re-run, earlier features are done
```

`implement --all` writes code feature by feature, in `specs/` order. It skips features whose tasks are
all ticked and warns about feature folders without `tasks.md` or without any tasks. The next feature
only starts after the previous one finishes cleanly; a failure or blocking decision stops the batch and
the summary shows what was completed before it.

```bash
speckfish implement --all --yes                     # pending features, 001 -> 002 -> 003
speckfish implement --all --yes --verify --review-chunks
```

In the interactive console the command is `/implement --all`; the usual confirmation still runs first.

`review` and `drift` also take `--all-features` (review picks `plan.md` when it exists, `spec.md`
otherwise), so a whole project is one command instead of a shell loop:

```bash
speckfish review --all-features --harness claude      # Claude for review
speckfish drift  --all-features --harness claude
```

If the agent CLI runs out of quota mid-batch, `--fallback` finishes the feature with the other one:

```bash
speckfish review --all-features --skip-existing --harness claude
```

It only switches on quota/auth failures (a broken spec would fail on both), once per feature, and the
summary names every switch. A Copilot fallback is refused for `review`, `drift`, `split` and other
non-implement steps with exit 3; use Claude or Codex for those steps. A Codex fallback also needs the exact
kind granted with `--allow-shell` and stays in the read-only or workspace-write sandbox.

`speckfish review` and `drift` also accept an explicit document/directory when you want just one:

```bash
speckfish review specs/002-open-remember-repos/spec.md
speckfish drift specs/003-safe-staging-commit
```

Batch modes are opt-in: planning or implementing eight features still means eight paid agent runs.

### Approve the cut before paying for it

`--split` spends one call on the inventory and then one per feature. Review the cut first:

```bash
speckfish specify @requirements.md --split --max-features 7 --inventory-only
cat specs/features.json          # titles, descriptions, why, notes, open questions
```

It writes `specs/features.json` and stops, so you can drop or merge features before any spec is
generated.

A long split can stop halfway (a per-step timeout, a quota, a model that stalls). Continue where it
stopped without paying for the inventory again:

```bash
speckfish specify --split --only 5,6,7 --harness claude     # these features, from specs/features.json
speckfish specify --split --from-feature 5 --harness claude  # this one onwards
```

Per-step timeouts are configurable, and generous by default (specify/plan/tasks 30 min, review 30 min,
implement 60 min) because a local model can take 8-9 minutes per spec:

```bash
speckfish config timeout.specify=2400
``` Harnesses without `--json-schema` (copilot) answer in prose: the inventory is
recovered from the step log, preferring the richest `features` array over schemas or examples.

### Big briefs: split before specifying

Spec Kit allows **one feature per `/speckit-specify` invocation**, so a brief describing three ideas
lands in a single mixed spec (measured: a 3-request brief produced one `spec.md` containing all of
them). Use `--split` to cut it first:

```bash
speckfish specify @docs/brief.md --split                  # up to 6 features
speckfish specify @docs/brief.md --split --max-features 4
```

It makes two kinds of call: an inventory that must answer with JSON (`{"features": [...]}`) and then
one `/speckit-specify` per feature, each with a self-contained description. Everything lands in one
run (`runs/<id>/split.json` + `specify-N.result.json`), and the console lists what it decided:

```
run 20261113-2043: 3 feature(s)
  - exports CSV reports
  - tags and filtering
  - shared work file
  [ok] split 41s cost=1.1 credits
  [ok] specify-1 152s cost=2.2 credits
```

Cost is one extra model call for the inventory. If the inventory says it is a single feature, you get
one spec — same as without `--split`. Always review the split list before planning: the split is a
reading of your brief, not a requirement.

Add `--review` and EGM reviews each spec as soon as it is written (one goldfish review per feature, so
this multiplies the cost: budget it):

```bash
speckfish specify @docs/brief.md --split --review     # split, specify and goldfish-review each spec
speckfish specify "one feature" --review              # same for a single spec
```

Without `--review`, specifying never calls EGM: `review` is its own step (`speckfish review`) and the
usual place to run it is on the `plan.md`, once the technical decisions exist.

### Passing a Markdown file as input

Any step that takes text accepts a file instead: prefix the argument with `@`, or pass a path that
clearly is one (`.md`, `.markdown`, `.txt`, `.rst`). Small files (under 12 KB) are inlined into the
prompt; bigger ones are referenced by absolute path so the agent reads them itself.

```bash
speckfish constitution @.specify/memory/constitution-template.md   # your own principles file
speckfish constitution docs/team-constitution.md                 # same, without the @
speckfish specify @docs/brief.md                                 # a written brief instead of a line
speckfish plan @docs/stack.md                                    # constraints from a document
speckfish checklist @docs/quality.md
```

Real run on this machine: `constitution @constitution-template.md` produced a Spec Kit
`constitution.md` with the five principles of the template formalised (with its version/Sync Impact
Report), 133 s, 1.33 AI credits with Copilot.

Relative paths resolve against `--root`; a missing file fails loudly instead of being sent as text.
`review` and `drift` take a path natively — they do not need the `@`.

### Use it from VS Code (Copilot, Claude, Codex)

`speckfish editors` writes the entry points each tool documents, so the same steps are one
slash command or one task away:

`speckfish init` generates them **by default** (all four targets); use `--no-editors` to skip it, or
regenerate later:

```bash
speckfish editors                     # vscode + copilot + claude + codex
speckfish editors --targets claude    # only what you use
speckfish editors --prefix sf         # shorter slash commands: /sf-review
speckfish init --no-editors           # project setup without editor files
```

| Target | Files | How you invoke it |
|---|---|---|
| `vscode` | `.vscode/tasks.json` | Command Palette → **Run Task** → *spfish: review* (works with any agent, no extension needed) |
| `copilot` | `.github/skills/spfish-*/SKILL.md` | Copilot Chat: `/spfish-review`, `/spfish-specify`, `/spfish-plan`, `/spfish-drift`, `/spfish-doctor` |
| `claude` | `.claude/commands/spfish-*.md` | Claude Code: `/spfish-review` (custom slash commands, merged into skills) |
| `codex` | `$CODEX_HOME/prompts/spfish-*.md` (default `~/.codex/prompts`) | Codex CLI/IDE: `/prompts:spfish-review` |

The prefix is short on purpose: Spec Kit installs its own `/speckit-*` commands, and a long
`/speckfish-*` prefix made both families show up together when you typed `/speck`. Change it with
`--prefix` (e.g. `speckfish editors --prefix sf`).

Every generated file runs the real CLI in the integrated terminal and then tells the agent to read
`.speckfish/runs/<id>/state.json` and the Markdown reports, so the chat answer contains the verdict
and costs instead of a guess. They never edit the documents themselves.

Claude commands grant only their exact wrapper (`Bash(speckfish slash review:*)`, for example), so a
review command cannot run `implement`. Run `speckfish editors --targets claude` after upgrading: commands
generated by older releases keep the broad `Bash(speckfish:*)` rule until they are regenerated.

Two details that matter:

- The generated command is auto-detected: `speckfish` when the binary works, `python -m speckfish`
  when Device Guard blocks it (override with `--command`).
- Codex prompts are user-global (that is where Codex looks), not per-repo: point them elsewhere with
  `--codex-home`. Everything else lives in the repo and can be committed.

`--no-force` keeps files you have already edited.

### Language of the generated artifacts

Everything `speckfish` produces (specs, plans, reports, answer text) is written in **English by
default**, whatever language the input is in — including when your brief is in Spanish:

```bash
speckfish config                      # language: en
speckfish specify @docs/brief-es.md   # spec.md comes out in English
speckfish config language=es          # switch the whole project back to Spanish
```

The instruction is appended to every prompt (`Write every document, report and answer in English,
regardless of the language of the input material`), so it applies to `specify`, `plan`, `review`,
`drift` and every Spec Kit skill. Set `language=` to any code you like (`en`, `es`, `fr`, `de`, `pt`,
`it`; anything else is used as-is, capitalised).

The CLI's own messages, help, README and workflows are in English.

### Using your own provider (no Claude/OpenAI subscription)

Any agent CLI that can be pointed at an OpenAI-compatible endpoint works. `codex` is the direct route
because it reads a model provider from its own config, so no keys are stored in this repo:

```toml
# ~/.codex/config.toml
model = "deepseek-v4-flash"
model_provider = "nan"

[model_providers.nan]
name = "nan.builders"
base_url = "https://api.nan.builders/v1"   # must speak the Responses API
env_key = "NAN_API_KEY"
wire_api = "responses"
```

```bash
export NAN_API_KEY=...          # read by the agent CLI, never by speckfish
speckfish doctor --harness codex
speckfish plan --harness codex --allow-shell plan                 # workspace-write sandbox
speckfish review --harness codex --allow-shell review             # workspace-write for its report
speckfish implement "a tiny JSON task CLI" --harness codex --yes --unsafe
```

The adapter keeps these rules explicit:

- `wire_api = "chat"` is rejected outright; the provider must expose `/v1/responses`.
- Read-only steps run with `-s read-only`; design and other writing steps run with
  `-s workspace-write`. Both keep Codex's OS sandbox and normal approvals, with no
  `--dangerously-bypass-approvals-and-sandbox`.
- `implement` keeps the existing `--dangerously-bypass-approvals-and-sandbox` policy and therefore still
  requires `--unsafe` or `config unsafe=true`. Outside `implement`, Codex's shell use remains opt-in through
  `--allow-shell kind[,kind]`.

`speckfish` now also **verifies the artifact** instead of trusting the exit code: a `specify` run that
writes no `specs/*/spec.md` is reported as a failure.

Codex can run `specify`, `plan`, `tasks`, `analyze`, `review`, `drift`, `split` and the other step kinds with
the applicable sandbox profile. Copilot remains limited to `implement`: non-implement steps reject it rather
than silently granting all tools and paths.

### Which agent runs, and which model

`speckfish init --integration all` only writes **Spec Kit skills** for every agent. It does not
decide who runs the steps. The executor is picked independently, from `--harness`, `SPECKFISH_HARNESS`
or your saved choice in `~/.speckfish/harness.json`, and defaults to `auto` = the first agent CLI found
installed, in this order: **claude → copilot → codex**. A `harness` in `.speckfish/config.json` is ignored:
a repository cannot choose which agent runs on your machine. Copilot comes after Claude but is only
accepted by `implement`; `review`, `drift`, `split` and other non-implement steps reject it with exit 3, so
choose Claude or Codex explicitly for those steps when Copilot is the only installed CLI.

| Question | How it is decided |
|---|---|
| Which agent runs `specify`/`plan`/`review` | `--harness claude\|copilot\|codex` (also accepted after the subcommand), `SPECKFISH_HARNESS`, or your choice in `~/.speckfish/harness.json`; default `auto`. A repository's `harness` is ignored. Copilot is limited to `implement`; Codex uses its per-step sandbox and needs `--allow-shell` outside `implement` |
| Which model | you do not choose one by default: the agent CLI uses its own default/pinned model. Force it with `--model <name>` (forwarded to `claude --model`, `copilot --model`, `codex --model`) |
| What actually ran | every step records `harness` and `model` in `state.json` and `<step>.result.json`; the summary line prints `model: …` |

Measured on this machine (defaults, no `--model`):

| Harness | Model the CLI picked | Where it comes from |
|---|---|---|
| Claude Code | `claude-sonnet-5-5` | `modelUsage` in the JSON result |
| Copilot CLI | `gpt-6-luna` (with `mai-code-1.1-flash` for short turns) | `model.call_final_result` events in the JSONL |
| Codex CLI | n/a | not tested here |

```bash
speckfish specify "a JSON task CLI"                     # auto → claude on this machine
speckfish specify "a JSON task CLI" --harness copilot   # same work, Copilot
speckfish review --model claude-opus-4                 # pin the model for one step
```

Mixing is fine: skills installed for all three, execution with whichever agent you point at.

In the console, `/harness` and `/model` are pickers (arrows with the `[tui]` extra), and `--save` keeps the choice in
`~/.speckfish/harness.json` (for the model, `.speckfish/config.json`); outside it, `speckfish config
harness=claude` and `speckfish config model=opus` do the same. `config fallback=copilot` sets a second agent
that takes over when the first one runs out of quota or credentials, stored in `~/.speckfish/fallback.json`
(`--fallback` for one run). A `harness`, `fallback` or `permissions` in a cloned `.speckfish/config.json` is
ignored with a note.

**Only Codex `implement` needs the unsafe consent.** Safe steps use `-s read-only` or `-s workspace-write`
and require the exact `--allow-shell` grant instead. `implement` turns the sandbox and approvals off, so it
is refused until you accept it with `speckfish config unsafe=true`, `--unsafe` for one run, or
`SPECKFISH_UNSAFE=1`. The console asks when you choose Codex.

### Headless vs interactive

| Mode | Command | Behaviour |
|---|---|---|
| Headless (default) | `speckfish review` | One `-p` subprocess, no questions asked: the agent assumes defaults and the doubts show up later in the review report. Use it for CI and batch work. |
| Interactive | `speckfish review --interactive` | Launches the agent in **your terminal** (no `-p`): EGM renders its preset menu, asks for goldfish context and for line ranges, and you answer. Doubts get resolved on the spot instead of becoming assumptions. |

Both modes write the same artifacts to the same run directory; interactive runs are recorded with
`"interactive": true` in `state.json`. Interactive mode has no timeout and takes over the terminal,
so it is not meant for CI.

```bash
speckfish review --interactive                  # EGM asks, you decide
speckfish review --interactive --profile none   # same, literal EGM standard
```

What a real interactive run looks like (Claude Code, `plan.md` of a 75-line feature):

```
$ speckfish review --interactive
  Accessing workspace … Yes, I trust this folder
  → "Do you want to add more goldfish context? answer 'no extra context'"      → no extra context
  → menu: 1 interactive · 2 consolidated · 3 feature spec · 4 implementation · 5 type…
  → "Which ranges for the review?" 1 Stages 5-8 · 2 Stages 5-9 · 3 manual
  → Stage 5 written to artifacts/review/zoom_out_report.md
  exit 0 · 147.4s · state.json: {"interactive": true, "reports": [...], "blockers": 0}
```

### Exit codes

| Code | Meaning |
|---|---|
| `0` | step succeeded / review without blockers |
| `1` | review with blockers |
| `2` | execution error (timeout, budget, missing report) |
| `3` | incomplete environment (`doctor` fails), no quota or credentials, a corrupt `config.json`, an EGM that is not trusted, Codex `implement` without unsafe consent, Copilot outside `implement`, or a step without its required exact shell grant |
| `130` | interrupted with Ctrl+C |

## Settings and environment variables

`speckfish config` shows the project settings (`.speckfish/config.json`); `speckfish config KEY=VALUE` changes one.
If the file has a value of the wrong type or an impossible number, speckfish reports the file and key as an
environment error instead of printing a traceback; unknown keys are ignored with a warning.

| Key | Default | What it does |
|---|---|---|
| `harness` | `auto` | which agent CLI runs the steps: `claude`, `copilot`, `codex` or `auto` (the first installed). Stored in `~/.speckfish/harness.json`, not the repo |
| `fallback` | — | second agent for a step that stops on quota or credentials. Stored in `~/.speckfish/fallback.json`, not the repo |
| `model` | — | forwarded to the agent CLI; empty = the CLI's own choice |
| `language` | `en` | language of the generated documents |
| `profile` | `speckit` | review criteria profile |
| `permissions` | `scoped` | `scoped`: read-only steps (`review`, `drift`, the `--split` inventory) get no shell; `open`: every step gets every tool. Stored in `~/.speckfish/permissions.json`; a repo value is ignored |
| `allow_shell` | — | exact step kinds allowed to use a shell: Spec Kit scripts, plus every non-`implement` Codex step. Stored in `~/.speckfish/shell.json`; a repo value is ignored |
| `unsafe` | `false` | accept Codex `implement`, which runs with no sandbox or approvals. Saved for this project in `~/.speckfish/unsafe.json`, not in the repo: an `unsafe` inside `.speckfish/config.json` is ignored |
| `env_allowlist` | — | `NAME,PREFIX_*`: the only variables the agent inherits (plus what it needs to start and its provider's) |
| `keep_runs` | `50` | old run folders deleted after each command (`0` = never); a run `status` or `report` still needs is kept |
| `fullscreen` | `true` | the console takes the whole terminal |
| `verify` | `false` | `implement` runs each task's `check:` and unticks the tasks whose check fails (same as `--verify`). Stored in `~/.speckfish/verify.json` for this project, not in the repository; the saved hash covers the exact ordered check list |
| `verify_timeout` | `300` | seconds a `check:` command may run before it counts as failing |
| `verify_env_allowlist` | — | `NAME,PREFIX_*`: extra variables a `check:` may inherit. Stored in `~/.speckfish/verify-env.json` for this project, not in the repository; a repo value is ignored |
| `risk_paths` | — | comma list of extra path patterns (`src/legacy/*,ledger/`) that make a change risk tier 2; it can only raise a tier |
| `egm_root` · `specify` · `timeout.<step>` | | where EGM is, how to run Spec Kit, per-step timeouts in seconds |

| Variable | What it does |
|---|---|
| `SPECKFISH_HARNESS` · `SPECKFISH_EGM_ROOT` | override `harness` / `egm_root` |
| `SPECKFISH_UNSAFE=1` | accept an agent with no sandbox (for a disposable CI container) |
| `SPECKFISH_ENV_ALLOWLIST` | same as `env_allowlist` |
| `SPECKFISH_VERIFY_ENV_ALLOWLIST` | same as `verify_env_allowlist`, for `check:` commands |
| `SPECKFISH_TRUST_ALL=1` | skip the EGM trust check (disposable CI container only) |
| `SPECKFISH_HOME` | where `trusted.json` lives (default `~/.speckfish`) |
| `SPECKFISH_VERBOSE=1` · `SPECKFISH_FULLSCREEN=0` · `NO_COLOR` | keep every action / no full screen / no colour |
| `SPECKFISH_IDLE_SECONDS` · `SPECKFISH_RESULT_GRACE` · `SPECKFISH_POLL_SECONDS` | how long a silent agent may run, how long one that printed its final event may linger, how often those are checked |
| `SPECKFISH_SUSPEND_SECONDS` | a pause longer than this (default 30) between two looks at the agent is taken as the computer being suspended, and is not counted |

## How it works

1. **One subprocess per step.** `claude -p ...`, `copilot -p ...` or `codex exec ...`. Steps are
   never chained inside the same context: each one has to write its own artifact.
2. **Artifacts isolated per run.** Everything lands in `.speckfish/runs/<run-id>/`:
   `logs/<step>.log`, `artifacts/<step>/` (this is where EGM writes its reports, through
   `EGM artifact directory:`), `state.json` and `<step>.result.json`.
   That stops EGM from overwriting its fixed-name reports.
3. **`speckit` profile.** Without it, EGM judges a `plan.md` against its feature-spec standard and
   flags template-only sections as Blockers (missing *Alternatives Considered*, *Risks &
   Mitigations*…). The profile declares those out of scope and redirects the critique to
   consistency, mechanisms and technical risk. Measured: **2 Blockers → 0**, same cost.
4. **Structured verdict.** Claude gets `--json-schema` (`structured_output`: `verdict`,
   `blockers[]`, `majors`, `nits`, `reports[]`). For Copilot/Codex the consolidated Markdown
   report is parsed (tables or bullets, English or Spanish).
5. **Per-step cost limits.** `--max-budget-usd` (Claude) and `--max-ai-credits` (Copilot).
   Wall-clock timeout with process-tree kill: no agent CLI accepts `--timeout` or `--max-turns`,
   and `--print` can hang forever.
6. **EGM is never installed globally.** `--plugin-dir` points at `vendor/egm`, so user settings are
   untouched and the version is pinned in your repo.

## Security

speckfish runs agent CLIs that can read your repository and run commands as you, so it limits what they get
and what reaches them. The short version (full model and CI advice in [SECURITY.md](SECURITY.md)):

- **Shell is opt-in outside `implement`.** `review`, `drift`, `specify`, `plan`, `tasks`, `analyze` and the
  other Spec Kit steps run Claude with `Bash` and `PowerShell` denied. A step that needs its scripts must be
  granted with `--allow-shell kind[,kind]` for one run or `config allow_shell=...` in
  `~/.speckfish/shell.json`; otherwise it fails with exit 3 before launching. For Claude Spec Kit scripts,
  `--allow-shell` explicitly accepts execution **without a sandbox**; Codex commands stay inside its
  `-s read-only`/`-s workspace-write` sandbox. A repository's value is ignored. `permissions=open` is a
  separate user-only global grant stored in `~/.speckfish/permissions.json`.
- **Codex is sandboxed outside `implement`.** Read-only steps use `-s read-only`, writing/design steps
  `-s workspace-write`, and all non-`implement` steps need `--allow-shell`. Only `implement` uses the
  no-sandbox bypass, and that remains behind `config unsafe=true`.
- **EGM is pinned and trusted by hash.** `init` installs a verified version and trusts it; an EGM that comes
  with a repository is not loaded until you run `speckfish trust`.
- **`@file` stays inside the project** unless you pass `--allow-outside-root`.
- **Secrets**: `config env_allowlist=NAME,PREFIX_*` makes the agent inherit only what you list.
- **Logs stay out of git**: `init` adds `.speckfish/` to `.gitignore`.
- **The prompt stays out of argv.** Claude and Codex read it from stdin. Copilot has no documented stdin mode,
  so its prompt is written to a `0600` file inside the step's artifact directory and `-p` gets only a short
  instruction to read that path; the file is removed when the step ends. The text is not visible in `ps` or
  limited by the Windows command line.
- For CI or code you do not trust, use a disposable container with no credentials but the agent's own key.

## Observed cost (~75-line document)

| Step | Claude Code | Copilot CLI |
|---|---|---|
| specify | ~$0.26 / 49 s | — |
| plan | ~$0.21 / 46 s | — |
| review (`speckit` profile) | ~$1.0 / 4-5 min | 4.9 AI credits / ~7 min (10 subagents) |
| drift | ~$0.25 / 35 s | 0.63 AI credits / 64 s |

Figures come from each CLI's `total_cost_usd` / AI credits report; subscriptions are not billed the
same way. Always measure with `speckfish show`.

## Known limitations

- `structured_output` is a **soft contract**: when the model ignores it, parsing falls back to the
  Markdown report.
- EGM reports are free-form Markdown, so blocker/major/nit counts are heuristic.
- EGM can break the sequencing it promises with `Step=uninterrupted` (we have seen stage 6 launched
  in parallel with stage 5): keep the reports and never trust a single verdict blindly.
- `egm-brainstorm` / `egm-draft` run headless, but they are conversational by design: without a
  human they produce unvalidated hypotheses. Use them as draft generators.
- `pipeline` chains steps; `--gate` stops on the first failure or blocker.

## Development

```bash
uv venv && uv pip install -e ".[dev]"      # pytest, pytest-cov, ruff, mypy, prompt_toolkit, pyyaml
python -m pytest -q --cov=speckfish        # CI requires 80 % coverage
ruff check src tests && mypy
```

The README screenshots are regenerated with `python docs/screenshots/capture.py` (needs `pyte`, Node with
Playwright, `uv`, `git` and network; see the header of that script for what is real and what is scripted).

The suite is hermetic: no network and no agent CLI is invoked (steps run with `--dry-run`, the harness
is monkeypatched). CI runs it on Ubuntu and Windows, Python 3.10 and 3.12, on every push. macOS lives in
its own workflow (`tests-macos.yml`: weekly, on tags and manually) because this account's macOS runners
queue and then get cancelled without executing a step — that says nothing about the code.

`tests/test_e2e_fake_harness.py` runs `go` and `next` through the real CLI, runner and validators with a
fake harness that writes the expected artifacts, without invoking an agent or the network.

The former smoke suite is split by area under `tests/test_smoke_*.py` (CLI, editors, split, output,
feature batches, and the `go`/`next` flow), so a failure names the subsystem instead of one large file.

Branch → pull request → checks → squash merge. Details, including how a release is cut, are in
[CONTRIBUTING.md](CONTRIBUTING.md).

## License

MIT. Spec Kit is GitHub's, EGM is Google's (Apache-2.0); this orchestrator does not modify them,
it only invokes them.
