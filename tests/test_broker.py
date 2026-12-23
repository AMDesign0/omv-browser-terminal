import base64
import io
import json
import os
from pathlib import Path
import select
import shlex
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from unittest.mock import MagicMock, patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))
from daemon import Broker, Sessions
from session import Terminal, MAX_BUFFER
from ipc import exchange, handle, listen


def read_response(proc):
    if not select.select([proc.stdout], [], [], 8)[0]:
        raise TimeoutError("Test worker timed out")
    line = proc.stdout.readline()
    if not line:
        raise RuntimeError("Worker exited")
    return line.strip()


class LocalSessions(Sessions):
    """Keep each worker alive in its own OS process while replacing the broker."""
    def __init__(self, run, state, processes):
        super().__init__(run)
        self.state, self.processes = state, processes

    def start(self, sid, spec):
        directory = self.directory(sid)
        directory.mkdir(mode=0o700)
        proc = subprocess.Popen([sys.executable, ROOT / "tests/pipe_worker.py", directory, self.state],
                                text=True, stdin=subprocess.PIPE, stdout=subprocess.PIPE)
        self.processes[sid] = proc
        proc.stdin.write(json.dumps(spec) + "\n")
        proc.stdin.flush()
        if read_response(proc) != "ready":
            raise RuntimeError("Worker not ready")
        return self.metadata(sid)

    def request(self, sid, data):
        proc = self.processes[sid]
        proc.stdin.write(json.dumps(data) + "\n")
        proc.stdin.flush()
        reply = json.loads(read_response(proc))
        if "error" in reply:
            raise ValueError(reply["error"])
        return reply["result"]


class BrokerTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name)
        self.state = self.root / "state"
        self.run_dir = self.root / "broker"
        self.run_dir.mkdir()
        self.processes = {}
        self.restart()

    def restart(self):
        if hasattr(self, "broker"):
            self.broker.db.close()
        self.broker = Broker(LocalSessions(self.run_dir, self.state, self.processes), self.state)
        self.nonces = {}

    def tearDown(self):
        for proc in self.processes.values():
            proc.stdin.close()
            try:
                proc.wait(timeout=3)
            except subprocess.TimeoutExpired:
                proc.kill()
                proc.wait()
            proc.stdout.close()
        self.broker.db.close()
        self.temp.cleanup()

    def call(self, op, owner="alice", **kw):
        if owner not in self.nonces:
            self.nonces[owner] = self.broker.dispatch({"owner": owner, "op": "nonce"})["nonce"]
        kw.setdefault("nonce", self.nonces[owner])
        return self.broker.dispatch(dict(op=op, owner=owner, **kw))

    def send(self, sid, text):
        self.call("input", id=sid, data=base64.b64encode(text.encode()).decode())

    def until(self, test, timeout=5):
        limit = time.monotonic() + timeout
        while time.monotonic() < limit:
            value = test()
            if value:
                return value
            time.sleep(.04)
        self.fail("Timed out waiting for terminal state")

    def output(self, sid):
        r = self.call("poll", id=sid)
        data = base64.b64decode(r["data"])
        end = r["end"]
        while r["pos"] < end:
            r = self.call("poll", id=sid, pos=r["pos"])
            data += base64.b64decode(r["data"])
        return data

    def test_owner_and_nonce(self):
        s = self.call("open")
        sid = s["id"]
        row = self.call("listSessions", owner="bob")["sessions"][0]
        self.assertFalse(row["mine"])
        self.assertEqual(row["owner"], "alice")
        self.assertNotIn("token", row)
        for op in ("poll", "attach", "resize", "input", "terminate"):
            with self.assertRaisesRegex(ValueError, "owner"):
                self.call(op, owner="bob", id=sid)
        with self.assertRaises(ValueError):
            self.call("attach", id="../x")
        for nonce in ("invalid", self.nonces["bob"]):
            with self.assertRaisesRegex(ValueError, "token"):
                self.call("input", nonce=nonce, id=sid, data="")
        self.assertTrue(self.call("listSessions")["sessions"][0]["mine"])
        self.assertEqual(self.call("attach", id=sid), s)

    def test_service_launch_and_ticket_cleanup(self):
        sessions = Sessions(self.run_dir)
        sid = "1" * 24
        spec = {"id": sid, "created": 1, "owner": "alice", "cols": 80, "rows": 24}
        ticket = self.run_dir / (sid + ".json")
        unit = "omv-browser-terminal-session@" + sid + ".service"

        def fake_start(command, **kwargs):
            self.assertEqual(command, ["/usr/bin/systemctl", "start", unit])
            self.assertEqual(json.loads(ticket.read_text()), spec)
            self.assertTrue(kwargs["check"])
            directory = sessions.directory(sid)
            directory.mkdir(mode=0o700)
            (directory / "session.json").write_text(json.dumps({**spec, "pid": 123}))

        with patch("daemon.subprocess.run", side_effect=fake_start):
            metadata = sessions.start(sid, spec)
        self.assertFalse(ticket.exists())
        self.assertEqual(metadata["pid"], 123)
        self.assertEqual(Sessions(self.run_dir).all(), [metadata])
        with patch("daemon.subprocess.run", side_effect=subprocess.TimeoutExpired("start", 12)):
            with self.assertRaises(subprocess.TimeoutExpired):
                sessions.start("2"*24, {**spec, "id": "2"*24})
        self.assertEqual(list(self.run_dir.glob("*.json")), [])

    def test_private_transport_framing_and_disconnections(self):
        listener = MagicMock()
        conn = MagicMock()
        listener.accept.return_value = (conn, None)
        def request(payload):
            conn.makefile.return_value = io.BytesIO(payload)
            handle(listener, self.broker.dispatch)
            return json.loads(conn.sendall.call_args.args[0])
        valid = b'{"owner":"alice","op":"nonce"}\n'
        self.assertTrue(request(valid)["ok"])
        for malformed in (valid[:-1], b"[]\n", b"x"*131073 + b"\n"):
            self.assertFalse(request(malformed)["ok"])
        conn.sendall.side_effect = BrokenPipeError()
        request(valid)
        conn.sendall.side_effect = None
        self.assertTrue(request(valid)["ok"])

    def test_four_slots_explicit_stop_and_exit(self):
        with self.assertRaises(ValueError):
            self.call("open", cols="oops")
        ids = [self.call("open")["id"] for _ in range(4)]
        with self.assertRaises(ValueError):
            self.call("open")
        self.call("terminate", id=ids[2])
        self.processes[ids[2]].wait(timeout=4)
        self.assertEqual(len(self.call("listSessions")["sessions"]), 3)
        self.send(ids[0], "exit\r")
        self.processes[ids[0]].wait(timeout=4)
        self.assertEqual(len(self.call("listSessions")["sessions"]), 2)
        with self.assertRaises(ValueError):
            self.call("attach", id=ids[2])
        self.call("open")

    def test_history_presets_and_filter(self):
        sid = self.call("open")["id"]
        self.call("resize", id=sid, cols=88, rows=22)
        self.send(sid, "stty size\rpwd\rpwd\r echo skipme\recho --s3-secret-access-key dummy\r")
        self.until(lambda: b"22 88" in self.output(sid))
        self.until(lambda: self.call("list")["frequent"])
        items = self.call("list")
        self.assertEqual(items["frequent"], [{"command": "pwd", "count": 2}])
        self.assertFalse(any("dummy" in x["command"] or "skipme" in x["command"]
                             for x in items["history"]))
        self.call("historyClear")
        self.assertEqual(self.call("list")["history"], [])
        for i in range(101):
            self.call("presetSave", name=f"Preset {i:03}", command="pwd")
        self.call("presetSave", name="Preset 000", command="df -h")
        self.restart()
        first = self.call("list")
        self.assertEqual(len(first["presets"]), 100)
        self.assertEqual(first["presets"][0]["command"], "df -h")
        second = self.call("list", presetOffset=first["nextPresetOffset"])
        self.assertEqual(len(second["presets"]), 1)
        self.assertEqual(self.call("list", owner="bob")["presets"], [])
        self.call("presetDelete", id=second["presets"][0]["id"])
        self.assertIsNone(self.call("list")["nextPresetOffset"])
        with self.assertRaises(ValueError):
            self.call("presetSave", name="invalid", command="ls\nexit")

    def test_detached_output_is_bounded(self):
        sid = self.call("open")["id"]
        self.send(sid, "head -c 2400000 /dev/zero | tr '\\0' x; printf 'END_%s\\n' OK\r")
        time.sleep(.4)
        self.until(lambda: b"END_OK" in self.output(sid))
        first = self.call("poll", id=sid, pos=0)
        self.assertTrue(first["dropped"])
        self.assertGreater(first["end"], 2400000)
        self.assertEqual(len(self.output(sid)), MAX_BUFFER)

    def test_advance_clock_while_detached(self):
        session = Terminal(self.root, {"id": "1"*24, "owner":"alice","created":0,
                                       "rows":20,"cols":80}, self.state)
        try:
            session.publish()
            for elapsed in [1801, 24*3600, 365*24*3600]:
                with patch("session.time.monotonic", return_value=time.monotonic() + elapsed):
                    session.step(.01)
                    self.assertFalse(session.stopping)
                    os.kill(session.pid, 0)
            session.dispatch({"op": "terminate"})
            self.assertTrue(session.stopping)
        finally:
            session.finish()

    @unittest.skipUnless(shutil.which("rclone"), "rclone not installed")
    def test_real_rclone_across_broker_restart(self):
        src, dest = self.root / "src", self.root / "dest"
        src.mkdir()
        contents = os.urandom(3 * 1024 * 1024)
        (src / "sample.bin").write_bytes(contents)
        s = self.call("open")
        sid = s["id"]
        cmd = shlex.join(["rclone", "copy", str(src), str(dest), "--config", "/dev/null",
                          "--bwlimit", "512k", "--progress", "--stats", "250ms"])
        self.send(sid, cmd + "; printf 'TRANSFER_RESULT_%s\\n' $?\r")
        self.until(lambda: b"Transferred:" in self.output(sid))
        before = self.call("poll", id=sid)["end"]
        self.assertNotIn(b"TRANSFER_RESULT_0", self.output(sid))
        old_nonce = self.nonces["alice"]
        self.broker.db.close()
        time.sleep(1.3)  # No broker requests, independent terminal keeps draining.
        self.restart()
        with self.assertRaises(ValueError):
            self.call("poll", id=sid, nonce=old_nonce)
        self.assertEqual(self.call("attach", id=sid), s)
        self.assertGreater(self.call("poll", id=sid)["end"], before)
        self.until(lambda: b"TRANSFER_RESULT_0" in self.output(sid), 15)
        self.assertIn(b"100%", self.output(sid))
        self.assertEqual((dest / "sample.bin").read_bytes(), contents)
        self.send(sid, "printf 'ALIVE_%s\\n' $$\r")
        self.until(lambda: f"ALIVE_{s['pid']}".encode() in self.output(sid))

    def test_unix_transport(self):
        path = self.root / "check.sock"
        try:
            listener = listen(path)
        except PermissionError:
            self.skipTest("AF_UNIX unavailable in this environment")
        with listener:
            listener.settimeout(4)
            server = threading.Thread(target=handle, args=(listener, self.broker.dispatch))
            server.start()
            try:
                result = exchange(path, {"owner": "alice", "op": "nonce"})
                self.assertEqual(len(result["nonce"]), 64)
            finally:
                server.join(timeout=5)


if __name__ == "__main__":
    unittest.main()
