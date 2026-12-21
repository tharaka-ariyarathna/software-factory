---
name: factory-review
description: Human gate 2 - walk the review queue one integrated story at a time, in review order, and record approve / changes / proposal decisions. Use when the human wants to review factory work.
---

# /factory-review

1. Run `python factory.py review`. It prints the next story's review packet (or that the queue is empty).
2. Show the packet to the human as is. Offer to show the change (`git show <commit> --stat`,
   then specific files on request); don't dump the whole diff unasked.
3. Answer the human's questions about the change by reading only the files they ask about.
4. Record their decision with the exact command:
   - approve → `python factory.py accept <id>`
   - changes → `python factory.py changes <id> "<their note, in their words>"`
   - each proposed story → `python factory.py proposal <id> approve|reject|defer`
5. Move to the next story (step 1) until the queue is empty or the human stops.
6. When the queue is empty: if `changes` created fix stories, say `python factory.py loop` builds them;
   if everything is accepted, suggest `/factory-release`.

Only the human decides. Never accept or request changes on your own.
