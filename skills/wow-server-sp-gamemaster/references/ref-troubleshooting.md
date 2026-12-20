# Troubleshooting Reference

## Log Locations

All runtime logs are written to `/opt/stacks/azerothcore/logs/` on the host (bind-mounted from `./logs` inside `ac-worldserver` at `/azerothcore/env/dist/logs/`).

| File | Purpose | Notes |
|------|---------|-------|
| `Errors.log` | Runtime errors only | Mode `w` (truncated on each boot). **0 bytes = clean.** Authoritative signal. |
| `Server.log` | Boot / init output | Mode `w` (truncated on each boot). Quiet after `WORLD: World Initialized`. AI chat failures (`[Ollama Chat] …`) go here and to the console only, never to `Errors.log` (see `ref-ai-chat.md`). |
| `Playerbots.log` | Bot activity | Mode `w` (truncated on each boot). Chatty; see benign-noise section below. |
| `backup.log` | Nightly cron backup output | Appended by cron (`>>`); grows over time. |
| `install-<unix-ts>.log` | Full install transcript | Written to `/tmp/` first; relocated here once the dir exists. |

Live stdout (not written to any file on disk):
- `docker logs ac-worldserver` — worldserver stdout; authoritative for the bot stats block
- `docker logs ac-authserver` — authserver connection events
- `docker logs ac-database` — MySQL startup and errors

`docker logs` is capped at 10 × 100 MB per AC container (json-file `max-size: "100m"`, `max-file: "10"`), so on a long-running server the boot lines rotate away; read `Server.log` for the current boot instead.

## Triage Order

1. **Check `Errors.log` size first:**
   ```bash
   ls -la /opt/stacks/azerothcore/logs/Errors.log
   # 0 bytes = no runtime errors. If non-zero, read it:
   tail -100 /opt/stacks/azerothcore/logs/Errors.log
   ```

2. **Check live worldserver output:**
   ```bash
   docker logs --tail 100 ac-worldserver
   docker logs --follow ac-worldserver   # Stream in real time
   ```

3. **Check container status:**
   ```bash
   docker ps
   # All three should be Up: ac-worldserver, ac-authserver, ac-database
   ```

4. **Check Server.log** (for boot issues only):
   ```bash
   tail -100 /opt/stacks/azerothcore/logs/Server.log
   # Note: frozen mtime after "World Initialized" is NORMAL
   ```

5. **Check Playerbots.log** (for bot-related issues):
   ```bash
   tail -200 /opt/stacks/azerothcore/logs/Playerbots.log
   ```

6. **Check backup.log** (for backup failures):
   ```bash
   cat /opt/stacks/azerothcore/logs/backup.log
   ```

7. **Check install log** (for install or phase failures):
   ```bash
   # After relocation to the stack logs dir:
   ls -t /opt/stacks/azerothcore/logs/install-*.log 2>/dev/null | head -1 | xargs tail -100
   # Or still in /tmp/ (install running or never relocated):
   ls -t /tmp/azerothcore-install-*.log 2>/dev/null | head -1 | xargs tail -100
   ```

---

## Known-Benign Log Noise (Do NOT Chase These)

### Install log (Phase 3 build)
- Hundreds of clang `-Wsign-compare`, `-Wdeprecated-copy`, `-Wimplicit-const-int-float-conversion` warnings from `mod-playerbots` sources — **normal upstream build noise, build still succeeds**

### Server.log
- `mysql: [Warning] Using a password on the command line interface can be insecure.` — expected; scripts pass passwords non-interactively
- `Can't set process priority class, error: Permission denied` — worldserver lacks `CAP_SYS_NICE` in container, cosmetic
- `MoveSplineInitArgs::Validate: expression 'velocity > 0.01f' failed for GUID…` — upstream world-DB data quirk, cosmetic
- `>> The file 'YYYY_MM_DD_NN.sql' was applied to the database, but is missing in your update directory now!` — high volume (~2500+ lines per boot); DB still concludes "up-to-date", informational only
- **Frozen `Server.log` mtime after `WORLD: World Initialized`** — **NORMAL**, not a stall; runtime traffic goes to `Playerbots.log` and `docker logs ac-worldserver`
- `TeleportTo: invalid map (<id>) or invalid coordinates (X: …, Y: …, Z: -200000, O: …) given when teleporting player (…, name: <Bot>, …)` — a playerbot asked to teleport to a spot whose ground height is unknown (`-200000` is the core's "no height found" value, `VMAP_INVALID_HEIGHT_VALUE`). `Player::TeleportTo` rejects coordinates outside the map before doing anything, so the bot simply stays where it is. A handful per session is normal; cosmetic (it goes to the console and `Server.log`, not `Errors.log`)
- **After a reboot, all three logs still show the previous session** (`Server.log` ending in `Halting process...` and `All connections on DatabasePool … closed.`) — **NORMAL**: the files are truncated only when the world server next starts, and it no longer starts at boot. That tail is the clean shutdown of the last session (`Waiting for N queries to finish` is the character-save queue being flushed). While the world server is down the admin dashboard says so above the Logs tabs, with the time the logs were last written
- **NOT benign** (these also land only in `Server.log`/console, leaving `Errors.log` at 0 bytes — verifier Check 25 catches both): `Missing property …` means a `.conf` file lacks a key the core now reads (stale file, or an `AC_*` var that maps to nothing); `… built with generator …` means the mmaps do not match the core (client data from another generator version than the core expects — the core rejects those tiles, so there is no pathfinding)

### Playerbots.log
- `<BotName> A:<action> - FAILED` (e.g., `A:follow - FAILED`) — action-retry traces, **expected high volume**
- `Can cast spell failed. No spellid. - spellid: 0` — inapplicability trace, normal
- `Random teleporting bot <Name>…` — normal periodic relocation, not an error

### docker logs ac-worldserver
- `Random Bots Stats: 0 online` with all zeros — **NORMAL when no real player is logged in and `AC_PLAYERBOTS_DISABLED_WITHOUT_REAL_PLAYER=1`**. The installer default is `0` (since 2026-12-20): bots stay online without a player, so persistent zeros there mean the bots are not logging in

### Errors.log
- `Table \`graveyard_zone\` incomplete: Zone <id> Team <0|1> does not have a linked graveyard` — an upstream **data gap**, functionally benign (the server falls back to the default graveyard). Triggered by playerbot deaths in zones AzerothCore ships no graveyard for, so it surfaces only after hours of uptime. Does break the "0 bytes = clean" signal. See **"`graveyard_zone` incomplete errors"** under Common Issues for the root cause and the exact fix SQL.
- `Pool Id <id> is empty (has no creatures, no gameobjects, no quests and no valid child pools). The pool will not be spawned.` — a leftover from **mod-individual-progression**, functionally benign: a spawn pool with no members simply never spawns. On this server exactly one line, pool 1072 ("Mirelow", creature 14424, a rare spawn): AzerothCore ships it with 22 spawn points, and the module's `zone_wetlands.sql` replaces them with one waypoint-patrolling Mirelow (guid 91113) but forgets to delete the now-empty `pool_template` row. Mirelow still spawns and patrols normally. Cores since the 2026-10-27 upgrade (azerothcore-wotlk #27026) log it once at startup. Like the graveyard line it breaks the "0 bytes = clean" signal, and `verify-azerothcore.sh` Check 16 allow-lists it (INFO, not FAIL) when it is the only content; any other line in `Errors.log` still fails the check. No fix needed (the proper fix, `DELETE FROM pool_template WHERE entry = 1072;`, belongs in the module). Only pool 1072 is on the known-harmless list; a *different* pool id shows red on the dashboard and FAILs Check 16 — check it: `SELECT * FROM pool_template WHERE entry = <id>` and its `pool_creature`/`pool_gameobject` members.
- **Skettis "does not exist" lines (about 120 per start, `creature_addon` / `smart_scripts` / `game_event_creature` rows for missing Skettis creatures) — fixed, should not appear.** Core updates `2026_11_21_01.sql` (Skettis rebuild) and `2026_12_08_02.sql` re-insert rows for creatures mod-individual-progression's `zone_terokkar_forest.sql` removed. The local patch `scripts/patches/mod-individual-progression/0001-remove-skettis-orphan-rows-after-core-updates.patch` adds `data/sql/world/base/zz_local_skettis_orphan_cleanup.sql`, which DBUpdater runs after the core updates and which deletes only those rows whose creature is absent. These lines are **not** on the known-harmless list (Check 16 FAILs on them). If they appear: check that the patch is applied (`./scripts/apply-local-patches.sh /opt/stacks/azerothcore --check`, verifier Check 24); new guids after a later core update mean the patch's guid lists need extending.
- `SmartScript::ProcessAction: SMART_ACTION_TALK: ... using non-existent Text id <g> for talker <entry>, ignored` — an upstream **SmartAI data quirk**: a creature's own "say line" targets `ACTION_INVOKER` (target type 7) instead of `SELF`. Functionally benign — only the cosmetic emote is skipped; any other action on the same event (e.g. the enrage cast) still fires. Surfaces when a **playerbot guardian summon** (Spirit Wolf, Shadowfiend, Mirror Image, …) is the action invoker, because the engine then treats *it* as the talker and it has no matching `creature_text`. Does break the "0 bytes = clean" signal. See **"SMART_ACTION_TALK non-existent Text id"** under Common Issues for the root cause and the per-entry fix SQL. The confirmed entry 16878 line (Shattered Hand Berserker, Text id 0, any talker) is on the known-harmless list: the dashboard marks it KNOWN and `verify-azerothcore.sh` Check 16 reports INFO. Any *other* `SMART_ACTION_TALK` line still shows red / FAILs until it is checked and fixed.

---

## Common Issues

### `graveyard_zone` incomplete errors in Errors.log

```
Table `graveyard_zone` incomplete: Zone 2037 Team 0 does not have a linked graveyard.
Table `graveyard_zone` incomplete: Zone 3455 Team 1 does not have a linked graveyard.
```

**Root cause.** `Graveyard::GetClosestGraveyard()` (`src/server/game/Misc/GameGraveyard.cpp:168`) logs this on the `sql.sql` channel when an entity needs a *player* graveyard in a zone with no row in the `graveyard_zone` table for its team (and the map isn't a battleground/arena). It then falls back to `GetDefaultGraveyard()` — Westfall (Alliance) / Crossroads (Horde) — so **gameplay is unaffected**; this is log noise, but it makes `Errors.log` non-zero.

AzerothCore ships **no graveyard link** for a few zones a real player essentially never dies in (confirmed: absent from `data/sql/base/db_world/graveyard_zone.sql` and all update files — a genuine upstream gap, not local corruption):
- **Zone 2037 = Quel'thalas** (map 0, a vanilla leftover sliver in the far-north Eastern Kingdoms, bordering the Eastern Plaguelands)
- **Zone 3455 = The North Sea** (map 530, the open ocean around the blood-elf/Quel'Danas isle)

It surfaces **after hours of uptime, not at boot**, because it needs a death event there — playerbots roam, get RandomBot-teleported, swim, and drown, so one eventually dies in these zones. (Identify any other reported zone ID by parsing `AreaTable.dbc`, field 0 = ID, field 11 = enUS name.)

**Fix** — add a neutral (`Faction=0` = serves both factions) link per zone, pointing at the nearest existing graveyard on the **same map**. The IDs below are graveyards AzerothCore *already* classifies neutral (`Faction=0`) for their own adjacent zones, so they're proven safe for Alliance and Horde:

```sql
INSERT INTO acore_world.graveyard_zone (ID, GhostZone, Faction, Comment) VALUES
  (1448, 2037, 0, 'Quel''thalas -> EPL Northdale (custom: fill upstream graveyard_zone gap)'),
  (922,  3455, 0, 'The North Sea -> Eversong Fairbreeze GY (custom: fill upstream graveyard_zone gap)');
```
- `1448` = Eastern Plaguelands, Northdale (map 0) — neutral contested PvE, no faction guards
- `922` = Eversong Woods, Fairbreeze GY (map 530) — nearest blood-elf landmass GY

Apply live without a restart (the in-memory store is only refreshed on reload/boot):
```bash
docker attach ac-worldserver
reload graveyard_zone            # then detach: Ctrl-P Ctrl-Q  (NEVER Ctrl-C)
# console should print: >> Loaded <N> Graveyard-Zone Links
```

**Verify / revert:**
```bash
source /opt/stacks/azerothcore/.env
docker exec -i ac-database mysql -uroot -p"$DOCKER_DB_ROOT_PASSWORD" \
  -e "SELECT * FROM acore_world.graveyard_zone WHERE GhostZone IN (2037,3455);"
# Revert:
docker exec -i ac-database mysql -uroot -p"$DOCKER_DB_ROOT_PASSWORD" \
  -e "DELETE FROM acore_world.graveyard_zone WHERE (ID=1448 AND GhostZone=2037) OR (ID=922 AND GhostZone=3455);"
```

**Durability.** A direct `INSERT` persists across restarts (the world DB is not wiped on boot — DBUpdater only applies *pending* update files). A **fresh install** gets both rows automatically: installer Phase 1 copies `scripts/sql/custom/db_world/zz_local_graveyard_zone_links.sql` into `data/sql/custom/db_world/`, and the database import applies it once (idempotent: a zone that already has a link is left alone). On a stack installed before that, or after a manual world wipe without the installer, run the `INSERT` above. Pre-existing `Errors.log` lines clear on the next worldserver restart (the `Server`/`Errors` appenders open in mode `w`); the fix stops *new* ones immediately after `reload graveyard_zone`.

### SMART_ACTION_TALK "non-existent Text id" errors in Errors.log (talker resolves to a pet/summon)

```
SmartScript::ProcessAction: SMART_ACTION_TALK: EntryOrGuid 16878 SourceType 0 EventType 61 TargetType 7 using non-existent Text id 0 for talker 29264, ignored.
```

**Root cause.** In `SmartScript::ProcessAction` (`src/server/game/AI/SmartScripts/SmartScript.cpp:200`, `case SMART_ACTION_TALK`) the action's **target *is* the talker** (the one who speaks), not the recipient. A large number of stock `smart_scripts` rows give a creature's own "say line" a `target_type=7` (`SMART_TARGET_ACTION_INVOKER`) instead of `1` (`SMART_TARGET_SELF`). This normally works anyway: when the invoker is a **player**, the handler forces `talker = me` (the scripted creature), so the line plays and `Errors.log` stays clean.

It only breaks when the invoker is a **non-player creature that is not a true Pet** — i.e. a **guardian summon**. The `!IsPet()` filter (line 207) excludes hunter/warlock Pet-class pets but NOT guardians, so `talker` becomes the summon. If that summon has no `creature_text` for the referenced group, the engine logs this error and **ignores only the talk** — every other action on the same event still runs, so **gameplay is unaffected**. It does make `Errors.log` non-zero.

On this server it's **playerbot-driven**, exactly like the `graveyard_zone` noise: real players rarely make it fire, but bots constantly field guardian summons across old content. Confirmed example:
- **16878 = Shattered Hand Berserker** (Shattered Halls). At <30% HP it casts Enrage (`id=3`) and, via a linked event (`id=4`), should *emote* its own line 0 — `creature_text` 16878/0 = `"%s becomes enraged!"` (Type 16 = monster emote). The row ships with `target_type=7`, so when an **Enhancement Shaman bot's Feral Spirit (29264 "Spirit Wolf")** was the last invoker, the engine looked for text on the *wolf*, found none, and logged the error. The row is byte-for-byte identical to stock upstream `data/sql/base/db_world/smart_scripts.sql:17672` — an upstream data quirk, not local corruption.

**Fix (per-entry, only for verified self-talk).** Point the talk at SELF so the scripted creature speaks its own (existing) line:
```sql
UPDATE acore_world.smart_scripts
SET target_type = 1            -- SMART_TARGET_SELF (was 7 = SMART_TARGET_ACTION_INVOKER)
WHERE entryorguid = 16878 AND source_type = 0 AND id = 4;
```
Apply live without a restart (the in-memory script store is only refreshed on reload/boot):
```bash
docker attach ac-worldserver
reload smart_scripts            # then detach: Ctrl-P Ctrl-Q  (NEVER Ctrl-C)
```

**Verify / revert:**
```bash
source /opt/stacks/azerothcore/.env
docker exec -i ac-database mysql -uroot -p"$DOCKER_DB_ROOT_PASSWORD" \
  -e "SELECT id,event_type,action_type,target_type,comment FROM acore_world.smart_scripts WHERE entryorguid=16878 AND source_type=0 AND id=4;"
# Revert:
docker exec -i ac-database mysql -uroot -p"$DOCKER_DB_ROOT_PASSWORD" \
  -e "UPDATE acore_world.smart_scripts SET target_type=7 WHERE entryorguid=16878 AND source_type=0 AND id=4;"
```

**Scope — do NOT mass-fix.** ~335 stock rows use TALK + `ACTION_INVOKER`; most are correct (the player-invoker case, or escort/quest NPCs that legitimately make the *invoker* talk). Convert a row to SELF only after confirming **both**: (a) the row's intent is self-talk (comment like "Say Line N"; text is self-referential), and (b) the *scripted* creature actually has `creature_text` for that group. Fix reactively — when a new `for talker <entry>` appears in `Errors.log`, map it with the query below and fix that one row.
```bash
# Map a surfaced error: find the offending TALK row(s) for the scripted entry and its text group.
# <ENTRY> = the EntryOrGuid in the error line (the scripted creature, NOT the "talker" id).
docker exec -i ac-database mysql -uroot -p"$DOCKER_DB_ROOT_PASSWORD" -e "
SELECT entryorguid,id,action_param1 AS text_group,target_type,comment
FROM acore_world.smart_scripts WHERE action_type=1 AND target_type=7 AND source_type=0 AND entryorguid=<ENTRY>;"
```

**Durability caveat.** Same as `graveyard_zone`: a direct `UPDATE` persists across restarts (the world DB is not wiped on boot — DBUpdater only applies *pending* update files), but a **full world re-import** (fresh install / wipe) reverts it to the upstream `target_type=7`. Not baked into the installer. Pre-existing `Errors.log` lines clear on the next worldserver restart (the `Server`/`Errors` appenders open in mode `w`); the fix stops *new* ones immediately after `reload smart_scripts`.

### Playerbots pile up on gryphons at continent borders (stuck taxi flight)

**Symptom.** Groups of bots sit motionless on flight-path gryphons, stacked on top of each other, at the edge of a continent — most visibly the **Gates of Ironforge** (map 0, ≈ `-5034 -819 520`). They never dismount or move; the count grows the longer the server runs. Other clusters form at any cross-continent route's origin-map border (e.g. the Ghostlands ⇄ Outland boundary).

**Root cause.** The mod-playerbots "New RPG" engine has idle bots randomly pick `RPG_TRAVEL_FLIGHT`, fly to a flight master and call `ActivateTaxiPathTo`. The destination is chosen by level-bracket / capital city with **no same-continent constraint** (`TravelMgr::GetOptimalFlightDestinations` → `FindTaxiPath`). The WotLK 3.3.5 data places the Isle of Quel'Danas / Sunwell "Shattered Sun" and Zul'Aman/Ghostlands taxi nodes on **map 530** (the TBC "Expansion01" map) and ships real direct flights from capital cities to them (e.g. `TaxiPath` 807: node 6 *Ironforge, map 0* → node 213 *Shattered Sun, map 530*). Bots are flagged taxi-cheaters (`PlayerbotAI.cpp:137-138`), so they bypass the "node known" and gold gates and get routed onto these cross-map flights.

A taxi flight that crosses a map boundary only advances when the **game client** sends two packets: `CMSG_MOVE_SPLINE_DONE` (→ `HandleMoveSplineDoneOpcode`, `TaxiHandler.cpp`, which teleports the player to the next map) and then `MSG_MOVE_WORLDPORT_ACK` (→ `HandleMoveWorldportAck`, `MovementHandler.cpp`, which re-initialises the flight on the new map). A bot has no client, and mod-playerbots never synthesises `CMSG_MOVE_SPLINE_DONE`, so the cross-map teleport is never initiated. The server-side spline finishes at the last node on the origin map and the bot stays `UNIT_STATE_IN_FLIGHT` forever, frozen at the border. **Same-continent flights are unaffected** (they finalise server-side). This is **not** caused by mod-individual-progression, and it is **not player-facing** — real clients send the packets, so player flights work normally.

**Restart behaviour (a partial cleaner, not a fix).** On login a saved `taxi_path` is reloaded and `Player::ContinueTaxiFlight()` (`Player.cpp:10397`) either *resumes* or *clears* it: it searches the current leg's nodes for a segment on the bot's **current map**. Bots frozen *at* the continent boundary were saved at the last node on their origin map, so no same-map segment remains ahead — `startNode == 0` and the taxi is **cleared** (`:10453-10456`), unsticking them on relogin. Bots saved *mid-route* (a same-map segment still ahead) **resume** and keep flying. So a restart clears the boundary-frozen pile-ups (e.g. the Ironforge gates cluster) but not every taxi-carrying bot — and, crucially, **without disabling RPG flights (Solution A) the cleared bots just pick fresh cross-continent flights and re-accumulate.** A restart alone is therefore not a durable fix.

**Detection.**
```bash
source /opt/stacks/azerothcore/.env
docker exec -i ac-database mysql -uroot -p"$DOCKER_DB_ROOT_PASSWORD" -e "
SELECT map, COUNT(*) n FROM acore_characters.characters
WHERE taxi_path<>'' AND online=1 GROUP BY map ORDER BY n DESC;"
```
A persistent population of online characters with a non-empty `taxi_path` (often clustered at identical coordinates) is the signature. The `taxi_path` format is `<flightMasterFactionId> <srcNode> <node…>`; map a node id to its continent via the `ContinentID` field of `TaxiNodes.dbc`.

#### Solution A — config mitigation (no rebuild, instant, reversible)

Stop bots from ever auto-selecting a flight by zeroing the RPG flight weight:

- Key: `Playerbots.RpgStatusProbWeight.TravelFlight = 0` (default `15`)
- Env var: `AC_PLAYERBOTS_RPG_STATUS_PROB_WEIGHT_TRAVEL_FLIGHT=0`
- Apply via the admin app (Settings → set the key → Apply), or add the env var to `docker-compose.override.yml` / `docker-compose.admin.yml` and restart the worldserver.

The nine `Playerbots.RpgStatusProbWeight.*` weights (WanderRandom, WanderNpc, GoGrind, GoCamp, DoQuest, TravelFlight, Rest, OutdoorPvp, DoGather) are **relative**, not absolute percentages (the pinned dist's defaults sum to 165, not 100). Setting `TravelFlight` to `0` simply drops it from the weighted lottery — the other statuses keep their relative proportions automatically, so there is **no need to redistribute the 15** to the other weights.

Trade-off: disables **all** bot RPG flights, including the same-continent ones that work fine, so bots no longer ride gryphons at all. They still relocate across continents via the independent `RandomPlayerbotMgr` teleport system (direct teleport, no flight), so zone population and redistribution are unaffected — the loss is purely cosmetic.

#### Solution B — code fix (recommended; requires a worldserver rebuild)

Restrict bot flight selection to same-continent routes. In `modules/mod-playerbots/src/Mgr/Travel/TravelMgr.cpp`, `GetOptimalFlightDestinations`, reject any candidate route whose nodes are not all on the bot's current map (compare each node's `TaxiNodesEntry->map_id` to the start node's map before returning the path). This keeps working same-continent flights and eliminates the stalls. It is **bot-only** — the core taxi/movement code and player flights are untouched.

Deploy with the isolated redeploy script (**not** the installer — `install-azerothcore.sh --resume-from=3` would also run Phase 4 DB-init, account-creation pauses, etc.):
```bash
./scripts/redeploy-azerothcore.sh
```
No DB impact — characters, progression and items are untouched; only the worldserver image is rebuilt and the container recreated. Because the module source lives in the gitignored stack dir, carry the change as a numbered patch under `scripts/patches/mod-playerbots/` (applied by `scripts/apply-local-patches.sh`, which installer Phase 1 runs after pinning the checkouts; verifier Check 24 fails if a patch is not applied) so it survives a fresh install and an upgrade.

#### Cleanup — unstick the bots already frozen

A restart clears the boundary-frozen bots but *resumes* any saved mid-route (see **Restart behaviour** above), so on its own it is not a complete cleanup. **In practice, applying Solution A via the admin app already restarts the worldserver** — which clears the bulk on relogin — and any residual in-progress flights then drain within the 1–5 h `RandomBotTeleportInterval` (each bot's periodic `RandomTeleportForLevel` teleports it away and clears the taxi). So a separate cleanup is usually unnecessary. If you do want a deterministic, instant full clear, wipe `taxi_path` while the worldserver is **stopped** — for an online bot the authoritative flight state is in memory, so a live `UPDATE` is ignored and overwritten on the next save:
```bash
cd /opt/stacks/azerothcore
docker compose stop -t 120 ac-worldserver
source .env
docker exec -i ac-database mysql -uroot -p"$DOCKER_DB_ROOT_PASSWORD" -e "
UPDATE acore_characters.characters SET taxi_path='' WHERE taxi_path<>'';"
docker compose up -d ac-worldserver
```
Pair this with Solution A or B — otherwise bots will re-stick on the next round of RPG flights.

### Scarlet Monastery Cathedral: "Chapel Door" needs The Scarlet Key even via Dungeon Finder

**Symptom.** A Dungeon Finder group lands inside the Cathedral wing, clears the Chapel Gardens, and the big door to the chapel (Mograine/Whitemane) says *Requires The Scarlet Key*. Nothing is broken — `Errors.log` stays at 0 bytes.

**Root cause (Blizzlike, deliberate upstream).** Dungeon Finder teleports past the *courtyard* key door (map 0, gameobject 101850), but the *inner* **Chapel Door** (gameobject 104591, spawn guid 11875, map 189) carries the same **lock 299** and, since AC update `2025_01_19_02.sql` (Jan 2025, comment *"It takes time to open the door with a key in Blizzard servers"*), `gameobject_template_addon.flags=34` = `GO_FLAG_LOCKED|NODESPAWN`. Matches TrinityCore issue #23432. Before that update AC's door simply opened on click, which is why older guides/AC experience say "no key needed". Herod's Door in the Armory (101854) is the same.

Lock 299 (decoded from the server's `Lock.dbc`) accepts any one of: item **7146 The Scarlet Key**, **Lockpicking ≥ 175** (rogue), or **Blasting ≥ 175** (Engineering — Large Seaforium Charge, item 4398, needs Engineering 200). Retail LFG groups were expected to bring one of those; otherwise the group left to fetch the key.

**Ways to open it (choose one):**

1. **Blizzlike.** Leave through the wing's entrance portal (LFG eye → *Teleport out* also works), enter the **Library** portal in the same courtyard, kill Arcanist Doan, loot **Doan's Strongbox** (gameobject 103821, loot 4668 — 100% Scarlet Key, goes to the keyring). All four wings share one map/instance id, so Cathedral progress is kept; the key also opens the courtyard Cathedral Door on the way back.
2. **Rogue bot.** mod-playerbots has no "pick lock on a door" action (`unlock items` is lockboxes only), but the bot `use` command calls `GameObject::Use()` directly and the server never enforces door locks on use (the lock is client-side). Whisper any bot standing near the door: `los gos` → shift-click the `[Chapel Door]` link → `use [Chapel Door]`. See `ref-playerbots.md` → "Open a door/lever with a bot". This bypasses the lock rather than picking it.
3. **GM, in-game and inside that instance:** `.gobject activate 11875` (spawn guid; the GM must be on the same map/instance). Or select the player and `.additem 7146`. From the console: `.send items <Name> "Scarlet Key" "text" 7146:1`.
4. **Server data (revert upstream's lock — diverges from Blizzlike, lost on a world re-import, needs a worldserver restart because there is no `.reload gameobject_template*`):**
   ```sql
   UPDATE acore_world.gameobject_template_addon SET flags = 32 WHERE entry = 104591;  -- Chapel Door
   -- optionally also 101854 (Herod's Door). Revert: SET flags = 34
   ```

**Verify the data state:**
```bash
source /opt/stacks/azerothcore/.env
docker exec -i ac-database mysql -uroot -p"$DOCKER_DB_ROOT_PASSWORD" -e \
  "SELECT t.entry,t.name,t.Data1 AS lockId,a.flags FROM acore_world.gameobject_template t \
   JOIN acore_world.gameobject_template_addon a ON a.entry=t.entry WHERE t.entry IN (104591,101854,101850,101851);"
# flags 34 = locked (upstream default since 2025-01), 32 = opens on click
```

### Post-Unexpected-Shutdown Verification (power loss, forced reboot, OOM kill)

Run these in order — stop at the first failure and investigate before continuing:

```bash
# 1. Confirm the database and login server are up
docker ps --format "table {{.Names}}\t{{.Status}}" | grep ac-
# Expected after a boot: ac-authserver, ac-database Up. ac-worldserver stays
# down by design (also after a power cut) until Start in the admin app — press
# Start before steps 3-4

# 2. Check MySQL recovered cleanly
docker logs ac-database 2>&1 | grep -E "InnoDB|ERROR|crash|recover" | tail -30
# InnoDB self-recovers; look for "ready for connections" at the end, no [ERROR] lines

# 3. Check Errors.log — must be 0 bytes
ls -la /opt/stacks/azerothcore/logs/Errors.log

# 4. Confirm worldserver is healthy
# "World Initialized" may not be in the tail if server has been up for minutes —
# the bot stats block in stdout is equally authoritative
docker logs --tail 200 ac-worldserver 2>&1 | tail -30

# 5. MySQL table check (only if steps above show errors)
source /opt/stacks/azerothcore/.env
docker exec -i ac-database mysql -uroot -p"$DOCKER_DB_ROOT_PASSWORD" \
    -e "CHECK TABLE acore_characters.characters, acore_characters.character_inventory, acore_auth.account;"
# All rows must return status: OK
```

InnoDB is crash-safe — actual corruption is rare. The main risk is a few seconds of in-flight character saves lost (data loss, not corruption). If containers are not up, press **Start** in the admin app (it also brings up a database or login server that is down), or `cd /opt/stacks/azerothcore && docker compose up -d ac-database ac-authserver ac-worldserver`

### AI chat: bots silent or the dashboard AI Chat card is amber/red
AI chat failures never land in `Errors.log`, so the Errors bar and Check 16 stay green. Look at the dashboard **AI Chat** card (or the `[INFO] AI chat: …` line of `verify-azerothcore.sh` Check 28) and `grep -a '\[Ollama Chat\]' /opt/stacks/azerothcore/logs/Server.log | tail -20`. The eight reasons (`key rejected`, `spend limit or rate limit`, `Anthropic unavailable`, `request rejected`, `no HTTPS support in this build`, `network error`, `no answer (all thinking)`, `other`) and what to do for each: `ref-ai-chat.md`. A root-owned or unreadable `secrets/ollama-chat.env` makes **every** `docker compose` command of the stack fail: it must be mode 600 and owned by the install user.

### Docker log cap missing (Check 27 FAIL)
Check 27 requires each running `ac-worldserver`/`ac-authserver`/`ac-database` to have `json-file 100m 10` logging (`docker inspect` `LogConfig`). A FAIL means the container was created before the cap was added, or the override lacks the `logging:` block (an `--adopt` install keeps its old override). Add the block under each service in `docker-compose.override.yml` (the upgrade cutover does this with `ensure-override-blocks.sh --logging`), then recreate: `cd /opt/stacks/azerothcore && docker compose up -d <service>`. A stopped container is skipped (INFO). The admin's own container is checked the same way by `verify-azerothcore-admin.sh` step 2b.

### Containers not running
An `ac-worldserver` that is down after a reboot, power cut or Docker restart is **by design**: the boot unit (`azerothcore.service`) starts only `ac-database` and `ac-authserver`, and the world server has `restart: "no"`. Start it from the admin app (Dashboard → Start). Anything else missing:
```bash
docker ps | grep ac-
# If missing, start them (or press Start in the admin app):
cd /opt/stacks/azerothcore
docker compose up -d ac-database ac-authserver ac-worldserver
```

### Worldserver crashed / restarting loop
The world server does not restart itself after a crash (`restart: "no"`); it stays down until Start. Read why first:
```bash
docker logs ac-worldserver | tail -100
# Look for panics, assertions, or DB errors
# Also check Errors.log
```

### Database errors on boot
```
[ERROR]: Table 'acore_world.table' doesn't exist
```
Database is not up to date. The Docker image auto-updates on start if configured correctly. If not:
```bash
# Connect to database:
docker exec -it ac-database mysql -uroot -p<DOCKER_DB_ROOT_PASSWORD>
# Then check DB update status
```

### "Random Bots Stats: 0 online" when player is logged in
- Check `AC_PLAYERBOTS_ENABLED=1` in override.yml
- Check `AC_PLAYERBOTS_DISABLED_WITHOUT_REAL_PLAYER` (`1`: bots activate only once you log in; `0`, the installer default: they are online already)
- Give it a few minutes — bots ramp up gradually
- Run `playerbot rndbot stats` in worldserver console to check state

### Bot pool integrity check
```bash
docker exec -i ac-database mysql -uroot -p"$DOCKER_DB_ROOT_PASSWORD" \
    -e "SELECT COUNT(*) FROM acore_characters.characters c \
        JOIN acore_auth.account a ON a.id=c.account \
        WHERE a.username LIKE 'RNDBOT%'"
# Expected count = configured_accounts × chars_per_account
# Check your configured bot count:
grep -E "AC_PLAYERBOTS_(MIN|MAX)_RANDOM_BOTS" /opt/stacks/azerothcore/docker-compose.override.yml
```

### Cannot connect with WoW client
```bash
# Check Tailscale is running:
tailscale status
# Check realmlist.wtf in WoW client Data/enUS/ folder:
# Should be: set realmlist <tailscale-ip>
# Check authserver is up:
docker ps | grep ac-authserver
```

### GM commands not working
- Verify account has GM level: `account set gmlevel <account> 3 -1` (from console)
- In-game commands need leading dot: `.gm on`
- Console commands don't need leading dot

### Server is laggy / high diff time
```
# In-game: .server info
# Diff time should be < 70-80ms. If higher:
```
1. Check bot count — if `BotActiveAlone = 100` and many bots are active, set to `10`
2. Increase `MapUpdate.Threads` (set to 4-6 in override.yml, restart worldserver)
3. Check for memory pressure: `free -h` on host
4. Restart worldserver (memory footprint grows over time with bots)

### Admin web app not accessible
```bash
# Check admin container:
docker ps | grep azerothcore-admin
# Check admin logs:
docker logs azerothcore-admin
# Verify tailscale IP matches .env:
cat /opt/stacks/azerothcore-admin/.env | grep TAILSCALE_IP
tailscale ip -4
```

### Admin Apply broke the server
1. Go to admin web app → Settings → Rollback
2. Or manually restore the snapshot:
   ```bash
   ls /opt/stacks/azerothcore-admin/snapshots/
   cp /opt/stacks/azerothcore-admin/snapshots/admin.yml.bak.<ts> \
      /opt/stacks/azerothcore/docker-compose.admin.yml
   # recreate, so the restored environment applies (a plain docker restart keeps the old env)
   cd /opt/stacks/azerothcore && docker compose up -d ac-worldserver
   ```

### Install failed at a phase
```bash
# Check log:
cat /tmp/azerothcore-install-<ts>.log | tail -50
# Or after relocation:
cat /opt/stacks/azerothcore/logs/install-<ts>.log | tail -50
# Resume from last good phase:
./scripts/install-azerothcore.sh --resume-from=<phase>
```
On a server that is already running, never resume from phase `1` or earlier — Phase 1 moves the git checkouts (pinned revisions) under the running worldserver. Use `scripts/upgrade-azerothcore.sh` for upstream changes.

---

## AzerothCore Error Codes

| Code | Symptom | Fix |
|------|---------|-----|
| ACE00001 | `Table 'acore_world.table' doesn't exist` | Run DB updates |
| ACE00002 | `Cannot connect to world database` | Check DB running, credentials |
| ACE00003 | `Loaded 0 acore strings. DB table acore_string is empty.` | DB not imported at all |
| ACE00004 | `Unknown column 'level'` | Binaries/DB version mismatch |
| ACE00040 | `dbc exists, and has N field(s) (expected M)` | Wrong client version DBC files |
| ACE00043 | `AzerothCore does not support MySQL versions below 8.0` | Upgrade MySQL |
| ACE00045 | `Map file is from incompatible map version` | Recompile tools and re-extract maps |

> Full error code list: `docs/wikis/azerothcore-wiki/docs/common-errors.md`

---

## Useful Diagnostic Commands

```bash
# Server uptime and version:
docker exec ac-worldserver cat /proc/uptime

# DB sizes:
docker exec -i ac-database mysql -uroot -p"$DOCKER_DB_ROOT_PASSWORD" \
    -e "SELECT table_schema, ROUND(SUM(data_length+index_length)/1024/1024,1) AS 'MB' \
        FROM information_schema.tables GROUP BY table_schema"

# Check worldserver environment (verify AC_* are loaded; the filter keeps the AI chat key out of the output):
docker exec ac-worldserver env | grep '^AC_' | grep -v '^AC_OLLAMA_CHAT_API_KEY'

# Number of online players:
docker exec -i ac-database mysql -uroot -p"$DOCKER_DB_ROOT_PASSWORD" \
    -e "SELECT COUNT(*) AS online FROM acore_characters.characters WHERE online=1"

# Recent backup list:
ls -la /opt/stacks/azerothcore/backups/
```

---

## Shellcheck Warnings to Ignore

When running `shellcheck scripts/*.sh`:
- **SC2016 on `escape_regex_metachars`** (~line 775): Single quotes in `sed 's/[.[\*^$()+?{}|]/\\&/g'` are intentional — `\&` is sed's back-reference; double quotes would break it.
- **SC2001 on multi-line `sed 's/^/    - /'`**: Correct tool for adding per-line prefix to multi-line strings.
- **SC2012 on `ls modules/mod-…/ | head -10`** (~lines 2414-2416): Informational stdout only; safe in this context.

---

## GitHub Issue Search (Fallback)

Use this **only** after reading the relevant reference file and local wikis haven't resolved the issue.

### Step 1: Strip local noise from the error

Remove everything installation-specific before composing a search query:
- File paths (`/opt/stacks/…`, `/home/…`)
- Port numbers, IP addresses, Tailscale addresses
- Line numbers (`line 42`, `:3477`)
- UUIDs and character GUIDs
- Timestamps and dates

Keep: exception class, function/module name, error code, error message text, table or column names.

**Example:**
```
Raw:    [ERROR] /opt/stacks/azerothcore/data/dbc/Spell.dbc: Cannot open file (Error 2)
Search: Cannot open file dbc Spell.dbc Error 2
```

### Step 2: Choose the repo

| Error context | Repo |
|--------------|------|
| Core server, authserver, DB, maps, DBC | `azerothcore/azerothcore-wotlk` |
| Playerbot behaviour, AI, commands | `mod-playerbots/mod-playerbots` |
| Auction House Bot | `azerothcore/mod-ah-bot` |
| Individual Progression | `ZhengPeiRu21/mod-individual-progression` |
| AI bot chat (`[Ollama Chat]` lines) | `DustinHendrickson/mod-ollama-chat` |
| Unclear | Start with `azerothcore/azerothcore-wotlk`, then broaden |

### Step 3: Search open AND closed issues

```bash
# Preferred — gh CLI (searches both open and closed in one shot):
gh issue list --repo azerothcore/azerothcore-wotlk \
    --search "your search terms here" --state all --limit 10

# Fallback — curl (if gh is not authenticated or not installed):
curl -s "https://api.github.com/search/issues?q=your+search+terms+repo:azerothcore/azerothcore-wotlk&per_page=10" \
    | python3 -c "
import sys, json
for i in json.load(sys.stdin).get('items', []):
    print(f\"#{i['number']} [{i['state']}] {i['title']}\")
    print(f\"  {i['html_url']}\")
    print()
"
```

Substitute `azerothcore/azerothcore-wotlk` with the appropriate repo from Step 2.

### Step 4: Summarise findings

For each relevant result report:
- Issue title, number, state (open/closed), URL
- Whether a fix is confirmed: an accepted answer, a linked PR, or a maintainer comment saying "fixed in…"

If no useful results in the first repo, repeat with the next most likely repo.

### Step 5: If a closed issue links a PR or commit, fetch the fix

```bash
# With gh CLI:
gh pr view {number} --repo {owner}/{repo} --json title,state,mergedAt,body

# With curl:
curl -s "https://api.github.com/repos/{owner}/{repo}/pulls/{number}" \
    | python3 -c "
import sys, json
d = json.load(sys.stdin)
print(d['title'], '—', d['state'])
print(d['html_url'])
print()
print((d['body'] or '(no description)')[:800])
"
```

Summarise: what the PR changed, whether it was merged, and whether the fix applies to this installation's version.
