"""Command data, compatible with the 0.2.x database."""
import os
import re
import sqlite3
import time

# Best effort only. The terminal itself can still display sensitive text.
SENSITIVE = re.compile(
    r"(?i)(?:--[\w-]*(?:pass(?:word)?|secret(?:-access-key)?|token|access-key-id|api-key|private-key)"
    r"(?:\s|=|$)|(?:password|secret|_token|api_key|access_key_id|secret_access_key)\s*=|"
    r"authorization:\s*\S+|://[^/\s:]+:[^/\s@]+@)"
)


def connect(state):
    state.mkdir(mode=0o700, parents=True, exist_ok=True)
    os.chmod(state, 0o700)
    path = state / "commands.sqlite3"
    db = sqlite3.connect(path, timeout=1.0)
    os.chmod(path, 0o600)
    db.executescript("""
        CREATE TABLE IF NOT EXISTS history (
            id INTEGER PRIMARY KEY, owner TEXT NOT NULL,
            command TEXT NOT NULL, created INTEGER NOT NULL);
        CREATE INDEX IF NOT EXISTS history_owner ON history(owner, id);
        CREATE TABLE IF NOT EXISTS presets (
            id INTEGER PRIMARY KEY, owner TEXT NOT NULL,
            name TEXT NOT NULL, command TEXT NOT NULL,
            UNIQUE(owner, name));
    """)
    return db


def remember(db, owner, lines):
    now = int(time.time())
    rows = [(owner, line, now) for line in lines
            if line.strip() and not line.startswith(" ") and len(line) <= 8192
            and not SENSITIVE.search(line)]
    if rows:
        with db:
            db.executemany("INSERT INTO history(owner,command,created) VALUES(?,?,?)", rows)
            db.execute("DELETE FROM history WHERE owner=? AND id NOT IN "
                       "(SELECT id FROM history WHERE owner=? ORDER BY id DESC LIMIT 2000)",
                       (owner, owner))


def commands(db, owner, req):
    op = req["op"]
    if op == "list":
        offset = max(0, int(req.get("presetOffset", 0)))
        presets = db.execute(
            "SELECT id,name,command FROM presets WHERE owner=? ORDER BY name LIMIT 101 OFFSET ?",
            (owner, offset)).fetchall()
        result = {"presets": [{"id": i, "name": n, "command": c} for i,n,c in presets[:100]],
                  "nextPresetOffset": offset + 100 if len(presets) > 100 else None}
        if offset == 0:
            history = db.execute(
                "SELECT command,created FROM history WHERE owner=? ORDER BY id DESC LIMIT 200",
                (owner,))
            result["history"] = [{"command": c, "created": t} for c,t in history]
            frequent = db.execute(
                "SELECT command,COUNT(*) AS n FROM history WHERE owner=? GROUP BY command "
                "HAVING COUNT(*)>=2 ORDER BY n DESC,MAX(id) DESC LIMIT 30", (owner,))
            result["frequent"] = [{"command": c, "count": n} for c,n in frequent]
        return result
    with db:
        if op == "presetSave":
            name, cmd = req.get("name"), req.get("command")
            if not isinstance(name, str) or not name.strip() or len(name) > 100:
                raise ValueError("Name must contain 1–100 characters.")
            if not isinstance(cmd, str) or not cmd.strip() or len(cmd) > 8192:
                raise ValueError("Command must contain 1–8192 characters.")
            if any(ord(ch) < 32 or ord(ch) == 127 for ch in cmd + name):
                raise ValueError("Use one line without control characters.")
            db.execute("INSERT INTO presets(owner,name,command) VALUES(?,?,?) "
                       "ON CONFLICT(owner,name) DO UPDATE SET command=excluded.command",
                       (owner, name.strip(), cmd))
        elif op == "presetDelete":
            db.execute("DELETE FROM presets WHERE owner=? AND id=?", (owner, int(req["id"])))
        elif op == "historyClear":
            db.execute("DELETE FROM history WHERE owner=?", (owner,))
        else:
            raise ValueError("Unknown operation.")
    return {}
