"""End-to-end tests of the relay Worker (wrangler dev) with both ends: hub/relay.py and the app's
Java classes. Run by test.sh with the relay's URL, its token and the Java class path."""

import hashlib, os, subprocess, sys, tempfile, threading, time, unittest, urllib.error, urllib.request
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "hub"))
import relay
from relay import RelayLink, Session, pack, unpack

URL, TOKEN, CLASSES, JAVA = sys.argv[1:5]


def until(what, seconds=10):
    end = time.time() + seconds
    while time.time() < end:
        if what():
            return True
        time.sleep(0.02)
    return False


class End:
    """One end with its own folders and a record of what it received."""

    def __init__(self, role, token=TOKEN, folder=None):
        self.dir = Path(folder or tempfile.mkdtemp())
        self.frames, self.files, self.logs, self.ups = [], [], [], 0
        self.link = RelayLink(URL, token, self.dir / "in", lambda h, d: self.frames.append((h, d)),
                              self.commit, lambda offer: False, self.up, self.logs.append, role)
        self.link.start()

    def up(self, info):
        self.ups += 1

    def commit(self, kind, name, path, mtime):
        out = self.dir / f"{len(self.files)}-{name}"
        os.rename(path, out)
        self.files.append((kind, name, out))

    def stop(self):
        self.link.token = "stopped"     # reconnects are refused from now on
        ws = self.link.ws
        if ws:
            ws.close()


class RelayTest(unittest.TestCase):
    def pair(self):
        m, p = End("mac"), End("phone")
        self.addCleanup(m.stop)
        self.addCleanup(p.stop)
        self.assertTrue(until(lambda: m.link.ready and p.link.ready), (m.logs, p.logs))
        return m, p

    def tearDown(self):
        time.sleep(0.3)

    def test_refuses_a_wrong_token(self):
        for auth in ({}, {"Authorization": "Bearer nope"}):
            with self.assertRaises(urllib.error.HTTPError) as e:
                urllib.request.urlopen(urllib.request.Request(URL.replace("ws", "http", 1) + "/mac", headers=auth))
            self.assertEqual(e.exception.code, 401)

    def test_messages_both_ways_in_order(self):
        m, p = self.pair()
        for i in range(200):
            m.link.send({"t": "clip", "text": f"m{i} 日本語"})
            p.link.send({"t": "clip", "text": f"p{i}"})
        self.assertTrue(until(lambda: len(m.frames) == len(p.frames) == 200))
        self.assertEqual([h["text"] for h, _ in p.frames], [f"m{i} 日本語" for i in range(200)])

    def test_java_app_classes_agree(self):
        m = End("mac")
        self.addCleanup(m.stop)
        java = subprocess.Popen([JAVA, "-cp", CLASSES, "com.anurag.ferry.EchoPhone", URL, TOKEN])
        self.addCleanup(java.wait)
        self.addCleanup(java.kill)
        self.assertTrue(until(lambda: m.link.ready), m.logs)
        self.assertEqual(m.link.info["model"], "java")
        sizes = [0, 1, 125, 126, 65535, 65536, relay.PIECE, relay.PIECE + 1, 3_000_000]
        sent = [os.urandom(n) for n in sizes]
        for d in sent:
            self.assertTrue(m.link.send({"t": "clip_img"}, d))
        self.assertTrue(until(lambda: len(m.frames) == len(sizes)), (len(m.frames), m.logs))
        self.assertEqual([d or b"" for _, d in m.frames], sent)

    def test_file_survives_disconnects_and_arrives_once(self):
        m, p = self.pair()
        src = m.dir / "big.bin"
        src.write_bytes(os.urandom(20_000_000))
        real, cut = m.link.send, {8, 40}
        count = 0

        def flaky(h, d=None):
            nonlocal count
            if h["t"] == "part":
                count += 1
                if count in cut:
                    (m if count == 8 else p).link.ws.close()
            return real(h, d)
        m.link.send = flaky
        tries = 0
        while tries < 10:
            tries += 1
            if m.link.send_file(src, "file", "f1", timeout=5):
                break
            self.assertTrue(until(lambda: m.link.ready and p.link.ready))
        self.assertEqual(tries, 3, (m.logs, p.logs))
        self.assertLess(count, 77 + 20)     # 77 parts in all: it resumed instead of starting over
        self.assertTrue(m.link.send_file(src, "file", "f1"))
        self.assertEqual(len(p.files), 1)
        self.assertEqual(hashlib.sha256(p.files[0][2].read_bytes()).digest(), hashlib.sha256(src.read_bytes()).digest())

    def test_refusal_says_why(self):
        m, p = self.pair()
        p.link.inbox.handle = lambda h, d: p.link.send({"t": "refuse", "id": h["id"], "err": "off"})
        (m.dir / "x").write_bytes(b"x")
        with self.assertRaisesRegex(relay.Refused, "off"):
            m.link.send_file(m.dir / "x", "app", "x", timeout=5, package="a.b")

    def test_empty_file(self):
        m, p = self.pair()
        (m.dir / "empty").write_bytes(b"")
        self.assertTrue(m.link.send_file(m.dir / "empty", "file", "e", timeout=5))
        self.assertEqual(p.files[0][2].stat().st_size, 0)

    def test_newer_connection_replaces_the_old_one(self):
        m, p = self.pair()
        p2 = End("phone")
        self.addCleanup(p2.stop)
        p.link.token = "stopped"
        self.assertTrue(until(lambda: p2.link.ready and m.link.ready and m.ups >= 2))
        m.link.send({"t": "clip", "text": "x"})
        self.assertTrue(until(lambda: p2.frames))
        self.assertEqual(p.frames, [])

    def test_a_message_that_breaks_dispatch_reconnects(self):
        m, p = self.pair()
        good = m.link.dispatch

        def dispatch(h, d):
            if h["text"] == "bad":
                raise TypeError("bad message")
            good(h, d)
        m.link.dispatch = dispatch
        p.link.send({"t": "clip", "text": "bad"})
        self.assertTrue(until(lambda: m.ups >= 2 and p.ups >= 2 and m.link.ready and p.link.ready), m.logs)
        p.link.send({"t": "clip", "text": "good"})
        self.assertTrue(until(lambda: [h["text"] for h, _ in m.frames] == ["good"]))

    def test_peer_leaving_is_noticed(self):
        m, p = self.pair()
        p.stop()
        self.assertTrue(until(lambda: not m.link.ready))
        self.assertTrue(m.link.online)
        self.assertFalse(m.link.send({"t": "clip", "text": "x"}))


class SessionTest(unittest.TestCase):
    def setUp(self):
        self.m, self.p = Session(TOKEN, "mac"), Session(TOKEN, "phone")
        self.hm, self.hp = self.m.hello(), self.p.hello()
        self.m.on_hello(self.hp)
        self.p.on_hello(self.hm)

    def test_tampering_replay_and_reflection_fail(self):
        a, b = [next(iter(self.m.seal(pack({"t": "clip", "text": x})))) for x in "ab"]
        with self.assertRaises(Exception):
            self.p.open(b)                      # out of order
        self.setUp()
        a = next(iter(self.m.seal(pack({"t": "clip"}))))
        self.assertEqual(unpack(self.p.open(a))[0], {"t": "clip"})
        with self.assertRaises(Exception):
            self.p.open(a)                      # replayed
        self.setUp()
        a = next(iter(self.m.seal(pack({"t": "clip"}))))
        with self.assertRaises(Exception):
            self.m.open(a)                      # sent back to its sender
        self.setUp()
        a = bytearray(next(iter(self.m.seal(pack({"t": "clip"})))))
        a[0] = relay.MORE
        with self.assertRaises(Exception):
            self.p.open(bytes(a))               # changed

    def test_hello_needs_the_token_and_works_once(self):
        with self.assertRaises(Exception):
            Session("other", "mac").on_hello(self.hp)
        with self.assertRaises(ValueError):
            self.m.on_hello(self.hp)

    def test_relay_cannot_derive_the_keys(self):
        self.assertNotIn(relay.mac(TOKEN, "ferry relay hello v1").hex(), relay.relay_auth(TOKEN))


unittest.main(argv=["test_relay"], verbosity=1)
