# Roll out control to the Ubuntu 26.04 hosts and drop the systemd symlinks

Opened: 2026-12-23
Status: open - 0.12 released and rolled out 2026-12-23; left: the two symlinks and kirk

## Context

`SystemD.systemd_version()` ran `systemd --version`; Ubuntu 26.04, Debian 13 and
Fedora have no `systemd` on PATH, so `control install` failed with
`FileNotFoundError: 'systemd'`. It now asks `systemctl --version`. The fix is on
`master` and released as 0.12.

## Host state before the rollout (SUPERSEDED by the next section)

| Host | OS | `/usr/local/bin/systemd` symlink | installed control |
|---|---|---|---|
| orange | 26.04 | yes (2026-09-12) | 0.10, works |
| clippy | 26.04 | yes (2026-12-21) | 0.10, works |
| alpha | 26.04 | no | 0.10, **broken**: `ModuleNotFoundError: No module named 'control'` |
| delta | 26.04 | no | 0.10, **broken**: same error |
| kirk | 26.04 | no | **none**, although 6 unit files in `/etc/systemd/system` carry control's header |
| lemon, spock-ubuntu | 24.04 | not needed (`/usr/bin/systemd` from the package) | 0.10, works |

alpha and delta: the tool venv points at `/usr/bin/python3`, which became 3.14
with the OS upgrade, while its packages sit in `lib/python3.12` (alpha) and
`lib/python3.10` (delta). Running services are not affected, no unit references
the `control` binary. Any distribution upgrade that moves `/usr/bin/python3`
breaks the install this way; the reinstall command in `AGENTS.md` repairs it.

## Done 2026-12-23

Released v0.12 and reinstalled on orange (first, alone), then clippy, alpha and
delta, pinned to the tag (`git+https://github.com/mo22/control@v0.12`). On each:
`control --help` starts, `control status` reads every config with a unit on the
host, `systemd_version()` returns 259 with `/usr/local/bin` left out of PATH, and
unit files, main PIDs and restart counters are unchanged. `AGENTS.md` corrected.

## Left

1. Symlink `/usr/local/bin/systemd` on orange and clippy: no longer needed by
   control, kept on Moritz's decision. Before removing it, repeat the search for
   other users with sudo (the first grep of `/etc`, `/usr/local/bin` and
   `/usr/local/sbin` ran as mmoeller and found none). Then update the notes that
   describe it: `heimnetz/network-agent.md` and `straiqr/clippy/AGENTS.md`; both
   also still name control commit `8f3602a` as the installed version.
2. kirk: decide whether control is still wanted there. If so, install it with the
   command from `AGENTS.md`.
