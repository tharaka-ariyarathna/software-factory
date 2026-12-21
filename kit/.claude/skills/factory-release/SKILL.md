---
name: factory-release
description: Final check and release of all accepted factory stories from the integration branch into main. Use when every story is accepted.
---

# /factory-release

1. `python factory.py report`. If anything is not ACCEPTED (except PROPOSED/DEFERRED/REJECTED),
   list it and stop.
2. Show the human: stories to release, open PROPOSED or DEFERRED stories, and that the full check will
   run on the integration branch first. Ask for a clear yes.
3. On yes: `python factory.py release`. Report the result in one line.
