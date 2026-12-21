---
name: factory-status
description: Show the factory board, escalations, review queue and token usage. Use when the human asks how the factory run is going.
---

# /factory-status

Run `python factory.py report` and `python factory.py usage`, and show `.factory/board.md`.
Summarize in at most 5 lines: progress, escalations needing an answer (with the
`python factory.py answer <id> "..."` command), review queue size, and tokens used vs. stories left.
Don't read anything else.
