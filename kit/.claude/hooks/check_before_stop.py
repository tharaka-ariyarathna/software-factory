"""Stop hook: don't let a story session stop in the middle of the pipeline.

- A story still in an in-progress state (QA_DESIGN..QA_TESTING) -> block, at
  most 3 times, telling Claude to finish the step or escalate.
- Escalated (NEEDS_HUMAN / FAILED), INTEGRATED or nothing in progress -> allow,
  and print any escalation summary for the human.
"""

import json
import os
import sys
from pathlib import Path

root = Path(os.environ.get("CLAUDE_PROJECT_DIR", ".")).resolve()
board_f = root / ".factory" / "board.json"
state_f = root / ".factory" / "state" / "stop_blocks.json"
IN_PROGRESS = {"QA_DESIGN", "PLANNING", "BUILDING", "VERIFYING", "REVIEW", "QA_TESTING"}

try:
    json.load(sys.stdin)
    board = json.loads(board_f.read_text(encoding="utf-8"))
except Exception:
    sys.exit(0)

busy = [s for s in board.get("stories", []) if s.get("status") in IN_PROGRESS]
esc = [s for s in board.get("stories", []) if s.get("status") in ("NEEDS_HUMAN", "FAILED")]

if not busy:
    state_f.unlink(missing_ok=True)
    if esc:
        msg = "; ".join(f"{s['id']} {s['status']}: {(s.get('notes') or [{}])[-1].get('text', '')[:120]}" for s in esc)
        print(json.dumps({"systemMessage": "Escalations for the human: " + msg}))
    sys.exit(0)

state_f.parent.mkdir(parents=True, exist_ok=True)
counts = json.loads(state_f.read_text()) if state_f.exists() else {}
s = busy[0]
counts[s["id"]] = counts.get(s["id"], 0) + 1
state_f.write_text(json.dumps(counts))
if counts[s["id"]] > 3:
    print(json.dumps({"systemMessage": f"{s['id']} left in {s['status']} after 3 stop attempts; the next run resumes it."}))
    sys.exit(0)

print(
    f"Story {s['id']} is still {s['status']}. Finish the pipeline step, or if you are blocked run "
    f"`python factory.py set-status {s['id']} NEEDS_HUMAN --note \"<question>\"` "
    f"(or FAILED with the reason), then stop.",
    file=sys.stderr,
)
sys.exit(2)
