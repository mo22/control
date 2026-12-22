# launchd ProcessType per service (Background starves interactive services)

Status: rollout done 2026-12-09 (see "Rollout"); still open: the repeated 15 min CPU sample and one run on battery. Read "Investigation 2026-12-08" first; it corrects the sections above it.
Created 2026-11-26 by an agent-setup session (lowprio / gitleaks lag investigation).

## Problem

`control/api.py` `_generate_plist` hardcodes `"ProcessType": "Background"` for every
launchd service. All 17 `control.*` agents on the Mac therefore run at scheduler
priority 4 (`ps -o pri`), with darwinbg CPU/I/O throttling and heavy timer coalescing,
including the interactive ones: webshell, orbit, columbo (the HTTP proxy), winmgr,
scheduler, claude-remote-mcp gateways and tunnels, hav-assistant.

Agent tool calls run at `nice 10` (agent-setup `bin/lowprio`), which still outranks
priority 4. Measured 2026-11-26 on the M4 Max (probe = launchd agent sleeping 2 ms in a
loop, overshoot over 20 s windows, full `gitleaks git` scan of fleet-sbom in parallel):

| probe ProcessType | load | p99 | max |
|---|---|---|---|
| Background | idle | ~128 ms | ~143 ms |
| Background | gitleaks at nice 10 | 0.5-1.7 s | 1.85 s |
| Background | gitleaks + `taskpolicy -b` | 64-131 ms | 143 ms |
| Interactive | idle | ~1 ms | ~1 ms |
| Interactive | gitleaks at nice 10 | ~1 ms | 3 ms |

So a Background service is ~100x slower to wake even when idle, and stalls for seconds
when any agent saturates the CPU. That is the most likely source of "the Mac is slow"
while an agent builds or scans: what Moritz uses through WebShell / Orbit / columbo
stalls, while native apps stay fast.

## Proposal

1. New per-service key `process_type` in `control.yaml` (schema + `Service`):
   `background | standard | interactive | adaptive`, mapped to launchd `ProcessType`
   (`Background`/`Standard`/`Interactive`/`Adaptive`). systemd ignores it, or maps it
   to `Nice=`/`CPUWeight=` later.
2. Default: see Decision.
3. Set `interactive` (or `standard`) for webshell, orbit, columbo, winmgr, the
   claude-remote-mcp gateways/tunnels and the agent-setup scheduler; reinstall them.
   That is a restart of live services, so it needs Moritz's OK.
4. Re-measure with the probe above (scripts in the agent-setup session scratchpad;
   simple to rebuild: a launchd plist with the ProcessType under test running a
   Python loop of `time.sleep(0.002)` overshoots).

## Decision (Moritz) - SUPERSEDED by the recommendation at the end

- A (recommended): default stays `Background` (safe for cron-like jobs), interactive
  services opt in with `process_type: standard`.
- B: default `Standard`, batch jobs opt into `background`.

## Re-measured 2026-12-08 (agent-mcp session 1ae87e45; M4 Max, CPU ~89 % idle)

Moritz: "nur e kerne ist scheisse". Temporary launchd jobs, pure CPU loop (normal shell: 0.18 s) and
overshoot of a 2 ms sleep over 5 s; started child processes inherit the class, also with setsid:

| ProcessType | CPU | wake p50 | wake p99 | child |
|---|---|---|---|---|
| Background | 1.1 s | 113 ms | 128 ms | 1.0 s |
| Adaptive | 1.2-1.4 s | 125 ms | 134 ms | 1.3 s |
| Standard | 0.19 s | 8 ms | 16 ms | 0.19 s |
| Standard + Nice 5 | 0.19 s | 12 ms | 16 ms | 0.19 s |
| Interactive | 0.18 s | 1 ms | 1 ms | 0.19 s |

So `adaptive` is no option (a plain daemon gets Background treatment). Proposal C, replaces A/B:
default by type: `daemon` -> Standard, `cron`/`periodic` -> Background, `process_type` overrides.
`interactive` for webshell, orbit, columbo, winmgr, agent-mcp backend/gateway and both tunnels;
`background` for fileindex watch. Reinstalling restarts the services: needs Moritz's OK.

## Investigation 2026-12-08 (evening, control session)

AC power, High Power mode. Temporary launchd jobs, all removed. Load = CPU burners at nice 10.

**Why Background:** no reason recorded. It came with the first launchd backend (c450a63, 2026-01-02, message "..").

**CPU, 15 min, `proc_pid_rusage`:** all control services together 59 % of ONE E-core, 0.0 % P-core time, 61 mW
attributed CPU energy. Scheduler 30 % (main process 23, google-chat watcher 6), orbit 17, webshell 6, sbom-watch 3,
fileindex 1.3, the rest below 1 each. Sampled every 2 s, so short-lived children are partly missing. The scheduler main
process averages only about 4.5 % over its 32 h lifetime; why it was at 23 % is open. Orbit's native `claude` children run at pri 4 too.

**Load** (socket request with fixed CPU work, p50 of 3 runs, one class at a time, random order):

| burners | Background | Standard | Interactive |
|---|---|---|---|
| 0 | 60 ms | 37 ms | 38 ms |
| 12 | 36-42 ms | 29 ms | 31 ms |
| 16 | 259-1194 ms | 172-202 ms | 23 ms |

Python start with imports: 0.29 / 0.05 / 0.05 s idle; with 16 burners not done in 15 s / 0.7-1.2 s / 0.07-0.09 s.

**Runaway daemon against 16 default-QoS workers** (1.76 s alone): Standard 1 or 4 threads 1.76-1.78 s;
Interactive 1 thread 1.89 s, 4 threads 2.31 s. A thread with user-interactive QoS was not disturbed by either.
Real apps (frames, audio) were not measured.

**Corrections to the earlier sections**
- The ~120 ms wake delay applies to timers. Idle socket wake-ups take 0.16 ms in every class; they only stall under load (Background p99 120-380 ms).
- Standard is pri 20, below terminal work at nice 10 (pri 31). It equals Interactive until all 16 cores are busy, then it stalls too. `Nice` in the plist changed nothing.
- `taskpolicy -B -p` did not lift a running Background job (pri stayed 4, child stayed on E-cores): the change needs a reinstall.
- `taskpolicy -b` inside an Interactive job works for single heavy children.

**Battery:** not measured on battery. Same work costs about 1.7x the energy in short bursts and 19x in continuous P-core
work at 4.4 GHz (synthetic loop). Applied to 61 mW: roughly 0.1 W to 1.2 W, an estimate and not a bound.

**Codex review (effort high):** rejected "all daemons Interactive" (my interim proposal D). Checked: correct, see the runaway
test. Also correct that Standard only stalls at full saturation, and that the energy figure is no bound.

**Recommendation = C, confirmed:** daemon -> Standard, cron/periodic -> Background; `interactive` for webshell, orbit, columbo,
winmgr, agent-mcp backend/gateway, both tunnels; `background` for fileindex.watch; the rest, including the scheduler, on the default.

Draft: local branch `launchd-process-type` (worktree `~/workspace/worktrees/control/launchd-process-type`), unit tests pass;
a temporary control service switched 4 -> 20 -> 31 on reinstall, child included.

Rollout (needs Moritz's OK): merge + release; set `process_type` in the service repos (old control versions ignore the key;
fileindex before its reinstall); `control install` per service from an interactive shell (restarts it); check `ps -o pri`
(31/20/4); repeat the 15 min CPU sample, once on battery.

## Rollout (DONE 2026-12-09, Moritz approved "rollout default")

Scope: the new default only, no `interactive` opt-ins. Released v0.11 (merged branch
`launchd-process-type`), Mac CLI reinstalled. `fileindex-mcp` got `process_type: background`
(commit 382d0ce there). The 13 other daemons were stopped, reinstalled with their old plist PATH
from their config dir, and started. Verified: the plist diff is only `ProcessType` Background ->
Standard, all 13 at pri 20, old pids gone, last exit 0. fileindex.watch stays at 4 and was not
reinstalled. Cron/periodic jobs (certbot.renew, fleet-sbom, log-rotation) stay Background
with no reinstall needed.

Left over: the whatsapp-bridge (pid started at boot, detached from file-butler's
whatsapp-watcher) still runs at pri 4 until its next restart. Not done: the second 15 min CPU
sample and the battery run.
