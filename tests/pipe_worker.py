"""Test-only launcher. Replace systemd and its Unix socket with parent-owned pipes."""
import json
import selectors
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
from session import Terminal


def main():
    spec = json.loads(sys.stdin.readline())
    term = Terminal(Path(sys.argv[1]), spec, Path(sys.argv[2]))
    try:
        term.sel.register(sys.stdin, selectors.EVENT_READ)
        term.publish()
        print("ready", flush=True)

        def request():
            line = sys.stdin.readline()
            if not line:
                term.stopping = True
                return
            try:
                print(json.dumps({"result": term.dispatch(json.loads(line))}), flush=True)
            except ValueError as e:
                print(json.dumps({"error": str(e)}), flush=True)
        while not term.stopping:
            term.step(.2, request)
    finally:
        term.finish()


if __name__ == "__main__":
    main()
