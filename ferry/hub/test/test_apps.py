"""Tests the Mac's side of `ferry install` and `ferry apps` with a pretend phone and pretend GitHub.
Run: ~/.config/ferry/venv/bin/python hub/test/test_apps.py"""

import json, sys, tempfile, unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import apps
from apps import Apps, Failed


class Phone:
    def __init__(self):
        self.version, self.cert, self.installs, self.pushed, self.answer = 1, "c", 0, [], "ok"

    def ask(self, what, timeout, **args):
        if what == "apps":
            return {"a.b": {"version": self.version, "name": str(self.version), "cert": self.cert}}, None
        if args.get("list"):
            self.pushed.append(args["list"])
        return {"said": ["AB: installing 3"], "apps": {"a.b": {"installed": 2, "installedName": "2", "version": 3, "name": "3"}}}, None

    def send(self, hdr):
        self.pushed.append(hdr["list"])

    def send_app(self, path, fid, info):
        self.installs += 1
        self.apps.on_state({"id": fid, "state": self.answer, "msg": "cancelled on the phone"})


class Mac(unittest.TestCase):
    def setUp(self):
        self.phone, self.dir = Phone(), Path(tempfile.mkdtemp())
        (self.dir / "token").write_text("t\n")
        self.a = self.phone.apps = Apps(self.phone, self.dir / "apps", self.dir / "token", lambda s: None)
        self.apk = self.dir / "x.apk"
        self.apk.write_bytes(b"x")
        self.info = {"package": "a.b", "version": 2, "name": "2", "label": "AB", "certs": ["c"]}
        apps.apk_info = lambda path: self.info
        self.releases = [
            {"draft": False, "prerelease": True, "assets": [{"id": 9, "name": "beta.apk"}]},
            {"draft": False, "prerelease": False, "assets": [{"id": 1, "name": "x-x86.apk"}, {"id": 2, "name": "x-arm64.apk"}]}]
        self.urls = []
        self.a._get = lambda url, accept, limit: self.urls.append(url) or (
            json.dumps(self.releases).encode() if "per_page" in url else b"apk")

    def test_install(self):
        self.assertEqual(self.a.install(self.apk), ("ok", "installed AB 2"))

    def test_install_refuses_other_key_and_downgrade(self):
        self.phone.cert = "other"
        with self.assertRaisesRegex(Failed, "different key"):
            self.a.install(self.apk)
        self.phone.cert, self.phone.version = "c", 3
        with self.assertRaisesRegex(Failed, "newer"):
            self.a.install(self.apk)
        self.assertEqual(self.phone.installs, 0)

    def test_declined_install_fails(self):
        self.phone.answer = "failed"
        with self.assertRaisesRegex(Failed, "cancelled"):
            self.a.install(self.apk)

    def test_add_and_remove_reach_the_phone(self):
        self.a.add("https://github.com/o/r.git")
        self.assertTrue(self.urls[-1].endswith("/o/r/releases/assets/2"))      # full release, arm64
        self.assertEqual(self.phone.pushed[-1], {"token": "t", "apps": {"a.b": {"repo": "o/r", "label": "AB"}}})
        self.a.remove("ab")
        self.assertEqual(self.phone.pushed[-1]["apps"], {})

    def test_list_and_update(self):
        self.a.add("o/r")
        said = []
        self.a.list(said.append)
        self.assertIn("2 -> 3", said[0])
        self.a.update(said.append)
        self.assertEqual(said[1], "AB: installing 3")


unittest.main(verbosity=1)
