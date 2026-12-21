# Software Factory: Architecture (v2)

A small, local AI software factory built on Claude Code. You give it a design
doc. A **BA agent** turns the doc into small stories with solid acceptance
criteria, in an order that is easy to review. You approve them once. The
factory then drives every story through a fixed pipeline on its own: QA design
→ plan → build → verify → review → QA test → integrate. Each finished story
lands in a **review queue**, and you review them one at a time, in order,
whenever it suits you. When all are accepted, you release to `main`.

The flow is **generic**: nothing in it is specific to one project. Everything
project-specific (how to start the service, which checks to run, what kind of
QA fits) lives in `factory.config.json` and in the stories.
First test project: the **Expense Approval Service** (`docs/design.md`).

It is built for a **Claude Pro plan** (5-hour usage windows, no unlimited
tokens). Section 7, context engineering, is as important as the pipeline itself.

> **For Claude Code:** this file is a build spec. Section 11 lists every file to
> create. Section 12 is the order to build them in. Don't invent extra
> components; if something here is unclear, ask before building it.

---

## 1. Principles

1. **The design doc is the source of truth.** Stories, acceptance criteria and
   rules all come from it. Agents never change it; better ideas go to the
   human as notes or proposed stories.
2. **Acceptance criteria are settled before any code.** Every criterion is
   testable, traceable to a spec section, and approved by the human.
3. **Small stories only.** One story = one focused change, roughly under 300
   changed lines. Anything bigger gets split.
4. **Trust comes from checks, not from the model.** A story moves on when
   deterministic checks pass, not when an agent says so.
5. **Separate roles, separate context.** Whoever writes the code doesn't review
   or QA it. QA cases are written from the criteria before the code exists.
6. **The human is involved in two places:** approving the stories up front,
   and reviewing each finished story in order (never one giant diff). The
   factory never waits for a review; it keeps building. The only other
   interruption is an escalation (section 5.3), which goes straight to the human.
7. **Scripts before agents.** Anything deterministic (board updates, starting
   services, running checks, merging) is a script, which costs no tokens.
8. **Everything is visible and resumable.** The board and run log show what
   happened. A run interrupted by a usage limit picks up where it stopped.

---

## 2. Overview

```mermaid
flowchart TD
  H1([Human gate 1<br/>approve stories + AC]) --> RUN
  SPEC[docs/design.md] --> BA[BA agent<br/>stories + G/W/T AC]
  BA --> CR[AC critic]
  CR -->|questions| H1
  CR --> H1
  subgraph RUN [Automatic, per story]
    QD[QA Designer<br/>test cases] --> P[Planner]
    P --> B[Builder]
    B --> V[Verifier<br/>scripts]
    V -->|fail, max 3| B
    V --> R[Reviewer]
    R -->|changes, max 2 rounds| B
    R --> QT[QA Tester<br/>HTTP / browser / CLI]
    QT -->|bug in AC, max 2 rounds| B
    QT --> I[Squash-merge into<br/>integration branch]
  end
  QT -.->|gap outside AC| PROP[Proposed stories]
  RUN -.->|escalation| ESC([Human: escalation])
  I --> Q[(Review queue<br/>in story order)]
  Q --> H2([Human gate 2<br/>review one story at a time])
  H2 -->|changes| FIX[Fix story at front of TODO]
  FIX --> RUN
  H2 -->|all accepted| MAIN[Release: integration → main]
  PROP --> H2
```

| # | Component | Kind | Model | Responsibility |
|---|---|---|---|---|
| 1 | Spec | `docs/design.md` | — | What to build |
| 2 | BA | subagent | sonnet | Splits the spec into stories with Given/When/Then AC |
| 3 | AC critic | subagent | sonnet | Finds gaps and ambiguity in the AC; turns them into questions |
| 4 | Project Manager | subagent | haiku | Decisions only: next story, escalations, final report |
| 5 | Board + run log | `.factory/` + `factory.py` | — (script) | Shared state; only changed through the script |
| 6 | Driver + orchestrator | `factory.py loop` + skill `/factory-run-one` | one fresh session per story | Driver starts a new headless session per story; the skill runs that story's pipeline |
| 7 | QA Designer | subagent | sonnet | Writes QA test cases from the AC, before any code |
| 8 | Planner | subagent, read-only | **opus** | Turns a story into a concrete plan, or asks a question |
| 9 | Builder | subagent | sonnet | Writes the failing test, then the code |
| 10 | Verifier | `factory.py verify` | — (script) | Lint, types, tests, "tests are real", story checks |
| 11 | Reviewer | subagent, read-only | sonnet | Checks the diff against the story with fresh eyes |
| 12 | QA Tester | subagent | sonnet | Starts the app, runs QA cases, explores edge cases like a manual tester |
| 13 | Guardrails | `CLAUDE.md` + `settings.json` + hooks | — | Hard limits the agents can't cross |

Every story runs in its **own fresh session**, and inside it the heavy work runs
in subagents, so no context carries over except what is written to disk
(section 7).

---

## 3. Stories and acceptance criteria (BA + AC critic)

### 3.1 BA agent

Reads `docs/design.md` once and writes the draft board through `factory.py`.

Each story has:
- `id`, `title`, `spec_section` (the exact headings it implements)
- `depends_on`, `parallel_ok`
- `acceptance`: a list of criteria in **Given / When / Then** form. Exact values
  from the spec (status codes, field names, error shapes, order of checks) are
  copied **word for word**.
- `checks`: for each criterion, how it is proven: `unit`, `http`, `browser`,
  `cli` or `manual-note`. A criterion with no way to prove it is not ready.
- `qa_level`: `light` (QA Tester runs the designed cases only) or `full`
  (designed cases plus exploratory testing). Skeleton and docs stories are `light`.

If the doc already lists stories (the example's does), the BA keeps that split and
only writes or sharpens the AC.

### 3.2 AC critic

One pass over the **whole board** (not per story, to save tokens). It looks
for missing error cases, unstated defaults, conflicting rules, criteria that
can't be tested, and stories that are too big. Its output is either fixes to
the AC (applied through `factory.py`) or questions for the human.

### 3.3 Review order

The BA orders stories by dependency first, then by **what a reviewer needs to
see first**, so the review queue reads like a story of the system:
skeleton → data model → core happy path → validation and errors → business
rules → outside integrations → edge cases → docs. Each story's `review_order`
is its position in that list. Gate 1 approves the order too.

### 3.4 Definition of Ready (human gate 1)

`/factory-plan` ends by showing `board.md` and the open questions. The human
answers the questions and approves. Only then do stories move from `DRAFT` to
`TODO`. After this the run needs no human until gate 2, unless something
escalates.

---

## 4. Board, state and run log

### 4.1 Where state lives

- `.factory/` is **gitignored** and lives in the main checkout only. Story
  branches never contain it, so it can't cause merge conflicts and git history
  stays clean.
- The board is changed **only** through `factory.py`. Direct edits to
  `board.json` are denied for every agent in `settings.json`. This replaces
  the old "who is editing" hook, which couldn't tell agents apart.
- Every `factory.py` write also appends to `log.jsonl` and regenerates
  `board.md`, so logging and the readable board never drift.

### 4.2 `factory.py` commands

| Command | What it does |
|---|---|
| `init` / `add-story` / `set-ac` | Used by the BA and critic to build the board |
| `approve-board` | Human gate 1: `DRAFT` → `TODO` |
| `next` | First `TODO` story whose dependencies are `INTEGRATED` or `DONE`; skips stories blocked by an escalation |
| `set-status <id> <STATUS> [--note]` | Validates the transition against the state machine below |
| `card <id>` | Prints the **story card**: story, AC, QA cases path, and only the spec sections it names (section 7) |
| `up` / `down` / `health` | Starts, stops and checks the services from `factory.config.json` |
| `verify <id>` | Runs the verifier (section 5.4); prints a short summary, full output to a file |
| `branch <id>` / `integrate <id>` | Git: story branch; squash-merge into integration as **one commit per story**, then write the review packet |
| `review next` / `accept <id>` / `changes <id> "note"` | Review queue (section 5.2) |
| `release` | Only when every story is `ACCEPTED`: merge integration into main, mark `DONE` |
| `loop [--max N]` | The driver: one fresh `claude -p` session per story (section 5.1) |
| `usage` | Token and cost totals per story, per agent run and per day (section 7.8) |
| `report` | Done / blocked / proposed / in review, attempts, tokens used |

### 4.3 `factory.config.json` (project-specific, written once, committed)

```json
{
  "project": "Expense Approval Service",
  "spec": "docs/design.md",
  "base_branch": "main",
  "integration_branch": "factory/integration",
  "services": [
    {"name": "mocks", "start": "python mocks/run_mocks.py", "health": "http://127.0.0.1:9000/health"},
    {"name": "app",   "start": "python run.py",            "health": "http://127.0.0.1:8000/health"}
  ],
  "check": "make check",
  "qa_surfaces": ["http"],
  "retry_limits": {"verify": 3, "review": 2, "qa": 2}
}
```

`qa_surfaces` tells the QA agents what they may use: `http`, `browser`, `cli`.
A project with a frontend adds `"browser"` and a `"web_url"`.
The example paths above are examples; the BA confirms the real ones from the repo.

### 4.4 `.factory/board.json` (one story shown)

```json
{
  "stories": [
    {
      "id": "S2",
      "title": "Create and get expense, validation, CREATED audit",
      "spec_section": ["Part A: Expenses", "Data model"],
      "depends_on": ["S1"],
      "parallel_ok": false,
      "acceptance": [
        {"id": "S2-AC1", "given": "the service is running",
         "when": "POST /expenses with a valid body",
         "then": "201 and the stored expense with status PENDING",
         "check": "http"}
      ],
      "qa_level": "full",
      "status": "TODO",
      "attempts": {"verify": 0, "review": 0, "qa": 0},
      "parent": null,
      "branch": null,
      "started_at": null,
      "finished_at": null,
      "notes": []
    }
  ]
}
```

A QA bug is recorded as a defect on the same story (`S2-BUG1` in `notes` and
in `.factory/runs/S2/qa_report.md`). A gap outside the AC becomes a new story
with `status: PROPOSED` and `parent: "S2"`. Proposed stories are never built
until the human approves them at gate 2.

### 4.5 Story states

```mermaid
stateDiagram-v2
  [*] --> DRAFT
  DRAFT --> TODO: human gate 1
  TODO --> QA_DESIGN
  QA_DESIGN --> PLANNING
  PLANNING --> NEEDS_HUMAN: question the spec can't answer
  PLANNING --> BUILDING
  BUILDING --> VERIFYING
  VERIFYING --> BUILDING: checks fail (max 3)
  VERIFYING --> FAILED: still failing after 3
  VERIFYING --> REVIEW
  REVIEW --> BUILDING: changes requested (max 2 rounds)
  REVIEW --> FAILED: still blocking after 2 rounds
  REVIEW --> QA_TESTING
  QA_TESTING --> BUILDING: bug against the AC (max 2 rounds)
  QA_TESTING --> FAILED: still buggy after 2 rounds
  QA_TESTING --> INTEGRATED: QA passes, merged into integration
  INTEGRATED --> ACCEPTED: human review approves
  INTEGRATED --> CHANGES: human review asks for changes
  CHANGES --> ACCEPTED: fix story integrated and accepted
  ACCEPTED --> DONE: release
  NEEDS_HUMAN --> TODO: human answers
  FAILED --> TODO: human fixes or re-scopes
  DONE --> [*]
```

Review works the normal company way: if the reviewer requests changes, the
story goes back to the builder **with the comments**. That can happen twice.
If the third review still has blocking items, the story is escalated instead
of looping forever. QA works the same way.

### 4.6 Files per story run

`.factory/runs/<id>/` holds small handoff files: `qa_cases.md`, `plan.md`,
`verify.log`, `review.md`, `qa_report.md` (with request/response evidence),
`summary.md` (what this story left behind for later stories) and
`review_packet.md` (for the human). Agents pass **paths** to each other, never
the file contents (section 7).

---

## 5. Pipeline

### 5.1 Driver (`factory.py loop`) and orchestrator (`/factory-run-one`)

**The driver** is a plain Python loop, so it costs no tokens:
1. `factory.py up` (start services, wait for health).
2. `next` → story id. None left → stop, print the report, `down`.
3. Run `claude -p "/factory-run-one <id>" --output-format json
   --permission-mode acceptEdits`. This is a **brand-new session** with an
   empty context.
4. Read the JSON result: record tokens, cost, turns and duration in the usage
   database (section 7.8). Read the board to see where the story ended up.
5. If the session ended early (usage limit, crash), stop the loop. Re-running
   `factory.py loop` later resumes from the board.
6. Go to step 2. `--max N` stops after N stories.

**The orchestrator skill `/factory-run-one <id>`** runs inside that fresh
session and handles exactly one story. It stays thin: it reads only the short
contract blocks agents return, and calls `factory.py` for everything routine.
You can also run it by hand in an interactive session to watch a story.

For the story:
1. `factory.py card <id>` (the only context it loads).
2. `factory.py branch <id>` (from the integration branch), `set-status QA_DESIGN`.
3. **QA Designer** → `runs/<id>/qa_cases.md`. `set-status PLANNING`.
4. **Planner** → `READY` (writes `plan.md`) or `NEEDS_HUMAN` (escalate, section 5.3).
5. `set-status BUILDING`. **Builder** follows `plan.md`.
6. `set-status VERIFYING`. `factory.py verify <id>`. On fail, send the short
   summary back to the builder (step 5). Retry limit 3.
7. `set-status REVIEW`. **Reviewer** reads the card, plan and diff.
   `CHANGES_REQUESTED` → builder with `review.md`, then re-verify. Limit 2 rounds.
8. `set-status QA_TESTING`. **QA Tester** runs. Bug against the AC → builder
   with `qa_report.md`, then re-verify, re-review only the new diff, re-test.
   Limit 2 rounds. Pass → the builder writes `summary.md`, then
   `factory.py integrate <id>` → `INTEGRATED`. The session ends.

Every step is idempotent: if the session dies, the next run of
`/factory-run-one <id>` picks up from the story's current status. The PM agent
is called only when `next` reports something that needs a decision (all
remaining stories blocked, or a dependency failed), and for the final report.

### 5.2 Human gate 2: review queue (option B)

The factory **never waits** for reviews. Each integrated story is one squashed
commit on the integration branch, in `review_order`, plus a review packet.

**`runs/<id>/review_packet.md`** (written by `factory.py integrate`, no tokens):
- what changed in 3 lines (from `summary.md`) and diff stats
- an **AC → evidence table**: each criterion, the test that proves it, the QA result
- the reviewer's non-blocking notes and QA's proposed stories
- "look here first": the 2–3 files that matter most
- the command to see the change: `git show <commit>`

**Skill `/factory-review`** shows the next story in the queue (lowest
`review_order` that is `INTEGRATED`). You answer:
- **approve** → `factory.py accept <id>` → `ACCEPTED`
- **changes + note** → `factory.py changes <id> "note"` creates a fix story
  (`S2-FIX1`, AC from your note) at the front of `TODO`. Stories that depend on
  S2 are re-verified by script after the fix lands; they're rebuilt only if
  their checks fail.
- **proposed stories** in the packet: approve (→ `TODO`), reject or defer.

When every story is `ACCEPTED`, **`/factory-release`** shows a short final
check (full test run, open proposed stories) and `factory.py release` merges
integration into `main`.

Later, once the factory has earned trust, `factory.config.json` can mark story types
as `auto_accept` to skip their review.

### 5.3 Escalations (the only interruptions)

When a story becomes `NEEDS_HUMAN` or `FAILED`:
1. The board records the reason, the questions or the last failure summary.
2. The orchestrator **tells the human immediately**: story, reason, what it
   needs, and how to answer (`factory.py answer <id> "..."` or just a chat reply).
3. The run **does not stop**. It continues with every story that doesn't depend
   on the blocked one. When nothing is left to do, it stops and waits.
4. The Stop hook allows stopping in this case (section 9).

### 5.4 Verifier (`factory.py verify`, no tokens)

Cheapest first; stops at the first failing layer:
1. **Lint/format:** already applied on every edit by the PostToolUse hook.
2. **`check` command** from config (example: ruff + mypy + pytest).
3. **Tests are real:** runs the story's new or changed tests against the
   integration branch in a temporary worktree. They must **fail** there. A
   test that already passes without the change proves nothing and fails this step.
4. **Story checks:** any extra commands on the story, run against the services
   started by `factory.py up` (restarted first, so the new code is live).

Output: one line per layer (`PASS` / `FAIL` + failing test names, at most 20
lines). The full output goes to `runs/<id>/verify.log`.

### 5.5 QA Designer (subagent)

**Input:** the story card only. It never sees the code; the code doesn't exist yet.
**Output:** `runs/<id>/qa_cases.md`, a numbered list of cases. Each case has an
AC id, a surface (`http` / `browser` / `cli`), steps, the exact expected
result, and whether it is a happy path, error or edge case. It covers every AC
plus the obvious negatives (missing fields, wrong types, wrong state, not found,
repeated action).

### 5.6 Planner (subagent, read-only, opus)

Runs on **Opus**, because a good plan saves more builder retries than it costs.
On Pro, Opus uses the usage window faster; the planner's input is small (card +
QA cases + targeted reads), which keeps that in check.

**Input:** story card, `qa_cases.md`, and the repo (read-only tools).
**Output contract:**
```
PLAN_STATUS: READY | NEEDS_HUMAN
FILES: <files to create or change>
FAILING_TEST: <test file and test name to write first, and why it fails today>
STEPS: <at most 6 numbered steps>
RISKS: <one or two lines>
QUESTIONS: <only if NEEDS_HUMAN: specific questions the spec doesn't answer>
```
`READY` writes the full plan to `runs/<id>/plan.md`; the contract block above is
all the orchestrator reads. If the spec gives an exact value, the plan uses it
word for word.

### 5.7 Builder (subagent)

**Input:** paths to the card, `plan.md`, and (on a retry) `verify.log` summary,
`review.md` or `qa_report.md`.
Writes the failing test first and confirms it fails for the right reason, then
the smallest change that passes. Stays inside the plan's files. Never edits the
spec, `.factory/` (except its own `runs/<id>/summary.md`), mocks or anything
off-limits. Commits on the story branch. When the story passes QA it writes
`summary.md` (at most 15 lines: files added, public functions and endpoints,
decisions a later story must know).
**Output contract:**
```
BUILD_STATUS: DONE | BLOCKED
CHANGED: <files>
NOTE: <one line>
```

### 5.8 Reviewer (subagent, read-only)

**Input:** story card, `plan.md`, and `git diff <integration>...HEAD` (on a
re-review, only the diff since the last review).
Checks in order: AC met → matches the spec exactly → scope creep → off-limits
untouched → correctness and edge cases → readability.
**Output:** `runs/<id>/review.md` plus:
```
REVIEW: APPROVE | CHANGES_REQUESTED
BLOCKING: <count>
NON_BLOCKING: <count>
```
Only blocking items send the story back. Non-blocking items go into the
release summary.

### 5.9 QA Tester (subagent)

Acts like a manual tester: it uses the running system, not the code.

**Input:** story card, `qa_cases.md`, `qa_level`, and the `qa_surfaces` and
URLs from config. Services are already up (`factory.py up` restarts them on
the story branch first).

**It picks the right tool for each case:**
- `http`: `curl`, or Postman CLI when the project has a collection
  (`postman collection run`), for APIs
- `browser`: the built-in browser tools or Playwright, for web UIs: navigate,
  click, fill forms, read the page, check the console for errors
- `cli`: runs the command and checks its output and exit code

**Steps:**
1. Run every designed case and record the result with evidence (request and
   response, or a page snapshot).
2. If `qa_level` is `full`, explore beyond the cases: boundary values, wrong
   state order, repeated and concurrent actions, dependency failures (for
   example: each mock scenario), restart and persistence, response shape.
   Exploratory testing has a cap of 15 extra cases so it can't run forever.
3. Classify each finding:
   - **Bug:** breaks an AC or the spec → back to the builder.
   - **Gap:** reasonable behaviour the AC never mentions → `PROPOSED` story
     for gate 2. Never fixed in this run.

**Output:** `runs/<id>/qa_report.md` plus:
```
QA: PASS | BUGS_FOUND
CASES: <passed>/<total>
BUGS: <ids, one line each>
PROPOSED: <count>
```

### 5.10 Project Manager (subagent, decisions only)

Called only for:
- stories blocked or failed in a way that needs a decision (skip, re-order, re-scope)
- the final report at gate 2

It never writes code or tests, never edits the spec, and never marks anything
`DONE`. Only `factory.py release` after human gate 2 does that.
**Output contract:**
```
PM_ACTION: CONTINUE | ESCALATE | REPORT | ALL_DONE
STORY: <id or "none">
MESSAGE: <one or two sentences for the human>
```

---

## 6. Worked example: expense approval service

The design doc already lists seven stories, so the BA keeps that split and
writes the AC:

| ID | Story | Depends on | QA level | Main QA surface |
|---|---|---|---|---|
| S1 | Skeleton: `run.py`, config, SQLite init, JSON errors, `requirements.txt` | — | light | http (starts, JSON errors) |
| S2 | Create and get expense, validation, CREATED audit | S1 | full | http (201 / 422 / 404) |
| S3 | Approve and reject, PENDING lock, audit endpoint | S2 | full | http + `check_basics.py` |
| S4 | AI policy check | S2 | full | http, all 7 mock scenarios |
| S5 | Approval rules | S3 | full | http (403 / 422 rules) |
| S6 | Finance payout | S3, S5 | full | http (`fail`, `record_then_fail`, `rate_limited`, 400) |
| S7 | Edge-case tests and README | S1–S6 | light | cli (pytest green, README sections) |

There is no fixed time budget in the flow. Stories are limited by retries
(3 / 2 / 2) and by the token rules in section 7, not by minutes. Time used is
still recorded on the board for information.

---

## 7. Context engineering and token budget

The factory has to finish a project inside a few Pro-plan 5-hour windows.
These rules apply to every component.

### 7.1 How context is passed: disk is the only memory

No conversation is ever carried from one story to the next, or from one agent
to another. **Everything an agent knows, it reads from a file or from the code.**

| Level | What carries the context | Who writes it | Who reads it |
|---|---|---|---|
| Project | `CLAUDE.md` (rules, commands, under 60 lines) | human, once | every session and agent (auto-loaded) |
| Project | `.factory/context/project.md`: module map and conventions so far, under 80 lines | `factory.py integrate` appends each story's `summary.md` headline and trims | planner, builder |
| Story | **story card** (`factory.py card <id>`) | script | every agent in that story |
| Story → later story | `runs/<dep>/summary.md` for each dependency (paths listed in the card) | builder of the dependency | planner, builder of the dependent story |
| Inside a story | `qa_cases.md` → `plan.md` → `verify.log` → `review.md` → `qa_report.md` | each agent | the next agent, given only the path |
| Human → factory | escalation answers and review notes, stored on the board | `factory.py answer` / `changes` | printed into the card |
| Ground truth | the code and tests in git | builder | planner, reviewer, QA (targeted reads) |

**What the story card contains** (printed by script, capped at about 150 lines):
1. the story, its AC and checks
2. only the spec sections the story names
3. answers to any earlier escalation, and review notes if it is a fix story
4. paths to dependency `summary.md` files and `project.md`
5. paths to this story's run files that already exist (on a resume)

**One story, step by step:**
```
driver ──"claude -p /factory-run-one S3"──▶ fresh session (empty context)
  session: reads CLAUDE.md (auto) + card S3
  ├─ qa-designer   gets: card path            → writes qa_cases.md   → returns 4 lines
  ├─ planner       gets: card + qa_cases path → writes plan.md       → returns 6 lines
  ├─ builder       gets: card + plan path     → writes code, commits → returns 3 lines
  ├─ factory.py verify                        → writes verify.log    → prints ≤20 lines
  ├─ reviewer      gets: card + plan + diff   → writes review.md     → returns 3 lines
  ├─ qa-tester     gets: card + qa_cases      → writes qa_report.md  → returns 4 lines
  ├─ builder       writes summary.md
  └─ factory.py integrate → commit + review packet + project.md update
session ends; its whole context is discarded.
```

### 7.2 Keep the orchestrator thin
- The orchestrator never reads code, diffs, logs or the spec. It reads only
  the short contract blocks and `factory.py` summaries.
- All heavy work happens in subagents, whose large contexts are thrown away
  when they finish. Only their contract block comes back.
- Each story is its own session, so the orchestrator's context never grows
  across stories, and no `/compact` is needed.

### 7.3 Give each agent only what it needs
- **Story card, not the spec.** `factory.py card <id>` extracts only the spec
  sections the story names. Only the BA and the AC critic ever read the full spec.
- **Paths, not contents.** Agents hand off through files in `runs/<id>/`.
- **Diffs, not files.** The reviewer reads the diff, and on re-review only the
  new part of it.
- **Short CLAUDE.md.** It is loaded into every agent, so it holds rules and
  commands only (target under 60 lines). Details live in docs agents open on demand.

### 7.4 Scripts instead of tokens
Board updates, service start/stop, verification, the "tests are real" check,
branching, merging, review packets, `project.md` and `board.md` are all
`factory.py`. An agent is used only where judgment is needed.

### 7.5 Trim every output
- `factory.py` prints summaries only (at most 20 lines); full output goes to files.
- `make check` runs pytest with `-q --tb=short`.
- Agents are told to read files with ranges and Grep before reading whole files.

### 7.6 Right-size the model
- `haiku`: PM (routine decisions and reports).
- `opus`: planner (small input, high leverage).
- `sonnet`: BA, critic, QA designer, builder, reviewer, QA tester, and the
  orchestrator session itself (`claude -p --model sonnet`).
Set in each agent's frontmatter (`model:`); change one line to switch.

### 7.7 Hard caps
- Retries: verify 3, review 2, QA 2. Exploratory QA: 15 extra cases.
- Builder: at most 300 changed lines per story; more means the story should be split.
- A story that hits a cap escalates instead of spending more tokens.

### 7.8 Measure real token use

Because each story is one `claude -p --output-format json` session, its result
includes **real totals for that session, subagents included**: input, output,
cache-read and cache-write tokens per model, cost, turns and duration. The
driver writes them to **`.factory/usage.db` (SQLite)**.

SQLite instead of Postgres in Docker: it's a single file, needs no service
running, and Python has it built in. The volume (a few rows per story) never
needs a server. The schema is plain SQL, so moving to Postgres later is a copy.

Tables:
- `runs`: one row per session: story, started/ended, status reached, turns,
  duration, cost, session id
- `model_usage`: one row per model per run: input, output, cache read, cache write
- `events`: mirror of `log.jsonl` (status changes, retries) for queries

`factory.py usage` prints: tokens per story, per model, per day, and the most
expensive stories with their retry counts. That tells you exactly what to tune.
Interactive sessions (`/factory-plan`, `/factory-review`) aren't captured;
check `/usage` there.

### 7.9 Survive the usage limit
- All state is on disk; every step is idempotent.
- If a session hits the 5-hour limit mid-story, the driver sees the failed
  result and stops. The next `factory.py loop` resumes from the story's current
  status. A half-finished `BUILDING` step restarts from the last commit on the
  story branch.
- `factory.py report` shows stories left and average tokens per story, so you
  can tell whether the next window will be enough.

---

## 8. Guardrails (`CLAUDE.md` + `settings.json`)

**`CLAUDE.md` (short) must say:**
- what the project is, the stack, the exact run and test commands
- "Match `docs/design.md` exactly; better ideas go to the human"
- project conventions (for example: strict Pydantic validation, money as integer
  minor units via `Decimal`, one transaction per state change + audit row)
- off-limits: `docs/design.md`, `.factory/`, mock servers, policy files, `.env`,
  new dependencies without asking

**`settings.json` deny rules:**
`Edit(./docs/design.md)`, `Write(./docs/design.md)`,
`Edit(./.factory/board.json)`, `Write(./.factory/board.json)`,
`Edit(./mocks/**)`, `Write(./mocks/**)`,
`Read(./.env)`, `Edit(./.env)`, `Bash(cat .env*)`, `Bash(type .env*)`,
`Bash(git push --force:*)`, `Bash(git push -f:*)`, `Bash(git push:*)`.

There is no push and no PR: everything is local. Merges into `main` happen only
through `factory.py release` after human gate 2.

---

## 9. Hooks

Hooks are small Python scripts, so they work the same on Windows and Unix.

| Hook | Event | What it does |
|---|---|---|
| `lint_changed.py` | PostToolUse (Edit/Write/MultiEdit) | Runs `lint_cmd` from config on the edited file; exit 2 sends leftover problems back (15 lines max) |
| `check_before_stop.py` | Stop | Reads the board. If a story is still in an in-progress state, blocks the stop (max 3 times) and tells Claude to finish the step or escalate. If the open stories are only escalated, integrated or done, allows the stop and prints the escalation summary for the human. It doesn't run checks itself; `factory.py verify` does that inside the pipeline |

Events are logged by `factory.py` on every status change, so no SubagentStop hook is needed.

---

## 10. Agent prompts: what each must contain

Every agent file in `.claude/agents/` has: frontmatter (`name`, `description`,
`tools`, `model`), its inputs (paths only), its steps, its output contract from
section 5, and its "must not" list. Tools:

| Agent | Tools |
|---|---|
| ba, ac-critic | Read, Grep, Glob, Bash (`factory.py` only) |
| project-manager | Read, Bash (`factory.py` only) |
| qa-designer | Read, Write (`.factory/runs/**` only) |
| planner (opus) | Read, Grep, Glob, Write (`.factory/runs/**` only) |
| builder | Read, Grep, Glob, Edit, Write, Bash |
| reviewer | Read, Grep, Glob, Bash (`git diff` only), Write (`.factory/runs/**` only) |
| qa-tester | Read, Bash, Write (`.factory/runs/**` only), browser tools when `browser` is a surface |

---

## 11. Files to create

```
CLAUDE.md                                  # short guardrails (section 8)
Makefile                                   # check = lint + typecheck + test
.gitignore                                 # includes .factory/
docs/design.md                             # the spec (example design doc)
docs/factory.md                            # this file
factory.py                                 # board, services, verify, git, loop, usage (section 4.2)
factory.config.json                        # project-specific settings (section 4.3), committed
.factory/board.json                        # created by /factory-plan
.factory/board.md                          # regenerated by factory.py
.factory/log.jsonl                         # written by factory.py
.factory/usage.db                          # token use per story (section 7.8)
.factory/context/project.md                # living project summary (section 7.1)
.factory/runs/<id>/                        # handoff files + review packet per story
.claude/settings.json                      # hooks + deny rules
.claude/agents/ba.md
.claude/agents/ac-critic.md
.claude/agents/project-manager.md
.claude/agents/qa-designer.md
.claude/agents/planner.md
.claude/agents/builder.md
.claude/agents/reviewer.md
.claude/agents/qa-tester.md
.claude/skills/factory-plan/SKILL.md       # BA + critic → board → human gate 1
.claude/skills/factory-run-one/SKILL.md    # one story's pipeline (section 5.1)
.claude/skills/factory-status/SKILL.md     # prints board.md + factory.py report
.claude/skills/factory-review/SKILL.md     # review queue, one story at a time (section 5.2)
.claude/skills/factory-release/SKILL.md    # final check → factory.py release
.claude/hooks/lint_changed.py
.claude/hooks/check_before_stop.py
```

All contracts are defined in this file; nothing depends on an outside kit.
`factory.py` and `factory.config.json` sit at the repo root and are committed;
The generic kit
lives in `Software Factory/kit/`, and `python factory.py install <repo>` copies
it into a project.

---

## 12. Build order

1. Put the design doc at `docs/design.md` and this file at `docs/factory.md`.
2. Write `factory.py` and `factory.config.json`. Test `up`, `health`, `down` and the
   state machine by hand before any agent exists.
3. Write `CLAUDE.md`, `Makefile`, `.gitignore`, `.claude/settings.json` and the hooks.
4. Create the eight agents.
5. Create `/factory-plan` and run it. **Human gate 1:** check the stories and AC.
6. Create `/factory-status`, `/factory-run-one`, `/factory-review` and `/factory-release`.
7. Run `/factory-run-one S1` interactively and watch every step. Fix prompts or scripts if needed.
8. Run `python factory.py loop --max 2`, check `factory.py usage`, then run the rest.
   Answer escalations when they come.
9. **Human gate 2:** `/factory-review` story by story, then `/factory-release`.
10. Afterwards: read `factory.py usage` and `log.jsonl`, then tighten prompts,
    checks and caps. That tuning loop is the real work.

### Starter prompt for Claude Code

```
Read docs/factory.md and docs/design.md. Set up the factory described in
docs/factory.md, following section 12 steps 2–5 only. Don't write any product
code. When the board is created, show me board.md and the open questions,
then stop so I can approve the stories.
```

---

## 13. Scaling later (not now)

- **Parallel stories:** run `parallel_ok` stories in separate git worktrees,
  one session each. Costs more tokens per hour, so only on a bigger plan.
- **Multiple repos:** one story per repo, with the contract between them
  (API shape, event schema) as story 0, which must be `INTEGRATED` first.
- **Headless:** run each story as `claude -p` from a driver script, or move
  intake to GitHub issues with the Claude Code GitHub Action.
- **Own orchestrator:** replace `factory.py loop` with a Claude Agent SDK service
  (queue, state machine, cost tracking) once the bottlenecks are clear.
