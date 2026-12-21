# <Project name>

<One line: what it is.> Stack: <languages, frameworks>.

## Commands
- Run: `<start command>`
- Check (lint + types + tests): `make check`
- Factory: `python factory.py help`

## Rules
- Match `docs/design.md` exactly (status codes, field names, order of checks). Better ideas go to the human, never into the code.
- Write the failing test first, then the smallest change that passes.
- Stay inside the files your plan names. No new dependencies without asking.
- Read files with ranges; Grep before reading whole files. Keep replies short.

## Conventions
- <project conventions, e.g. strict Pydantic validation; money as integer minor units via Decimal; one transaction per state change + audit row>

## Off-limits
- `docs/design.md`, `.factory/` (except your own `.factory/runs/<id>/` files), mock servers, policy files, `.env`
- Board changes only through `python factory.py ...`
- Never switch branches, merge, rebase or push; `factory.py` does git flow.
