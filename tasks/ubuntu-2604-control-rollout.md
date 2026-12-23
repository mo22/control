# Roll out control to the Ubuntu 26.04 hosts and drop the systemd symlinks

Opened: 2026-12-23
Status: open - needs Moritz's go for the version bump and the host changes

## Context

`SystemD.systemd_version()` ran `systemd --version`; Ubuntu 26.04, Debian 13 and
Fedora have no `systemd` on PATH, so `control install` failed with
`FileNotFoundError: 'systemd'`. It now asks `systemctl --version`. The fix is on
`master`, unreleased; the installed copies are still 0.10.

## Host state (read-only check over ssh, 2026-12-23)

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

## Steps

1. Release (version bump and tag, see `AGENTS.md`).
2. Reinstall on alpha, delta, orange, clippy (and kirk, if control is still
   wanted there) with the system-wide command from `AGENTS.md`. This does not
   touch running units.
3. On orange and clippy, check that the new version works without the symlink:
   run the installed `SystemD().systemd_version()` with a PATH that leaves out
   `/usr/local/bin`. Then remove `/usr/local/bin/systemd`. A grep of `/etc`,
   `/usr/local/bin` and `/usr/local/sbin` (as mmoeller, so root-only files were
   not covered) found no other user of that path; repeat it with sudo first.
4. Correct the "all six servers ... running 0.10" paragraph in `AGENTS.md`, and
   add the distribution-upgrade trap there.
