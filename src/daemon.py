#!/usr/bin/python3
"""OMV RPC bridge. Terminals belong to separate systemd service instances."""
import hmac
import json
import logging
import os
from pathlib import Path
import secrets
import signal
import subprocess
import time

from ipc import RUN, STATE, SESSION_ID, exchange, handle, listen
import store


class Sessions:
    def __init__(self, run=RUN):
        self.run = run

    def directory(self, sid):
        if not isinstance(sid, str) or not SESSION_ID.fullmatch(sid):
            raise ValueError("Invalid session ID.")
        return self.run.parent / ("omv-bt-" + sid)

    def metadata(self, sid):
        try:
            return json.loads((self.directory(sid) / "session.json").read_text())
        except FileNotFoundError:
            raise ValueError("Session has ended.") from None

    def all(self):
        items = []
        for path in self.run.parent.glob("omv-bt-*/session.json"):
            sid = path.parent.name.removeprefix("omv-bt-")
            if SESSION_ID.fullmatch(sid):
                try:
                    items.append(self.metadata(sid))
                except (OSError, ValueError):
                    # Session exited during enumeration.
                    continue
        return sorted(items, key=lambda s: s["created"])

    def start(self, sid, spec):
        ticket = self.run / (sid + ".json")
        with ticket.open("x") as f:
            json.dump(spec, f)
        try:
            subprocess.run(["/usr/bin/systemctl", "start",
                            "omv-browser-terminal-session@" + sid + ".service"],
                           check=True, timeout=12, stdin=subprocess.DEVNULL)
        finally:
            ticket.unlink(missing_ok=True)
        return self.metadata(sid)

    def request(self, sid, data):
        return exchange(self.directory(sid) / "pty.sock", data)


class Broker:
    def __init__(self, sessions, state=STATE):
        self.sessions = sessions
        self.db = store.connect(state)
        self.nonces = {}

    def dispatch(self, req):
        owner = req.get("owner")
        if not isinstance(owner, str) or not 1 <= len(owner) <= 256:
            raise ValueError("Invalid owner.")
        op = req.get("op")
        if op == "nonce":
            if owner not in self.nonces:
                self.nonces[owner] = secrets.token_hex(32)
            return {"nonce": self.nonces[owner]}
        nonce = req.get("nonce")
        if not isinstance(nonce, str) or owner not in self.nonces or not hmac.compare_digest(
                nonce.encode(), self.nonces[owner].encode()):
            raise ValueError("Invalid request token. Reload the page.")
        if op == "listSessions":
            # Administrators can see the inventory. Only the creator controls the PTY.
            return {"sessions": [
                {"id": s["id"], "owner": s["owner"], "pid": s["pid"],
                 "created": s["created"], "mine": s["owner"] == owner}
                for s in self.sessions.all()]}
        if op == "open":
            if sum(s["owner"] == owner for s in self.sessions.all()) >= 4:
                raise ValueError("Four sessions are open. Reconnect to one or end it first.")
            sid = secrets.token_hex(12)
            spec = {"id": sid, "owner": owner, "created": int(time.time()),
                    "cols": max(20, min(300, int(req.get("cols", 100)))),
                    "rows": max(5, min(120, int(req.get("rows", 30))))}
            session = self.sessions.start(sid, spec)
            return {"id": sid, "pid": session["pid"]}
        if op in ("attach", "terminate", "input", "resize", "poll"):
            sid = req.get("id")
            session = self.sessions.metadata(sid)
            if session["owner"] != owner:
                raise ValueError("Only the session owner can control this shell.")
            if op == "attach":
                return {"id": sid, "pid": session["pid"]}
            data = {k: req[k] for k in ("op", "cols", "rows", "data", "pos") if k in req}
            return self.sessions.request(sid, data)
        if op == "historyClear":
            for s in self.sessions.all():
                if s["owner"] == owner:
                    try:
                        self.sessions.request(s["id"], {"op": "discardHistory"})
                    except (FileNotFoundError, ConnectionRefusedError):
                        pass
        return store.commands(self.db, owner, req)


def stop(signum, frame):
    raise SystemExit(0)


if __name__ == "__main__":
    os.umask(0o077)
    logging.basicConfig(level=logging.WARNING)
    signal.signal(signal.SIGTERM, stop)
    signal.signal(signal.SIGINT, stop)
    broker = Broker(Sessions())
    path = RUN / "control.sock"
    try:
        with listen(path) as listener:
            while True:
                handle(listener, broker.dispatch)
    finally:
        path.unlink(missing_ok=True)
        broker.db.close()
