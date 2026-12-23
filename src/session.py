#!/usr/bin/python3
"""One PTY per systemd instance. No browser or broker lifetime dependency."""
import base64
import errno
import fcntl
import json
import logging
import os
from pathlib import Path
import pty
import pwd
import selectors
import shlex
import signal
import socket
import sqlite3
import struct
import sys
import termios
import time

from ipc import RUN, STATE, SESSION_ID, handle, listen
import store

MAX_BUFFER = 1024 * 1024
CHUNK = 65536


class Terminal:
    def __init__(self, directory, spec, state=STATE):
        self.directory = directory
        self.db = store.connect(state)
        self.history = directory / "commands"
        self.metadata = directory / "session.json"
        self.spec = spec
        self.output = bytearray()
        self.base = 0
        self.pending = bytearray()
        self.stopping = False
        self.next_import = 0
        self.sel = selectors.DefaultSelector()
        rc = directory / "bashrc"
        # Keep each session's Bash history in memory. Emit only new entries to
        # a private spool on prompt, never to the host's ~/.bash_history.
        self.history.touch(mode=0o600)
        rc.write_text("unset HISTFILE\nHISTSIZE=2000\nHISTCONTROL=ignorespace\n"
                      "shopt -s cmdhist\n"
                      "_omv_history() { builtin history -a " + shlex.quote(str(self.history)) + "; }\n"
                      "PROMPT_COMMAND=_omv_history\n"
                      "PS1='\\u@\\h:\\w\\$ '\n")
        pid, fd = pty.fork()
        if pid == 0:
            try:
                user = pwd.getpwuid(os.getuid())
                os.chdir(user.pw_dir)
                env = {"HOME": user.pw_dir, "USER": user.pw_name, "LOGNAME": user.pw_name,
                       "PATH": "/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin",
                       "TERM": "xterm-256color", "LANG": "C.UTF-8"}
                os.execve("/bin/bash", ["bash", "--noprofile", "--rcfile", str(rc), "-i"], env)
            finally:
                os._exit(127)
        self.pid, self.fd = pid, fd
        os.set_blocking(fd, False)
        self.resize(spec["cols"], spec["rows"])
        self.sel.register(fd, selectors.EVENT_READ)

    def publish(self):
        tmp = self.directory / "session.tmp"
        tmp.write_text(json.dumps({**self.spec, "pid": self.pid}))
        tmp.replace(self.metadata)

    def resize(self, cols, rows):
        cols = max(20, min(300, int(cols)))
        rows = max(5, min(120, int(rows)))
        fcntl.ioctl(self.fd, termios.TIOCSWINSZ, struct.pack("HHHH", rows, cols, 0, 0))

    def history_update(self, discard=False):
        # A fresh file per batch bounds /run use even on long-lived shells.
        batch = self.directory / "batch"
        try:
            if discard:
                batch.unlink(missing_ok=True)
                self.history.unlink(missing_ok=True)
                return
            if not batch.exists():
                if not self.history.exists() or self.history.stat().st_size == 0:
                    return
                self.history.replace(batch)
            with batch.open("rb") as stream:
                stream.seek(max(0, os.fstat(stream.fileno()).st_size - MAX_BUFFER))
                if stream.tell():
                    stream.readline()
                lines = stream.read(MAX_BUFFER).decode("utf-8", "replace").splitlines()
            store.remember(self.db, self.spec["owner"], lines[-2000:])
            batch.unlink(missing_ok=True)
        except (OSError, sqlite3.Error) as exc:
            logging.warning("Command history unavailable (%s)", type(exc).__name__)
            if discard:
                raise

    def dispatch(self, req):
        op = req.get("op")
        if op == "terminate":
            self.stopping = True
            self.metadata.unlink(missing_ok=True)
        elif op == "resize":
            self.resize(req["cols"], req["rows"])
        elif op == "input":
            data = base64.b64decode(req["data"], validate=True)
            if len(self.pending) + len(data) > CHUNK:
                raise ValueError("Input queue is full.")
            if data:
                self.pending.extend(data)
                self.sel.modify(self.fd, selectors.EVENT_READ | selectors.EVENT_WRITE)
        elif op == "poll":
            pos = max(0, int(req.get("pos", 0)))
            end = self.base + len(self.output)
            start = max(self.base, min(pos, end))
            chunk = self.output[start-self.base:start-self.base+CHUNK]
            return {"data": base64.b64encode(chunk).decode("ascii"),
                    "pos": start + len(chunk), "end": end, "dropped": pos < self.base}
        elif op == "discardHistory":
            self.history_update(discard=True)
        else:
            raise ValueError("Unknown terminal operation.")
        return {}

    def step(self, timeout, on_request=None):
        # Drain the PTY even when nobody is connected. A full PTY would block
        # the foreground process the next time it wrote a progress message.
        for key, mask in self.sel.select(timeout):
            if key.fd != self.fd:
                on_request()
                continue
            if mask & selectors.EVENT_READ:
                try:
                    data = os.read(self.fd, CHUNK)
                except BlockingIOError:
                    continue
                except OSError as exc:
                    if exc.errno != errno.EIO:
                        raise
                    data = b""
                if not data:
                    self.stopping = True
                    break
                self.output.extend(data)
                extra = len(self.output) - MAX_BUFFER
                if extra > 0:
                    del self.output[:extra]
                    self.base += extra
            if mask & selectors.EVENT_WRITE:
                try:
                    size = os.write(self.fd, self.pending)
                    del self.pending[:size]
                except BlockingIOError:
                    pass
                except OSError as exc:
                    if exc.errno != errno.EIO:
                        raise
                    self.pending.clear()
                if not self.pending:
                    self.sel.modify(self.fd, selectors.EVENT_READ)
        now = time.monotonic()
        if now >= self.next_import:
            self.history_update()
            self.next_import = now + 1

    def finish(self):
        self.metadata.unlink(missing_ok=True)
        self.sel.close()
        os.close(self.fd)
        self.history_update()
        self.db.close()
        # The unit's control group handles any remaining foreground and background jobs.
        try:
            os.waitpid(self.pid, os.WNOHANG)
        except ChildProcessError:
            pass


def ready():
    address = os.environ["NOTIFY_SOCKET"]
    if address.startswith("@"):
        address = "\0" + address[1:]
    with socket.socket(socket.AF_UNIX, socket.SOCK_DGRAM) as notify:
        notify.sendto(b"READY=1", address)


def main(sid):
    if not SESSION_ID.fullmatch(sid):
        raise ValueError("Invalid session ID.")
    os.umask(0o077)
    ticket = RUN / (sid + ".json")
    spec = json.loads(ticket.read_text())
    if spec["id"] != sid:
        raise ValueError("Session launch mismatch.")
    directory = RUN.parent / ("omv-bt-" + sid)
    with listen(directory / "pty.sock") as listener:
        term = Terminal(directory, spec)
        try:
            def stop(signum, frame):
                term.stopping = True

            signal.signal(signal.SIGTERM, stop)
            signal.signal(signal.SIGINT, stop)
            term.sel.register(listener, selectors.EVENT_READ)
            term.publish()
            ready()
            while not term.stopping:
                term.step(1, lambda: handle(listener, term.dispatch))
        finally:
            term.finish()


if __name__ == "__main__":
    main(sys.argv[1])
