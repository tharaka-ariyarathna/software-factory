# Software Factory kit

Generic kit for the factory described in `../docs/design.md`.

## Install into a project
```powershell
python factory.py install "C:\path\to\repo"
```
Then in the repo:
1. Edit `factory.config.json` (services, health URLs, check command, QA surfaces).
2. Fill in `CLAUDE.md` from the template (keep it under 60 lines).
3. Put the spec at the `spec` path (default `docs/design.md`).
4. Make sure the repo is a git repo with a commit on `main` and a working `make check`.
5. In Claude Code: `/factory-plan` → approve (gate 1).
6. `python factory.py loop --max 1`, check `python factory.py usage`, then `python factory.py loop`.
7. `/factory-review` story by story (gate 2), then `/factory-release`.

## Contents
- `factory.py`: board, state machine, services, verify, git flow, review queue, loop, usage DB
- `.claude/agents/`: ba, ac-critic, project-manager (haiku), qa-designer, planner (opus), builder, reviewer, qa-tester
- `.claude/skills/`: factory-plan, factory-run-one, factory-status, factory-review, factory-release
- `.claude/hooks/`: lint on edit, stop guard
- `.claude/settings.json`: allow/deny rules for headless runs
