# Command reference

Everything in the CLI, including the options that are easy to miss. For the overview and the quick
start, see the [README](../README.md).

## Contents

- [Global flags](#global-flags)
- [Commands](#commands)
- [A complete worked example](#a-complete-worked-example)
- [Running and watching a step](#running-and-watching-a-step)
- [Reading the outcome](#reading-the-outcome)
- [Choosing the active feature](#choosing-the-active-feature)
- [Implementing every pending feature](#implementing-every-pending-feature)
- [Splitting a large brief](#splitting-a-large-brief)
- [Passing a Markdown file as input](#passing-a-markdown-file-as-input)
- [Editor integrations](#editor-integrations)
- [Language of the generated artifacts](#language-of-the-generated-artifacts)
- [Harnesses, providers and models](#harnesses-providers-and-models)
- [Headless vs interactive](#headless-vs-interactive)
- [Settings and environment variables](#settings-and-environment-variables)
- [Exit codes](#exit-codes)
- [How it works](#how-it-works)
- [Observed cost](#observed-cost)
- [Known limitations](#known-limitations)
- [Windows launcher blocked by Device Guard](#windows-launcher-blocked-by-device-guard)

## Global flags

Accepted by every command, before or after the subcommand:

| Flag | What it does |
|---|---|
| `--root <path>` | project root (default: cwd). `~` and `/c/...` are resolved on Windows |
| `--harness claude\|copilot\|codex` | which agent CLI runs the steps (default: the first installed). Copilot is limited to `implement`; Codex picks a sandbox profile per step and needs `--allow-shell` outside `implement` |
| `--model <name>` | forwarded to the agent CLI; otherwise the CLI picks its own |
| `--json` | machine-readable output on stdout |
| `--fallback <agent>` | if a step stops for quota or credentials, retry it once with this agent |
| `--allow-shell kind[,kind]` | opt in a shell for exact step kinds in this run; saved per project with `config allow_shell=...` |
| `--no-progress` / `--quiet` / `--dry-run` | silence the live line / the agent echo / run nothing, print the command |
| `--verbose` | keep every action the agent takes on screen, not only the milestones |
| `--unsafe` | accept an agent that runs with no sandbox (Codex `implement`) for this run |
| `--allow-outside-root` | let `@file` read files outside the project folder |
| `--stream` | forward the agent's own output (on by default) |

## Commands

### Setup and inspection

| Command | Options | What it does |
|---|---|---|
| `init` | `--integration claude\|copilot\|codex\|all\|list` · `--no-egm` · `--egm-ref` · `--no-editors` · `--prefix` | git + `specify init` + EGM in `vendor/` + editor commands |
| `doctor` | - | versions of specify/EGM/harness, whether EGM is the pinned commit and trusted, project state |
| `trust` | `--path` · `--show` | trust the EGM checkout this project uses (it runs with the agent's permissions) |
| `shell` | - | the interactive console (what `speckfish` alone opens in a terminal) |
| `features` | - | every feature under `specs/`, its artifacts and which one is active |
| `use [feature]` | number, name or path | show the numbered feature list and, in a terminal, choose one; `use 002` switches the active feature directly |
| `config [key=value]` | e.g. `config timeout.revise=3600`; see [Settings](#settings-and-environment-variables) | show or store project defaults |
| `runs` / `show` | `runs --clean --keep N` | list runs / detail one run |
| `editors` | `--targets` · `--command` · `--prefix` · `--codex-home` · `--no-force` | VS Code tasks, Copilot prompts, Claude commands, Codex prompts |

### Orchestration

| Command | Options | What it does |
|---|---|---|
| `go [idea\|@file]` | `--stack` · `--split`/`--no-split` · `--max-features` · `--feature` · `--implement` · `--yes` · `--verify` · `--review-chunks` · `--chunk` · `--jobs` · `--budget` · `--review-spec` · `--max-rounds` · `--majors` · `--fallback` | runs or resumes the whole chain for a new idea or existing features |
| `next` | `--feature` · `--stack` · `--explain` plus the `go` flow flags | runs only the one step the active feature needs next |
| `status` | - | where every feature stands, what is next and what it cost |

`go` runs `specify` (or `specify --split` for a long brief), `plan`, `tasks`, `analyze`, `review` and
`revise`. With `--implement --yes` it also implements in chunks, checks drift and can converge. It is
resumable: it works out what is missing from `specs/` and from earlier runs, so the same command starts
a project and continues it later.

`go --feature 002` restricts the whole chain to one existing feature. It accepts the same number,
directory name or path as `next --feature`. It cannot be combined with a new description, because
`--feature` points at something that already exists.

### Explore (optional, EGM)

| Command | Options | What it does |
|---|---|---|
| `brainstorm <idea\|@file>` | `--run-id` | `concepts_brief.md`: alternatives, risks, hypotheses |
| `draft <concept\|@file>` | `--run-id` | `design_draft.md`: design sketch (conversational) |

### Specify (Spec Kit)

| Command | Options | What it does |
|---|---|---|
| `constitution [principles\|@file]` | `--feature` | `.specify/memory/constitution.md` |
| `specify <desc\|@file>` | `--split` · `--max-features N` · `--inventory-only` · `--only 4,5,6` · `--from-feature N` · `--review` | `specs/NNN-slug/spec.md`, one per feature with `--split` |
| `plan [stack\|@file]` | `--feature` · `--all-features` | `plan.md`, `research.md`, `data-model.md`, `contracts/` |
| `tasks` | `--feature` · `--all-features` | `tasks.md` |
| `analyze` · `checklist` · `clarify` · `converge` | `--feature` (`analyze` also `--all-features`) | cross-check, checklist, clarification questions, remaining work |

### Verify (EGM)

| Command | Options | What it does |
|---|---|---|
| `review <doc>` | `--profile` · `--stage` · `--target-file` · `--interactive` · `--with-analyze` | goldfish review -> `consolidated_review_report.md` + verdict |
| `drift <dir>` | - | design vs code -> `DRIFT_REPORT.md` |
| `report` | `--full` · `--lines N` | print the report in the terminal |
| `pipeline <desc>` | `--stack` · `--target` · `--gate` · `--with-tasks` · `--with-analyze` · `--with-drift` | the older chain with one run id; `go` is the usual entry point |

### Ship

| Command | Options | What it does |
|---|---|---|
| `implement` | `--feature` · `--all` · `--yes` · `--verify` · `--strict` · `--review-chunks` · `--chunk` · `--max-chunks` · `--budget` | writes code and tests (one feature by default, gated on purpose); `--all` walks pending features in order; with `--verify` runs each task's `check:` and unticks the ones that fail; with `--review-chunks` reviews each chunk's diff by risk tier |
| `verify` | `--feature` · `--strict` · `--yes` | runs the `check:` of every ticked task, writes `verification.md` + `verify.json` (exit 0 clean, 1 failing, 2 no `tasks.md`) |
| `decide <Qn>` | `--approve` · `--reject` · `[note]` · `--feature` | closes an entry of the decision queue with your decision, note and the date |
| `findings` | `--feature` · `--stats` · `outcome <id> <outcome>` | the findings ledger: list, noise statistics, close a finding as `fixed`, `false`, `intentional` or `irrelevant` |
| `risk` | `--base REF` · `--json` | risk tier (0 docs, 1 code, 2 sensitive) of the change, with the paths that raise it; deterministic, no agent |

## A complete worked example

A 230-line requirements document with seven consolidated specs, run with Claude for the Spec Kit steps
(with the required shell opt-in) and Copilot for `implement`:

```bash
speckfish init --integration codex,copilot,claude
speckfish config language=es
speckfish config allow_shell=specify,plan,tasks

speckfish constitution @constitution-template.md --harness claude     # 2m27s -> 195 lines, 15 principles
speckfish specify @requirements.md --split --max-features 7 \
        --inventory-only --harness claude                              # 75s -> specs/features.json (7 features)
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

What the console shows while that runs:

```text
[specify-4] 00:13 | $ Get-Content -Raw .agents/skills/speckit-specify/SKILL.md
[specify-4] 02:04 | wrote specs/004-external-escalation-test-mode/spec.md

4 spec(s) generated
  specs/004-external-escalation-test-mode/spec.md
  ...

  run 20261114-230243  -  34m12s
```

## Running and watching a step

A three-minute silent subprocess looks like a hang, so while the agent runs there is one live line that
updates itself in place, cut to the width of the terminal so it never wraps:

```text
| constitution  00:21  -  listing .specify  -  7 actions
```

`[System.IO.File]::ReadAllText('C:\Users\me\proj\.agents\skills\speckit-constitution\SKILL.md')` shows as
`reading .agents/skills/speckit-constitution/SKILL.md`; `git status --short; git log ...` shows as
`git status`; `rg --files -g '*.csproj'` shows as `searching the project`.

Only milestones stay on screen: files written or edited, subagents started, warnings. Reads, listings and
commands only move the live line. `--verbose` (or `SPECKFISH_VERBOSE=1`, or `/verbose` in the console)
keeps every action. The activity comes from the CLI's own events, so it is real: which command ran,
which file was written, which subagent started.

Without a terminal (CI, a pipe) there is no live line: every action is one plain line, easy to grep:

```text
[specify-1] 00:13 | $ Get-Content -Raw .agents/skills/speckit-specify/SKILL.md
[specify-1] 00:21 | $ Get-ChildItem -Force -Recurse specs
[specify-1] 02:04 | wrote specs/001-api-v1-platform-foundation/spec.md
```

Agent JSON is never echoed: whole JSON lines and anything over 1200 characters stay in the log. When the
step ends the line is erased and the summary takes over, including what the agent did (`agent: 14
commands - wrote .specify/memory/constitution.md - 2 subagents`). Everything the agent printed is in
`.speckfish/runs/<id>/logs/<step>.log`, and `<step>.meta.json` next to it records how the step was run
(agent and version, arguments without the prompt, the prompt's length and hash, permissions, EGM commit
and trust, cost). Turn the live line off with `--no-progress` (implied by `--quiet` and `--json`). Colour
is used only on a terminal; `NO_COLOR` turns it off.

**Sleep and standby.** If the computer is suspended while a step runs, everything is frozen, agent
included. speckfish notices the pause, does not count it as the agent being silent or as part of the
duration, and says so (`the computer was suspended for 4h 08m; that time is not counted`). For a long
overnight run, keep the machine awake.

**Ctrl+C.** It prints `Stopping the agent...`, stops the whole tree of processes the agent started, and
checks that it is gone. If it could not, it says so and prints the exact command to do it by hand. A
second Ctrl+C forces it.

## Reading the outcome

The console shows a summary, never the agent's raw JSON. For a review that is:

```text
OK  review  -  3m22s  -  claude-sonnet-5-5  -  $1.29
  Apto con cambios. No hay Blockers. Hay 9 acciones Major consolidadas y varios Nits.

  does NOT meet the standard  -  0 blockers - 9 majors - 7 nits

  5 report(s):
    .speckfish/runs/20261113-211218/artifacts/review/consolidated_review_report.md   <- start here
    .speckfish/runs/20261113-211218/artifacts/review/comprehension_report.md
    ...

  artifacts: .speckfish/runs/20261113-211218/artifacts/review
  log:       .speckfish/runs/20261113-211218/logs/review.log
```

The verdict is the headline, the counts are one line, and paths are relative to the project. To read the
report without leaving the terminal:

```bash
speckfish report              # consolidated report of the latest run (first 40 lines)
speckfish report --full       # the whole thing
speckfish report 20261113-211218 --lines 100
```

When a step fails, the error is a sentence you can act on, never the agent's payload:

```text
FAILED  review  -  6s  -  exit 1
  ERROR  the agent ran out of quota (HTTP 429): You've hit your weekly limit - resets 8pm (Europe/Madrid)
  fix: wait for the limit to reset, or run the same step with another agent (`--harness claude`).
       Nothing was lost: retry the same command.
```

Out of quota (HTTP 429) and bad credentials (401/403) exit with **3** (environment), so a script can tell
"the document has problems" apart from "the agent could not run". The agent's full output stays in
`.speckfish/runs/<id>/logs/`.

## Choosing the active feature

Spec Kit works on one feature at a time: the one in `.specify/feature.json`. `speckfish plan`, `tasks`,
`analyze`, `checklist`, `converge` and `implement` act on the active feature by default.

```bash
speckfish features                       # what exists, what each one has, which one is active
speckfish use 002                        # switch the active feature directly
speckfish use                            # list them; in a terminal, pick one (Enter cancels)
speckfish plan "Swift 6" --feature 002   # switch and plan that one in one command
speckfish implement --yes --feature 002
```

```text
$ speckfish features
  001-json-task-cli                  [++-]
  002-open-remember-repos            [+--]
  003-safe-staging-commit            [+--]
* 009-settings-preferences           [+--]

* active (Spec Kit will work on it)   [+spec +plan +tasks]
```

`--feature` accepts a number (`002`), a directory name (`002-open-remember-repos`) or a path, and it
writes `.specify/feature.json`, the same file Spec Kit reads. A missing feature fails with the list of
what exists instead of guessing. The `use` command does the same without running a step; without a
terminal, or with `--json`, it returns the list and the active feature without blocking.

Every feature-oriented step (`plan`, `tasks`, `analyze`, `clarify`, `checklist`, `converge`, `review`,
`drift`) takes the same selection flags:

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
speckfish review --all-features --harness claude  # review picks plan.md, else spec.md
speckfish drift --all-features --harness claude
```

A batch shares one run id, stops at the first failure and prints where it stopped. Earlier features stay
done, so a re-run only redoes what is missing. If the agent CLI runs out of quota mid-batch, `--fallback`
finishes the feature with the other one; it only switches on quota/auth failures, once per feature. A
Copilot fallback is refused outside `implement`; use Claude or Codex. A Codex fallback also needs the
exact kind granted with `--allow-shell`.

## Implementing every pending feature

`implement --all` (also `--all-features`) writes code feature by feature, in `specs/` order. It skips
features whose tasks are all ticked and warns about feature folders without `tasks.md` or without any
tasks. The next feature only starts after the previous one finishes cleanly; a failure or blocking
decision stops the batch and the summary shows what was completed before it.

```bash
speckfish implement --all --yes                     # pending features, 001 -> 002 -> 003
speckfish implement --all --yes --verify --review-chunks
```

In the interactive console the command is `/implement --all`; the usual confirmation still runs first.

## Splitting a large brief

Spec Kit allows one feature per `/speckit-specify` invocation, so a brief describing three ideas lands
in a single mixed spec. Use `--split` to cut it first:

```bash
speckfish specify @docs/brief.md --split                  # up to 6 features
speckfish specify @docs/brief.md --split --max-features 4
```

It makes two kinds of call: an inventory that must answer with JSON (`{"features": [...]}`) and then
one `/speckit-specify` per feature, each with a self-contained description. Everything lands in one run
(`runs/<id>/split.json` + `specify-N.result.json`), and the console lists what it decided:

```text
run 20261113-2043: 3 feature(s)
  - exports CSV reports
  - tags and filtering
  - shared work file
  [ok] split 41s cost=1.1 credits
  [ok] specify-1 152s cost=2.2 credits
```

Cost is one extra model call for the inventory. If the inventory says it is a single feature, you get
one spec, same as without `--split`. Always review the split list before planning: the split is a reading
of your brief, not a requirement.

Review the cut before paying for it:

```bash
speckfish specify @requirements.md --split --max-features 7 --inventory-only
cat specs/features.json          # titles, descriptions, why, notes, open questions
```

It writes `specs/features.json` and stops, so you can drop or merge features before any spec is
generated. A long split can stop halfway; continue without paying for the inventory again:

```bash
speckfish specify --split --only 5,6,7 --harness claude     # these features, from specs/features.json
speckfish specify --split --from-feature 5 --harness claude  # this one onwards
```

Per-step timeouts are configurable and generous by default (specify/plan/tasks 30 min, review 30 min,
implement 60 min), because a local model can take 8-9 minutes per spec:

```bash
speckfish config timeout.specify=2400
```

Harnesses without `--json-schema` (Copilot) answer in prose: the inventory is recovered from the step
log, preferring the richest `features` array over schemas or examples.

Add `--review` and EGM reviews each spec as soon as it is written (one goldfish review per feature, so
this multiplies the cost):

```bash
speckfish specify @docs/brief.md --split --review     # split, specify and goldfish-review each spec
speckfish specify "one feature" --review              # same for a single spec
```

Without `--review`, specifying never calls EGM: `review` is its own step, and the usual place to run it
is on `plan.md`, once the technical decisions exist.

## Passing a Markdown file as input

Any step that takes text accepts a file instead: prefix the argument with `@`, or pass a path that clearly
is one (`.md`, `.markdown`, `.txt`, `.rst`). Small files (under 12 KB) are inlined into the prompt; bigger
ones are referenced by absolute path so the agent reads them itself.

```bash
speckfish constitution @.specify/memory/constitution-template.md   # your own principles file
speckfish constitution docs/team-constitution.md                 # same, without the @
speckfish specify @docs/brief.md                                 # a written brief instead of a line
speckfish plan @docs/stack.md                                    # constraints from a document
speckfish checklist @docs/quality.md
```

Relative paths resolve against `--root`; a missing file fails loudly instead of being sent as text.
`review` and `drift` take a path natively, so they do not need the `@`.

## Editor integrations

`speckfish editors` writes the entry points each tool documents, so the same steps are one slash command
or one task away. `speckfish init` generates them by default (all four targets); use `--no-editors` to
skip it, or regenerate later:

```bash
speckfish editors                     # vscode + copilot + claude + codex
speckfish editors --targets claude    # only what you use
speckfish editors --prefix sf         # shorter slash commands: /sf-review
speckfish init --no-editors           # project setup without editor files
```

| Target | Files | How you invoke it |
|---|---|---|
| `vscode` | `.vscode/tasks.json` | Command Palette -> **Run Task** -> *spfish: review* (works with any agent, no extension needed) |
| `copilot` | `.github/skills/spfish-*/SKILL.md` | Copilot Chat: `/spfish-review`, `/spfish-specify`, `/spfish-plan`, `/spfish-drift`, `/spfish-doctor` |
| `claude` | `.claude/commands/spfish-*.md` | Claude Code: `/spfish-review` (custom slash commands, merged into skills) |
| `codex` | `$CODEX_HOME/prompts/spfish-*.md` (default `~/.codex/prompts`) | Codex CLI/IDE: `/prompts:spfish-review` |

The prefix is short on purpose: Spec Kit installs its own `/speckit-*` commands, and a long
`/speckfish-*` prefix made both families show up together when you typed `/speck`. Change it with
`--prefix` (e.g. `speckfish editors --prefix sf`).

Every generated file runs the real CLI in the integrated terminal and then tells the agent to read
`.speckfish/runs/<id>/state.json` and the Markdown reports, so the chat answer contains the verdict and
costs instead of a guess. They never edit the documents themselves.

Claude commands grant only their exact wrapper (`Bash(speckfish slash review:*)`, for example), so a
review command cannot run `implement`. Run `speckfish editors --targets claude` after upgrading: commands
generated by older releases keep the broad `Bash(speckfish:*)` rule until they are regenerated.

Two details that matter:

- The generated command is auto-detected: `speckfish` when the binary works, `python -m speckfish` when
  Device Guard blocks it (override with `--command`).
- Codex prompts are user-global (that is where Codex looks), not per-repo: point them elsewhere with
  `--codex-home`. Everything else lives in the repo and can be committed. `--no-force` keeps files you
  have already edited.

## Language of the generated artifacts

Everything `speckfish` produces (specs, plans, reports, answer text) is written in English by default,
whatever language the input is in, including when your brief is in Spanish:

```bash
speckfish config                      # language: en
speckfish specify @docs/brief-es.md   # spec.md comes out in English
speckfish config language=es          # switch the whole project back to Spanish
```

The instruction is appended to every prompt (`Write every document, report and answer in English,
regardless of the language of the input material`), so it applies to `specify`, `plan`, `review`, `drift`
and every Spec Kit skill. Set `language=` to any code you like (`en`, `es`, `fr`, `de`, `pt`, `it`;
anything else is used as-is, capitalised). The CLI's own messages, help, README and workflows are in
English.

## Harnesses, providers and models

| Harness | Status | Notes |
|---|---|---|
| **Claude Code** | Verified end-to-end | `specify` -> `plan` -> `egm-review` (7 subagents via `Agent`) -> `egm-drift-report`; verdict through `--json-schema`; ~$0.85-1.04 per review |
| **GitHub Copilot CLI** | Verified for `implement`; rejected for other steps | Historical full review: 10 subagents, 0 blockers with the `speckit` profile, 8 majors; 4.9 AI credits. The current policy allows Copilot only for `implement`, because its CLI cannot be scoped per step |
| **Codex CLI** | Step-specific sandbox profiles | Read-only steps (`analyze`, `audit`, `split`) use `-s read-only`; `review`, `drift`, design and other writing steps use `-s workspace-write` because they write reports or project files; `implement` keeps the sandbox bypass behind the existing `unsafe` consent. Every non-`implement` step still needs an exact `--allow-shell` grant because Codex runs commands inside its sandbox |

`speckfish` counts the subagents launched by each run (Claude: `subagent_stats.spawned`; Copilot:
`subagent.started` events) and stores it in the step result. That is the evidence that a review was a
real Goldfish review and not a same-context review.

**Harness vs provider.** The harness is the agent CLI that runs a step (`claude`, `copilot`, `codex`). The
provider is where its model comes from. Running `codex` against `nan.builders` is still `--harness codex`:
nan only decides which model answers.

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
- Read-only steps run with `-s read-only`; design, review, drift and other writing steps run with
  `-s workspace-write`. Both keep Codex's OS sandbox and normal approvals, with no
  `--dangerously-bypass-approvals-and-sandbox`.
- `implement` keeps the existing `--dangerously-bypass-approvals-and-sandbox` policy and therefore still
  requires `--unsafe` or `config unsafe=true`. Outside `implement`, Codex's shell use remains opt-in
  through `--allow-shell kind[,kind]`.

`speckfish` also verifies the artifact instead of trusting the exit code: a `specify` run that writes no
`specs/*/spec.md` is reported as a failure.

### Which agent runs, and which model

`speckfish init --integration all` only writes Spec Kit skills for every agent. It does not decide who
runs the steps. The executor is picked independently, from `--harness`, `SPECKFISH_HARNESS` or your
saved choice in `~/.speckfish/harness.json`, and defaults to `auto`: the first agent CLI found installed,
in this order: **claude -> copilot -> codex**. A `harness` in `.speckfish/config.json` is ignored: a
repository cannot choose which agent runs on your machine. Copilot comes after Claude but is only
accepted by `implement`; `review`, `drift`, `split` and other non-implement steps reject it with exit 3,
so choose Claude or Codex explicitly for those steps when Copilot is the only installed CLI.

| Question | How it is decided |
|---|---|
| Which agent runs `specify`/`plan`/`review` | `--harness claude\|copilot\|codex` (also accepted after the subcommand), `SPECKFISH_HARNESS`, or your choice in `~/.speckfish/harness.json`; default `auto`. A repository's `harness` is ignored. Copilot is limited to `implement`; Codex uses its per-step sandbox and needs `--allow-shell` outside `implement` |
| Which model | you do not choose one by default: the agent CLI uses its own default/pinned model. Force it with `--model <name>` (forwarded to `claude --model`, `copilot --model`, `codex --model`) |
| What actually ran | every step records `harness` and `model` in `state.json` and `<step>.result.json`; the summary line prints `model: ...` |

Measured on this machine (defaults, no `--model`):

| Harness | Model the CLI picked | Where it comes from |
|---|---|---|
| Claude Code | `claude-sonnet-5-5` | `modelUsage` in the JSON result |
| Copilot CLI | `gpt-6-luna` (with `mai-code-1.1-flash` for short turns) | `model.call_final_result` events in the JSONL |
| Codex CLI | n/a | not tested here |

```bash
speckfish specify "a JSON task CLI"                     # auto -> claude on this machine
speckfish specify "a JSON task CLI" --harness copilot   # same work, Copilot
speckfish review --model claude-opus-4                 # pin the model for one step
```

Mixing is fine: skills installed for all three, execution with whichever agent you point at. In the
console, `/harness` and `/model` are pickers (arrows with the `[tui]` extra), and `--save` keeps the choice
in `~/.speckfish/harness.json` (for the model, `.speckfish/config.json`). Outside it, `speckfish config
harness=claude` and `speckfish config model=opus` do the same. `config fallback=copilot` sets a second
agent that takes over when the first one runs out of quota or credentials, stored in
`~/.speckfish/fallback.json` (`--fallback` for one run). A `harness`, `fallback` or `permissions` in a
cloned `.speckfish/config.json` is ignored with a note.

**Only Codex `implement` needs the unsafe consent.** Safe steps use `-s read-only` or
`-s workspace-write` and require the exact `--allow-shell` grant instead. `implement` turns the sandbox
and approvals off, so it is refused until you accept it with `speckfish config unsafe=true`, `--unsafe`
for one run, or `SPECKFISH_UNSAFE=1`. The console asks when you choose Codex.

## Headless vs interactive

| Mode | Command | Behaviour |
|---|---|---|
| Headless (default) | `speckfish review` | One `-p` subprocess, no questions asked: the agent assumes defaults and the doubts show up later in the review report. Use it for CI and batch work. |
| Interactive | `speckfish review --interactive` | Launches the agent in your terminal (no `-p`): EGM renders its preset menu, asks for goldfish context and for line ranges, and you answer. Doubts get resolved on the spot instead of becoming assumptions. |

Both modes write the same artifacts to the same run directory; interactive runs are recorded with
`"interactive": true` in `state.json`. Interactive mode has no timeout and takes over the terminal, so it
is not meant for CI.

```bash
speckfish review --interactive                  # EGM asks, you decide
speckfish review --interactive --profile none   # same, literal EGM standard
```

## Settings and environment variables

`speckfish config` shows the project settings (`.speckfish/config.json`); `speckfish config KEY=VALUE`
changes one. If the file has a value of the wrong type or an impossible number, speckfish reports the
file and key as an environment error instead of printing a traceback; unknown keys are ignored with a
warning.

| Key | Default | What it does |
|---|---|---|
| `harness` | `auto` | which agent CLI runs the steps: `claude`, `copilot`, `codex` or `auto` (the first installed). Stored in `~/.speckfish/harness.json`, not the repo |
| `fallback` | - | second agent for a step that stops on quota or credentials. Stored in `~/.speckfish/fallback.json`, not the repo |
| `model` | - | forwarded to the agent CLI; empty = the CLI's own choice |
| `language` | `en` | language of the generated documents |
| `profile` | `speckit` | review criteria profile |
| `permissions` | `scoped` | `scoped`: review/drift and analysis steps get no shell; `open`: every step gets every tool. Stored in `~/.speckfish/permissions.json`; a repo value is ignored |
| `allow_shell` | - | exact step kinds allowed to use a shell: Spec Kit scripts, plus every non-`implement` Codex step. Stored in `~/.speckfish/shell.json`; a repo value is ignored |
| `unsafe` | `false` | accept Codex `implement`, which runs with no sandbox or approvals. Saved for this project in `~/.speckfish/unsafe.json`, not in the repo: an `unsafe` inside `.speckfish/config.json` is ignored |
| `env_allowlist` | - | `NAME,PREFIX_*`: the only variables the agent inherits (plus what it needs to start and its provider's) |
| `keep_runs` | `50` | old run folders deleted after each command (`0` = never); a run `status` or `report` still needs is kept |
| `fullscreen` | `true` | the console takes the whole terminal |
| `verify` | `false` | `implement` runs each task's `check:` and unticks the tasks whose check fails (same as `--verify`). Stored in `~/.speckfish/verify.json` for this project, not in the repository; the saved hash covers the exact ordered check list |
| `verify_timeout` | `300` | seconds a `check:` command may run before it counts as failing |
| `verify_env_allowlist` | - | `NAME,PREFIX_*`: extra variables a `check:` may inherit. Stored in `~/.speckfish/verify-env.json` for this project, not in the repository; a repo value is ignored |
| `risk_paths` | - | comma list of extra path patterns (`src/legacy/*,ledger/`) that make a change risk tier 2; it can only raise a tier |
| `egm_root` - `specify` - `timeout.<step>` |  | where EGM is, how to run Spec Kit, per-step timeouts in seconds |

| Variable | What it does |
|---|---|
| `SPECKFISH_HARNESS` - `SPECKFISH_EGM_ROOT` | override `harness` / `egm_root` |
| `SPECKFISH_UNSAFE=1` | accept an agent with no sandbox (for a disposable CI container) |
| `SPECKFISH_ENV_ALLOWLIST` | same as `env_allowlist` |
| `SPECKFISH_VERIFY_ENV_ALLOWLIST` | same as `verify_env_allowlist`, for `check:` commands |
| `SPECKFISH_TRUST_ALL=1` | skip the EGM trust check (disposable CI container only) |
| `SPECKFISH_HOME` | where `trusted.json` lives (default `~/.speckfish`) |
| `SPECKFISH_VERBOSE=1` - `SPECKFISH_FULLSCREEN=0` - `NO_COLOR` | keep every action / no full screen / no colour |
| `SPECKFISH_IDLE_SECONDS` - `SPECKFISH_RESULT_GRACE` - `SPECKFISH_POLL_SECONDS` | how long a silent agent may run, how long one that printed its final event may linger, how often those are checked |
| `SPECKFISH_SUSPEND_SECONDS` | a pause longer than this (default 30) between two looks at the agent is taken as the computer being suspended, and is not counted |

## Exit codes

| Code | Meaning |
|---|---|
| `0` | step succeeded / review without blockers |
| `1` | review with blockers |
| `2` | execution error (timeout, budget, missing report) |
| `3` | incomplete environment (`doctor` fails), no quota or credentials, a corrupt `config.json`, an EGM that is not trusted, Codex `implement` without unsafe consent, Copilot outside `implement`, or a step without its required exact shell grant |
| `130` | interrupted with Ctrl+C |

## How it works

1. **One subprocess per step.** `claude -p ...`, `copilot -p ...` or `codex exec ...`. Steps are never
   chained inside the same context: each one has to write its own artifact.
2. **Artifacts isolated per run.** Everything lands in `.speckfish/runs/<run-id>/`:
   `logs/<step>.log`, `artifacts/<step>/` (this is where EGM writes its reports, through
   `EGM artifact directory:`), `state.json` and `<step>.result.json`. That stops EGM from overwriting
   its fixed-name reports.
3. **`speckit` profile.** Without it, EGM judges a `plan.md` against its feature-spec standard and flags
   template-only sections as Blockers (missing *Alternatives Considered*, *Risks & Mitigations*...).
   The profile declares those out of scope and redirects the critique to consistency, mechanisms and
   technical risk. Measured: **2 Blockers -> 0**, same cost.
4. **Structured verdict.** Claude gets `--json-schema` (`structured_output`: `verdict`, `blockers[]`,
   `majors`, `nits`, `reports[]`). For Copilot/Codex the consolidated Markdown report is parsed (tables
   or bullets, English or Spanish).
5. **Per-step cost limits.** `--max-budget-usd` (Claude) and `--max-ai-credits` (Copilot). Wall-clock
   timeout with process-tree kill: no agent CLI accepts `--timeout` or `--max-turns`, and `--print` can
   hang forever.
6. **EGM is never installed globally.** `--plugin-dir` points at `vendor/egm`, so user settings are
   untouched and the version is pinned in your repo.

## Observed cost

Figures for a ~75-line document, from each CLI's `total_cost_usd` / AI credits report. Subscriptions are
not billed the same way. Always measure with `speckfish show`.

| Step | Claude Code | Copilot CLI |
|---|---|---|
| specify | ~$0.26 / 49 s | - |
| plan | ~$0.21 / 46 s | - |
| review (`speckit` profile) | ~$1.0 / 4-5 min | 4.9 AI credits / ~7 min (10 subagents) |
| drift | ~$0.25 / 35 s | 0.63 AI credits / 64 s |

## Known limitations

- `structured_output` is a soft contract: when the model ignores it, parsing falls back to the Markdown
  report.
- EGM reports are free-form Markdown, so blocker/major/nit counts are heuristic.
- EGM can break the sequencing it promises with `Step=uninterrupted` (we have seen stage 6 launched in
  parallel with stage 5): keep the reports and never trust a single verdict blindly.
- `egm-brainstorm` / `egm-draft` run headless, but they are conversational by design: without a human they
  produce unvalidated hypotheses. Use them as draft generators.
- `pipeline` chains steps; `--gate` stops on the first failure or blocker. New projects should use `go`.

## Windows launcher blocked by Device Guard

Some managed Windows machines block the unsigned console-script `.exe` that pip/uv generates
(`'speckfish.exe' has been blocked by your organization's Device Guard policy`), while `python.exe` runs
fine. `uv tool install` puts the package in its own isolated venv, so `python -m speckfish` fails with a
plain `python` on PATH ("No module named speckfish"). Pick one of these:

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

Two Windows details worth knowing: `PATHEXT` resolves `.EXE` before `.BAT`, so a `speckfish.bat` never
wins over the blocked `speckfish.exe` (uninstall the stub or rename the `.bat`); and the `--user` install
also generates an `.exe`, which is harmless because you never call it.
