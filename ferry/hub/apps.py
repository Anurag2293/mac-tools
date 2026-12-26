"""Installing apps on the phone through the relay (`ferry install`), and the list of apps the phone
keeps up to date from their GitHub releases (`ferry apps`; see Updates.java)."""

import json
import os
import re
import ssl
import subprocess
import tempfile
import threading
import time
import urllib.error
import urllib.request
from pathlib import Path

import certifi

SDK = Path(os.environ.get("ANDROID_HOME", "/opt/homebrew/share/android-commandlinetools")) / "build-tools/36.1.0"
JDK = os.environ.get("FERRY_JDK", "/opt/homebrew/opt/openjdk@21/libexec/openjdk.jdk/Contents/Home")
TAP_TIMEOUT = 120


class Failed(Exception):
    """Something to tell the user as it is."""


def call(*args, timeout=60):
    try:
        r = subprocess.run([str(a) for a in args], capture_output=True, timeout=timeout,
                           env={**os.environ, "JAVA_HOME": JDK})
    except (OSError, subprocess.TimeoutExpired) as e:
        raise Failed(f"{Path(str(args[0])).name}: {e}")
    if r.returncode:
        raise Failed((r.stderr.decode(errors="replace").strip().splitlines() or [f"{args[0]} failed"])[-1])
    return r.stdout.decode(errors="replace")


def apk_info(path):
    """Package, version, label and signing certificate of an APK."""
    out = call(SDK / "aapt2", "dump", "badging", path)
    m = re.search(r"^package: name='([^']+)' versionCode='(\d+)' versionName='([^']*)'", out, re.M)
    if not m:
        raise Failed(f"{path} is not an app")
    label = re.search(r"^application-label:'(.*)'$", out, re.M)
    certs = re.findall(r"certificate SHA-256 digest: ([0-9a-f]{64})", call(SDK / "apksigner", "verify", "--print-certs", path))
    if not certs:
        raise Failed(f"{path} is not signed")
    return {"package": m[1], "version": int(m[2]), "name": m[3], "label": label[1] if label else m[1], "certs": certs}


class Apps:
    """`link` is the hub's Link: ask(), send(), send_app()."""

    def __init__(self, link, folder, token_file, log):
        self.link, self.folder, self.token_file, self.log = link, Path(folder), Path(token_file), log
        self.file = self.folder / "apps.json"
        self.lock = threading.RLock()        # one install or change of the list at a time
        self.results = {}                    # transfer id -> [Condition, latest state from the phone]

    # --- installing ---

    def installed(self, packages):
        reply, err = self.link.ask("apps", 15, pkgs=list(packages))
        if err:
            raise Failed(err)
        return reply

    def on_state(self, hdr):
        """The phone says how an install is going: tap, ok or failed."""
        entry = self.results.get(hdr.get("id"))
        self.log(f"install: {hdr.get('label') or hdr.get('id')}: {hdr.get('state')} {hdr.get('msg', '')}".rstrip())
        if entry:
            with entry[0]:
                entry[1] = hdr
                entry[0].notify_all()

    def install(self, path, say=lambda s: None, wait=TAP_TIMEOUT):
        """Returns (state, message) with state ok or tap; raises Failed."""
        path = Path(path)
        info = apk_info(path)
        with self.lock:
            now = self.installed([info["package"]]).get(info["package"])
            if now and now["cert"] not in info["certs"]:
                raise Failed(f"{info['label']} on the phone is signed with a different key. Android will not replace it; "
                             "uninstalling it first would delete its data")
            if now and now["version"] > info["version"]:
                raise Failed(f"the phone has a newer {info['label']} ({now['name']}, this is {info['name']})")
            fid = f"app-{info['package']}-{info['version']}-{path.stat().st_size}-{info['certs'][0][:8]}"
            cond = threading.Condition()
            entry = self.results[fid] = [cond, None]
            try:
                say(f"sending {info['label']} {info['name']} ({path.stat().st_size / 1e6:.1f} MB)")
                self.link.send_app(path, fid, info)
                end, told = time.monotonic() + wait, False
                with cond:
                    while True:
                        state = (entry[1] or {}).get("state")
                        if state == "ok":
                            return "ok", f"installed {info['label']} {info['name']}"
                        if state == "failed":
                            raise Failed(entry[1].get("msg") or "the phone could not install it")
                        if state == "tap" and not told:
                            told = True
                            say("confirm it on the phone: tap Ferry's notification")
                        if not cond.wait(max(0, end - time.monotonic())) and time.monotonic() >= end:
                            return "tap", f"{info['label']} {info['name']} is on the phone, waiting for you to confirm it"
            finally:
                self.results.pop(fid, None)

    # --- updates from GitHub: this Mac keeps the list, the phone does the rest (Updates.java) ---

    def _load(self):
        try:
            return json.loads(self.file.read_text())
        except FileNotFoundError:
            return {}

    def _save(self, apps):
        self.folder.mkdir(parents=True, exist_ok=True)
        tmp = self.file.with_suffix(".tmp")
        tmp.write_text(json.dumps(apps, indent=2) + "\n")
        tmp.replace(self.file)

    def _list(self):
        token = self.token_file.read_text().strip() if self.token_file.exists() else ""
        return {"apps": self._load(), "token": token}

    def push(self):
        """On every connection, so the phone has the list even if it changed while it was away."""
        if self.file.exists():
            self.link.send({"t": "updates", "id": "push", "list": self._list()})

    def _get(self, url, accept, limit):
        req = urllib.request.Request(url, headers={"Accept": accept, "User-Agent": "ferry"})
        token = self._list()["token"]
        if token:
            req.add_unredirected_header("Authorization", f"Bearer {token}")
        try:
            with urllib.request.urlopen(req, timeout=60, context=ssl.create_default_context(cafile=certifi.where())) as r:
                return r.read(limit)
        except urllib.error.HTTPError as e:
            raise Failed({401: "GitHub does not accept the token (ferry apps token)",
                          404: "no such repo, or the GitHub token cannot read it (ferry apps token)"}
                         .get(e.code, f"GitHub answered {e.code}"))
        except OSError as e:
            raise Failed(f"GitHub: {e}")

    def _latest(self, repo):
        """The APK in the newest full release that has one."""
        for r in json.loads(self._get(f"https://api.github.com/repos/{repo}/releases?per_page=20",
                                      "application/vnd.github+json", 32 << 20)):
            apks = [a for a in r["assets"] if a["name"].endswith(".apk")]
            if apks and not r["draft"] and not r["prerelease"]:
                for want in ("arm64", "universal", ""):
                    for a in apks:
                        if want in a["name"]:
                            return a
        raise Failed(f"{repo} has no release with an APK")

    def add(self, repo, say=lambda s: None):
        repo = re.sub(r"^(https://github\.com/|git@github\.com:)|(\.git)?/?$", "", repo)
        if not re.fullmatch(r"[\w.-]+/[\w.-]+", repo):
            raise Failed("usage: ferry apps add OWNER/REPO")
        asset = self._latest(repo)
        say(f"reading {asset['name']}")
        with tempfile.NamedTemporaryFile(suffix=".apk") as f:
            f.write(self._get(f"https://api.github.com/repos/{repo}/releases/assets/{asset['id']}",
                              "application/octet-stream", 1 << 30))
            f.flush()
            info = apk_info(f.name)
        with self.lock:
            apps = self._load()
            apps[info["package"]] = {"repo": repo, "label": info["label"]}
            self._save(apps)
        self.push()
        return f"{info['label']} ({info['package']}) now updates from {repo}"

    def remove(self, what):
        with self.lock:
            apps = self._load()
            keys = [p for p, a in apps.items() if what.lower() in (p.lower(), a["label"].lower(), a["repo"].lower())]
            if not keys:
                raise Failed(f"no app called {what} (see ferry apps)")
            for k in keys:
                del apps[k]
            self._save(apps)
        self.push()
        return f"{what} no longer updates through Ferry; it stays on the phone"

    def list(self, say):
        apps = self._load()
        if not apps:
            return "no apps yet: ferry apps add OWNER/REPO"
        reply, err = self.link.ask("updates", 15)
        if err:
            say(f"phone: {err}")
        for p, a in apps.items():
            s = (reply or {}).get("apps", {}).get(p, {})
            if err:
                state = "?"
            elif "installed" not in s:
                state = "not installed"
            elif s.get("version", 0) > s["installed"]:
                state = f"{s['installedName']} -> {s['name']}"
            else:
                state = s["installedName"] + (", up to date" if s.get("version") else "")
            say(f"{a['label']:<16} {state}{' (' + s['note'] + ')' if s.get('note') else ''}  [{a['repo']}]")
        return ""

    def update(self, say):
        """Has the phone look now, and install even what was declined there before."""
        reply, err = self.link.ask("updates", 600, list=self._list(), check=True)
        if err:
            raise Failed(err)
        for line in reply["said"]:
            say(line)
        return "if the phone asks, tap Ferry's notification" if any(": installing" in s for s in reply["said"]) else ""
