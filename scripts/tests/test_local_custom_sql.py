"""Local custom SQL (scripts/sql/custom/db_<name>/) and its Phase 1 staging."""

import re
import subprocess
from pathlib import Path

SCRIPTS = Path("/src") if Path("/src/install-azerothcore.sh").is_file() else Path(__file__).resolve().parents[1]
INSTALL = (SCRIPTS / "install-azerothcore.sh").read_text()
CUSTOM = SCRIPTS / "sql" / "custom"
GRAVEYARD_SQL = CUSTOM / "db_world" / "zz_local_graveyard_zone_links.sql"

# The rows this server added by hand on 2026-06-15 (gamemaster
# ref-troubleshooting.md): graveyard id, zone, map of that graveyard, comment.
LINKS = [
    (1448, 2037, 0, "Quel''thalas -> EPL Northdale (custom: fill upstream graveyard_zone gap)"),
    (922, 3455, 530, "The North Sea -> Eversong Fairbreeze GY (custom: fill upstream graveyard_zone gap)"),
]


def _function(name: str) -> str:
    start = INSTALL.index(f"{name}() {{")
    return INSTALL[start:INSTALL.index("\n}\n", start) + 3]


def _statements(sql: str) -> list[str]:
    code = "\n".join(line for line in sql.splitlines() if not line.lstrip().startswith("--"))
    return [s.strip() for s in code.split(";") if s.strip()]


def test_graveyard_links_are_the_documented_rows_and_each_is_guarded():
    statements = _statements(GRAVEYARD_SQL.read_text())
    assert len(statements) == len(LINKS)
    for statement, (gy, zone, map_id, comment) in zip(statements, LINKS):
        assert statement.startswith("INSERT INTO `graveyard_zone` (`ID`, `GhostZone`, `Faction`, `Comment`)")
        assert f"SELECT {gy}, {zone}, 0, '{comment}'" in statement
        # Idempotent: no insert when the zone already has any link ...
        assert (f"WHERE NOT EXISTS (SELECT 1 FROM (SELECT `GhostZone` FROM `graveyard_zone` "
                f"WHERE `GhostZone` = {zone} LIMIT 1) AS `linked`)") in statement
        # ... or when the graveyard is not on the expected map.
        assert f"AND EXISTS (SELECT 1 FROM `game_graveyard` WHERE `ID` = {gy} AND `Map` = {map_id})" in statement
        # Custom update files run inside the world database: no schema prefix.
        assert "acore_world." not in statement


def test_graveyard_links_match_the_troubleshooting_reference():
    ref = SCRIPTS.parent / "skills/wow-server-sp-gamemaster/references/ref-troubleshooting.md"
    if not ref.is_file():
        return  # the standalone scripts container does not mount skills/
    text = ref.read_text()
    for gy, zone, _, comment in LINKS:
        assert f"({gy}, {zone}, 0, '{comment}')" in re.sub(r"\(\s*(\d+),\s+", r"(\1, ", text)


def test_phase_1_stages_the_custom_sql_after_pinning():
    phase1 = INSTALL[INSTALL.index("# PHASE 1 "):INSTALL.index("# PHASE 2.1")]
    assert phase1.index("    pin_upstream_checkouts\n") < phase1.index("    stage_local_custom_sql\n")
    assert INSTALL.index("    stage_local_custom_sql\n") < INSTALL.index("# PHASE 3 ")


def test_stage_local_custom_sql_copies_every_file_into_the_stack(tmp_path):
    src = tmp_path / "repo" / "sql" / "custom"
    (src / "db_world").mkdir(parents=True)
    (src / "db_world" / "a.sql").write_text("SELECT 1;\n")
    (src / "db_characters").mkdir()
    (src / "db_characters" / "b.sql").write_text("SELECT 2;\n")
    (src / "db_auth").mkdir()  # empty: nothing staged, no error
    stack = tmp_path / "stack"
    (stack / "data" / "sql" / "custom" / "db_world").mkdir(parents=True)
    (stack / "data" / "sql" / "custom" / "db_world" / "keep.sql").write_text("-- owner's own\n")
    script = (_function("stage_local_custom_sql")
              + f'\nset -euo pipefail\nSCRIPT_SOURCE_DIR={tmp_path / "repo"}\nSTACK_DIR={stack}\n'
              + "stage_local_custom_sql\nstage_local_custom_sql\n")
    result = subprocess.run(["bash", "-c", script], capture_output=True, text=True)
    assert result.returncode == 0, result.stderr
    custom = stack / "data" / "sql" / "custom"
    assert (custom / "db_world" / "a.sql").read_text() == "SELECT 1;\n"
    assert (custom / "db_characters" / "b.sql").read_text() == "SELECT 2;\n"
    assert (custom / "db_world" / "keep.sql").read_text() == "-- owner's own\n"
    assert oct((custom / "db_world" / "a.sql").stat().st_mode & 0o777) == "0o644"
    assert "Staged local custom SQL: data/sql/custom/db_world/a.sql" in result.stdout


def test_stage_local_custom_sql_without_a_source_dir_is_a_no_op(tmp_path):
    script = (_function("stage_local_custom_sql")
              + f'\nset -euo pipefail\nSCRIPT_SOURCE_DIR={tmp_path}\nSTACK_DIR={tmp_path / "stack"}\n'
              + "stage_local_custom_sql\n")
    result = subprocess.run(["bash", "-c", script], capture_output=True, text=True)
    assert result.returncode == 0 and result.stdout == ""
    assert not (tmp_path / "stack").exists()


def test_custom_sql_basenames_are_unique():
    """DBUpdater aborts on a file name seen twice across its directories; the
    local patches also create SQL files (e.g. the Skettis cleanup)."""
    names = [p.name for p in CUSTOM.rglob("*.sql")]
    patched = re.findall(r"^\+\+\+ b/.*/([^/\s]+\.sql)$",
                         "\n".join(p.read_text() for p in (SCRIPTS / "patches").rglob("*.patch")), re.M)
    assert len(names) == len(set(names))
    assert not set(names) & set(patched)
