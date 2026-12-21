# Software Factory

A multi-agent software factory built on Claude Code. It turns a design doc into reviewed,
tested, integrated code, story by story, with two human gates.

- **8 agents**: BA, AC critic, project manager, QA designer, planner, builder, reviewer, QA tester
- **`factory.py`**: board and story state machine, verify/review/QA retry caps, git flow
  (`story/<id>` → `factory/integration` → `main`), review queue, headless loop, token-usage DB
- **Guardrails**: deny rules for headless runs, lint and stop hooks, clean-tree checks,
  and a "tests are real" check (new tests must fail without the change)
- Designed to run within a Claude Pro plan's limits by keeping each agent's context small

Tested on a realistic backend task: an expense approval service (FastAPI, SQLite, an AI policy
check with Claude, approval rules, payouts to an unreliable finance API), built in 10 stories,
106 tests passing.

## Layout
- `kit/`: the installable kit (see [kit/README.md](kit/README.md))
- `docs/design.md`: the full factory design
- `docs/portfolio.html`: write-up of the design, the test run, results and lessons

## Quick start
```
python kit/factory.py install /path/to/repo
```
Then follow [kit/README.md](kit/README.md).
