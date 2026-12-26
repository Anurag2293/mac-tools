# ferry

Clipboard, files and screenshots between a Mac and an Android phone, on any network. A small
Continuity for Android: copy on one side, paste on the other; share a photo from the phone and it
lands in `~/Downloads`; every phone screenshot shows up on the Mac; ask the Mac for a live
screenshot of the phone.

Both devices connect out to a small relay on Cloudflare (`relay/`), so nothing depends on the
Wi-Fi, a VPN or adb. The two ends encrypt everything between themselves; the relay stores nothing
and cannot read what it passes on. adb is needed once, to install the app (Android only grants
READ_LOGS and WRITE_SECURE_SETTINGS over adb).

## What it does

| Direction | How |
| --- | --- |
| Mac → phone | Text and images copied on the Mac are put on the phone clipboard. |
| Phone → Mac, automatic | Text and images copied on the phone appear on the Mac clipboard. Text shows a notification-style card in the top-right corner (links are clickable; clips marked sensitive by password managers stay hidden). |
| Phone → Mac, manual | "Send to Mac" Quick Settings tile, a button on the app's notification, and Share › Send to Mac (files go to `~/Downloads` with a corner thumbnail). |
| Live screenshot | `ferry shot` captures the phone screen in about a second, even while it is locked. |
| Phone screenshots | Each new one is sent to `~/Pictures/PhoneScreenshots` as it is taken and slides in as a bottom-right thumbnail, like macOS screenshots. `ferry last [N]` returns the newest. |
| Apps | `ferry install app.apk` installs any APK on the phone. `ferry apps add OWNER/REPO` keeps an app up to date from its GitHub releases, also while the Mac is off. |
| Ferry's own updates | `ferry app update` builds the app and sends it to the phone, which installs it itself. |

If the other side is away, screenshots and files wait on the phone and continue where they stopped;
of the clipboard only the latest copy is kept.

## Parts

```
ferry            CLI: shot, last, status, setup, app update, relay deploy, logs …
relay/           the relay Worker (Cloudflare); relay/test/test.sh tests it with both ends
hub/             Mac hub (Python): ferryd, launchd agent com.anurag.ferry, and relay.py
peek/peek.swift  corner thumbnails and text cards, launchd agent com.anurag.ferry-peek
android/         the Ferry app (com.anurag.ferry), plain Java, built without Gradle
```

- **Relay.** A Cloudflare Worker with one Durable Object that joins the Mac's and the phone's
  WebSockets (`relay/src/index.js`). It lets in whoever has a secret derived from
  `~/.config/ferry/token`; the encryption keys are derived from the same token but never leave the
  two ends. It fits in the Workers free plan.
- **Session.** `hub/relay.py` and `RelaySession.java` are twins: AES-256-GCM with fresh keys per
  connection and counter nonces, so replayed, reordered or changed messages end the connection.
  Files go in 256 KB parts with acknowledgements and resume after a disconnect.
- **Hub.** `ferryd` (launchd) runs from `~/.config/ferry/venv`, which `ferry setup` creates from
  `hub/requirements.txt`. It serves a control socket (`~/.config/ferry/ctl.sock`) for the CLI.
- **Features.** The app's home page is one switch each for Clipboard, Screenshots, Files (the entry in
  the share sheet), Live view (`ferry shot`) and Apps (`ferry install`, `ferry apps`). Screenshots taken while the switch is off are never sent.
- **App updates on the home page.** Below the switches, each app from `ferry apps` with its version,
  an Update button when a newer one is waiting, and Check now. Hidden while Apps is off.
- **Apps.** The phone looks at the GitHub releases itself about every 15 minutes (`Updates.java`),
  so whatever publishes a release (CircleCI, GitHub Actions, Claude in the cloud) reaches it
  without the Mac. The Mac only keeps the list (`~/.config/ferry/apps/apps.json`) and the GitHub token
  for private repos (`~/.config/ferry/github_token`: fine-grained, Contents read-only; replace it with
  `ferry apps token`), and sends both over the encrypted link. `ferry install` sends an APK from the
  Mac (`hub/apps.py`). `Installer.java` hands APKs to Android's PackageInstaller; one signed
  with another key or older than the installed app is refused.
- **App.** A foreground service keeps the connection up. Android 10+ blocks background clipboard
  reads, so the app watches logcat for the system's "Denying clipboard access" line, then a 1×1
  activity takes focus for a moment and reads the clipboard. Live screenshots use an
  accessibility service (`takeScreenshot`); secure screens come out black. The service is off
  except during a capture: the app turns it on through `WRITE_SECURE_SETTINGS`, takes the shot,
  and calls `disableSelf()`, because banking apps refuse to open while an unknown accessibility
  service is enabled.
- **Peek.** A nonactivating AppKit panel: drag the thumbnail into any app, swipe or press x to
  dismiss, right-click for Copy / Show in Finder.

## Install

Requirements: Apple silicon Mac, Xcode Command Line Tools (`swiftc`), Python 3, Node, a free
Cloudflare account, and for building the app:

```sh
brew install --cask android-commandlinetools android-platform-tools
brew install openjdk@21
sdkmanager 'platforms;android-36.1' 'build-tools;36.1.0'
```

Then:

```sh
ln -s "$PWD/ferry" ~/.local/bin/ferry
(cd relay && npm ci && npx wrangler login)   # once
ferry relay deploy          # the relay, and its address in ~/.config/ferry/relay_url
ferry setup                 # Mac services (hub + previews)
ferry adb pair HOST:PORT CODE   # once: Developer options > Wireless debugging > Pair with code
ferry app install           # build, install, grant permissions, point the app at this Mac
```

Open Ferry on the phone and tap **Allow** when Android asks about device logs. Android 13+ asks
again after every reboot or app update; the app's notification says so when it is needed.

## Use

```sh
ferry shot          # live screenshot; prints the PNG path and copies the image
ferry last 3        # the 3 newest phone screenshots
ferry install x.apk # install or update any app on the phone
ferry apps          # apps kept up to date from GitHub: add OWNER/REPO, remove APP, update (check now), token
ferry status        # services, relay, phone, screenshots
ferry logs app      # follow the app's logcat (needs adb)
```

After editing the hub or peek, run `ferry setup`; the app, `ferry app update` (or `ferry app install`
over adb if it needs a new permission); the relay, `ferry relay deploy`. `./test.sh` runs all
tests (see Tests).

## Gotchas

- **App updates:** silent if the last one was more than about 30 s ago; otherwise, or when Play
  Protect wants a look, the phone asks. A declined update is not offered again until the next
  `ferry app update`. An update restarts the app, so log access has to be approved again (open Ferry).
- **Other apps' updates:** the first one through Ferry needs a tap on the phone, because Android only
  lets the app that installed something update it silently. A declined version is not offered again;
  `ferry apps update` offers it once more. An app uninstalled on the phone stays uninstalled until
  then too. Don't let Obtainium manage the same app.
- **Wireless debugging** turns itself off whenever Wi-Fi drops; `ferry adb connect` asks the app to
  turn it back on.
- **Frame headers:** `size` is reserved for the length of the attached data; a file offer uses `length`.
- **App build** (no Gradle): aapt2, javac (`--release 17` against the android-36.1 jar), d8,
  zipalign, apksigner. Never delete `~/.config/ferry/release.keystore`; a new key forces an
  uninstall on the phone.
- **Log-access consent:** Android 13+ offers it only while the app is in the foreground. A logcat
  started in the background silently sees only its own lines. MainActivity restarts the reader
  until it sees a line from another pid; a reader the UI started gets 20 s before it may be
  restarted. A background-start denial is cached for about a minute.
- **Self-trigger loop:** the app's own denied clipboard reads log the same "Denying clipboard
  access" line, so it reads only with focus and ignores hints within 1.5 s of its own reads.
- **No accessibility trigger:** accessibility events don't reveal copies on a Pixel.
- **adb over Tailscale:** `ferry adb connect` is the one command that still uses it (the phone's
  address is in `~/.config/ferry/phone_host`). Only `ferry app install` needs adb.

Tested on a Pixel 7 Pro with Android 17 and macOS 26.

## Tests

```sh
ferry/test.sh
```

One command runs everything and exits non-zero on any failure; it prints passed, failed and skipped
per group and in total. Nothing needs the phone, the Android SDK, a running hub or the deployed relay:

- `tests/test_cli_*.sh`: the `ferry` script in a sandbox with fake adb, launchctl, osascript, swiftc
  and the SDK tools first on PATH, a temporary HOME, and a fake control-socket hub.
- `tests/test_hub_*.py`: `hub/ferryd` imported under `unittest` (stdlib only) with a temporary
  config directory and a pretend relay; never `~/.config/ferry`.
- `tests/run_java.sh`: `Frame` and `LogLine` compiled with a stand-in `org.json` on a plain JDK.
  Skipped with a message when `javac` or `java` is missing.
- `hub/test/test_apps.py`: the Mac's side of `ferry install` and `ferry apps`. Uses the venv from
  `ferry setup`; skipped without it.
- `relay/test/test.sh`: the relay Worker under `wrangler dev` with both ends, Python and Java. Also
  needs `npm ci` in `relay/`; skipped without it.

Not covered: `peek/peek.swift` (AppKit views, no separable logic), the Android classes that need
the Android SDK (`Prefs`, services, activities), the real hub under launchd, adb and the phone.
