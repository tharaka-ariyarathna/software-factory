---
name: factory-run-one
description: Run one factory story through the full pipeline (QA design, plan, build, verify, review, QA test, integrate). Usually started by `python factory.py loop` in a fresh headless session; can be run by hand as /factory-run-one <id>.
---

# /factory-run-one <id>

You are the orchestrator for ONE story. Stay thin:
- Never read code, diffs, logs or the spec yourself. Agents and `factory.py` do that.
- Pass agents the story id and file **paths**, never file contents.
- Read only the short reply blocks agents return and `factory.py` output.
- Keep your own messages to one line per step.

Status changes: `python factory.py set-status <id> <STATUS> [--note "..."]`.

**Temporary API errors** (overloaded/529, rate limit/429, 5xx, timeouts) are not escalations:
run `python -c "import time; time.sleep(60)"`, then call the same agent again, up to 2 retries.
Only if it still fails, `set-status <id> NEEDS_HUMAN --note "API: <error>; retry later"` and end.
If `set-status` prints `FAILED` or `ESCALATION`, stop the story: report one line and end.

## 0. Resume
Run `python factory.py card <id>` once and note its **Status** line. Start at the step for that
status (TODO → step 1, QA_DESIGN → 2, PLANNING → 3, BUILDING → 4, VERIFYING → 5, REVIEW → 6,
QA_TESTING → 7). Don't repeat finished steps whose files exist.

## 1. Branch
`python factory.py branch <id>` then `set-status <id> QA_DESIGN`.

## 2. QA design
Agent `qa-designer`: "Story <id>. Write the QA cases." → `set-status <id> PLANNING`.

## 3. Plan
Agent `planner`: "Story <id>. QA cases at .factory/runs/<id>/qa_cases.md."
- `NEEDS_HUMAN` → `set-status <id> NEEDS_HUMAN --note "<the questions>"` and end.
- `READY` → `set-status <id> BUILDING`.

## 4. Build
Agent `builder`: "Story <id>. Build from .factory/runs/<id>/plan.md." On a fix round add:
"Fix only what is listed in <path>." → `set-status <id> VERIFYING`.
`BLOCKED` → `set-status <id> NEEDS_HUMAN --note "<reason>"` and end.

## 5. Verify
`python factory.py verify <id>`.
- FAIL → `set-status <id> BUILDING --note "verify failed"`, go to 4 with
  "Fix the failures summarized in .factory/runs/<id>/verify.log".
- PASS → record `git rev-parse HEAD` as REVIEWED_AT, `set-status <id> REVIEW`.

## 6. Review
Agent `reviewer`: "Story <id>." On a re-review add: "Re-review only `git diff <REVIEWED_AT>..HEAD`."
- `CHANGES_REQUESTED` → `set-status <id> BUILDING --note "review"`, go to 4 with
  "Fix the Blocking items in .factory/runs/<id>/review.md".
- `APPROVE` → `set-status <id> QA_TESTING`.

## 7. QA test
Run `python factory.py restart` first, so QA tests the code on this branch (not a stale process).
Agent `qa-tester`: "Story <id>. Services were just restarted on this branch."
- `BUGS_FOUND` → `set-status <id> BUILDING --note "qa bugs"`, go to 4 with
  "Fix the Bugs in .factory/runs/<id>/qa_report.md", then 5 → 6 (re-review only the new diff) → 7.
- `PASS` → go to 8.

## 8. Integrate
Agent `builder`: "Story <id>. Summary mode: write .factory/runs/<id>/summary.md."
Then `python factory.py integrate <id>`.

## End
Reply with exactly one line: `<id>: <final status> | <one-line note>`.
