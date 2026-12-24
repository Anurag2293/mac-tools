"""The Mac's end of Ferry's relay link: an outgoing WebSocket to the relay Worker, an end-to-end
encrypted session with the phone inside it, and resumable file transfers inside that.

Session: when the relay says "up", both ends send an encrypted hello with a fresh random value.
The two values and the shared token give one AES-256-GCM key per direction; nonces are counters, so
the relay can neither read, change, replay nor reorder anything without the link being dropped.
Every message is a Ferry frame (u32 header length, JSON header, data) cut into pieces of at most
PIECE bytes. The Java twin of this file is RelaySession.java; test.sh checks that they agree.
"""

import hashlib
import hmac
import json
import os
import ssl
import struct
import threading
import time
from pathlib import Path

HELLO, FINAL, MORE = 0, 1, 2
PIECE = 512 << 10
PART = 256 << 10
WINDOW = 4 * PART
MAX_MESSAGE = 72 << 20
MAX_FILE = 4 << 30
PEER_TIMEOUT = 90


def mac(token, label):
    return hmac.new(token.encode(), label.encode(), hashlib.sha256).digest()


def relay_auth(token):
    return mac(token, "ferry relay auth v1").hex()


def pack(hdr, data=None):
    if data is not None:
        hdr = {**hdr, "size": len(data)}
    raw = json.dumps(hdr).encode()
    return struct.pack(">I", len(raw)) + raw + (data or b"")


def unpack(buf):
    n = struct.unpack_from(">I", buf)[0]
    hdr = json.loads(buf[4:4 + n])
    data = bytes(buf[4 + n:])
    if len(data) != int(hdr.get("size", 0)):
        raise ValueError("frame size mismatch")
    return hdr, (data or None)


class Refused(Exception):
    """The phone will not take this file; str() says why."""


class Session:
    """Crypto for one pairing of the two ends. Raises on anything that does not authenticate."""

    def __init__(self, token, role):
        from cryptography.hazmat.primitives.ciphers.aead import AESGCM
        self.gcm = AESGCM
        self.token, self.role = token, role
        self.peer = "phone" if role == "mac" else "mac"
        self.hello_key = AESGCM(mac(token, "ferry relay hello v1"))
        self.mine = os.urandom(16).hex()
        self.ready = False
        self.partial = bytearray()

    def hello(self, **info):
        nonce = os.urandom(12)
        body = json.dumps({**info, "n": self.mine}).encode()
        return bytes([HELLO]) + nonce + self.hello_key.encrypt(nonce, body, self.role.encode())

    def _key(self, sender, theirs):
        m, p = (self.mine, theirs) if self.role == "mac" else (theirs, self.mine)
        return self.gcm(mac(self.token, f"ferry relay session v1|{m}|{p}|{sender}"))

    def on_hello(self, msg):
        if self.ready:
            raise ValueError("second hello in one session")   # would restart the nonce counters
        info = json.loads(self.hello_key.decrypt(msg[1:13], msg[13:], self.peer.encode()))
        self.tx, self.rx = self._key(self.role, info["n"]), self._key(self.peer, info["n"])
        self.sent = self.received = 0
        self.partial.clear()
        self.ready = True
        return info

    def seal(self, frame):
        for i in range(0, len(frame), PIECE):
            kind = bytes([MORE if i + PIECE < len(frame) else FINAL])
            nonce = self.sent.to_bytes(12, "big")
            self.sent += 1
            yield kind + self.tx.encrypt(nonce, frame[i:i + PIECE], kind)

    def open(self, msg):
        """The whole frame once its last piece is in, else None."""
        kind = bytes(msg[:1])
        self.partial += self.rx.decrypt(self.received.to_bytes(12, "big"), bytes(msg[1:]), kind)
        self.received += 1
        if len(self.partial) > MAX_MESSAGE:
            raise ValueError("message too large")
        if kind[0] == MORE:
            return None
        frame, self.partial = bytes(self.partial), bytearray()
        return frame


class Inbox:
    """Receives files in parts, keeps partial ones across disconnects, and hands each finished
    file to `commit(kind, name, path, mtime)`. An id is only ever committed once."""

    def __init__(self, folder, commit, have, send, log):
        self.folder, self.commit, self.have, self.send, self.log = Path(folder), commit, have, send, log
        self.folder.mkdir(parents=True, exist_ok=True)
        self.done_file = self.folder / "done.json"
        try:
            self.done = json.loads(self.done_file.read_text())
        except (OSError, ValueError):
            self.done = []
        self.current = None
        for p in self.folder.glob("*.part"):
            if time.time() - p.stat().st_mtime > 14 * 86400:
                p.unlink()

    def _part(self, fid):
        return self.folder / (hashlib.sha256(fid.encode()).hexdigest()[:32] + ".part")

    def _finish(self, fid):
        self.done = (self.done + [fid])[-1000:]
        tmp = self.done_file.with_suffix(".tmp")
        tmp.write_text(json.dumps(self.done))
        tmp.replace(self.done_file)

    def handle(self, hdr, data):
        t, fid = hdr["t"], str(hdr["id"])
        if t == "offer":
            size = int(hdr["length"])
            if not 0 <= size <= MAX_FILE:
                self.send({"t": "refuse", "id": fid})
                return
            if fid in self.done or self.have(hdr):
                self.send({"t": "done", "id": fid})
                return
            path = self._part(fid)
            off = path.stat().st_size if path.exists() else 0
            if off > size:
                path.unlink()
                off = 0
            path.touch()
            self.current = (fid, hdr, path, off)
            if off == size:
                self._complete()
            else:
                self.send({"t": "want", "id": fid, "off": off})
        elif t == "part" and self.current and self.current[0] == fid:
            _, offer, path, off = self.current
            data = data or b""
            if int(hdr["off"]) != off or off + len(data) > int(offer["length"]):
                raise ValueError("file part out of order")
            with open(path, "ab") as f:
                f.write(data)
            off += len(data)
            self.current = (fid, offer, path, off)
            if off == int(offer["length"]):
                self._complete()
            else:
                self.send({"t": "got", "id": fid, "off": off})

    def _complete(self):
        fid, offer, path, _ = self.current
        self.current = None
        self.commit(offer.get("kind", "file"), str(offer.get("name", "")), path, offer.get("mtime"))
        self._finish(fid)
        self.send({"t": "done", "id": fid})


class RelayLink:
    """Keeps the relay connection up for good. `dispatch(hdr, data)` gets every frame that is not
    link upkeep; `on_ready(info)` runs (in its own thread) whenever the phone is reachable again."""

    def __init__(self, url, token, inbox_dir, dispatch, commit, have, on_ready, log, role="mac"):
        self.url, self.token, self.role = url.rstrip("/"), token, role
        self.dispatch, self.on_ready, self.log = dispatch, on_ready, log
        self.lock = threading.Lock()   # guards ws and session, and keeps pieces of a frame together
        self.ws = self.session = None
        self.info = {}
        self.heard = 0.0
        self.queued = None             # how many files the phone still has to send
        self.replies = {}              # transfer id -> [Condition, latest reply]
        self.inbox = Inbox(inbox_dir, commit, have, self.send, log)

    @property
    def online(self):
        return self.ws is not None

    @property
    def ready(self):
        s = self.session
        return s is not None and s.ready

    def start(self):
        threading.Thread(target=self._run, daemon=True).start()
        threading.Thread(target=self._pinger, daemon=True).start()

    def send(self, hdr, data=None):
        with self.lock:
            if not self.ready:
                return False
            try:
                for piece in self.session.seal(pack(hdr, data)):
                    self.ws.send(piece)
                return True
            except Exception as e:
                self.log(f"relay: send failed ({e})")
                ws, self.session = self.ws, None
        self._close(ws)
        return False

    def _close(self, ws):
        try:
            ws.close()
        except Exception:
            pass

    def _run(self):
        import certifi
        from websockets.sync.client import connect
        ctx = ssl.create_default_context(cafile=certifi.where()) if self.url.startswith("wss:") else None
        backoff, last_error = 1, None
        while True:
            try:
                with connect(f"{self.url}/{self.role}", ssl=ctx, compression=None, max_size=PIECE + 1024,
                             additional_headers={"Authorization": f"Bearer {relay_auth(self.token)}"},
                             user_agent_header="ferry", open_timeout=15, close_timeout=3,
                             ping_interval=20, ping_timeout=20) as ws:
                    with self.lock:
                        self.ws = ws
                    self.log("relay: online")
                    backoff, last_error = 1, None
                    for msg in ws:
                        self._message(ws, msg)
                raise ConnectionError("closed by the relay")
            except Exception as e:
                was_online = self.online
                self._drop()
                with self.lock:
                    self.ws = None
                error = f"{type(e).__name__}: {e}"
                if was_online or error != last_error:
                    self.log(f"relay: offline ({error})")
                last_error = error
            time.sleep(backoff)
            backoff = min(backoff * 2, 30)

    def _drop(self):
        with self.lock:
            was, self.session = self.ready, None
            waiting = list(self.replies.values())
        if was:
            self.log("relay: phone disconnected")
        for cond, _ in waiting:
            with cond:
                cond.notify_all()

    def _message(self, ws, msg):
        if isinstance(msg, str):
            if msg == "up":
                self._drop()
                with self.lock:
                    self.session = Session(self.token, self.role)
                    ws.send(self.session.hello(v=1))
            elif msg == "down":
                self._drop()
            return
        s = self.session
        if s is None or not msg:
            return
        if msg[0] == HELLO:
            with self.lock:
                self.info = s.on_hello(msg)
            self.heard = time.monotonic()
            self.log(f"relay: {self.info.get('model', 'phone')} connected (app {self.info.get('app', '?')})")
            threading.Thread(target=self.on_ready, args=(self.info,), daemon=True).start()
            return
        if not s.ready:
            return    # still from the previous session
        frame = s.open(msg)
        self.heard = time.monotonic()
        if frame is None:
            return
        hdr, data = unpack(frame)
        t = hdr.get("t")
        if t == "ping":
            self.send({"t": "pong"})
        elif t in ("offer", "part"):
            self.inbox.handle(hdr, data)
        elif t in ("want", "got", "done", "refuse"):
            entry = self.replies.get(hdr.get("id"))
            if entry:
                with entry[0]:
                    entry[1] = hdr
                    entry[0].notify_all()
        elif t == "queue":
            self.queued = int(hdr.get("n", 0))
        elif t != "pong":
            self.dispatch(hdr, data)

    def _pinger(self):
        """The phone's radio sleeps; a message from us wakes it, and keeps its connection open."""
        while True:
            time.sleep(30)
            if self.ready:
                if time.monotonic() - self.heard > PEER_TIMEOUT:
                    self.log("relay: the phone stopped answering")
                    self._drop()
                else:
                    self.send({"t": "ping"})

    def send_file(self, path, kind, fid, timeout=60, **extra):
        """Sends a file to the phone; True once the phone has all of it. Raises Refused."""
        path = Path(path)
        size = path.stat().st_size
        cond = threading.Condition()
        entry = self.replies[fid] = [cond, None]
        session = self.session
        try:
            with cond:
                if not self.send({**extra, "t": "offer", "id": fid, "kind": kind, "name": path.name, "length": size,
                                  "mtime": int(path.stat().st_mtime * 1000)}):
                    return False
                sent = None

                def can_go_on():
                    r = entry[1]
                    return self.session is not session or (r is not None and (
                        r["t"] in ("done", "refuse") or sent is None
                        or (sent < size and sent - r["off"] < WINDOW)))

                with open(path, "rb") as f:
                    while cond.wait_for(can_go_on, timeout) and self.session is session:
                        if entry[1]["t"] == "refuse":
                            raise Refused(entry[1].get("err") or "the phone refused the file")
                        if entry[1]["t"] == "done":
                            return True
                        if sent is None:
                            sent = entry[1]["off"]
                            f.seek(sent)
                        data = f.read(PART)
                        cond.release()
                        try:
                            ok = self.send({"t": "part", "id": fid, "off": sent}, data)
                        finally:
                            cond.acquire()
                        if not ok:
                            break
                        sent += len(data)
                return False
        finally:
            self.replies.pop(fid, None)
