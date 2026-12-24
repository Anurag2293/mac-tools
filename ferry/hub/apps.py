"""Installing apps on the phone through the relay: `ferry install` and automatic updates from GitHub
releases (`ferry apps`). The Ferry app does the installing; see Installer.java."""

import json
import os
import re
import subprocess
import threading
import time
from pathlib import Path

SDK = Path(os.environ.get("ANDROID_HOME", "/opt/homebrew/share/android-commandlinetools")) / "build-tools/36.1.0"
JDK = os.environ.get("FERRY_JDK", "/opt/homebrew/opt/openjdk@21/libexec/openjdk.jdk/Contents/Home")
CHECK_EVERY = 30 * 60
TAP_TIMEOUT = 120


class Failed(Exception):
    """Something to tell the user as it is."""


class Declined(Failed):
    """The phone got the app and did not install it (say, the user cancelled)."""


def call(*args, timeout=60, stdout=subprocess.PIPE):
    try:
        r = subprocess.run([str(a) for a in args], stdout=stdout, stderr=subprocess.PIPE, timeout=timeout,
                           env={**os.environ, "JAVA_HOME": JDK, "GH_PROMPT_DISABLED": "1",
                                "PATH": "/opt/homebrew/bin:/usr/local/bin:/usr/bin:/bin"})
    except (OSError, subprocess.TimeoutExpired) as e:
        raise Failed(f"{Path(str(args[0])).name}: {e}")
    if r.returncode:
        raise Failed((r.stderr.decode(errors="replace").strip().splitlines() or [f"{args[0]} failed"])[-1])
    return r.stdout.decode(errors="replace") if stdout is subprocess.PIPE else None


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
    """`link` is the hub's Link: ask(), send_app(), connected."""

    def __init__(self, link, folder, log):
        self.link, self.folder, self.log = link, Path(folder), log
        self.file = self.folder / "apps.json"
        self.lock = threading.RLock()        # one install or check at a time
        self.wake = threading.Event()
        self.results = {}                    # transfer id -> [Condition, latest state from the phone]

    def start(self):
        threading.Thread(target=self._loop, daemon=True).start()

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
                            raise Declined(entry[1].get("msg") or "the phone could not install it")
                        if state == "tap" and not told:
                            told = True
                            say("confirm it on the phone: tap Ferry's notification")
                        if not cond.wait(max(0, end - time.monotonic())) and time.monotonic() >= end:
                            return "tap", f"{info['label']} {info['name']} is on the phone, waiting for you to confirm it"
            finally:
                self.results.pop(fid, None)

    # --- updates from GitHub ---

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

    def _latest(self, repo):
        """The APK in the newest full release that has one."""
        for r in json.loads(call("gh", "api", f"repos/{repo}/releases?per_page=20")):
            apks = [a for a in r["assets"] if a["name"].endswith(".apk")]
            if apks and not r["draft"] and not r["prerelease"]:
                for want in ("arm64", "universal", ""):
                    for a in apks:
                        if want in a["name"]:
                            return a
        raise Failed(f"{repo} has no release with an APK")

    def _download(self, repo, asset):
        self.folder.mkdir(parents=True, exist_ok=True)
        path = self.folder / f"{repo.replace('/', '-')}-{asset['id']}.apk"
        if path.exists() and path.stat().st_size == asset["size"]:
            return path                      # from a check that could not send it
        self._clean(repo)
        with open(path, "wb") as f:
            call("gh", "api", "-H", "Accept: application/octet-stream", f"repos/{repo}/releases/assets/{asset['id']}",
                 timeout=600, stdout=f)
        if path.stat().st_size != asset["size"]:
            raise Failed(f"{asset['name']} did not download completely")
        return path

    def _clean(self, repo):
        for f in self.folder.glob(f"{repo.replace('/', '-')}-*.apk"):
            f.unlink()

    def add(self, repo, say=lambda s: None):
        repo = re.sub(r"^(https://github\.com/|git@github\.com:)|(\.git)?/?$", "", repo)
        if not re.fullmatch(r"[\w.-]+/[\w.-]+", repo):
            raise Failed("usage: ferry apps add OWNER/REPO")
        with self.lock:
            asset = self._latest(repo)
            say(f"reading {asset['name']}")
            path = self._download(repo, asset)
            info = apk_info(path)
            apps = self._load()
            apps[info["package"]] = {"repo": repo, "label": info["label"], "asset": asset["id"],
                                     "version": info["version"], "name": info["name"]}
            self._save(apps)
        self.wake.set()
        return f"{info['label']} ({info['package']}) now updates from {repo}"

    def remove(self, what):
        with self.lock:
            apps = self._load()
            keys = [p for p, a in apps.items() if what.lower() in (p.lower(), a["label"].lower(), a["repo"].lower())]
            if not keys:
                raise Failed(f"no app called {what} (see ferry apps)")
            for k in keys:
                self._clean(apps.pop(k)["repo"])
            self._save(apps)
        return f"{what} no longer updates through Ferry; it stays on the phone"

    def list(self, say):
        apps = self._load()
        if not apps:
            return "no apps yet: ferry apps add OWNER/REPO"
        try:
            phone = self.installed(apps)
        except Failed as e:
            phone = None
            say(f"phone: {e}")
        for p, a in apps.items():
            now = (phone or {}).get(p)
            if phone is None:
                state = f"latest {a['name']}"
            elif not now:
                state = f"not installed, latest {a['name']}"
            elif now["version"] >= a["version"]:
                state = f"{now['name']}, up to date"
            else:
                state = f"{now['name']} -> {a['name']}"
            say(f"{a['label']:<16} {state}{' (' + a['note'] + ')' if a.get('note') else ''}  [{a['repo']}]")
        return ""

    def check(self, force=False, say=lambda s: None):
        """Sends every app whose latest release is newer than the phone's copy. A version the phone
        already got (say, declined there) is only sent again with `force`."""
        with self.lock:
            apps = self._load()
            for p, a in apps.items():
                try:
                    asset, path = self._latest(a["repo"]), None
                    if asset["id"] != a.get("asset"):
                        path = self._download(a["repo"], asset)
                        info = apk_info(path)
                        if info["package"] != p:
                            raise Failed(f"{asset['name']} is {info['package']}, not {p}")
                        a.update(asset=asset["id"], version=info["version"], name=info["name"])
                        self._save(apps)
                    now = self.installed([p]).get(p)
                    if now and now["version"] >= a["version"]:
                        a.pop("note", None)
                        self._clean(a["repo"])
                        say(f"{a['label']}: up to date ({now['name']})")
                    elif not now and not force:
                        pass                 # not on the phone (any more): only install it when asked
                    elif a.get("sent") == a["version"] and not force:
                        pass
                    else:
                        state, msg = self.install(path or self._download(a["repo"], asset), say)
                        a["sent"] = a["version"]
                        a["note"] = "waiting for you on the phone" if state == "tap" else ""
                        self._clean(a["repo"])
                        say(msg)
                except Failed as e:
                    if isinstance(e, Declined):
                        a["sent"] = a["version"]
                        self._clean(a["repo"])
                    if a.get("note") != str(e):
                        self.log(f"apps: {a['label']}: {e}")
                    a["note"] = str(e)
                    say(f"{a['label']}: {e}")
                self._save(apps)

    def _loop(self):
        last = 0.0
        while True:
            self.wake.wait(60)
            woken = self.wake.is_set()
            self.wake.clear()
            if self.link.connected and (woken or time.time() - last > CHECK_EVERY):
                last = time.time()
                try:
                    self.check()
                except Exception as e:
                    self.log(f"apps: check failed: {type(e).__name__}: {e}")
