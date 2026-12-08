# control

A process manager for managing services via systemd.

## Installation

On a server, install **system-wide** so that root, systemd and every login user
resolve the same binary:

```bash
sudo env UV_TOOL_DIR=/usr/local/share/uv/tools UV_TOOL_BIN_DIR=/usr/local/bin \
  uv tool install --python /usr/bin/python3 git+https://github.com/mo22/control
```

`--python` matters: without it `uv` under `sudo` picks an interpreter under
`/root/.local/share/uv/python/`, which works for root and fails for everyone
else with `bad interpreter: Permission denied`. Use `/usr/bin/python3` where it
satisfies `requires-python`; otherwise add
`UV_PYTHON_INSTALL_DIR=/usr/local/share/uv/python` and pin a version
(`--python 3.10`) so the managed interpreter lands somewhere world-readable.

For a single-user machine, the plain per-user install is fine:

```bash
uv tool install git+https://github.com/mo22/control
```

Pick one per host. Running both leaves two copies at different versions, and
which one you get depends on `PATH` order.

## Configuration

Create a `control.yaml` file with your service definitions. Add the schema reference for editor autocompletion and validation:

```yaml
# yaml-language-server: $schema=https://raw.githubusercontent.com/mo22/control/master/control.schema.json

name: myproject
version: https://github.com/mo22/control

env:
  PORT: 3000

services:
  web:
    run: node server.js
    type: daemon

  cleanup:
    shell: rm -rf /tmp/cache/*
    type: periodic
    interval: 1h
```

### Referencing Environment Values

control injects the installer's `PATH` into generated systemd units and
launchd plists when a service does not set `env.PATH`. Service-level
`env` values can also reference explicit environment sources:

- `{user.VAR}` reads from the environment of the `control install` process.
- `{sys.PATH}` reads control's built-in fallback path.

Quote values that start with `{...}` so YAML treats them as strings:

```yaml
services:
  worker:
    shell: my-daemon
    type: daemon
    env:
      PATH: "{user.PATH}:/opt/custom/bin"
      API_KEY: "{user.API_KEY}"
```

If a referenced `{user.VAR}` or `{sys.VAR}` value is missing, install
fails instead of writing a unit with a silently empty value.

## Subprocess cleanup

Services run by control are tracked as a systemd cgroup with
`KillMode=mixed`. When a service is stopped, restarted, crashes with
`Restart=on-failure`, or (for cron/periodic jobs) finishes naturally,
systemd kills every process in the cgroup — including orphaned descendants
whose parent already exited. You don't need to set `PR_SET_PDEATHSIG` or
manage your own process groups for the common "service with subprocess
helpers" pattern.

This guarantee only applies to services managed by control. A process
started outside systemd (e.g. via a user-session `run.sh`) is not in any
tracked cgroup, and orphaned children there will keep running until killed
manually.

**On macOS (launchd) there is no cgroup and this guarantee does not hold.**
On stop, launchd sends `SIGTERM` to the job's main process and, after the
`ExitTimeOut` grace period, `SIGKILL`s **the main process only**. The job's
process group receives at most a single `SIGTERM` and never a `SIGKILL`, and a
descendant that left the group (via `setsid`/`setpgid`, as `uv run` and many
wrappers do) is not signalled at all. A subprocess that ignores `SIGTERM` — or
whose parent is killed before it can reap it — therefore survives as an orphan
reparented to PID 1. On macOS a service is responsible for tearing down its own
subprocesses when it receives `SIGTERM`; control does not do it for you. (A
supervisor that kills the whole descendant tree on stop is under design — see
`tasks/macos-stop-semantics-and-supervisor.md`.)

### Stop grace period

Both backends wait a grace period between `SIGTERM` and `SIGKILL` on stop:
systemd's `TimeoutStopSec` and launchd's `ExitTimeOut`. control sets both to
**30 s** by default (launchd's own default is much shorter — 5 s was observed
for control's jobs — which is too little for a daemon that does real teardown).
Override it per service with `stop_timeout` (seconds):

```yaml
services:
  web:
    type: daemon
    run: ./server
    stop_timeout: 60
```

### Scheduling class (macOS)

`process_type` sets launchd's `ProcessType` (see `launchd.plist(5)`); systemd
ignores it. Child processes inherit the class unless they change it themselves.

| `process_type` | Use for |
|---|---|
| `standard` (default for `daemon`) | most services |
| `interactive` | services a person waits on directly; no resource limits, so a runaway one competes with apps |
| `background` (default for `periodic`/`cron`) | indexers, scans, batch work; CPU, I/O and timers are throttled |

Measured on an M4 Max (macOS 27): `background` ran on the efficiency cores only,
about 4x slower in continuous work. `standard` matched `interactive` until
terminal commands kept all 16 cores busy (even at `nice 10`); then its requests
took about 8x as long as with `interactive`, which was unaffected.

```yaml
services:
  web:
    type: daemon
    run: ./server
    process_type: interactive
```

Changing it needs a `control install`, which restarts the service.

## Log rotation (macOS)

On the systemd backend service output goes to journald, which enforces its own
retention. On macOS launchd captures stdout/stderr into plain files under
`~/Library/Logs/control` and never bounds them, so control ships an optional
rotation agent:

```bash
control install-log-rotation                            # every 15 min, over 50 MiB, keep 4
control install-log-rotation --max-bytes 200M --interval 1h --keep 2
control log-rotation --dry-run                          # what would be rotated right now
control uninstall-log-rotation
```

Archives are numbered before the extension, so a decompressed archive is still a
`.log` file:

```
control.myproject.web.stderr.log          ← live
control.myproject.web.stderr.1.log.gz     ← most recent generation
control.myproject.web.stderr.2.log.gz
control.myproject.web.stderr.3.log.gz
control.myproject.web.stderr.4.log.gz     ← oldest kept; dropped on the next rotation
```

stdout and stderr rotate independently, so a service has at most `2 * (keep + 1)`
files. Worst case on disk per stream is the trigger size plus one sweep interval
of growth, plus `keep` compressed archives.

One agent per user account covers every control-managed service on the machine,
so it is installed once per Mac rather than once per project. While it is
missing, `control install` prints a one-line reminder — silence that with
`CONTROL_NO_LOG_ROTATION_HINT=1`.

Rotation is **copy-truncate, never rename**. launchd opens the log once at
service start and holds the fd for the life of the process, with no
reopen-on-signal, so renaming the file leaves the daemon writing into the
archive while the fresh file stays empty. control snapshots the log with an APFS
clone, truncates it in place, then compresses the snapshot into generation 1,
rolling the older ones down. Only output written between the clone and the
truncate is lost — measured at 10 ms against a service writing continuously.
Rotating the *archives* by rename is fine: nothing holds those open.

These three commands are macOS-only and exit non-zero elsewhere.

## Schema

The JSON schema is available at:
```
https://raw.githubusercontent.com/mo22/control/master/control.schema.json
```

Works with VS Code (YAML extension), IntelliJ, and other editors supporting yaml-language-server.
