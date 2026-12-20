# Installation Reference

## Scripts Overview

All scripts live in `scripts/` and `wow-server-sp-admin/scripts/`.
**Never run as root** — scripts call `sudo` internally.

```bash
chmod +x scripts/*.sh

# Fresh install (auto-resumes from last checkpoint if interrupted):
./scripts/install-azerothcore.sh

# Resume from a specific phase:
./scripts/install-azerothcore.sh --resume-from=2.5
./scripts/install-azerothcore.sh --force-from=2.5   # same as above

# Full wipe and restart (requires typing WIPE at the confirmation prompt):
./scripts/install-azerothcore.sh --force-fresh

# Adopt an existing install (verifies state before marking phases complete):
./scripts/install-azerothcore.sh --adopt

# Explicitly permit capacity warnings in noninteractive automation:
./scripts/install-azerothcore.sh --allow-capacity-warnings

# List available phases:
./scripts/install-azerothcore.sh --help

# Post-install verification (exits 0=pass, 1=fail):
./scripts/verify-azerothcore.sh

# Uninstall:
./scripts/uninstall-azerothcore.sh --dry-run   # preview
./scripts/uninstall-azerothcore.sh             # full teardown (with confirmation)
./scripts/uninstall-azerothcore.sh --yes       # skip confirmation

# Admin app:
./wow-server-sp-admin/scripts/install-azerothcore-admin.sh
./wow-server-sp-admin/scripts/redeploy-azerothcore-admin.sh    # rebuild+restart (preserves admin.yml, .env, snapshots)
./wow-server-sp-admin/scripts/verify-azerothcore-admin.sh
./wow-server-sp-admin/scripts/uninstall-azerothcore-admin.sh [--dry-run] [--yes]
```

## Install Phases

State is saved in `~/.azerothcore-install-state`. Each phase can be resumed individually.

| Phase | Description |
|-------|-------------|
| `0.0` | Pre-flight checks |
| `0.1` | OS version check (Ubuntu 22.04 recommended; 24.04 requires user confirmation) |
| `0.2` | System packages (apt) |
| `0.3` | Docker Engine install + verify (needs Docker Compose **2.24 or newer**, for the optional AI chat `env_file`; an older one stops the install with the upgrade command) |
| `0.4` | Tailscale install + authentication (**Manual pause 1**: Tailscale auth inline here) |
| `0.5` | Directory structure |
| `1` | Clone five repos — AzerothCore (mod-playerbots fork) + mod-playerbots + mod-ah-bot-plus + mod-individual-progression + mod-ollama-chat — **pin each checkout** to `scripts/upstream-versions.env`, then apply `scripts/patches/` (`apply-local-patches.sh`) |
| `2.1` | Create `.env` |
| `2.2` | Create data directories |
| `2.3` | Clean Playerbots custom SQL duplicates |
| `2.4` | MySQL tuning config |
| `2.5` | Create `docker-compose.override.yml` (all AC_* env vars, incl. the AI chat block with `AC_OLLAMA_CHAT_ENABLE: "0"` and the optional `env_file` for the key) and the empty `secrets/` dir (mode 700) |
| `2.6` | Compose validation |
| `3` | Docker compose build (compiles AzerothCore from source — takes a long time) |
| `3.1` | Install module conf templates (`mod_ahbot`, `individualProgression`, `mod_ollama_chat`; `playerbots` too) |
| `4` | First run + DB init + client data download |
| `pause-2` | **Manual pause 2**: Account creation (GM + AHBOT) via `docker attach ac-worldserver` |
| `5` | Networking — Tailscale realmlist (+ `localAddress`/`localSubnetMask` for the optional LAN IP) |
| `5.1` | UFW firewall (conditional) |
| `pause-3` | **Manual pause 3**: AH bot character creation in WoW client |
| `6.1.4` | Write GUID(s) into `configs/modules/mod_ahbot.conf` |
| `6.1.5` | Worldserver restart + AH verify |
| `7` | Backup script + cron |
| `8` | Systemd auto-start (conditional): the database + login server at boot. The world server never starts at boot (`restart: "no"`): start it with the admin app's Start button or `docker compose up -d ac-worldserver` |

> There is **no** `pause-1` phase. The first manual pause (Tailscale auth) runs inline inside phase `0.4`.

## Manual Pauses

### Pause 1 — Tailscale Auth (inside phase 0.4)
The script prints your Tailscale auth URL and waits. Open it in a browser, authenticate, and press Enter when done.

### Pause 2 — Account Creation (phase `pause-2`)
Attach to the worldserver console:
```bash
docker attach ac-worldserver
# Inside the console (no leading dot needed here):
account create <gmname> <password>
account set gmlevel <gmname> 3 -1

account create ahbot <password>
# Detach with Ctrl-P, Ctrl-Q (never Ctrl-C — kills the server)
```
Then re-run the installer to continue past this pause.

### Pause 3 — AH Bot Characters (phase `pause-3`)
1. Log into the WoW client using the `ahbot` account.
2. Create characters on both factions (or whichever the installer prompts for).
3. Log out of the WoW client.
4. Re-run the installer. It will discover the GUIDs automatically and write them to `mod_ahbot.conf`.

## Key Files Created by the Installer

| File | Description |
|------|-------------|
| `/opt/stacks/azerothcore/.env` | DB passwords, Docker image tags (mode 600) |
| `/opt/stacks/azerothcore/docker-compose.override.yml` | All AC_* env vars (source of truth for tuning) |
| `/opt/stacks/azerothcore/docker-compose.admin.yml` | Empty placeholder, populated by admin UI |
| `/opt/stacks/azerothcore/configs/modules/mod_ahbot.conf` | Only file edited post-install (GUIDs) |
| `/opt/stacks/azerothcore/configs/mysql/custom.cnf` | MySQL tuning (`innodb_buffer_pool_size` etc.) |
| `/opt/stacks/azerothcore/secrets/` | Created empty (mode 700). The owner later writes `ollama-chat.env` (the AI chat key, mode 600) here; never in backups |
| `~/.azerothcore-install-config` | Persisted prompt answers (shredded on success) |
| `~/.azerothcore-install-state` | Current phase checkpoint |

## After the Install: AI Bot Chat (optional)

The install ends by printing the owner steps; AI chat stays **off** until they are done (full guide: `ref-ai-chat.md`):
1. Create a key in the Anthropic Console and set a monthly spend limit there ($10).
2. Write it, as your normal user (not `sudo`), to `/opt/stacks/azerothcore/secrets/ollama-chat.env` as one line `AC_OLLAMA_CHAT_API_KEY=<key>` (one line, no quotes, no spaces: anything else makes every `docker compose` command of the stack fail): `(umask 077 && nano /opt/stacks/azerothcore/secrets/ollama-chat.env)`, then `chmod 600` it. Keep your own copy; it is never in a backup archive.
3. Admin app → Settings → `OllamaChat.Enable = 1` → Apply (recreates the world server, which then reads the key file).

## Configuration Captured at Install Time

The installer asks these questions up front and persists answers:
- Server XP rate (x1, x3, x5, or x7)
- Playerbot count (default: 1500)
- PvP enabled/disabled
- Map update threads
- GM account name and password
- AH bot account name and password
- Whether to install systemd auto-start
- Whether to configure UFW firewall

## Capacity Preflight

Phase `0.0` measures free space on `/opt` and physical RAM. It fails below 25 GiB free on `/opt`, warns from 25 GiB through less than 50 GiB, and has no disk warning at 50 GiB or more. It also warns when the selected InnoDB buffer pool is greater than 50% of physical RAM.

Interactive installs must acknowledge each warning. Noninteractive installs fail for either warning unless `--allow-capacity-warnings` is supplied explicitly. This flag is intentionally limited to capacity warnings; use it only after reviewing the target host's storage and RAM.

## Adopting an Existing Install

`--adopt` verifies existing stack state before marking phases complete. It does NOT blindly mark state as done. If verification fails it aborts. This is intentional — do not add a `--force-adopt` bypass. Its Phase 1 check requires all four module checkouts, mod-ollama-chat included. Adopt skips Phases 2.5/2.6, so an adopted install keeps its old override: add the Docker log-cap blocks (and `restart: "no"` on ac-worldserver) by hand, or Check 27 FAILs.

## Troubleshooting Installation

**Build fails (Phase 3):** Docker build can take 30-60+ minutes. Check `/tmp/azerothcore-install-<ts>.log` for the actual error. Clang warnings during compilation are normal (benign upstream warnings from mod-playerbots).

**Phase checkpoint out of sync:** Delete `~/.azerothcore-install-state` and use `--resume-from=<last_good_phase>` to reset the checkpoint to a known-good phase. On a server that is already running, never pick phase `1` or earlier (see "Pinned Upstream Revisions and Upgrades" below).

**Config needs re-entering:** The config file `~/.azerothcore-install-config` can be edited manually if a value needs changing before resuming.

**Log file location:** Starts at `/tmp/azerothcore-install-<ts>.log`, relocated to `/opt/stacks/azerothcore/logs/` once that directory exists.

## Pinned Upstream Revisions and Upgrades

**Pins.** `scripts/upstream-versions.env` is the only place upstream revisions are recorded: URL, branch and a full 40-character commit SHA for the core (`mod-playerbots/azerothcore-wotlk`, branch `Playerbot`) and for mod-playerbots, mod-ah-bot-plus, mod-individual-progression and mod-ollama-chat (`DustinHendrickson/mod-ollama-chat`, branch `main`), plus the client data version (`CLIENT_DATA_VERSION`, currently `v20.0`; ~1.2 GB download in Phase 4). Phase 1 checks every repo out at its pin, the verifier (Checks 24 and 26) compares the live checkouts and client data to it, and `upgrade-azerothcore.sh` is the only thing that changes it.

**Local patches.** `scripts/patches/<module>/*.patch` are applied to `modules/<module>` by `scripts/apply-local-patches.sh SOURCE_ROOT [--check|--reverse]` (idempotent). Current patches: `mod-playerbots/0001-mark-only-logging-out-character-offline.patch` — without it, any logout marks *every* character on the account offline, so dismissing one alt-bot flags the human player offline for up to 15 minutes, which breaks the admin's presence tracker, Players page and online counts; and `mod-individual-progression/0001-remove-skettis-orphan-rows-after-core-updates.patch` — adds a `zz_` world SQL file that deletes the Skettis `creature_addon`/`smart_scripts`/`game_event_creature` rows that 2026-11/12 core updates re-insert for creatures the module removed (otherwise 123 `does not exist` lines in `Errors.log` every start, and Check 16 FAILs). If a new upstream revision breaks the patch the script says "refresh the patch for this upstream revision"; fix the patch, do not skip it.

**Fifth repo on an older live stack.** A live server installed before mod-ollama-chat has only four checkouts until the upgrade cutover adds `modules/mod-ollama-chat` (cloned from the staging checkout, no network). In that window Check 24 FAILs `mod-ollama-chat: not installed (run the upgrade cutover)` by design (so the admin redeploy is blocked), backups simply omit the module's revision, and restores treat "absent on both sides" as a match. To turn chat on in the same cutover, pass `--pin AC_OLLAMA_CHAT_ENABLE=1` (preflight then requires the key file: mode 600, owned by you, `secrets/` 700).

**Never re-run the installer from Phase 1 or earlier (`--resume-from`/`--force-from` ≤ 1) on a live server that is not already at the pins.** It moves the checkouts under the running containers, and the worldserver applies mod-playerbots' DB updates from the host-mounted `./modules` checkout — new SQL against the old binary can abort the boot. Resuming from Phase 2 or later is fine.

**Upgrades.** Only `scripts/upgrade-azerothcore.sh` changes upstream versions on a live stack: `preflight` (read-only checks) → `stage` (build a staging checkout, candidate images and client data while the server keeps running) → `rehearse` (boot the candidate against a restored backup on an isolated network) → `cutover` (the one disruptive step: cold `preupgrade` backup, switch, boot, verify) → `finalize` (delete rollback artifacts) or `rollback` (return to the exact pre-cutover state). Usage: `cutover --previous-repo-rev REV [--pin AC_K=V]... [--yes] [--state DIR] [--skip-rehearsal] [--allow-online-players]`; rehearse with the same `--pin` set (the cutover accepts only a rehearsal of the staged build with identical pins). The cutover compares account and character counts with its cold backup: a drop stops the realm, a rise only prints a `WARNING` (and records `COUNTS_WARNING`) — check it before opening the realm. A failed cutover stops the realm and prints how to resume (`cutover --state DIR`) or roll back; a resume refuses changed pins/patches, a realm restarted since the stop (e.g. a reboot) and the 02:30–03:45 UTC window. After go-live, `rollback` first saves the upgraded databases (`prerollback` backup, never pruned) and configs to `~/azerothcore-upgrade/cutover-<ts>/pre-rollback/`; if that backup fails it stops with nothing overwritten (`--no-safety-backup` skips it knowingly). If only the previous verifier fails after the stack is restored, re-run `rollback --state DIR` to verify again (nothing is restored twice) or close it with `--accept-verify-failure`. `stage` refuses while a cutover or its rollback is unfinished, and never overwrites a complete client-data rollback copy that differs from the live data (inspect both, then remove the rollback volume by hand to re-copy). Work files live in `~/azerothcore-upgrade/`. `redeploy-azerothcore.sh` is **not** an upgrade tool (it rebuilds only the worldserver). `cutover` and `rollback` stop and restart the server — run them only when the operator asks.

**Env-var rename.** `scripts/migrate-ac-env.sh` rewrites `AC_AI_PLAYERBOT_*` to `AC_PLAYERBOTS_*` in `docker-compose.override.yml` and `docker-compose.admin.yml` (originals are copied to `--backup-dir` first; `--pin AC_K=V` adds pinned values to the admin overlay; `--dry-run` shows the diff). A fresh install already uses the new names.

**Verifier expectations.** Until the cutover, `verify-azerothcore.sh` is *expected* to FAIL Check 8 (the override lacks the new `AC_PLAYERBOTS_*` names), Check 11's legacy-key test (`AiPlayerbot.*` in `playerbots.conf`), Check 12 (managed names not in the worldserver env), Check 24 (checkouts not at the pins / patch not applied) and Check 26 (client data not `v20.0`) on a server installed before the pins existed, and Check 15 until the new `backup.sh` is deployed. Check 25 only looks at the current boot and passes on a self-consistent old boot. `redeploy-azerothcore-admin.sh` verifies its candidate (via the AC verifier) and rolls back on failure, so admin redeploy is blocked until the cutover; the admin installer is not gated (it just prints a "Verify with:" hint). Check 25 inspects only the current boot's `Server.log` (falling back to `docker logs` with an INFO when `Server.log` is missing or older than the container start) for `Missing property` (stale `.conf` files or unmapped keys) and `built with generator` (mmaps from the wrong client-data generation — these go to `Server.log`/console, **not** `Errors.log`). Check 27 checks that the running AC containers carry the Docker log cap (`json-file`, 100m × 10); Check 28 is the INFO-only AI chat status line (`ref-ai-chat.md`).
