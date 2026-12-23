#!/usr/bin/env bash
#
# Security audit. Copied from ~/workspace/agent-setup/templates/audit/audit.sh
# (template v4, 2026-11-26). It is a copy on purpose, not a call into
# agent-setup, so the repo carries no dependency on this machine. To pick up
# template changes, diff this file against the template.
#
# Two blocking checks:
#
#   1. osv-scanner  every tracked lockfile   Google OSV DB   blocks on any finding
#   2. gitleaks     git history                              blocks on any finding
#
# The OSV database includes the GitHub Advisory DB (what `npm audit` reads) and
# the PyPA Advisory DB (what `uv-secure` / `pip-audit` read), so one scanner and
# ONE accept list cover npm, Python, Go, Rust, Ruby, PHP and Dart alike.
# npm audit used to run as a second gate here; it has no ignore list, so a
# single accepted advisory forced a skip of the whole audit (and it kept
# reporting an advisory GitHub had already withdrawn, which OSV dropped).
#
# Accepted findings: osv-scanner.toml next to this script, one entry each with
# a reason and an expiry, after which the finding blocks again:
#
#   [[IgnoredVulns]]
#   id = "GHSA-xxxx-xxxx-xxxx"
#   effectiveUntil = 2027-01-31
#   reason = "why it does not apply here; checked YYYY-MM-DD"
#
# Reviewed gitleaks false positives go into .gitleaksignore (fingerprint plus a
# comment saying why). osv-scanner has no severity threshold: every finding
# blocks until it is fixed or accepted with a reason. Exception, kept on purpose
# (Moritz, 2026-11-19): for Go, osv-scanner runs call analysis whenever `go` is
# on PATH and hides advisories in code the module never calls. Without `go` it
# reports them all, so a repo with a go.mod installs Go in CI (setup-go) to get
# the same answer there as on a workstation.
#
# Lockfiles are taken from `git ls-files`, so gitignored data (node_modules,
# vendored checkouts, sandbox volumes) is never scanned and a new lockfile is
# picked up without editing this script. PEP 723 script locks (`<script>.py.lock`,
# from `uv lock --script`) have no standard name, so they are passed with the
# uv.lock parser named explicitly (v2).
#
# Load (v4): on macOS both scanners run in the background class
# (`taskpolicy -b`: E-cores, throttled I/O) at nice 10; elsewhere at nice 10.
# nice 10 alone was not enough: it still outranks every launchd service with
# ProcessType=Background, and a full gitleaks scan (fleet-sbom, 296 commits,
# 510 MB of diffs: 96 s wall, 730 CPU-s, 1.3 GB RSS) stalled such a service's
# 2 ms sleep to p99 0.5-1.7 s; with -b it stayed at its idle value (2026-11-26).
# gitleaks is also incremental: after a clean scan the ref tips go into
# .git/audit-gitleaks.state, and the next run scans only commits not reachable
# from them (a finding leaves the state as it was). A change to the gitleaks version, .gitleaks.toml or .gitleaksignore
# (or AUDIT_FULL=1) forces a full scan; so does a missing or pruned tip. CI has
# no state and always scans everything.
#
# Every step runs even if an earlier one fails, so one run shows everything.
# Exit 0 = all blocking checks passed; 1 = findings; 2 = scanner missing/error.
# Install: brew install osv-scanner gitleaks

set -uo pipefail

ROOT="$(cd "$(dirname "$0")" && pwd)"
EXIT=0

red()    { printf '\033[31m%s\033[0m\n' "$*"; }
green()  { printf '\033[32m%s\033[0m\n' "$*"; }
yellow() { printf '\033[33m%s\033[0m\n' "$*"; }
hr()     { printf -- '----------------------------------------------------------------\n'; }
fail()   { [[ "$EXIT" -lt "$1" ]] && EXIT="$1"; return 0; }

# Low priority for both scanners (see "Load" above). Fail open.
LOW=()
command -v nice >/dev/null 2>&1 && LOW=(nice -n 10)
[[ "$(uname -s)" == Darwin && -x /usr/sbin/taskpolicy ]] && LOW+=(/usr/sbin/taskpolicy -b)

LOCKFILE_RE='(^|/)(package-lock\.json|npm-shrinkwrap\.json|pnpm-lock\.yaml|yarn\.lock|bun\.lock|uv\.lock|poetry\.lock|pdm\.lock|Pipfile\.lock|requirements[^/]*\.txt|Cargo\.lock|go\.mod|Gemfile\.lock|composer\.lock|pubspec\.lock|gradle\.lockfile|packages\.lock\.json|mix\.lock)$'

# --- 1/2 osv-scanner ---------------------------------------------------------
hr; echo "1/2  osv-scanner (tracked lockfiles, block on any finding)"; hr
LOCK_ARGS=()
while IFS= read -r -d '' f; do
  if [[ "$f" == *.py.lock ]]; then
    LOCK_ARGS+=(-L "uv.lock:$ROOT/$f")
  elif [[ "$f" =~ $LOCKFILE_RE ]]; then
    LOCK_ARGS+=(-L "$ROOT/$f")
  fi
done < <(git -C "$ROOT" ls-files -z)

if ! command -v osv-scanner >/dev/null 2>&1; then
  red "osv-scanner: missing (install: brew install osv-scanner)"; fail 2
elif [[ ${#LOCK_ARGS[@]} -eq 0 ]]; then
  # osv-scanner exits 128 when given nothing to scan; no lockfile is not a finding.
  yellow "osv-scanner: skipped (no tracked lockfile)"
else
  CONFIG_ARGS=()
  [[ -f "$ROOT/osv-scanner.toml" ]] && CONFIG_ARGS=(--config="$ROOT/osv-scanner.toml")
  ${LOW[@]+"${LOW[@]}"} osv-scanner scan source ${CONFIG_ARGS[@]+"${CONFIG_ARGS[@]}"} "${LOCK_ARGS[@]}"
  case $? in
    0) green "osv-scanner: clean" ;;
    1) red   "osv-scanner: findings"; fail 1 ;;
    *) red   "osv-scanner: scanner error"; fail 2 ;;
  esac
fi

# --- 2/2 gitleaks ------------------------------------------------------------
hr; echo "2/2  gitleaks (git history, block on any finding)"; hr
if ! command -v gitleaks >/dev/null 2>&1; then
  red "gitleaks: missing (install: brew install gitleaks)"; fail 2
else
  IGNORE_ARGS=()
  [[ -f "$ROOT/.gitleaksignore" ]] && IGNORE_ARGS=(--gitleaks-ignore-path "$ROOT/.gitleaksignore")
  # Incremental scan (see "Load" above). gitleaks itself reports "no leaks"
  # for an unknown base commit, so every stored tip is checked here first.
  STATE="$(git -C "$ROOT" rev-parse --path-format=absolute --git-path audit-gitleaks.state 2>/dev/null || true)"
  KEY="$( { gitleaks version; cat "$ROOT/.gitleaks.toml" "$ROOT/.gitleaksignore" 2>/dev/null; } | git hash-object --stdin)"
  TIPS="$(git -C "$ROOT" for-each-ref --format='%(objectname)' | sort -u)"
  LOG_ARGS=()
  if [[ -n "$STATE" && -f "$STATE" && "${AUDIT_FULL:-}" != 1 && "$(head -n1 "$STATE")" == "$KEY" ]]; then
    OLD=()
    while IFS= read -r t; do
      git -C "$ROOT" cat-file -e "$t^{commit}" 2>/dev/null || { OLD=(); break; }
      OLD+=("$t")
    done < <(tail -n +2 "$STATE")
    [[ ${#OLD[@]} -gt 0 ]] && LOG_ARGS=(--log-opts "--full-history --all --not ${OLD[*]}")
  fi
  if [[ ${#LOG_ARGS[@]} -gt 0 ]]; then
    echo "incremental: commits since the last clean scan (AUDIT_FULL=1 for all)"
  else
    echo "full history scan"
  fi
  # --redact keeps any value out of the output (and out of agent transcripts).
  ${LOW[@]+"${LOW[@]}"} gitleaks git --no-banner --redact ${IGNORE_ARGS[@]+"${IGNORE_ARGS[@]}"} ${LOG_ARGS[@]+"${LOG_ARGS[@]}"} "$ROOT"
  case $? in
    0) green "gitleaks: no unreviewed secrets"
       if [[ -n "$STATE" && -n "$TIPS" ]]; then
         printf '%s\n%s\n' "$KEY" "$TIPS" >"$STATE.tmp" && mv -f "$STATE.tmp" "$STATE"
       fi ;;
    1) red   "gitleaks: secrets detected"; fail 1 ;;  # state kept: same range next run
    *) red   "gitleaks: scanner error"; fail 2 ;;
  esac
fi

hr
if [[ "$EXIT" -eq 0 ]]; then
  green "all blocking checks passed"
else
  red "audit failed (exit $EXIT)"
fi
exit "$EXIT"
