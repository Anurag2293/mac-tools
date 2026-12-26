"""Control-socket peer for the CLI tests: python3 fake_ctl_hub.py MODE [PNG].

Modes: real-ok, real-connected, real-disconnected run the real ferryd.serve_control
with a stub link; garbage, truncated, ok-no-size, empty-reply answer with hand-written replies.
The state files `sync` and `adb_port` set what the stub answers to those commands.
Binds only HOME/.config/ferry/ctl.sock (HOME is the test sandbox).
"""
import importlib.machinery
import importlib.util
import os
import socket
import sys
import time
from pathlib import Path

HERE = Path(__file__).resolve().parent
home = Path(os.environ["HOME"])
if not str(home).startswith("/private/tmp/ferry-test."):
    sys.exit("fake_ctl_hub: HOME is not a test sandbox")

mode = sys.argv[1]
png = Path(sys.argv[2]).read_bytes() if len(sys.argv) > 2 else b""
state = Path(os.environ["FERRY_TEST_STATE"])
sock_path = home / ".config/ferry/ctl.sock"

loader = importlib.machinery.SourceFileLoader("ferryd_ctl", str(HERE.parent / "hub/ferryd"))
spec = importlib.util.spec_from_loader("ferryd_ctl", loader)
ferryd = importlib.util.module_from_spec(spec)
loader.exec_module(ferryd)
assert ferryd.CTL_SOCK == sock_path, ferryd.CTL_SOCK


class StubLink:
    model = "Pixel 7 Pro"

    def __init__(self, mode):
        self.mode = mode

    def status(self):
        return "disconnected" if self.mode == "real-disconnected" else f"connected {self.model}"

    def relay_status(self):
        return "online"

    def sync_status(self):
        f = state / "sync"
        return f.read_text().strip() if f.exists() else "synced"

    def adb_port(self):
        f = state / "adb_port"
        return (f.read_text().strip(), None) if f.exists() else (None, "phone app not connected")

    def update_app(self):
        return "sent 77"

    def screenshot(self, timeout=15):
        if self.mode == "real-ok":
            return png, None
        return None, "phone app not connected"


def raw_server(reply):
    sock_path.parent.mkdir(parents=True, exist_ok=True)
    sock_path.unlink(missing_ok=True)
    srv = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    srv.bind(str(sock_path))
    srv.listen(4)
    while True:
        c, _ = srv.accept()
        c.recv(64)
        c.sendall(reply)
        c.close()


if mode.startswith("real-"):
    ferryd.serve_control(StubLink(mode))
    while True:
        time.sleep(1)
else:
    replies = {
        "garbage": b"bogus\n",
        "truncated": b"ok 100\n" + b"x" * 10,
        "ok-no-size": b"ok\n",
        "empty-reply": b"",
    }
    raw_server(replies[mode])
