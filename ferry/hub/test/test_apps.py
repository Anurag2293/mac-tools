"""Tests when `ferry apps` sends an update, with a pretend phone and pretend GitHub releases.
Run: python3 hub/test/test_apps.py"""

import sys, tempfile, unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import apps
from apps import Apps, Failed


class Phone:
    def __init__(self):
        self.connected, self.version, self.answer, self.sent, self.apps = True, 1, "ok", 0, None

    def ask(self, what, timeout, pkgs):
        return ({"a.b": {"version": self.version, "name": str(self.version), "cert": "c"}} if self.version else {}), None

    def send_app(self, path, fid, info):
        if self.answer == "off":
            raise Failed("the Apps switch is off")
        self.sent += 1
        if self.answer == "ok":
            self.version = info["version"]
        self.apps.on_state({"id": fid, "state": self.answer, "msg": "cancelled on the phone"})


class Updates(unittest.TestCase):
    def setUp(self):
        self.phone, self.release, self.downloads = Phone(), 1, 0
        self.dir = Path(tempfile.mkdtemp())
        self.a = self.phone.apps = Apps(self.phone, self.dir, lambda s: None)
        self.a._latest = lambda repo: {"id": self.release, "name": "x.apk", "size": 1}
        apps.apk_info = lambda path: {"package": "a.b", "version": self.release, "name": str(self.release), "label": "AB", "certs": ["c"]}
        apps.call = self.call
        apps.TAP_TIMEOUT = 0
        self.a.add("o/r")

    def call(self, *args, stdout=None, **kw):
        self.downloads += 1
        stdout.write(b"x")

    def check(self, **kw):
        said = []
        self.a.check(say=said.append, **kw)
        return said

    def test_nothing_to_send_when_current(self):
        self.check()
        self.assertEqual(self.phone.sent, 0)
        self.assertEqual(list(self.dir.glob("*.apk")), [])

    def test_new_release_is_sent_once(self):
        self.release = 2
        self.check(); self.check()
        self.assertEqual((self.phone.sent, self.phone.version), (1, 2))
        self.assertEqual(list(self.dir.glob("*.apk")), [])

    def test_declined_update_is_not_offered_again(self):
        self.release, self.phone.answer = 2, "failed"
        self.assertIn("AB: cancelled on the phone", self.check())
        self.check(); self.check()
        self.assertEqual(self.phone.sent, 1)
        self.check(force=True)
        self.assertEqual(self.phone.sent, 2)
        self.release = 3
        self.check()
        self.assertEqual(self.phone.sent, 3)

    def test_switch_off_downloads_once_and_sends_when_on(self):
        self.release, self.phone.answer = 2, "off"
        before = self.downloads
        self.check(); self.check()
        self.assertEqual((self.downloads - before, self.phone.sent), (1, 0))
        self.phone.answer = "ok"
        self.check()
        self.assertEqual((self.downloads - before, self.phone.version), (1, 2))

    def test_uninstalled_app_stays_uninstalled(self):
        self.release, self.phone.version = 2, None
        self.check()
        self.assertEqual(self.phone.sent, 0)

    def test_other_key_is_never_sent(self):
        self.release = 2
        info = apps.apk_info
        apps.apk_info = lambda path: {**info(path), "certs": ["other"]}
        self.assertIn("different key", self.check()[-1])
        self.assertEqual(self.phone.sent, 0)

    def test_remove(self):
        self.a.remove("ab")
        self.assertEqual(self.a._load(), {})


unittest.main(verbosity=1)
