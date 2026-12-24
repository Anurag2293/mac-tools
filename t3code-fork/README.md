# t3code-fork

My T3 Code UI patches on the Mac: TickTick in the sidebar, a dialog and the thread details, and pull
requests grouped by repository in the thread details. The desktop app stays the stock nightly and
updates itself; it loads a patched build of the web UI through **View → Use Custom Frontend…**.

The patches are edited on RRJP104 only, on the branch `fork/desktop` of its `t3code` clone, and
the linux-tools repo's `t3code-fork/README.md` explains them. That machine also opens a fix thread
when a new nightly breaks them. This tool only follows that branch.

## What runs

| What | Where |
| --- | --- |
| `com.anurag.t3-fork` | every 10 minutes: `t3-fork run` |
| `com.anurag.t3-ticktick` | `ticktick/ticktick.py` on `127.0.0.1:47143`, the UI's way to TickTick's API |
| Clone and build tree | `~/.t3/fork/t3code` (reset on every build; never work in it) |
| Published UI | `~/.t3/fork/frontend` |
| Logs | `~/.t3/fork/logs/`, `~/Library/Logs/t3-fork.log`, `~/Library/Logs/t3-ticktick.log` |

`t3-fork run` fetches `fork/desktop` from RRJP104 over SSH. When the installed version or the branch
has changed, it rebases the patches onto the installed version's tag, builds the web UI, checks that
the version and the patches are in the bundle, and publishes it. The app reloads its window when
`index.html` changes; agent threads keep running. With RRJP104 unreachable it uses the patches it
fetched last.

If the patches don't apply or the build fails, nothing is published and the app keeps the last UI.
It tries that nightly again when the branch moves (RRJP104's fix thread usually does that) or after
3 hours. `t3-fork status` shows the last result.

## Install

Needs SSH access to `rrjp104` and Node 26 under nvm (`nvm install 26`).

```sh
t3code-fork/t3-fork setup          # command symlink and the two launchd agents
t3code-fork/t3-fork run            # or wait for the agent's first build
```

TickTick needs an API token (TickTick's web app: Settings → Account → API Token) in
`~/.config/t3-ticktick/token`, mode 0600. The service reads it on every call, so a new token needs
no restart.

Then in T3 Code: **View → Use Custom Frontend…**, enter the full path of `~/.t3/fork/frontend`, then
**Trust and Use**. **View → Restore Bundled Frontend** goes back to the stock UI.

## Good to know

- `ticktick/ticktick.py` and `verify.py` are copies of the ones in linux-tools. When a patch needs
  a newer service, copy both again, run `ticktick/verify.py` (it tests against a fake TickTick), then
  `launchctl kickstart -k gui/$(id -u)/com.anurag.t3-ticktick`.
- Azure DevOps story points are not set up here: they need `az`, which is only on RRJP104. The UI hides
  them.
- `~/.t3/fork/frontend` must be a real directory, not a symlink, or the app stops trusting it.
