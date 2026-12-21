---
name: factory-plan
description: Build the factory board from the spec - BA writes stories with Given/When/Then acceptance criteria in review order, the AC critic tightens them, then the human approves (gate 1). Use when starting a project with the factory.
---

# /factory-plan

1. Check `factory.config.json` exists and its `spec` file exists. If not, tell the human what is missing and stop.
2. Agent `ba`: "Build the draft board from the spec." Wait for `BA: DONE`.
3. Agent `ac-critic`: "Review .factory/draft.json once." Wait for `CRITIC: DONE`.
4. Show the human `.factory/board.md` and the `questions` list from `.factory/board.json`
   (read only that key). Then say:
   - answer the questions (you will update the draft and re-import with the answers applied:
     edit `.factory/draft.json`, then `python factory.py import-board .factory/draft.json`)
   - or ask for changes to stories, AC or order
   - or approve: `python factory.py approve-board`
5. When the human approves, run `python factory.py approve-board` and tell them the next step:
   `python factory.py loop --max 1` for a first story, then `python factory.py loop`.

Gate 1 is the human's decision. Never approve on their behalf.
