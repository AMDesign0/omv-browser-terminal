"""One bounded JSON message per connection. Both endpoints are private to root."""
import json
import logging
import os
import re
import socket
from pathlib import Path

RUN = Path("/run/omv-browser-terminal")
STATE = Path("/var/lib/omv-browser-terminal")
SESSION_ID = re.compile(r"[0-9a-f]{24}")
MAX_REQUEST = 128 * 1024
MAX_RESPONSE = 16 * 1024 * 1024


def listen(path):
    sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    path.unlink(missing_ok=True)
    sock.bind(str(path))
    os.chmod(path, 0o600)
    sock.listen(32)
    return sock


def send_message(conn, obj):
    conn.sendall(json.dumps(obj, ensure_ascii=False, separators=(",", ":")).encode() + b"\n")


def read_message(conn, limit):
    with conn.makefile("rb") as stream:
        line = stream.readline(limit + 1)
    if not line.endswith(b"\n") or len(line) > limit:
        raise ValueError("Incomplete or oversized message.")
    msg = json.loads(line)
    if not isinstance(msg, dict):
        raise ValueError("Expected an object.")
    return msg


def handle(listener, dispatch):
    try:
        conn, _ = listener.accept()
        with conn:
            conn.settimeout(2)
            try:
                result = dispatch(read_message(conn, MAX_REQUEST))
                reply = {"ok": True, "result": result}
            except (ValueError, TypeError, KeyError, OverflowError) as exc:
                reply = {"ok": False, "error": str(exc)[:220]}
            except Exception as exc:
                logging.warning("Request failed (%s)", type(exc).__name__)
                reply = {"ok": False, "error": "Service unavailable. Check the service log."}
            send_message(conn, reply)
    except OSError:
        # The caller can disconnect at any time, including during output.
        return


def exchange(path, req):
    with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as conn:
        conn.settimeout(3)
        conn.connect(str(path))
        send_message(conn, req)
        reply = read_message(conn, MAX_RESPONSE)
    if not reply["ok"]:
        raise ValueError(reply["error"])
    return reply["result"]
