# Relative `cwd:` resolves against the invoking shell, not the config file

Status: open (found 2026-09-24, session fd7a2d8b; confirmed in code 2026-12-22).

`ServiceConfig` resolves an explicit `cwd:` with `os.path.realpath(self.cwd)`
(`control/models.py:57`), i.e. against the CWD of the shell that runs `control install`.
Only an omitted `cwd:` falls back to the config file's directory. So
`control --config ~/workspace/webshell/control.yaml install web` with `cwd: backend` and
`run: ./webshell-tcc` resolves the executable in the wrong place unless it is run from the
repo root.

Worse: `LaunchD.install()` unloads the old job before `_generate_plist` validates, so a
resolution failure leaves the service down. Recovery: `launchctl load` of the intact old plist.

Proposed fix:
1. Resolve a relative `cwd:` against the config file's directory (same base as the default).
2. Generate and validate the plist before unloading the old job.
Both need a test; (1) changes behaviour for anyone relying on shell-relative paths (check
the live `control.yaml` files for relative `cwd:` first).
