#!/usr/bin/env python3
"""Software Factory control script.

Owns the board, services, verification, git flow, the review queue, the
per-story driver loop and token-usage tracking. Standard library only.
Every command prints a short summary; full output goes to files.
Run `python factory.py help` for the command list.
"""

from __future__ import annotations

import datetime as dt
import fnmatch
import json
import os
import re
import shutil
import signal
import sqlite3
import subprocess
import sys
import tempfile
import time
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parent
FDIR = ROOT / ".factory"
BOARD = FDIR / "board.json"
BOARD_MD = FDIR / "board.md"
LOG = FDIR / "log.jsonl"
RUNS = FDIR / "runs"
STATE = FDIR / "state"
LOGS = FDIR / "logs"
CONTEXT = FDIR / "context" / "project.md"
USAGE_DB = FDIR / "usage.db"
CONFIG = ROOT / "factory.config.json"

MAX_SUMMARY_LINES = 20
# Factory infrastructure: never counted as a story's uncommitted work.
INFRA = (".factory", ".venv", ".claude", "factory.py", "factory.config.json")
CARD_SPEC_LINE_CAP = 150
PROJECT_MD_CAP = 80

IN_PROGRESS = ["QA_DESIGN", "PLANNING", "BUILDING", "VERIFYING", "REVIEW", "QA_TESTING"]
ESCALATED = ["NEEDS_HUMAN", "FAILED"]
SATISFIED = ["INTEGRATED", "CHANGES", "ACCEPTED", "DONE"]

TRANSITIONS = {
    "DRAFT": ["TODO"],
    "PROPOSED": ["TODO", "REJECTED", "DEFERRED"],
    "DEFERRED": ["TODO", "REJECTED"],
    "TODO": ["QA_DESIGN"],
    "QA_DESIGN": ["PLANNING"],
    "PLANNING": ["BUILDING"],
    "BUILDING": ["VERIFYING"],
    "VERIFYING": ["BUILDING", "REVIEW"],
    "REVIEW": ["BUILDING", "QA_TESTING"],
    "QA_TESTING": ["BUILDING", "INTEGRATED"],
    "INTEGRATED": ["ACCEPTED", "CHANGES"],
    "CHANGES": ["ACCEPTED"],
    "ACCEPTED": ["DONE"],
    "NEEDS_HUMAN": ["TODO"],
    "FAILED": ["TODO"],
}
# Any in-progress story may escalate.
for _s in IN_PROGRESS:
    TRANSITIONS[_s] = TRANSITIONS[_s] + ESCALATED

# Going back to BUILDING from these states costs one attempt of that kind.
RETRY_KIND = {"VERIFYING": "verify", "REVIEW": "review", "QA_TESTING": "qa"}


# --------------------------------------------------------------------- utils
def now() -> str:
    return dt.datetime.now().astimezone().isoformat(timespec="seconds")


def die(msg: str, code: int = 1) -> None:
    print(f"ERROR: {msg}")
    sys.exit(code)


def load_config() -> dict:
    if not CONFIG.exists():
        die(f"{CONFIG.name} not found. Copy factory.config.example.json and edit it.")
    cfg = json.loads(CONFIG.read_text(encoding="utf-8"))
    cfg.setdefault("base_branch", "main")
    cfg.setdefault("integration_branch", "factory/integration")
    cfg.setdefault("services", [])
    cfg.setdefault("qa_surfaces", ["http"])
    cfg.setdefault("retry_limits", {"verify": 3, "review": 2, "qa": 2})
    cfg.setdefault("test_globs", ["tests/*", "tests/**/*", "test_*.py", "*_test.py"])
    cfg.setdefault("test_files_cmd", "python -m pytest -q --tb=line -p no:cacheprovider {files}")
    cfg.setdefault("orchestrator_model", "sonnet")
    return cfg


def load_board() -> dict:
    if not BOARD.exists():
        die("no board yet. Run /factory-plan first.")
    return json.loads(BOARD.read_text(encoding="utf-8"))


def save_board(board: dict) -> None:
    FDIR.mkdir(exist_ok=True)
    tmp = BOARD.with_suffix(".tmp")
    tmp.write_text(json.dumps(board, indent=2, ensure_ascii=False), encoding="utf-8")
    tmp.replace(BOARD)
    render_board_md(board)


def story_of(board: dict, sid: str) -> dict:
    for s in board["stories"]:
        if s["id"] == sid:
            return s
    die(f"unknown story {sid}")
    raise AssertionError


def log_event(story: str, event: str, detail: str = "", by: str = "factory") -> None:
    FDIR.mkdir(exist_ok=True)
    rec = {"ts": now(), "story": story, "event": event, "detail": detail, "by": by}
    with LOG.open("a", encoding="utf-8") as f:
        f.write(json.dumps(rec, ensure_ascii=False) + "\n")
    try:
        with db() as con:
            con.execute(
                "INSERT INTO events(ts, story, event, detail, by) VALUES (?,?,?,?,?)",
                (rec["ts"], story, event, detail, by),
            )
    except sqlite3.Error:
        pass


def run(cmd, cwd=None, timeout=None, capture=True, env=None, shell=None) -> subprocess.CompletedProcess:
    if shell is None:
        shell = isinstance(cmd, str)
    return subprocess.run(
        cmd, cwd=cwd or ROOT, shell=shell, timeout=timeout, env=env,
        stdout=subprocess.PIPE if capture else None,
        stderr=subprocess.STDOUT if capture else None,
        text=True, encoding="utf-8", errors="replace",
    )


def git(*args, check=True, cwd=None) -> str:
    p = run(["git", *args], cwd=cwd, shell=False)
    if check and p.returncode != 0:
        die(f"git {' '.join(args)} failed:\n{tail(p.stdout, 15)}")
    return (p.stdout or "").strip()


def tail(text: str, n: int = MAX_SUMMARY_LINES) -> str:
    lines = (text or "").rstrip().splitlines()
    if len(lines) <= n:
        return "\n".join(lines)
    return "\n".join([f"... ({len(lines) - n} lines omitted)"] + lines[-n:])


def slug(text: str) -> str:
    return re.sub(r"[^a-z0-9]+", "-", text.lower()).strip("-")[:40]


def run_dir(sid: str) -> Path:
    d = RUNS / sid
    d.mkdir(parents=True, exist_ok=True)
    return d


# ------------------------------------------------------------------ board.md
def render_board_md(board: dict) -> None:
    rows = ["| # | ID | Title | Status | Attempts v/r/q | Last note |", "|---|---|---|---|---|---|"]
    for s in sorted(board["stories"], key=lambda x: x.get("review_order", 999)):
        a = s.get("attempts", {})
        note = s["notes"][-1]["text"] if s.get("notes") else ""
        note = note.replace("|", "/").replace("\n", " ")[:70]
        rows.append(
            f"| {s.get('review_order', '')} | {s['id']} | {s['title'][:60]} | {s['status']} | "
            f"{a.get('verify', 0)}/{a.get('review', 0)}/{a.get('qa', 0)} | {note} |"
        )
    head = f"# Board: {board.get('project', '')}\n\nUpdated {now()}\n\n"
    BOARD_MD.write_text(head + "\n".join(rows) + "\n", encoding="utf-8")


# -------------------------------------------------------------------- usage
def db() -> sqlite3.Connection:
    FDIR.mkdir(exist_ok=True)
    con = sqlite3.connect(USAGE_DB)
    con.executescript(
        """
        CREATE TABLE IF NOT EXISTS runs(
          id INTEGER PRIMARY KEY, story TEXT, started TEXT, ended TEXT,
          status_before TEXT, status_after TEXT, is_error INTEGER, subtype TEXT,
          turns INTEGER, duration_ms INTEGER, cost_usd REAL, session_id TEXT,
          input_tokens INTEGER, output_tokens INTEGER,
          cache_read_tokens INTEGER, cache_write_tokens INTEGER);
        CREATE TABLE IF NOT EXISTS model_usage(
          run_id INTEGER, model TEXT, input_tokens INTEGER, output_tokens INTEGER,
          cache_read_tokens INTEGER, cache_write_tokens INTEGER, cost_usd REAL);
        CREATE TABLE IF NOT EXISTS events(
          ts TEXT, story TEXT, event TEXT, detail TEXT, by TEXT);
        """
    )
    return con


def record_run(sid, started, before, after, result: dict) -> None:
    u = result.get("usage") or {}
    with db() as con:
        cur = con.execute(
            "INSERT INTO runs(story, started, ended, status_before, status_after, is_error, subtype,"
            " turns, duration_ms, cost_usd, session_id, input_tokens, output_tokens,"
            " cache_read_tokens, cache_write_tokens) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
            (
                sid, started, now(), before, after, int(bool(result.get("is_error"))),
                result.get("subtype"), result.get("num_turns"), result.get("duration_ms"),
                result.get("total_cost_usd"), result.get("session_id"),
                u.get("input_tokens"), u.get("output_tokens"),
                u.get("cache_read_input_tokens"), u.get("cache_creation_input_tokens"),
            ),
        )
        for model, m in (result.get("modelUsage") or {}).items():
            con.execute(
                "INSERT INTO model_usage VALUES (?,?,?,?,?,?,?)",
                (
                    cur.lastrowid, model, m.get("inputTokens"), m.get("outputTokens"),
                    m.get("cacheReadInputTokens"), m.get("cacheCreationInputTokens"), m.get("costUSD"),
                ),
            )


def cmd_usage(args) -> None:
    con = db()
    tok = "COALESCE(SUM(input_tokens),0)+COALESCE(SUM(output_tokens),0)"
    print("Per story (tokens = input + output; cache shown separately):")
    q = (
        f"SELECT story, COUNT(*), {tok}, COALESCE(SUM(cache_read_tokens),0),"
        " COALESCE(SUM(cache_write_tokens),0), ROUND(COALESCE(SUM(cost_usd),0),3),"
        " COALESCE(SUM(turns),0) FROM runs GROUP BY story ORDER BY 3 DESC"
    )
    print(f"  {'story':10} {'runs':>4} {'tokens':>10} {'cache_rd':>10} {'cache_wr':>10} {'cost$':>7} {'turns':>5}")
    for r in con.execute(q):
        print(f"  {r[0]:10} {r[1]:>4} {r[2]:>10} {r[3]:>10} {r[4]:>10} {r[5]:>7} {r[6]:>5}")
    print("Per model:")
    for r in con.execute(
        "SELECT model, SUM(input_tokens)+SUM(output_tokens), SUM(cache_read_tokens),"
        " ROUND(SUM(cost_usd),3) FROM model_usage GROUP BY model ORDER BY 2 DESC"
    ):
        print(f"  {r[0]:40} tokens={r[1]} cache_rd={r[2]} cost$={r[3]}")
    print("Per day:")
    for r in con.execute(
        f"SELECT substr(started,1,10), COUNT(*), {tok}, ROUND(COALESCE(SUM(cost_usd),0),3)"
        " FROM runs GROUP BY 1 ORDER BY 1"
    ):
        print(f"  {r[0]} runs={r[1]} tokens={r[2]} cost$={r[3]}")
    print("Retries (from events):")
    for r in con.execute(
        "SELECT story, COUNT(*) FROM events WHERE event='RETRY' GROUP BY story ORDER BY 2 DESC LIMIT 5"
    ):
        print(f"  {r[0]} retries={r[1]}")


# --------------------------------------------------------------- board build
def cmd_import_board(args) -> None:
    """Validate a draft board written by the BA/critic and install it as DRAFT."""
    if not args:
        die("usage: import-board <draft.json>")
    draft = json.loads(Path(args[0]).read_text(encoding="utf-8"))
    cfg = load_config()
    if BOARD.exists():
        old = load_board()
        if any(s["status"] not in ("DRAFT",) for s in old["stories"]):
            die("board already approved; use propose/changes to add stories.")
    errors = []
    ids = set()
    for i, s in enumerate(draft.get("stories", []), 1):
        sid = s.get("id")
        if not sid or sid in ids:
            errors.append(f"story #{i}: missing or duplicate id")
        ids.add(sid)
        for k in ("title", "spec_section", "acceptance"):
            if not s.get(k):
                errors.append(f"{sid}: missing {k}")
        for ac in s.get("acceptance", []):
            for k in ("id", "given", "when", "then", "check"):
                if not ac.get(k):
                    errors.append(f"{sid}/{ac.get('id', '?')}: AC missing {k}")
            if ac.get("check") not in ("unit", "http", "browser", "cli", "manual-note"):
                errors.append(f"{sid}/{ac.get('id', '?')}: check must be unit|http|browser|cli|manual-note")
    for s in draft.get("stories", []):
        for d in s.get("depends_on", []):
            if d not in ids:
                errors.append(f"{s.get('id')}: depends on unknown {d}")
    if errors:
        print("Draft rejected:")
        print("\n".join(f"  - {e}" for e in errors[:30]))
        sys.exit(1)
    for n, s in enumerate(draft["stories"], 1):
        s.setdefault("review_order", n)
        s.setdefault("depends_on", [])
        s.setdefault("parallel_ok", False)
        s.setdefault("qa_level", "full")
        s.setdefault("check_cmds", [])
        if isinstance(s["spec_section"], str):
            s["spec_section"] = [x.strip() for x in s["spec_section"].split(";")]
        s.update(status="DRAFT", attempts={"verify": 0, "review": 0, "qa": 0}, parent=s.get("parent"),
                 branch=None, commit=None, started_at=None, finished_at=None, notes=[])
    board = {
        "project": cfg.get("project", draft.get("project", "")),
        "spec": cfg.get("spec", "docs/design.md"),
        "questions": draft.get("questions", []),
        "stories": draft["stories"],
    }
    save_board(board)
    log_event("-", "BOARD_IMPORTED", f"{len(board['stories'])} stories", "ba")
    print(f"Board imported: {len(board['stories'])} stories, {len(board['questions'])} open questions.")
    print(f"See {BOARD_MD.relative_to(ROOT)}")


def cmd_approve_board(args) -> None:
    board = load_board()
    n = 0
    for s in board["stories"]:
        if s["status"] == "DRAFT":
            s["status"] = "TODO"
            n += 1
    board["questions"] = []
    save_board(board)
    log_event("-", "BOARD_APPROVED", f"{n} stories", "human")
    print(f"Approved {n} stories. Run: python factory.py loop")


# ---------------------------------------------------------------- next/state
def deps_ok(board, s) -> bool:
    by_id = {x["id"]: x for x in board["stories"]}
    return all(by_id.get(d, {}).get("status") in SATISFIED for d in s.get("depends_on", []))


def blocked_by(board, s) -> list[str]:
    by_id = {x["id"]: x for x in board["stories"]}
    out = []
    for d in s.get("depends_on", []):
        st = by_id.get(d, {}).get("status")
        if st in ESCALATED or st in ("REJECTED",):
            out.append(f"{d}={st}")
        elif d in by_id and blocked_by(board, by_id[d]):
            out.append(f"{d}=blocked")
    return out


def pick_next(board) -> tuple[str | None, str]:
    order = sorted(board["stories"], key=lambda x: x.get("review_order", 999))
    for s in order:
        if s["status"] in IN_PROGRESS:
            return s["id"], f"resume ({s['status']})"
    for s in order:
        if s["status"] == "TODO" and deps_ok(board, s):
            return s["id"], "ready"
    waiting = [s for s in order if s["status"] == "TODO"]
    if not waiting:
        return None, "ALL_DONE" if not any(s["status"] in ESCALATED for s in order) else "ONLY_ESCALATED"
    return None, "BLOCKED: " + ", ".join(f"{s['id']}<-{'/'.join(blocked_by(board, s)) or 'deps'}" for s in waiting)


def cmd_next(args) -> None:
    sid, why = pick_next(load_board())
    print(f"NEXT: {sid or 'none'}\nREASON: {why}")


def set_status(board, s, new, note="", by="factory") -> str:
    old = s["status"]
    if new == old:
        return new
    if new not in TRANSITIONS.get(old, []):
        die(f"{s['id']}: {old} -> {new} is not allowed (allowed: {TRANSITIONS.get(old)})")
    cfg = load_config()
    if new == "BUILDING" and old in RETRY_KIND:
        kind = RETRY_KIND[old]
        s["attempts"][kind] = s["attempts"].get(kind, 0) + 1
        limit = cfg["retry_limits"].get(kind, 2)
        log_event(s["id"], "RETRY", f"{kind} {s['attempts'][kind]}/{limit}", by)
        if s["attempts"][kind] > limit:
            new = "FAILED"
            note = (note + " | " if note else "") + f"{kind} retry limit {limit} reached"
    if new == "QA_DESIGN" and not s.get("started_at"):
        s["started_at"] = now()
    if new == "INTEGRATED":
        s["finished_at"] = now()
    s["status"] = new
    if note:
        s["notes"].append({"ts": now(), "by": by, "text": note})
    log_event(s["id"], f"STATUS {old}->{new}", note, by)
    if new in ESCALATED:
        print(f"ESCALATION: {s['id']} is {new}. {note}")
        print(f"Human: answer with  python factory.py answer {s['id']} \"...\"")
    return new


def cmd_set_status(args) -> None:
    if len(args) < 2:
        die("usage: set-status <id> <STATUS> [--note text] [--by who]")
    sid, new = args[0], args[1].upper()
    note = by = ""
    rest = args[2:]
    while rest:
        flag = rest.pop(0)
        if flag == "--note" and rest:
            note = rest.pop(0)
        elif flag == "--by" and rest:
            by = rest.pop(0)
    board = load_board()
    s = story_of(board, sid)
    final = set_status(board, s, new, note, by or "orchestrator")
    save_board(board)
    print(f"{sid}: {final}")


def cmd_answer(args) -> None:
    if len(args) < 2:
        die('usage: answer <id> "answer text"')
    board = load_board()
    s = story_of(board, args[0])
    if s["status"] not in ESCALATED:
        die(f"{s['id']} is {s['status']}, not escalated")
    s["notes"].append({"ts": now(), "by": "human", "text": "ANSWER: " + args[1]})
    s["attempts"] = {"verify": 0, "review": 0, "qa": 0}
    set_status(board, s, "TODO", "human answered", "human")
    save_board(board)
    print(f"{s['id']}: back to TODO with your answer in its card.")


def cmd_propose(args) -> None:
    """QA gap -> PROPOSED story (never built until the human approves it)."""
    if len(args) < 3:
        die('usage: propose <parent_id> "title" "what is missing"')
    board = load_board()
    parent = story_of(board, args[0])
    n = sum(1 for s in board["stories"] if s.get("parent") == parent["id"] and "-P" in s["id"]) + 1
    sid = f"{parent['id']}-P{n}"
    board["stories"].append(new_story(sid, args[1], args[2], parent, "PROPOSED"))
    save_board(board)
    log_event(sid, "PROPOSED", args[1], "qa-tester")
    print(f"Proposed {sid} (waits for human review).")


def new_story(sid, title, text, parent, status) -> dict:
    return {
        "id": sid, "title": title, "spec_section": parent["spec_section"],
        "depends_on": [], "parallel_ok": False, "qa_level": "full", "check_cmds": [],
        "acceptance": [{"id": f"{sid}-AC1", "given": f"the change from {parent['id']} is in place",
                        "when": "the behaviour below is exercised", "then": text, "check": "unit"}],
        "review_order": parent.get("review_order", 999) + 0.1,
        "status": status, "attempts": {"verify": 0, "review": 0, "qa": 0}, "parent": parent["id"],
        "branch": None, "commit": None, "started_at": None, "finished_at": None, "notes": [],
    }


# ---------------------------------------------------------------------- card
def spec_sections(spec_text: str, names: list[str]) -> str:
    lines = spec_text.splitlines()
    heads = [(i, len(m.group(1)), m.group(2).strip())
             for i, l in enumerate(lines) if (m := re.match(r"^(#{1,6})\s+(.*)", l))]
    out = []
    for name in names:
        key = name.lower().strip()
        hit = next(((i, lvl) for i, lvl, t in heads if key in t.lower()), None)
        if not hit:
            out.append(f"[spec section not found: {name}]")
            continue
        start, lvl = hit
        end = next((i for i, l2, _ in heads if i > start and l2 <= lvl), len(lines))
        out.extend(lines[start:end])
        out.append("")
    if len(out) > CARD_SPEC_LINE_CAP:
        out = out[:CARD_SPEC_LINE_CAP] + [f"[... truncated; read the spec around these headings: {names}]"]
    return "\n".join(out)


def cmd_card(args) -> None:
    if not args:
        die("usage: card <id>")
    board = load_board()
    cfg = load_config()
    s = story_of(board, args[0])
    by_id = {x["id"]: x for x in board["stories"]}
    p = [f"# Story card {s['id']}: {s['title']}",
         f"Status: {s['status']} | QA level: {s.get('qa_level')} | Attempts v/r/q: "
         f"{s['attempts']['verify']}/{s['attempts']['review']}/{s['attempts']['qa']}",
         f"Branch: {s.get('branch') or 'story/' + s['id'] + '-' + slug(s['title'])}",
         f"QA surfaces: {', '.join(cfg['qa_surfaces'])} | services: "
         + ", ".join(f"{x['name']}={x.get('health', '')}" for x in cfg["services"]),
         "", "## Acceptance criteria"]
    for ac in s["acceptance"]:
        p.append(f"- **{ac['id']}** [{ac['check']}] Given {ac['given']}, when {ac['when']}, then {ac['then']}")
    if s.get("check_cmds"):
        p += ["", "## Extra story checks", *[f"- `{c}`" for c in s["check_cmds"]]]
    human = [n for n in s["notes"] if n["by"] == "human"]
    if human:
        p += ["", "## Human answers and review notes (follow these exactly)", *[f"- {n['text']}" for n in human]]
    if s.get("parent") and s["parent"] in by_id:
        p += ["", f"## Fix/follow-up for {s['parent']}", f"- parent summary: .factory/runs/{s['parent']}/summary.md"]
    deps = [d for d in s.get("depends_on", [])]
    p += ["", "## Context files (read only what you need)",
          f"- project summary: {CONTEXT.relative_to(ROOT).as_posix()}" + ("" if CONTEXT.exists() else " (not yet)")]
    for d in deps:
        f = RUNS / d / "summary.md"
        if f.exists():
            p.append(f"- dependency {d}: {f.relative_to(ROOT).as_posix()}")
    rd = RUNS / s["id"]
    for name in ("qa_cases.md", "plan.md", "verify.log", "review.md", "qa_report.md"):
        if (rd / name).exists():
            p.append(f"- this story: {(rd / name).relative_to(ROOT).as_posix()}")
    spec = ROOT / board.get("spec", cfg.get("spec", "docs/design.md"))
    p += ["", f"## Spec excerpt ({spec.name}: {'; '.join(s['spec_section'])})"]
    p.append(spec_sections(spec.read_text(encoding="utf-8"), s["spec_section"]) if spec.exists() else "[spec missing]")
    print("\n".join(p))


# ------------------------------------------------------------------ services
def svc_state() -> dict:
    f = STATE / "services.json"
    return json.loads(f.read_text()) if f.exists() else {}


def healthy(url: str) -> bool:
    try:
        with urllib.request.urlopen(url, timeout=2) as r:
            return r.status < 500
    except Exception as e:  # noqa: BLE001
        return getattr(e, "code", 999) < 500


def cmd_up(args, quiet=False) -> bool:
    cfg = load_config()
    STATE.mkdir(parents=True, exist_ok=True)
    LOGS.mkdir(parents=True, exist_ok=True)
    st = svc_state()
    env = {**os.environ, **{k: str(v) for k, v in cfg.get("env", {}).items()}}
    ok = True
    for svc in cfg["services"]:
        name, url = svc["name"], svc.get("health")
        if url and healthy(url):
            if not quiet:
                print(f"  {name}: already up")
            continue
        logf = open(LOGS / f"{name}.log", "a", encoding="utf-8")
        kw = {"creationflags": subprocess.CREATE_NEW_PROCESS_GROUP} if os.name == "nt" else {"start_new_session": True}
        proc = subprocess.Popen(svc["start"], shell=True, cwd=ROOT / svc.get("cwd", "."), env=env,
                                stdout=logf, stderr=subprocess.STDOUT, **kw)
        st[name] = proc.pid
        deadline = time.time() + svc.get("timeout_s", 30)
        while url and time.time() < deadline and not healthy(url):
            if proc.poll() is not None:
                break
            time.sleep(0.5)
        up = (not url) or healthy(url)
        ok &= up
        print(f"  {name}: {'up' if up else 'FAILED, see .factory/logs/' + name + '.log'} (pid {proc.pid})")
    (STATE / "services.json").write_text(json.dumps(st))
    return ok


def kill_tree(pid: int) -> None:
    if os.name == "nt":
        run(["taskkill", "/PID", str(pid), "/T", "/F"], shell=False)
    else:
        try:
            os.killpg(pid, signal.SIGTERM)
        except OSError:
            pass


def cmd_down(args) -> None:
    st = svc_state()
    for name, pid in st.items():
        kill_tree(pid)
        print(f"  {name}: stopped")
    (STATE / "services.json").write_text("{}") if STATE.exists() else None


def cmd_health(args) -> None:
    for svc in load_config()["services"]:
        url = svc.get("health")
        print(f"  {svc['name']}: {'UP' if url and healthy(url) else 'DOWN'} {url or ''}")


def cmd_restart(args) -> None:
    ok = restart_services()
    print("RESTART: " + ("all services up" if ok else "a service failed; see .factory/logs/"))


def restart_services() -> bool:
    cmd_down([])
    time.sleep(1)
    return cmd_up([], quiet=True)


# ----------------------------------------------------------------------- git
def ensure_integration(cfg) -> None:
    ib, base = cfg["integration_branch"], cfg["base_branch"]
    if not git("branch", "--list", ib):
        git("branch", ib, base)


def cmd_branch(args) -> None:
    if not args:
        die("usage: branch <id>")
    cfg = load_config()
    board = load_board()
    s = story_of(board, args[0])
    ensure_integration(cfg)
    if git("status", "--porcelain", "--untracked-files=no"):
        die("working tree has uncommitted changes; commit or stash them first.")
    name = s.get("branch") or f"story/{s['id']}-{slug(s['title'])}"
    if git("branch", "--list", name):
        git("checkout", name)
    else:
        git("checkout", "-b", name, cfg["integration_branch"])
    s["branch"] = name
    save_board(board)
    print(f"On {name}")


def changed_files(cfg, branch=None) -> list[str]:
    out = git("diff", "--name-only", f"{cfg['integration_branch']}...{branch or 'HEAD'}")
    return [f for f in out.splitlines() if f]


def is_test(path: str, cfg) -> bool:
    return any(fnmatch.fnmatch(path, g) or fnmatch.fnmatch(Path(path).name, g) for g in cfg["test_globs"])


# -------------------------------------------------------------------- verify
def cmd_verify(args) -> None:
    if not args:
        die("usage: verify <id>")
    cfg = load_config()
    board = load_board()
    s = story_of(board, args[0])
    log = [f"# verify {s['id']} {now()}"]
    summary = []

    def layer(name, ok, detail=""):
        summary.append(f"{name}: {'PASS' if ok else 'FAIL'}" + (f"  {detail}" if detail else ""))

    # 0. everything must be committed: verify, review and QA must see exactly what gets integrated
    dirty = git("status", "--porcelain", "--untracked-files=normal", check=False)
    dirty = [l for l in dirty.splitlines() if not l[3:].startswith(INFRA)]
    if dirty:
        summary.append("committed: FAIL  uncommitted changes (commit them on the story branch): "
                       + ", ".join(l[3:] for l in dirty[:8]))
        print("VERIFY: FAIL")
        print(chr(10).join(summary))
        log_event(s["id"], "VERIFY_FAIL", summary[0][:400], "verifier")
        sys.exit(1)

    # 1. project check
    p = run(cfg.get("check", "make check"), timeout=900)
    log += ["## check", p.stdout or ""]
    ok = p.returncode == 0
    fails = [l for l in (p.stdout or "").splitlines() if re.search(r"FAILED|ERROR|error:|\bE\s", l)][:8]
    layer("check", ok, "" if ok else ("; ".join(fails) or tail(p.stdout, 3).replace("\n", " | "))[:600])

    # 2. tests are real
    if ok:
        tests = [f for f in changed_files(cfg) if is_test(f, cfg) and (ROOT / f).exists()]
        if not tests and not s.get("no_tests_ok"):
            ok = False
            layer("tests-real", False, "no new or changed test files on this branch")
        elif tests:
            tmp = Path(tempfile.mkdtemp(prefix="factory-base-"))
            try:
                git("worktree", "add", "--detach", str(tmp), cfg["integration_branch"])
                for t in tests:
                    (tmp / t).parent.mkdir(parents=True, exist_ok=True)
                    shutil.copy2(ROOT / t, tmp / t)
                cmd = cfg["test_files_cmd"].format(files=" ".join(f'"{t}"' for t in tests))
                bp = run(cmd, cwd=tmp, timeout=600)
                log += ["## tests-real (must FAIL on integration branch)", bp.stdout or ""]
                if bp.returncode == 0:
                    ok = False
                    layer("tests-real", False, "new tests already pass without the change: " + ", ".join(tests))
                else:
                    layer("tests-real", True, f"{len(tests)} test file(s) fail without the change")
            finally:
                git("worktree", "remove", "--force", str(tmp), check=False)
                shutil.rmtree(tmp, ignore_errors=True)

    # 3. story checks against restarted services
    if ok and s.get("check_cmds"):
        if cfg["services"] and not restart_services():
            ok = False
            layer("services", False, "a service failed to start; see .factory/logs/")
        else:
            for c in s["check_cmds"]:
                cp = run(c, timeout=600)
                log += [f"## story check: {c}", cp.stdout or ""]
                if cp.returncode != 0:
                    ok = False
                    layer(f"story-check `{c}`", False, tail(cp.stdout, 3).replace("\n", " | "))
                    break
            else:
                layer("story-checks", True, f"{len(s['check_cmds'])} passed")

    vf = run_dir(s["id"]) / "verify.log"
    vf.write_text("\n".join(log), encoding="utf-8")
    log_event(s["id"], "VERIFY_" + ("PASS" if ok else "FAIL"), " / ".join(summary)[:500], "verifier")
    print(f"VERIFY: {'PASS' if ok else 'FAIL'}")
    print("\n".join(summary[:MAX_SUMMARY_LINES]))
    print(f"FULL_LOG: {vf.relative_to(ROOT).as_posix()}")
    sys.exit(0 if ok else 1)


# ----------------------------------------------------------------- integrate
def cmd_integrate(args) -> None:
    if not args:
        die("usage: integrate <id>")
    cfg = load_config()
    board = load_board()
    s = story_of(board, args[0])
    if s["status"] != "QA_TESTING":
        die(f"{s['id']} is {s['status']}; only a story that passed QA can be integrated")
    rd = run_dir(s["id"])
    if not (rd / "summary.md").exists():
        die(f"write {rd.relative_to(ROOT).as_posix()}/summary.md first")
    if [l for l in git("status", "--porcelain", "--untracked-files=no").splitlines()
            if not l[3:].startswith(INFRA)]:
        die("uncommitted changes on the story branch; the builder must commit everything before integrate")
    branch = s["branch"]
    stat = git("diff", "--stat", f"{cfg['integration_branch']}...{branch}")
    files = changed_files(cfg, branch)
    git("checkout", cfg["integration_branch"])
    git("merge", "--squash", branch)
    git("commit", "-m", f"{s['id']}: {s['title']}\n\nFactory story {s['id']} (review order {s.get('review_order')}).")
    s["commit"] = git("rev-parse", "--short", "HEAD")
    set_status(board, s, "INTEGRATED", f"commit {s['commit']}")
    if s.get("parent"):
        parent = story_of(board, s["parent"])
        parent["notes"].append({"ts": now(), "by": "factory", "text": f"fix {s['id']} integrated"})
    save_board(board)
    write_review_packet(s, stat, files, cfg)
    update_project_md(s)
    # full check on the integration branch catches breakage in dependents
    p = run(cfg.get("check", "make check"), timeout=900)
    if p.returncode != 0:
        (rd / "integration_check.log").write_text(p.stdout or "", encoding="utf-8")
        s["notes"].append({"ts": now(), "by": "factory", "text": "WARNING: full check fails on integration after merge"})
        save_board(board)
        print("WARNING: full check fails on the integration branch; see integration_check.log")
    print(f"INTEGRATED: {s['id']} as {s['commit']}. Review packet: {(rd / 'review_packet.md').relative_to(ROOT).as_posix()}")


def section(text: str, head: str, n: int = 12) -> str:
    m = re.search(rf"^#+\s*{head}.*?$(.*?)(?=^#+\s|\Z)", text, re.S | re.M | re.I)
    return "\n".join((m.group(1).strip().splitlines() if m else [])[:n])


def write_review_packet(s, stat, files, cfg) -> None:
    rd = RUNS / s["id"]
    rd_txt = {n: (rd / n).read_text(encoding="utf-8") if (rd / n).exists() else ""
              for n in ("summary.md", "review.md", "qa_report.md", "qa_cases.md")}
    qa = rd_txt["qa_report.md"]
    rows = []
    for ac in s["acceptance"]:
        tests = sorted({m for m in re.findall(r"(test_\w+)", rd_txt["qa_cases.md"] + qa) if ac["id"].lower() in (rd_txt["qa_cases.md"] + qa).lower()})[:3]
        res = "PASS" if re.search(rf"{re.escape(ac['id'])}.*PASS", qa, re.I) else ("FAIL" if re.search(rf"{re.escape(ac['id'])}.*FAIL", qa, re.I) else "see qa_report")
        rows.append(f"| {ac['id']} | {ac['then'][:70]} | {', '.join(tests) or '-'} | {res} |")
    # Biggest non-test changes first; skip empty files.
    sizes = {}
    for line in git("show", "--numstat", "--format=", s.get("commit") or "HEAD", check=False).splitlines():
        parts = line.split("\t")
        if len(parts) == 3 and parts[0].isdigit():
            sizes[parts[2]] = int(parts[0]) + int(parts[1])
    code = sorted((f for f in files if not is_test(f, cfg) and sizes.get(f, 0) > 0),
                  key=lambda f: -sizes.get(f, 0))
    packet = [
        f"# Review {s['id']}: {s['title']}",
        f"Review order {s.get('review_order')} | commit `{s.get('commit')}` | see the change: `git show {s.get('commit')}`",
        "", "## What changed",
        "\n".join([l for l in rd_txt["summary.md"].splitlines() if l.strip() and not l.startswith("#")][:3]),
        "", "## Diff stats", "```", tail(stat, 15), "```",
        "", "## Look here first", *[f"- {f}" for f in code[:3]],
        "", "## Acceptance → evidence", "| AC | Then | Tests | QA |", "|---|---|---|---|", *rows,
        "", "## Reviewer notes (non-blocking)", section(rd_txt["review.md"], "non", 10) or "-",
        "", "## QA proposed stories", section(qa, "propos", 10) or "-",
        "", "## Your answer", f"- approve: `python factory.py accept {s['id']}`",
        f"- changes: `python factory.py changes {s['id']} \"what to change\"`",
    ]
    (rd / "review_packet.md").write_text("\n".join(packet) + "\n", encoding="utf-8")


def update_project_md(s) -> None:
    CONTEXT.parent.mkdir(parents=True, exist_ok=True)
    summ = (RUNS / s["id"] / "summary.md").read_text(encoding="utf-8").strip().splitlines()
    head = next((l.strip("#- ").strip() for l in summ if l.strip() and not l.startswith("#")), s["title"])
    lines = CONTEXT.read_text(encoding="utf-8").splitlines() if CONTEXT.exists() else [
        "# Project summary (auto, newest last)", "Details per story: .factory/runs/<id>/summary.md", ""]
    lines.append(f"- {s['id']}: {head[:160]}")
    if len(lines) > PROJECT_MD_CAP:
        lines = lines[:3] + lines[-(PROJECT_MD_CAP - 3):]
    CONTEXT.write_text("\n".join(lines) + "\n", encoding="utf-8")


# -------------------------------------------------------------- review queue
def cmd_review(args) -> None:
    board = load_board()
    queue = sorted([s for s in board["stories"] if s["status"] == "INTEGRATED"],
                   key=lambda x: x.get("review_order", 999))
    proposed = [s for s in board["stories"] if s["status"] == "PROPOSED"]
    if not queue:
        print("REVIEW_QUEUE: empty")
        if proposed:
            print("Proposed stories waiting: " + ", ".join(f"{s['id']} ({s['title']})" for s in proposed))
        return
    s = queue[0]
    print(f"REVIEW_QUEUE: {len(queue)} waiting. Next: {s['id']}")
    pk = RUNS / s["id"] / "review_packet.md"
    print(pk.read_text(encoding="utf-8") if pk.exists() else f"(no packet; run git show {s.get('commit')})")
    mine = [p for p in proposed if p.get("parent") == s["id"]]
    if mine:
        print("Proposed from this story: " + ", ".join(f"{p['id']}: {p['title']}" for p in mine))
        print("  python factory.py proposal <id> approve|reject|defer")


def cmd_accept(args) -> None:
    board = load_board()
    s = story_of(board, args[0])
    set_status(board, s, "ACCEPTED", "accepted in review", "human")
    if s.get("parent"):
        p = story_of(board, s["parent"])
        if p["status"] == "CHANGES" and not any(
            x.get("parent") == p["id"] and "-FIX" in x["id"] and x["status"] != "ACCEPTED" for x in board["stories"]
        ):
            set_status(board, p, "ACCEPTED", "all fixes accepted", "human")
    save_board(board)
    print(f"{s['id']}: ACCEPTED")


def cmd_changes(args) -> None:
    if len(args) < 2:
        die('usage: changes <id> "what to change"')
    board = load_board()
    s = story_of(board, args[0])
    n = sum(1 for x in board["stories"] if x.get("parent") == s["id"] and "-FIX" in x["id"]) + 1
    fid = f"{s['id']}-FIX{n}"
    fix = new_story(fid, f"Fix {s['id']}: {args[1][:50]}", args[1], s, "TODO")
    fix["review_order"] = s.get("review_order", 0) + 0.01 * n
    fix["notes"].append({"ts": now(), "by": "human", "text": "REVIEW NOTE: " + args[1]})
    board["stories"].append(fix)
    set_status(board, s, "CHANGES", args[1], "human")
    save_board(board)
    print(f"Created {fid} at the front of the queue. The next loop builds it first.")


def cmd_proposal(args) -> None:
    if len(args) < 2 or args[1] not in ("approve", "reject", "defer"):
        die("usage: proposal <id> approve|reject|defer")
    board = load_board()
    s = story_of(board, args[0])
    new = {"approve": "TODO", "reject": "REJECTED", "defer": "DEFERRED"}[args[1]]
    if new == "REJECTED":
        s["status"] = "REJECTED"
        log_event(s["id"], "STATUS ->REJECTED", "", "human")
    else:
        set_status(board, s, new, "", "human")
    save_board(board)
    print(f"{s['id']}: {s['status']}")


def cmd_release(args) -> None:
    cfg = load_config()
    board = load_board()
    active = [s for s in board["stories"] if s["status"] not in ("REJECTED", "DEFERRED", "PROPOSED", "DONE")]
    pending = [f"{s['id']}={s['status']}" for s in active if s["status"] != "ACCEPTED"]
    if pending:
        die("not everything is accepted: " + ", ".join(pending))
    git("checkout", cfg["integration_branch"])
    p = run(cfg.get("check", "make check"), timeout=900)
    if p.returncode != 0:
        die("full check fails on the integration branch:\n" + tail(p.stdout, 15))
    git("checkout", cfg["base_branch"])
    git("merge", "--no-ff", cfg["integration_branch"], "-m", f"Release: {len(active)} factory stories")
    for s in active:
        set_status(board, s, "DONE", "released", "human")
    save_board(board)
    print(f"Released {len(active)} stories into {cfg['base_branch']}.")


# ---------------------------------------------------------------------- loop
def cmd_loop(args) -> None:
    cfg = load_config()
    max_n = int(args[args.index("--max") + 1]) if "--max" in args else 999
    claude = shutil.which("claude") or die("claude CLI not on PATH")
    print("Starting services...")
    if cfg["services"] and not cmd_up([]):
        # Normal early in a project (e.g. run.py not built yet). verify restarts
        # services for story checks and the QA tester runs `up` itself.
        print("WARNING: not all services are up yet; continuing.")
    done = 0
    last = None
    try:
        while done < max_n:
            board = load_board()
            sid, why = pick_next(board)
            if not sid:
                print(f"LOOP END: {why}")
                break
            before = story_of(board, sid)["status"]
            if (sid, before) == last:
                print(f"LOOP STOP: {sid} made no progress last session (still {before}). Check its notes.")
                break
            last = (sid, before)
            print(f"\n=== {sid} ({why}) : fresh session ===")
            started = now()
            cmd = [claude, "-p", f"/factory-run-one {sid}", "--output-format", "json",
                   "--permission-mode", cfg.get("permission_mode", "acceptEdits"),
                   "--model", cfg["orchestrator_model"]]
            p = subprocess.run(cmd, cwd=ROOT, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                               text=True, encoding="utf-8", errors="replace")
            try:
                result = json.loads(p.stdout.strip().splitlines()[-1]) if p.stdout.strip() else {}
            except (json.JSONDecodeError, IndexError):
                result = {"is_error": True, "subtype": "unparseable", "result": tail(p.stdout, 5)}
            after = story_of(load_board(), sid)["status"]
            record_run(sid, started, before, after, result)
            u = result.get("usage") or {}
            print(f"{sid}: {before} -> {after} | turns {result.get('num_turns')} | "
                  f"tokens in/out {u.get('input_tokens')}/{u.get('output_tokens')} | "
                  f"cache rd {u.get('cache_read_input_tokens')} | ${result.get('total_cost_usd')}")
            print("Session said: " + tail(str(result.get("result", "")), 6))
            if result.get("is_error") or p.returncode != 0:
                print(f"LOOP STOP: session ended with an error ({result.get('subtype')}). "
                      "If this is the usage limit, re-run `python factory.py loop` after it resets.")
                if p.stderr:
                    print(tail(p.stderr, 5))
                break
            if after in ESCALATED:
                print(f"ESCALATION: {sid} is {after}; continuing with stories that don't depend on it.")
            done += 1
    finally:
        cmd_down([])
    cmd_report([])


# -------------------------------------------------------------------- report
def cmd_report(args) -> None:
    board = load_board()
    by: dict[str, list[str]] = {}
    for s in board["stories"]:
        by.setdefault(s["status"], []).append(s["id"])
    print("REPORT")
    for st in ["DRAFT", *IN_PROGRESS, "TODO", "INTEGRATED", "CHANGES", "ACCEPTED", "DONE",
               "NEEDS_HUMAN", "FAILED", "PAUSED", "PROPOSED", "DEFERRED", "REJECTED"]:
        if by.get(st):
            print(f"  {st:12} {', '.join(by[st])}")
    for s in board["stories"]:
        if s["status"] in ESCALATED and s["notes"]:
            print(f"  ! {s['id']}: {s['notes'][-1]['text'][:200]}")
    if USAGE_DB.exists():
        r = db().execute("SELECT COUNT(DISTINCT story), COALESCE(SUM(input_tokens),0)+COALESCE(SUM(output_tokens),0), "
                         "COALESCE(SUM(cache_read_tokens),0)+COALESCE(SUM(cache_write_tokens),0), "
                         "SUM(cost_usd) FROM runs").fetchone()
        if r and r[0]:
            left = len(by.get("TODO", [])) + len(by.get("PAUSED", [])) + sum(len(by.get(x, [])) for x in IN_PROGRESS)
            avg_cost = (r[3] or 0) / r[0]
            print(f"  usage: {r[0]} stories run | in+out {r[1]} tokens | cache {r[2]} tokens | "
                  f"API-equivalent ~${round(r[3] or 0, 2)} (not billed on a subscription; a usage gauge); "
                  f"{left} stories left")
    q = len(by.get("INTEGRATED", []))
    if q:
        print(f"  review queue: {q} waiting -> /factory-review")


def cmd_pause(args) -> None:
    """Stop the loop after the current story: park TODO stories as PAUSED."""
    board = load_board()
    n = 0
    for s in board["stories"]:
        if s["status"] == "TODO":
            s["status"] = "PAUSED"
            n += 1
    save_board(board)
    log_event("-", "PAUSED", f"{n} stories", "human")
    print(f"Paused {n} stories. The loop stops after the story in progress. Resume: python factory.py resume")


def cmd_resume(args) -> None:
    board = load_board()
    n = 0
    for s in board["stories"]:
        if s["status"] == "PAUSED":
            s["status"] = "TODO"
            n += 1
    save_board(board)
    log_event("-", "RESUMED", f"{n} stories", "human")
    print(f"Resumed {n} stories. Run: python factory.py loop")


def cmd_log(args) -> None:
    if len(args) < 2:
        die("usage: log <story> <event> [detail] [by]")
    log_event(args[0], args[1], args[2] if len(args) > 2 else "", args[3] if len(args) > 3 else "agent")


def cmd_render(args) -> None:
    render_board_md(load_board())
    print(BOARD_MD.read_text(encoding="utf-8"))


# ------------------------------------------------------------------- install
def cmd_install(args) -> None:
    if not args:
        die("usage: install <target repo dir>")
    target = Path(args[0]).resolve()
    if not target.is_dir():
        die(f"{target} is not a directory")
    kit = ROOT
    copied = []
    for rel in ["factory.py", ".claude/agents", ".claude/skills", ".claude/hooks"]:
        src = kit / rel
        dst = target / rel
        if src.is_dir():
            shutil.copytree(src, dst, dirs_exist_ok=True)
        else:
            dst.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(src, dst)
        copied.append(rel)
    for src_name, dst_name in [("factory.config.example.json", "factory.config.json"),
                               (".claude/settings.json", ".claude/settings.json"),
                               ("CLAUDE.template.md", "CLAUDE.md")]:
        if not (target / dst_name).exists():
            (target / dst_name).parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(kit / src_name, target / dst_name)
            copied.append(dst_name)
        else:
            print(f"  kept existing {dst_name} (merge {src_name} by hand if needed)")
    gi = target / ".gitignore"
    lines = gi.read_text(encoding="utf-8").splitlines() if gi.exists() else []
    for entry in [".factory/", ".claude/settings.local.json"]:
        if entry not in lines:
            lines.append(entry)
    gi.write_text("\n".join(lines) + "\n", encoding="utf-8")
    print("Installed: " + ", ".join(copied))
    print("Next: edit factory.config.json and CLAUDE.md, put the spec at the path in config, then /factory-plan")


# ---------------------------------------------------------------------- main
COMMANDS = {
    "import-board": cmd_import_board, "approve-board": cmd_approve_board, "next": cmd_next,
    "set-status": cmd_set_status, "answer": cmd_answer, "propose": cmd_propose, "card": cmd_card,
    "up": cmd_up, "down": cmd_down, "restart": cmd_restart, "health": cmd_health, "branch": cmd_branch, "verify": cmd_verify,
    "integrate": cmd_integrate, "review": cmd_review, "accept": cmd_accept, "changes": cmd_changes,
    "proposal": cmd_proposal, "release": cmd_release, "loop": cmd_loop, "usage": cmd_usage,
    "report": cmd_report, "pause": cmd_pause, "resume": cmd_resume, "log": cmd_log, "render": cmd_render, "install": cmd_install,
}


def main() -> None:
    if len(sys.argv) < 2 or sys.argv[1] in ("help", "-h", "--help") or sys.argv[1] not in COMMANDS:
        print("usage: python factory.py <command> [args]\ncommands: " + ", ".join(COMMANDS))
        sys.exit(0 if len(sys.argv) > 1 and sys.argv[1] in ("help", "-h", "--help") else 2)
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    COMMANDS[sys.argv[1]](sys.argv[2:])


if __name__ == "__main__":
    main()
