"""PostToolUse hook: format + lint the file that was just edited.

Exit 2 sends leftover problems back to Claude (short output only).
Uses lint_cmd / lint_ext from factory.config.json; does nothing if unset.
"""

import json
import os
import subprocess
import sys
from pathlib import Path

root = Path(os.environ.get("CLAUDE_PROJECT_DIR", ".")).resolve()
try:
    data = json.load(sys.stdin)
    cfg = json.loads((root / "factory.config.json").read_text(encoding="utf-8"))
except Exception:
    sys.exit(0)

path = (data.get("tool_input") or {}).get("file_path", "")
cmd = cfg.get("lint_cmd")
if not path or not cmd or ".factory" in Path(path).parts:
    sys.exit(0)
if Path(path).suffix not in cfg.get("lint_ext", [".py"]):
    sys.exit(0)

p = subprocess.run(cmd.format(file=path), shell=True, cwd=root, capture_output=True, text=True)
if p.returncode != 0:
    out = (p.stdout + p.stderr).strip().splitlines()
    print("Lint problems left after auto-fix:\n" + "\n".join(out[-15:]), file=sys.stderr)
    sys.exit(2)
sys.exit(0)
