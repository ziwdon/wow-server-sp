-- Local data fix (wow-server-sp): fill two upstream graveyard_zone gaps.
--
-- AzerothCore ships no graveyard link for zone 2037 (Quel'thalas, map 0) and
-- zone 3455 (The North Sea, map 530). Playerbots die there after hours of
-- uptime, and every death logs to Errors.log:
--   Table `graveyard_zone` incomplete: Zone <id> Team <0|1> does not have a linked graveyard.
-- The core then falls back to the default graveyard, so this is log noise only
-- (verifier Check 16 allow-lists it as `graveyard-zone`).
--
-- Each link is neutral (Faction 0 = both teams) and points at a graveyard that
-- AzerothCore already ships as neutral for the adjacent zone, on the same map:
--   1448 Eastern Plaguelands, Northdale (map 0)   -> zone 2037
--    922 Eversong Woods, Fairbreeze GY  (map 530) -> zone 3455
-- These are the rows this server added by hand on 2026-06-15 (gamemaster
-- ref-troubleshooting.md, "graveyard_zone incomplete errors").
--
-- The installer (Phase 1) copies this file into data/sql/custom/db_world/,
-- which the database import applies once (after all core updates) and records
-- in `updates`. It is idempotent: a zone that already has any link (a later
-- core update, or the hand-added row) is left alone, and nothing is inserted
-- unless the graveyard exists on the expected map.
-- Revert: DELETE FROM graveyard_zone WHERE (ID = 1448 AND GhostZone = 2037) OR (ID = 922 AND GhostZone = 3455);

INSERT INTO `graveyard_zone` (`ID`, `GhostZone`, `Faction`, `Comment`)
SELECT 1448, 2037, 0, 'Quel''thalas -> EPL Northdale (custom: fill upstream graveyard_zone gap)'
FROM DUAL
WHERE NOT EXISTS (SELECT 1 FROM (SELECT `GhostZone` FROM `graveyard_zone` WHERE `GhostZone` = 2037 LIMIT 1) AS `linked`)
  AND EXISTS (SELECT 1 FROM `game_graveyard` WHERE `ID` = 1448 AND `Map` = 0);

INSERT INTO `graveyard_zone` (`ID`, `GhostZone`, `Faction`, `Comment`)
SELECT 922, 3455, 0, 'The North Sea -> Eversong Fairbreeze GY (custom: fill upstream graveyard_zone gap)'
FROM DUAL
WHERE NOT EXISTS (SELECT 1 FROM (SELECT `GhostZone` FROM `graveyard_zone` WHERE `GhostZone` = 3455 LIMIT 1) AS `linked`)
  AND EXISTS (SELECT 1 FROM `game_graveyard` WHERE `ID` = 922 AND `Map` = 530);
