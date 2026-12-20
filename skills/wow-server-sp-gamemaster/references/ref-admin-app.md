# Admin Web App Reference (wow-server-sp-admin)

## Overview

`wow-server-sp-admin` is a FastAPI + HTMX web admin for monitoring and managing the running AzerothCore server. It runs as a separate Docker stack at `/opt/stacks/azerothcore-admin/`.

- **Access:** `http://<tailscale-ip>:<admin-port>/` (port set during install); optionally also `http://<lan-ip>:<admin-port>/` when `LAN_IP` is set
- **Stack:** Separate from AC's Docker stack — admin can manage AC without being affected by AC restarts
- **Filesystem writes:** Inside `/opt/stacks/azerothcore/`, the admin only writes `docker-compose.admin.yml` and files in `backups/`. In-app Restore also mutates AzerothCore databases via `docker exec`, as documented below.

## Installation / Management Scripts

```bash
# Install or upgrade the admin stack:
./wow-server-sp-admin/scripts/install-azerothcore-admin.sh

# Rebuild + restart after code changes (preserves admin.yml, .env, snapshots):
./wow-server-sp-admin/scripts/redeploy-azerothcore-admin.sh

# Post-install verification:
./wow-server-sp-admin/scripts/verify-azerothcore-admin.sh

# Remove admin stack only (does NOT touch AC):
./wow-server-sp-admin/scripts/uninstall-azerothcore-admin.sh [--dry-run] [--yes]
```

## Dashboard Features

### Status Panel
- Server status (online/offline/starting/stopping)
- Player count (real players online)
- Database size
- Server uptime

### Log Tabs (Dashboard)
Four tabs: Server.log, Playerbots.log, Errors.log, App Events.
- **Server Log** (`Server.log`) — boot/init log; quiet after world init (frozen mtime is normal)
- **Playerbots Log** (`Playerbots.log`) — bot activity; chatty and mostly benign
- **Errors Log** (`Errors.log`) — runtime errors. The bar above the tabs has three states:
  - green **No runtime errors** — the file is empty;
  - neutral **Only known harmless warnings (N)** — every line is a documented harmless one (graveyard gap, empty pool 1072, the Shattered Hand Berserker emote). The tab opens with a **Summary: known harmless warnings** section (each one's reason and count), then a **Raw log: last 40 lines** section where the matching lines are dimmed with a KNOWN tag. Nothing to do;
  - red **N runtime errors detected** — at least one line is not known. Known lines in the same file stay dimmed, so the real error stands out. Also red when the file is over 1 MB (not classified).
  The same list drives `verify-azerothcore.sh` Check 16 (INFO instead of FAIL).
- **App Events** — the admin app's own warnings/errors since its last restart

### Actions (Dashboard)
- **Start** — brings up the database, login server and world server (whichever are down) and waits for `World Initialized`. The world server does **not** start at boot and does **not** restart itself after a crash, a power cut or a Docker restart (`restart: "no"`): pressing Start is the way it comes up. The boot unit starts only the database and login server; the admin app itself starts at boot and retries until Tailscale is up
- **Restart** — graceful restart (announce → saveall → stop → wait → start)
- **Stop** — graceful stop with configurable countdown
- **Backup** — triggers a manual backup through the same bundled `backup.sh` used by nightly cron

### Backup Status
Shows the latest backup status from `/opt/stacks/azerothcore/backups/`.

### AI Chat Card
Read-only card for mod-ollama-chat (AI bot chat), refreshed every 60 s: a badge (`ON` green / `ERROR` red / `OFF` grey / `UNKNOWN` grey), this month's **estimated** cost in USD (`≈ $3.42 this month · est.`; hover for the basis) and a bottom line `Updated <HH:MM UTC>` — or, in a problem state, the reason in front of it (`network error · updated …`, `Key file missing · updated …`, `World server not running · updated …`, amber `<N> failures earlier · updated …`, red `Key file unusable — fix it (one line, no quotes, no spaces)`). Failure states come from the module's failure lines in the current boot's `Server.log` (they never reach `Errors.log`, so the Errors bar stays green while chat fails); the cost comes from the module's per-response `Usage` lines (local patch 0002), summed per month in `data/ai-chat-usage.json` and priced at list prices — an estimate, not Anthropic's bill. It shows only reasons, counts, status codes and token totals, never a log line, and checks `secrets/ollama-chat.env` only for presence and line shape (a binary scan that keeps nothing). Settings shows `OllamaChat.Url`/`Provider`/`VerifyCertificates` read-only (they decide where the key is sent; edit `docker-compose.override.yml` by hand). Badges, reasons and what to do: `ref-ai-chat.md`.

### Players Panel
Shows online real players with basic info.

**Who counts as "online" (Players tab + dashboard "Online" card):** the admin's presence tracker (see Player Announcements below) remembers the first character that came online on each real account — that is the human; alt-bots summoned afterwards are ignored. The Players tab's **Online now** card lists it as `Account (Character)`, exactly like the in-game announcement, and shows it immediately after login. If the tracker has no memory for an account (admin restarted while you were playing, or you were already logged in when the admin started), the page falls back to the old rule — a character with `online=1` **and** `latency > 0` — which can lag up to 15 minutes after login because AC only writes `latency` on its periodic character save. So a human never disappears from the list; they may just appear late in that fallback case. The "Last online" column in All characters shows `online` under the same rule, otherwise today/yesterday/N days ago.

## Settings Page

The Settings page allows browsing and modifying AzerothCore configuration via `AC_*` env vars.

### How it works
1. Browse ~2348 config keys from all `.conf.dist` files (built from the AC source tree the server was built from, so the list matches the deployed version; falls back to `docs/configs/` if a file is missing)
2. Filter by "Show only modified" (default) or show all
3. Click a key to see its description, default value, current value
4. Edit the value and add to pending changes
5. Click **Apply** to write changes to `docker-compose.admin.yml` and restart the worldserver

### Filters
- **Source file** — one checkbox per `.conf.dist`: worldserver, playerbots, mod_ahbot, individualProgression, mod_ollama_chat. On a stack without `modules/mod-ollama-chat` (and no fallback copy) the fifth file is skipped with a warning and its keys are not listed
- **Show only modified** (default) — shows keys with `source: admin` or `source: installer`
- When unchecked — shows all ~2348 keys
- Pending-count badge and Apply button always reflect true pending state

### Secret keys (AI chat)
`OllamaChat.ApiKey` and `OllamaChat.ApiKeyHeader` are never editable and their values are never shown: the current-value column (and Apply's verify messages) say only `(set, hidden)` or `(not set)`, with the reason `secret: key file only`. The key belongs only in `/opt/stacks/azerothcore/secrets/ollama-chat.env` (see `ref-ai-chat.md`). To turn AI chat on or off, edit `OllamaChat.Enable` here (`1` / `0`) and Apply.

### Apply Flow
1. Admin validates each AC_* against the loaded config keys (prevents silent-drop). It refuses outright while `docker-compose.admin.yml` holds `AC_OLLAMA_CHAT_API_KEY` or `AC_OLLAMA_CHAT_API_KEY_HEADER` ("remove it by hand; the AI chat key belongs only in the AC stack's secrets/ollama-chat.env"), and never writes either
2. Snapshots current `admin.yml` to `/opt/stacks/azerothcore-admin/snapshots/admin.yml.bak.<ts>`
3. Writes new `docker-compose.admin.yml`
4. Restarts worldserver (same graceful path as Dashboard Restart). Start, Restart and Apply run `docker compose up` with `OLLAMA_CHAT_ENV_FILE=/ac/secrets/ollama-chat.env`, so a recreated world server picks up the AI chat key file; the admin itself never reads it

### Rollback
If something breaks after Apply, use the Rollback button to restore the most recent snapshot.

## Progression Page

The Progression page (`/progression`) lets you advance individual characters through expansion tiers (Classic → TBC → WotLK) without GM commands or direct database access.

### How to use it
1. Select an account from the dropdown
2. Pick a character from the scrollable list (sorted by level high → low, then name)
3. Click the target expansion icon — grayed-out tiles are either the current expansion or a downgrade and cannot be selected
4. A confirmation dialog summarises the action and its caveats; click **Yes, proceed**
5. The admin inserts the missing `character_queststatus_rewarded` rows and returns the result inline

### Icon states
| State | Appearance | Meaning |
|-------|-----------|---------|
| Current | Dimmed, no click | The character's existing expansion boundary |
| Available | Semi-opaque, clickable | A valid upward target |
| Downgrade | Fully grayed, no click | Below the character's current progression state |

### Constraints
- The character must be **offline** — the page warns and blocks Apply for online characters
- Progression is **forward-only** — the service rejects downgrade requests server-side as well as in the UI
- The internal key `"vanilla"` is displayed as **"Classic"** throughout the UI; the database and service always use `"vanilla"`

### Banish (boss killer)

A third card on the Progression page. **Banish** is a one-shot spell for raid bosses that need a full raid to kill: on this small server most 25- and 40-player encounters cannot be completed as designed, so a chosen character learns Banish and ends the fight with one cast. It is a server-side redefinition of spell 35182, the client's own internal "Banish" test spell, so no client patch is needed. In game it keeps the client's name, icon and tooltip ("Banishes the target."); only the server's behaviour differs.

**Set-up (three steps, once):**
1. **Install definition** (card button, confirmation dialog). The admin writes one `acore_world.spell_dbc` row and one `acore_world.conditions` row in a single transaction. Pressing it again on an unchanged, active definition changes nothing. If the rows were edited by hand the status reads "Installed but differs from v1" and the button becomes **Update definition**.
2. **Restart the worldserver** (Dashboard → Restart). `spell_dbc` is read at boot only, so until the restart the spell does not do what it should. The card's Worldserver line says "Restart required" until the worldserver has started after the install; "Unknown" means the install time was not recorded (for example after restoring onto a fresh machine) and is harmless: restart once if the spell does not one-shot.
3. **Teach to a logged-out character**: pick the account, pick the character, press **Teach Banish**. Characters of real accounts only (bots and the AH bot are not listed); the character must be offline, because the spell is a `character_spell` row read at login. The card marks characters that already **know Banish**, and **Forget Banish** removes the row again. Teach is disabled until the definition shows "Installed (v1)"; if the worldserver has not loaded it yet, the dialog and result carry a "do not cast Banish until it has been restarted" warning (until then a cast is the client's original test spell, an unlimited banish) but still go through.

**In game:** log in, open the spellbook, choose the **Blizzard** tab and drag Banish to an action bar. Target the boss and cast it: the boss dies at once. It rewards as a normal kill, with loot, kill credit and achievements for the caster and the group (unlike the GM `.die` command, which gives none). The spell is instant, free, 100 yd, ignores line of sight, and cannot miss or be resisted.
- **"Invalid target"**: the target is a player, a bot or a friendly NPC. Banish only works on hostile or neutral NPCs and can never hit a player.
- **"Spell is not ready yet."**: the global cooldown (1.5 s) is enforced by the server only, so the action button does not grey out.
- It cannot kill a boss whose script keeps it at 1 HP until a phase event, or one flagged unattackable by a stuck script.

**Removal** (no button, by design). Do it in this order:
1. Forget Banish from every character that knows it (Forget button, or `DELETE FROM acore_characters.character_spell WHERE spell = 35182;`).
2. Delete the two definition rows: `DELETE FROM acore_world.spell_dbc WHERE ID = 35182;` and `DELETE FROM acore_world.conditions WHERE SourceTypeOrReferenceId = 17 AND SourceEntry = 35182;`
3. Restart the worldserver.

The order matters: the client's `Spell.dbc` still contains 35182, so the server never deletes the character rows itself, and a character that still knows the spell once the rows are gone gets the client's original test spell instead: an unlimited stun/banish usable on any target, players and bots included (a GM clears it with `.unaura 35182` on the target). The same collapsed "How to remove" note is on the card. Spell 35182 is reserved for this feature; do not use it for anything else.

The install time is kept in `/opt/stacks/azerothcore-admin/data/banish.json`, which is not included in backup archives. The taught spells themselves live in `acore_characters` and are backed up and restored with it.

## Armory Page

The Armory tab (`/armory`, one character at `/armory/<guid>`) is a read-only character sheet. Search by name (at least 2 letters; humans first, then bots tagged `bot`), or click any character name on the Players page.

**What it shows**
- Header: name in class colour, level, race, class, account (or `bot`), online / last seen.
- A **3D model** of the character in its gear (drag to rotate, *Sheathe weapons* toggle), drawn by Wowhead's model viewer. The browser never contacts Wowhead: the admin fetches each model file once, caches it in `azerothcore-admin/data/armory/cache/` (max 300 MB) and serves it itself; nothing is fetched that no one viewed (≈ 3–4 MB the first time a race/gender is shown, ~15 KB per new item).
- A **paper-doll** of the 19 equipment slots with tooltips (stats, enchant, gems, socket bonus, random suffix, set bonuses) and the average item level (same formula as the Players ranking). A small **"no 3D"** mark on a slot = Wowhead has no model for that item; the rest still renders.
- Tabs **Talents** (both specs, the three trees), **Glyphs** (3 major, 3 minor) and **Stats**.

**The stats setting.** AzerothCore saves character stats only when `PlayerSave.Stats.MinLevel` ≥ 1 (AzerothCore's default 0 = never). The installer sets it to 1 (`AC_PLAYER_SAVE_STATS_MIN_LEVEL`, since 2026-12-20); on an older install set it to 1 in **Settings** (search `PlayerSave.Stats`, Apply restarts the worldserver). Each character's Stats tab fills after its next logout. Keep `PlayerSave.Stats.SaveOnlyOnLogout = 1` (default). Until a row exists the tab says so and shows the current value.

**Footer controls**
- **3D viewer: On/Off** — Off stops all traffic to Wowhead (stored in `data/armory/armory.json`); already-cached models keep rendering, others show "3D viewer is switched off". The paper-doll and tabs never depend on it.
- **Clear cached model data** — deletes the cached model files and the "not found" memory; they are fetched again on the next view. It keeps the viewer script.
- **Update** / **Revert** — the viewer script is fetched once and pinned, so a change at Wowhead cannot break the page by itself. **Update** fetches the current version and keeps the old one; if the model then stops drawing, **Revert** pins the previous copy again.
- The footer also reports problems: "Wowhead unreachable since …" (models not yet cached are unavailable for a minute at a time; nothing else is affected), a cache folder that cannot be written, or reference files missing (talents/glyphs/tooltips then show ids).

**Good to know**
- Read-only: only `SELECT`s on the characters database, no console commands, no worldserver restarts.
- Talent/spell/item-set names come from the game's DBC files in AzerothCore's client-data volume (`azerothcore_ac-client-data`, mounted read-only). Because the admin uses that volume, uninstall the admin **before** AzerothCore when removing everything.
- `data/armory/` holds only re-fetchable data and is not in backup archives.
- `verify-azerothcore-admin.sh` prints one advisory line, e.g. `[INFO] armory: dbc ok, cache 12 MB, viewer fetched <time>, 3d on`; it never fails the verify.
- On an install older than the Armory, the first redeploy downloads `jquery.min.js` once by itself (the viewer needs jQuery) and keeps it for later redeploys. If that download fails, it stops before building and prints the `curl` command to run by hand; run it and redeploy again.

## Maintenance Page

- **Bot Control** — `Reset bots` (sends `playerbot rndbot init`: every random bot **currently logged in** keeps its name/race/class but is re-rolled to a fresh level within `RandomBotMinLevel`/`MaxLevel`, new talents and gear, and teleported to a level-appropriate zone; offline bots are untouched, no accounts or characters are deleted) and `Clear bots` (destructive: stops the server, safety backup, deletes every RNDBOT account and its characters, restarts; pool regenerates on next boot).
- **Player Announcements** — one checkbox, saves immediately. The admin always polls `acore_characters.characters.online` every 15 s for real accounts (not `RNDBOT%`/`ahbot`) to track who is in (this feeds the Players tab and the dashboard "Online" card); when the checkbox is on it also sends `announce Player <Account> (<Character>) is online.` / `… has gone offline.` over the worldserver console (account name title-cased; the character is omitted only when two characters appeared in the same poll). Presence is tracked **per account**: the first character to come online is the human, so alt-bots summoned from your own account are never announced; "offline" needs two consecutive empty polls, so a quick character swap is silent. Nothing is announced around admin Stop/Restart or worldserver boots (state reseeds silently). On by default (no `presence.json` yet); an unreadable `presence.json` counts as off. Config: `azerothcore-admin/data/presence.json`; API: `GET/POST /api/presence`.
- **Scheduled Restart** / **Stop / Start Window** — daily UTC-hour jobs run by the in-app scheduler (`maintenance.json`); the log below shows the last 20 runs. A fresh admin (no `maintenance.json` yet) has the daily restart **on at 05:00 UTC** and the window off; an unreadable `maintenance.json` runs no job until the schedule is saved again. The scheduled restart only restarts a **running** world server: when it is stopped (for example not started since the machine booted) the job is skipped and logged as `IDLE`, so it never starts a server you left off. The window's start hour does start it (that is its purpose).

## Customization Page

Changes the header brand shown on every page (issue #45). **Name** (up to 32 characters, no line breaks or control characters; empty = "AzerothCore Admin") is shown in the header and in browser tab titles (`<name> · <page>`). **Logo**: upload a PNG, JPG, WebP or GIF up to 512 KB (SVG is refused because it can carry script); it is shown at 36×36 in the header and also used as the browser tab icon. Without a logo the header shows ⚔. A live preview updates as you type or pick an image; nothing changes until **Save**. **Reset to defaults** clears the name and the logo (also needs Save). Stored in `azerothcore-admin/data/customization/` (`config.json` + `logo.<ext>`), so redeploys keep it; not included in backup archives.

## Backups & Restore

The Backups page lists available `azerothcore-backup-<label>-<stamp>.tar.gz` archives, creates manual backups, and restores a selected archive. Restore is a same-machine rollback path: it imports backed-up databases with `docker exec`, restores `docker-compose.admin.yml`, and takes a `prerestore` safety backup first. It refuses an archive taken on different AzerothCore/module source revisions than the running server (or one whose revisions are unknown); cross-version restores are host-only (`scripts/restore-azerothcore.sh`).

Backups are kept for 7 days by the nightly cron run of `backup.sh`; daily pruning covers every label (daily, manual, prerestore, preclear) except `preupgrade` and `prerollback` (an upgrade rollback's copy of the upgraded state), which are never pruned (delete those archives by hand once no longer needed). To keep a backup longer or off the server, copy the archive from `/opt/stacks/azerothcore/backups/` by hand or turn on Cloud Backup (below).

For fresh-machine disaster recovery, use `docs/runbooks/disaster-recovery.md`: reinstall AzerothCore first, copy the chosen archive to the new host, then run `./scripts/restore-azerothcore.sh /path/to/archive.tar.gz`. The script refuses an archive whose manifest `git_revisions` differ from the stack's checkouts: check out those revisions and rebuild first, or pass `--allow-version-mismatch` knowingly.

### Blocked Keys
`AuctionHouseBot.GUIDs` is blocked — it's installer-managed and cannot be set via the admin UI. `OllamaChat.ApiKey` and `OllamaChat.ApiKeyHeader` are blocked as secrets (see "Secret keys" above). A restored `docker-compose.admin.yml` that holds the AI chat key vars is rejected.

## Cloud Backup (Proton Drive)

Optional panel on the **Backups** tab (**Cloud backup · Proton Drive**) that copies each backup archive to a folder in the owner's own Proton Drive, so a dead disk or lost machine does not take every backup with it.

**What it does**
- Every 10 minutes it checks whether a selected backup is missing from the Drive folder and uploads only what is new. It never replaces a Drive file: a different file with the same name is reported in the panel (amber) and left alone — move that Drive copy to the Drive trash by hand if you want this server's version uploaded.
- Retention is applied on the Drive itself (default 7 days, 1–90, same cut-off as the local nightly prune): older copies go to the **Proton Drive trash** (recoverable — the owner empties it), never erased. `preupgrade`/`prerollback` archives are never removed, the newest archive is always kept, and nothing is trashed until the newest backup is confirmed in the Drive.
- Archives found in the Drive get an **In Drive** badge in the backups list. After a failed run the next automatic attempt waits 60 minutes (**Upload now** ignores that); failing for over 26 hours with no success shows **Stalled**.
- The panel's "Recent cloud runs" lists the last runs (`ok`, `warning` = conflicts only, `partial` = some files failed, `error` = the run stopped).

**Connect** (needs a TPM 2.0 chip; with none the panel says **Not available** and why, and there is no software-only fallback; a chip that failed only briefly is checked again about hourly, and **Disconnect** stays available there while a session is stored)
1. Click **Connect to Proton Drive**, open the link on your own device (copyable; it expires in 10 minutes), sign in on Proton's page and approve. The Proton password is never typed on the server.
2. Set the **Drive folder** (e.g. `/my-files/WoW Backups`; must start with `/my-files/` or `/shared-with-me/`). If it does not exist, **Create folder** makes the last part of the path (the folders above must exist).
3. Tick *Copy new backups to Proton Drive automatically*, optionally pick which backup kinds to copy and the keep-for days, **Save cloud settings**. **Upload now** works as soon as the connection and folder are good, even with automatic copying off. The folder cannot be changed while an upload, folder check or Create folder is running (the panel says it is busy; other settings still save).

**Disconnect** deletes the stored session from this server and stops the copies (settings are kept). It does **not** end the session at Proton: revoke it in the Proton account's session list. The same applies after uninstalling the admin app (the uninstaller prints the reminder).

**Restore from the Drive:** download the archive in Proton Drive, then **Import & Restore** on the Backups tab; on a new machine reinstall AzerothCore and run `scripts/restore-azerothcore.sh ARCHIVE`.

**Security in plain words**
- The password is typed only on Proton's page, on the owner's device.
- The stored session can read, change and trash the whole Drive and probably the rest of the account's encrypted data until revoked; it cannot change the password, 2FA or recovery settings.
- At rest it is GPG-encrypted with a passphrase that exists only sealed to this server's TPM: a stolen disk, a copied data folder or a backup archive is useless elsewhere. Whoever controls the running server (the owner's user, root, or the admin container, which has the Docker socket) can use it.
- The admin has no login, so anyone who can reach it (Tailscale/LAN) can use the panel like any other page, but no page reveals the session.
- Safer later: a separate Proton account with one folder shared to it as editor (folder `/shared-with-me/…`), so the worst case is a damaged backups folder.
- Only Proton receives data; its CLI sends crash reports/telemetry per the account's preference.

**Troubleshooting:** "Can't unlock the stored session — reconnect" = the TPM seal no longer opens (TPM cleared, or the data folder was copied to another machine): press **Reconnect**. A stale `TPM_DEVICE=/dev/tpmrm0` in `azerothcore-admin/.env` on a host without that device stops the admin container from starting — set `TPM_DEVICE=/dev/null` (or delete the line and redeploy). "Could not save the cloud status file — check that the admin data folder is writable." = `azerothcore-admin/data/cloud/state.json` cannot be written; the panel still shows the latest result from memory until a write works (a restart loses it). `verify-azerothcore-admin.sh` prints a single advisory `[INFO] cloud backup: …` line (when connected, with the last success's age, e.g. `last success 5h ago (<time>)`); it never fails the verify.

## Key Architecture Notes

**Admin container runs as non-root** with `HOST_UID:HOST_GID` and `group_add: [DOCKER_GID]` to access `/var/run/docker.sock`. Without the docker group membership, all Docker SDK calls fail with `PermissionError(13)`.

**Server restart path uses PTY attachment**, not `subprocess.PIPE`. The worldserver container has `Tty=true`; attaching via a pipe fails immediately. The admin opens a pseudo-terminal for command injection.

**Stop mechanism uses `docker stop -t 60`** (not `server shutdown N`). AC's SIGTERM handler collapses any in-progress `server shutdown N` countdown. The 60-second grace period accounts for bot-heavy saveall (30-45s) before Docker sends SIGKILL.

**SSE activity log at `/api/action/stream`** is exempt from GZip compression (some browsers silently drop gzip-encoded SSE events).

## Admin .env Variables

| Variable | Description |
|----------|-------------|
| `TAILSCALE_IP` | Admin app bind address (always on) |
| `LAN_IP` | Optional second bind on a LAN interface (empty = Tailscale only; unset falls back to loopback, never `0.0.0.0`). Set via `LAN_IP=<ip> ./install-azerothcore-admin.sh`, or add to `.env` and redeploy. The admin has no login — anyone on the LAN gets full control. Needs host sysctl `net.ipv4.ip_nonlocal_bind=1`, or a missing LAN IP stops the whole container (Tailscale too) |
| `ADMIN_PORT` | Port the admin listens on |
| `HOST_UID` / `HOST_GID` | User/group IDs for file ownership |
| `DOCKER_GID` | Docker group GID for socket access |
| `TPM_DEVICE` / `TSS_GID` | Cloud Backup: host TPM device mapped into the container (`/dev/tpmrm0`, or `/dev/null` when the host has none) and the `tss` group GID that can open it. The installer writes both; the redeploy appends whichever is missing and never edits existing lines |

## File Paths

| Path | Description |
|------|-------------|
| `/opt/stacks/azerothcore-admin/` | Admin stack root |
| `/opt/stacks/azerothcore-admin/.env` | Admin runtime vars (mode 600) |
| `/opt/stacks/azerothcore-admin/snapshots/` | `admin.yml.bak.<ts>` snapshots (7-day retention) |
| `/opt/stacks/azerothcore-admin/data/cloud/` | Cloud Backup: `config.json`, `state.json`, `log.jsonl` and `secrets/` (the encrypted Proton session; mode 700). Never included in backup archives |
| `/opt/stacks/azerothcore-admin/data/armory/` | Armory: `armory.json` (3D viewer On/Off), `displayid-map.json` (item → Wowhead model id) and `cache/` (Wowhead model files, icons and the pinned viewer script; max 300 MB). Re-fetchable; never included in backup archives |
| `/opt/stacks/azerothcore-admin/data/banish.json` | Banish: the time the definition was last installed (decides "Restart required" vs "Running with the definition loaded"). Never included in backup archives |
| `/opt/stacks/azerothcore-admin/data/customization/` | Customization: `config.json` (header name, logo type and sha256) and `logo.<ext>`. Never included in backup archives |
| `/opt/stacks/azerothcore/docker-compose.admin.yml` | Admin-written Compose overlay |
| `/opt/stacks/azerothcore/secrets/ollama-chat.env` | AI chat key, written by the owner (AC stack, not admin). The admin only checks that it exists (ro `/ac` mount); Compose reads it for ac-worldserver at Start/Restart/Apply. Never in backups |
| `/opt/stacks/azerothcore/backups/` | Consolidated backup archives (daily, manual, prerestore, preclear, preupgrade, prerollback) |

## Backup Format

Admin-created backups and nightly cron backups use the same single-archive format:
- `azerothcore-backup-<label>-<stamp>.tar.gz` — consolidated archive
- `manifest.json` — format version, label, database list, git revisions, image tag, image IDs, `client_data_version`, `backup_script_sha256`
- `sql/azerothcore.sql` — one mysqldump transaction covering all four databases
- `config/` — staged config files included for restore/DR workflows: `.env`, the compose overlays, `configs/`, the generated `etc/*.conf` from `env/dist/etc/`, and `admin-data/{maintenance,presence}.json`

## Viewing Admin Logs

```bash
docker logs azerothcore-admin           # JSON-formatted stdout
docker logs --tail 50 azerothcore-admin # Recent entries
```

## Running Tests

Admin app tests run in Docker (no local venv needed):
```bash
docker run --rm -v "$(pwd)/wow-server-sp-admin:/src" -w /src python:3.12-slim \
    bash -c "pip install -r requirements-dev.txt -q && python -m pytest -q"
```

Expected test warnings (harmless):
- pip "running as root" warning inside the container
- Starlette `multipart` pending-deprecation warning
- `TemplateResponse` call-style deprecation warning

## Redeploying After Code Changes

Use the redeploy script (never `docker compose up` directly — it would wipe config):
```bash
./wow-server-sp-admin/scripts/redeploy-azerothcore-admin.sh
```
This: rebuilds the image → stops old container → starts new container → preserves `admin.yml`, `.env`, snapshots.
