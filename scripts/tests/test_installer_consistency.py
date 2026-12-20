"""Regression guards for duplicated installer/verification conventions."""

import re
import subprocess
from pathlib import Path

import pytest


SCRIPTS = Path("/src") if Path("/src/install-azerothcore.sh").is_file() else Path(__file__).resolve().parents[1]
INSTALL = (SCRIPTS / "install-azerothcore.sh").read_text()
VERIFY = (SCRIPTS / "verify-azerothcore.sh").read_text()
EXCLUDED = {"AC_PLAYERBOTS_DATABASE_INFO"}
XP = {
    "AC_RATE_XP_QUEST", "AC_RATE_XP_KILL", "AC_RATE_XP_EXPLORE", "AC_RATE_XP_MONEY",
    "AC_RATE_XP_REPUTATION", "AC_RATE_XP_SKILL_DISCOVERY", "AC_RATE_XP_ITEM_NORMAL",
    "AC_RATE_XP_ITEM_UNCOMMON", "AC_RATE_SKILL_CRAFTING", "AC_RATE_SKILL_GATHERING",
    "AC_RATE_SKILL_WEAPON", "AC_RATE_SKILL_DEFENSE",
}
DYNAMIC = {
    "AC_PLAYERBOTS_MIN_RANDOM_BOTS", "AC_PLAYERBOTS_MAX_RANDOM_BOTS",
    "AC_MAP_UPDATE_THREADS", "AC_GAME_TYPE",
}


def _array(text: str, marker: str) -> set[str]:
    match = re.search(marker + r"\s*=\(\n(.*?)\n\s*\)", text, re.S)
    assert match, f"array not found: {marker}"
    return set(re.findall(r"\bAC_[A-Z0-9_]+\b", match.group(1)))


def test_managed_static_env_var_lists_stay_in_sync():
    install_managed = _array(INSTALL, r"local managed_vars")
    # The verifier expects the AI chat lines only on a stack that has
    # mod-ollama-chat (a separate array it appends then).
    verify_managed = _array(VERIFY, r"(?<![A-Z_])managed_vars") | _array(VERIFY, r"AI_CHAT_MANAGED_VARS")
    override_expected = _array(VERIFY, r"(?<![A-Z_])OVERRIDE_EXPECTED") | _array(VERIFY, r"AI_CHAT_OVERRIDE_EXPECTED")
    phase26 = set(re.findall(
        r"\bAC_[A-Z0-9_]+\b",
        re.search(r"# Worldserver overrides must be present.*?done", INSTALL, re.S).group(0),
    ))
    # Prompt-substituted values have dedicated shape/value checks rather than
    # entries in OVERRIDE_EXPECTED, but must still appear in Phase 2.6.
    expected = install_managed - XP - EXCLUDED - DYNAMIC
    assert expected == verify_managed - XP - EXCLUDED - DYNAMIC == override_expected - XP - EXCLUDED
    assert (install_managed | EXCLUDED | DYNAMIC) - XP <= phase26
    assert "AC_GAME_TYPE" in phase26


def test_xp_field_order_and_uninstall_safety_are_pinned():
    fields = (
        "quest kill explore money reputation skill_discovery item_normal item_uncommon "
        "skill_crafting skill_gathering skill_weapon skill_defense"
    )
    normalized = re.sub(r"\\\s*\n", " ", INSTALL)
    read_pattern = re.compile(
        r"read -r\s+" + re.escape(fields).replace(r"\ ", r"\s+")
        + r"\s+< <\(xp_rate_values", re.S,
    )
    assert len(read_pattern.findall(normalized)) >= 3
    core_uninstaller = "\n".join(
        line for line in (SCRIPTS / "uninstall-azerothcore.sh").read_text().splitlines()
        if not line.lstrip().startswith("#")
    )
    assert "--remove-orphans" not in core_uninstaller
    admin_uninstaller = SCRIPTS.parent / "wow-server-sp-admin/scripts/uninstall-azerothcore-admin.sh"
    if admin_uninstaller.is_file():
        admin_code = "\n".join(
            line for line in admin_uninstaller.read_text().splitlines()
            if not line.lstrip().startswith("#")
        )
        assert "--remove-orphans" not in admin_code
    else:
        pytest.skip("admin sibling is not mounted in the standalone scripts test container")


def test_systemd_stack_unit_recovers_from_docker_restarts():
    """The Compose launcher must survive a daemon/package restart mid-start."""
    systemd_unit = re.search(
        r"sudo tee /etc/systemd/system/azerothcore\.service <<'EOF' >/dev/null\n(.*?)\nEOF",
        INSTALL,
        re.S,
    )
    assert systemd_unit, "azerothcore.service heredoc not found"
    unit = systemd_unit.group(1)
    assert "PartOf=docker.service" in unit
    assert "Restart=on-failure" in unit
    assert "RestartSec=10s" in unit


def test_systemd_stack_unit_gives_worldserver_a_save_grace_period():
    systemd_unit = re.search(
        r"sudo tee /etc/systemd/system/azerothcore\.service <<'EOF' >/dev/null\n(.*?)\nEOF",
        INSTALL,
        re.S,
    )
    assert systemd_unit, "azerothcore.service heredoc not found"
    unit = systemd_unit.group(1)
    assert "ExecStop=/usr/bin/docker compose down --timeout 60" in unit
    assert "TimeoutStopSec=75" in unit


def _stack_unit() -> str:
    systemd_unit = re.search(
        r"sudo tee /etc/systemd/system/azerothcore\.service <<'EOF' >/dev/null\n(.*?)\nEOF",
        INSTALL,
        re.S,
    )
    assert systemd_unit, "azerothcore.service heredoc not found"
    return systemd_unit.group(1)


def test_systemd_stack_unit_starts_only_database_and_login_server():
    """The world server starts only from the admin app's Start button."""
    starts = [line for line in _stack_unit().splitlines() if line.startswith("ExecStart=")]
    assert starts == ["ExecStart=/usr/bin/docker compose up -d --no-build ac-database ac-authserver"]


def _override_heredoc() -> str:
    match = re.search(r"cat > docker-compose\.override\.yml <<'EOF'\n(.*?)\nEOF\n", INSTALL, re.S)
    assert match, "override heredoc not found"
    return match.group(1)


def test_override_heredoc_turns_off_worldserver_auto_restart():
    """Docker must not start the world server by itself, not even after a
    power cut (unless-stopped would)."""
    block = re.search(r"^  ac-worldserver:\n(.*?)(?=^  \S|\Z)", _override_heredoc(), re.S | re.M)
    assert block, "ac-worldserver block not found in override heredoc"
    assert '    restart: "no"' in block.group(1).splitlines()
    assert _override_heredoc().count("restart:") == 1


def _phase_2_6_restart_probe() -> str:
    phase = INSTALL[INSTALL.index("# PHASE 2.6"):INSTALL.index("# PHASE 3 ")]
    lines = [line for line in phase.splitlines() if line.lstrip().startswith('ws_restart="$(awk')]
    assert len(lines) == 1, "Phase 2.6 must read ac-worldserver's effective restart policy once"
    return lines[0].strip()


@pytest.mark.parametrize(
    ("effective", "expected"),
    [
        ('services:\n  ac-database:\n    restart: unless-stopped\n  ac-worldserver:\n'
         '    image: x\n    restart: "no"\n  ac-zzz:\n    restart: always\n', "no"),
        ('services:\n  ac-database:\n    restart: "no"\n  ac-worldserver:\n'
         '    image: x\n    restart: unless-stopped\n', "unless-stopped"),
        ('services:\n  ac-worldserver:\n    image: x\n  ac-zzz:\n    restart: "no"\n', ""),
        # Compose v5 renders the YAML-reserved word in single quotes.
        ("services:\n  ac-worldserver:\n    restart: 'no'\n", "no"),
    ],
)
def test_phase_2_6_reads_the_worldservers_own_effective_restart_policy(tmp_path, effective, expected):
    import subprocess

    config = tmp_path / "effective.yml"
    config.write_text(effective)
    script = f'COMPOSE_EFFECTIVE={config}\n{_phase_2_6_restart_probe()}\nprintf "%s" "$ws_restart"\n'
    result = subprocess.run(["bash", "-c", script], capture_output=True, text=True, check=True)
    assert result.stdout == expected


def test_phase_2_6_fails_unless_worldserver_restart_is_no():
    phase = INSTALL[INSTALL.index("# PHASE 2.6"):INSTALL.index("# PHASE 3 ")]
    assert 'if [ "$ws_restart" != "no" ]; then' in phase


LOG_CAP_SERVICES = ("ac-database", "ac-worldserver", "ac-authserver", "ac-db-import")


def test_override_heredoc_caps_docker_logs_on_the_four_services():
    yaml = pytest.importorskip("yaml")
    heredoc = _override_heredoc()
    services = yaml.safe_load(heredoc)["services"]
    for name in LOG_CAP_SERVICES:
        assert services[name]["logging"] == {
            "driver": "json-file", "options": {"max-size": "100m", "max-file": "10"}}, name
    assert services["ac-database"]["stop_grace_period"] == "120s"
    for line in ("    logging:", "      driver: json-file", '        max-size: "100m"', '        max-file: "10"'):
        assert heredoc.splitlines().count(line) == 4, line
    phase = INSTALL[INSTALL.index("# PHASE 2.5"):INSTALL.index("# PHASE 2.6")]
    assert 'grep -cFx "$expected" docker-compose.override.yml)" -ne 4' in phase
    assert "grep -qFx '    stop_grace_period: 120s' docker-compose.override.yml" in phase


def _phase_2_6_log_cap_probe() -> str:
    phase = INSTALL[INSTALL.index("# PHASE 2.6"):INSTALL.index("# PHASE 3 ")]
    lines = [line for line in phase.splitlines() if line.lstrip().startswith('log_cap="$(awk')]
    assert len(lines) == 1, "Phase 2.6 must read each service's effective logging once"
    return lines[0].strip()


def test_phase_2_6_checks_the_log_cap_of_the_four_services():
    phase = INSTALL[INSTALL.index("# PHASE 2.6"):INSTALL.index("# PHASE 3 ")]
    assert "for svc in " + " ".join(LOG_CAP_SERVICES) + "; do" in phase
    assert 'if [ "$log_cap" != "json-file 100m 10" ]; then' in phase


EFFECTIVE_LOGGING = (
    "services:\n  ac-database:\n    image: x\n    logging:\n      driver: json-file\n      options:\n"
    "        max-file: \"10\"\n        max-size: 100m\n    restart: unless-stopped\n"
    "  ac-worldserver:\n    logging:\n      driver: json-file\n      options:\n"
    "        max-file: '10'\n        max-size: 200m\n"
    "  ac-authserver:\n    image: y\n"
    "  ac-db-import:\n    logging:\n      driver: local\n  ac-zzz:\n    logging:\n      driver: json-file\n"
)


@pytest.mark.parametrize(("svc", "expected"), [
    ("ac-database", "json-file 100m 10"),
    ("ac-worldserver", "json-file 200m 10"),
    ("ac-authserver", "  "),
    ("ac-db-import", "local  "),
])
def test_phase_2_6_reads_each_services_own_effective_log_cap(tmp_path, svc, expected):
    import subprocess

    config = tmp_path / "effective.yml"
    config.write_text(EFFECTIVE_LOGGING)
    script = f'COMPOSE_EFFECTIVE={config}\nsvc={svc}\n{_phase_2_6_log_cap_probe()}\nprintf "%s" "$log_cap"\n'
    result = subprocess.run(["bash", "-c", script], capture_output=True, text=True, check=True)
    assert result.stdout == expected


def test_phase_2_6_rendered_config_is_removed_on_every_exit_path():
    """The render inlines .env values (and later env_file secrets)."""
    on_exit = re.search(r"^on_exit\(\) \{\n(.*?)^\}", INSTALL, re.S | re.M).group(1)
    clean_exit = re.search(r"^clean_exit\(\) \{\n(.*?)^\}", INSTALL, re.S | re.M).group(1)
    assert "remove_compose_effective" in on_exit and "remove_compose_effective" in clean_exit
    assert clean_exit.index("remove_compose_effective") < clean_exit.index("trap - EXIT")
    assert INSTALL.index('COMPOSE_EFFECTIVE=""') < INSTALL.index("trap on_exit EXIT")
    phase = INSTALL[INSTALL.index("# PHASE 2.6"):INSTALL.index("# PHASE 3 ")]
    assert "Inspect $COMPOSE_EFFECTIVE" not in phase


def test_installer_tells_the_owner_the_world_server_does_not_start_at_boot():
    final = INSTALL[INSTALL.index("# Finalisation"):]
    assert "The world server does not start at boot" in final
    assert "docker compose up -d ac-worldserver" in final


def test_no_script_uses_the_deprecated_docker_stop_time_flag():
    """Docker 28+ deprecates `docker stop --time` (warns, may be dropped);
    `-t` works on every version."""
    scripts = sorted(SCRIPTS.glob("*.sh")) + sorted((SCRIPTS / "lib").glob("*.sh"))
    admin_scripts = SCRIPTS.parent / "wow-server-sp-admin/scripts"
    scripts += sorted(admin_scripts.glob("*.sh")) if admin_scripts.is_dir() else []
    offenders = [
        f"{path.name}:{n}"
        for path in scripts
        for n, line in enumerate(path.read_text().splitlines(), 1)
        if re.search(r"\bstop\b.*--time\b(?!out)", line)
    ]
    assert offenders == []


def test_intentional_shellcheck_cases_are_narrowly_suppressed_and_documented():
    claude = (SCRIPTS.parent / "CLAUDE.md").read_text()

    assert INSTALL.count("# shellcheck disable=SC2001") == 1
    assert INSTALL.count("# shellcheck disable=SC2016") == 1
    assert INSTALL.count("# shellcheck disable=SC2012") == 4
    assert "four `ls modules/mod-…/ | head -10` lines" in claude
    assert "shellcheck scripts/*.sh wow-server-sp-admin/scripts/*.sh" in claude
    assert "narrow local suppressions" in claude


def test_manual_compose_override_guidance_recreates_only_worldserver():
    readme = (SCRIPTS.parent / "README.md").read_text()
    post_install_tuning = INSTALL.split('echo "Post-install tuning:"', 1)[1]
    worldserver_reference = (
        SCRIPTS.parent / "skills/wow-server-sp-gamemaster/references/ref-config-worldserver.md"
    ).read_text()
    manual_override_guidance = worldserver_reference.split("## Where to Edit Config", 1)[1].split(
        "## Key worldserver.conf Settings", 1
    )[0]

    assert "docker compose up -d --force-recreate ac-worldserver" in readme
    assert "docker compose up -d --force-recreate ac-worldserver" in post_install_tuning
    assert "docker compose restart ac-worldserver" not in post_install_tuning
    assert "docker compose up -d --force-recreate ac-worldserver" in manual_override_guidance
    assert "docker compose restart ac-worldserver" not in manual_override_guidance
    assert "docker logs --tail 50 ac-worldserver" in manual_override_guidance
    assert "Confirm the logs include `WORLD: World Initialized`." in manual_override_guidance


def test_installer_profile_default_and_installation_reference_stay_aligned():
    reference = (SCRIPTS.parent / "skills/wow-server-sp-gamemaster/references/ref-installation.md").read_text()

    assert 'AC_PLAYERBOTS_MIN_RANDOM_BOTS:-1500' in INSTALL
    assert 'Random bot count (1-2000, applied to both MIN and MAX)" 1 2000 1500' in INSTALL
    assert "Server XP rate (x1, x3, x5, or x7)" in reference
    assert "Playerbot count (default: 1500)" in reference


def test_capacity_warning_override_is_documented():
    readme = (SCRIPTS.parent / "README.md").read_text()
    reference = (SCRIPTS.parent / "skills/wow-server-sp-gamemaster/references/ref-installation.md").read_text()

    assert "--allow-capacity-warnings" in readme
    assert "--allow-capacity-warnings" in reference


def test_capacity_metric_test_seams_are_not_available_to_production_installs():
    assert "INSTALLER_TEST_OPT_FREE_KIB" not in INSTALL
    assert "INSTALLER_TEST_MEM_TOTAL_KIB" not in INSTALL
    assert "INSTALLER_TEST_ASSUME_INTERACTIVE" not in INSTALL


def test_phase1_pins_upstream_revisions_and_applies_local_patches():
    assert 'source "${SCRIPT_SOURCE_DIR}/lib/upstream-versions.sh"' in INSTALL
    phase1 = INSTALL[INSTALL.index('"ZhengPeiRu21/mod-individual-progression"'):INSTALL.index("# VERIFY Phase 1")]
    assert "pin_upstream_checkouts" in phase1


def test_upstream_versions_file_pins_full_shas():
    versions = (Path(__file__).resolve().parents[1] / "upstream-versions.env").read_text()
    for key in ("AC_CORE_REV", "MOD_PLAYERBOTS_REV", "MOD_AHBOT_REV", "MOD_IP_REV", "MOD_OLLAMA_CHAT_REV"):
        value = next(l.split("=", 1)[1] for l in versions.splitlines() if l.startswith(key + "="))
        assert len(value) == 40 and all(c in "0123456789abcdef" for c in value), key


def test_upstream_versions_file_pins_mod_ollama_chat():
    versions = (Path(__file__).resolve().parents[1] / "upstream-versions.env").read_text().splitlines()
    assert "MOD_OLLAMA_CHAT_REPO=https://github.com/DustinHendrickson/mod-ollama-chat.git" in versions
    assert "MOD_OLLAMA_CHAT_BRANCH=main" in versions
    assert "MOD_OLLAMA_CHAT_REV=c60bdf99f60278664e2c2bf7f0ea86a0d44b1fd4" in versions
    keys = [line.split("=", 1)[0] for line in versions if "=" in line and not line.startswith("#")]
    assert keys.index("MOD_OLLAMA_CHAT_REPO") == keys.index("MOD_IP_REV") + 1


def test_phase1_clones_mod_ollama_chat_before_pinning():
    phase1 = INSTALL[INSTALL.index('banner "1" "Clone AzerothCore + modules"'):INSTALL.index('mark_phase_complete "1"')]
    clone = phase1.index('"https://github.com/DustinHendrickson/mod-ollama-chat.git"')
    assert phase1.index("pin_upstream_checkouts") > clone
    assert '"${STACK_DIR}/modules/mod-ollama-chat"' in phase1
    assert '"DustinHendrickson/mod-ollama-chat"' in phase1
    assert '"main"' in phase1[clone:clone + 120]
    assert "    ls modules/mod-ollama-chat/ | head -10\n" in phase1


def test_phase_3_1_seeds_the_mod_ollama_chat_conf():
    phase31 = INSTALL[INSTALL.index('should_run_phase "3.1"'):INSTALL.index('mark_phase_complete "3.1"')]
    assert re.search(r'required_templates=\([^)]*"mod_ollama_chat\.conf\.dist"', phase31)
    find = re.search(r"done < <\(find ([^\n]*)\\", phase31).group(1).split()
    assert find == ["modules/mod-playerbots", "modules/mod-ah-bot-plus", "modules/mod-individual-progression",
                    "modules/mod-ollama-chat"]
    assert 'echo "  modules/mod-ollama-chat/**/conf/*.conf.dist"' in phase31
    assert "ls configs/modules/mod_ollama_chat.conf.dist" in phase31
    assert "ls configs/modules/mod_ollama_chat.conf\n" in phase31


def test_adopt_requires_all_four_modules():
    adopt = INSTALL[INSTALL.index("VERIFY 2.3: Playerbots custom SQL cleanup") - 3000:
                    INSTALL.index("VERIFY 2.3: Playerbots custom SQL cleanup")]
    for module in ("mod-playerbots", "mod-ah-bot-plus", "mod-individual-progression", "mod-ollama-chat"):
        assert f'[ -d "$STACK_DIR/modules/{module}" ]' in adopt, module
    assert "All four modules present" in adopt


def test_no_pre_rename_playerbots_names_remain():
    verify = (Path(__file__).resolve().parents[1] / "verify-azerothcore.sh").read_text()
    for text in (INSTALL, verify):
        assert "AC_AI_PLAYERBOT_" not in text
        assert "AiPlayerbot." not in text
    assert 'PLAYERBOT_COUNT="${AC_PLAYERBOTS_MIN_RANDOM_BOTS:-1500}"' in INSTALL


# --- Live-tuned settings are the fresh-install defaults (2026-12-20) ---------
# The owner tuned these in the admin app (docker-compose.admin.yml) after the
# install; a fresh install now writes them into docker-compose.override.yml.

LIVE_TUNED_DEFAULTS = {
    # mod-playerbots activation (changed from the earlier installer values)
    "AC_PLAYERBOTS_BOT_ACTIVE_ALONE": "10",
    "AC_PLAYERBOTS_DISABLED_WITHOUT_REAL_PLAYER": "0",
    "AC_PLAYERBOTS_BOT_ACTIVE_ALONE_FORCE_WHEN_IN_GUILD": "1",
    "AC_RESPAWN_DYNAMIC_RATE_CREATURE": "15",
    # mod-playerbots behaviour
    "AC_PLAYERBOTS_BOT_ACTIVE_ALONE_SMART_SCALE_DIFF_LIMITFLOOR": "70",
    "AC_PLAYERBOTS_ITERATIONS_PER_TICK": "20",
    "AC_PLAYERBOTS_REACT_DELAY": "50",
    "AC_PLAYERBOTS_GLOBAL_COOLDOWN": "300",
    "AC_PLAYERBOTS_DISABLE_DEATH_KNIGHT_LOGIN": "1",
    "AC_PLAYERBOTS_RANDOM_BOT_MAX_LEVEL": "60",
    "AC_PLAYERBOTS_RANDOM_BOT_MIN_LEVEL_CHANCE": "0.05",
    "AC_PLAYERBOTS_RANDOM_BOT_MAX_LEVEL_CHANCE": "0.05",
    "AC_PLAYERBOTS_RANDOM_BOT_XPRATE": "0.1",
    "AC_PLAYERBOTS_USE_GROUND_MOUNT_AT_MIN_LEVEL": "40",
    "AC_PLAYERBOTS_USE_FAST_GROUND_MOUNT_AT_MIN_LEVEL": "60",
    "AC_PLAYERBOTS_USE_FLY_MOUNT_AT_MIN_LEVEL": "70",
    "AC_PLAYERBOTS_RPG_STATUS_PROB_WEIGHT_OUTDOOR_PVP": "20",
    "AC_PLAYERBOTS_RPG_STATUS_PROB_WEIGHT_TRAVEL_FLIGHT": "0",
    # core worldserver
    "AC_ALL_FLIGHT_PATHS": "1",
    "AC_MIN_DUAL_SPEC_LEVEL": "30",
    "AC_NO_RESET_TALENTS_COST": "1",
    "AC_BATTLEGROUND_CAST_DESERTER": "0",
    "AC_BATTLEGROUND_GIVE_XPFOR_KILLS": "1",
    "AC_DUNGEON_FINDER_CAST_DESERTER": "0",
    "AC_DUNGEON_FINDER_DUNGEON_SELECTION_COOLDOWN": "45",
    "AC_DUNGEON_FINDER_OPTIONS_MASK": "5",
    "AC_PLAYER_SAVE_STATS_MIN_LEVEL": "1",
    "AC_RESPAWN_DYNAMIC_MINIMUM_CREATURE": "90",
    # mod-individual-progression
    "AC_INDIVIDUAL_PROGRESSION_ENFORCE_GROUP_RULES": "1",
    "AC_INDIVIDUAL_PROGRESSION_BOT_ACCOUNTS_MAX_LEVEL": "60",
    "AC_INDIVIDUAL_PROGRESSION_VANILLA_POWER_ADJUSTMENT": "0.6",
    "AC_INDIVIDUAL_PROGRESSION_VANILLA_HEALING_ADJUSTMENT": "0.5",
    "AC_INDIVIDUAL_PROGRESSION_TBCPOWER_ADJUSTMENT": "0.6",
    "AC_INDIVIDUAL_PROGRESSION_TBCHEALING_ADJUSTMENT": "0.5",
    **{f"AC_INDIVIDUAL_PROGRESSION_VANILLA_PVP_KILL_REQUIREMENT_RANK_{rank}": kills for rank, kills in (
        (2, "150"), (3, "200"), (4, "250"), (5, "300"), (6, "400"), (7, "500"), (8, "650"),
        (9, "750"), (10, "850"), (11, "1000"), (12, "1500"), (13, "2000"), (14, "2500"))},
}

# What the x5 XP-rate profile (the prompt's default) writes beyond the 12 base
# rates: exactly the live server's values.
LIVE_XP5_EXTRAS = {
    "AC_RATE_XP_PET": "5",
    "AC_RATE_XP_BATTLEGROUND_KILL_AB": "5",
    "AC_RATE_XP_BATTLEGROUND_KILL_AV": "3",
    "AC_RATE_XP_BATTLEGROUND_KILL_EOTS": "5",
    "AC_RATE_XP_BATTLEGROUND_KILL_IC": "5",
    "AC_RATE_XP_BATTLEGROUND_KILL_SOTA": "5",
    "AC_RATE_XP_BATTLEGROUND_KILL_WSG": "5",
    "AC_RATE_XP_BATTLEGROUND_BONUS": "5",
    "AC_RATE_XP_QUEST_DF": "3",
    "AC_RATE_REWARD_QUEST_MONEY": "3",
    "AC_RATE_REWARD_BONUS_MONEY": "3",
    "AC_RATE_REPUTATION_GAIN_AB": "3",
    "AC_RATE_REPUTATION_GAIN_WSG": "3",
}


def test_fresh_install_writes_the_live_tuned_settings():
    yaml = pytest.importorskip("yaml")
    env = yaml.safe_load(_override_heredoc())["services"]["ac-worldserver"]["environment"]
    assert {key: env.get(key) for key in LIVE_TUNED_DEFAULTS} == LIVE_TUNED_DEFAULTS
    # AI chat is the one live setting a fresh install keeps off: it needs the
    # owner's API key file first.
    assert env["AC_OLLAMA_CHAT_ENABLE"] == "0"


def test_live_tuned_settings_are_in_every_sync_point():
    """Phase 2.5 asserts the exact line; Phase 2.6, both managed_vars lists and
    Check 8 name the key (test_managed_static_env_var_lists_stay_in_sync keeps
    those equal)."""
    phase25 = INSTALL[INSTALL.index("# PHASE 2.5"):INSTALL.index("# PHASE 2.6")]
    asserted = phase25[phase25.index("for expected in \\\n        \"      AC_PLAYERBOTS_DATABASE_INFO"):]
    for key, value in LIVE_TUNED_DEFAULTS.items():
        assert f"'      {key}: \"{value}\"'" in asserted, key
        assert key in _array(INSTALL, r"local managed_vars"), key
    expected = _array(VERIFY, r"(?<![A-Z_])OVERRIDE_EXPECTED")
    assert set(LIVE_TUNED_DEFAULTS) <= expected


def _xp_functions() -> str:
    def body(name: str) -> str:
        start = INSTALL.index(f"{name}() {{")
        return INSTALL[start:INSTALL.index("\n}\n", start) + 3]

    keys = INSTALL[INSTALL.index("XP_RATE_EXTRA_KEYS=("):]
    keys = keys[:keys.index("\n)\n") + 3]
    names = ("escape_regex_metachars", "validate_xp_rate_choice", "xp_rate_values",
             "xp_rate_extra_overrides", "insert_xp_rate_overrides_into_compose",
             "verify_xp_rate_overrides_in_compose")
    return keys + "\n".join(body(name) for name in names)


def _xp_block(tmp_path, rate: str) -> tuple[str, subprocess.CompletedProcess]:
    override = tmp_path / f"override-{rate}.yml"
    override.write_text("    environment:\n      # ----- progression rate overrides -----\n")
    script = (_xp_functions() + f'\nSERVER_XP_RATE={rate}\n'
              f'insert_xp_rate_overrides_into_compose {override}\n'
              f'verify_xp_rate_overrides_in_compose {override}\n')
    result = subprocess.run(["bash", "-c", script], capture_output=True, text=True)
    return override.read_text(), result



@pytest.mark.parametrize(("rate", "expected"), [
    ("x5", LIVE_XP5_EXTRAS),
    ("x3", {"AC_RATE_XP_PET": "3", "AC_RATE_XP_BATTLEGROUND_KILL_AV": "3", "AC_RATE_XP_QUEST_DF": "3",
            "AC_RATE_REWARD_QUEST_MONEY": "2", "AC_RATE_REPUTATION_GAIN_WSG": "3"}),
    ("x7", {"AC_RATE_XP_PET": "7", "AC_RATE_XP_BATTLEGROUND_KILL_AV": "5", "AC_RATE_XP_QUEST_DF": "5",
            "AC_RATE_REWARD_QUEST_MONEY": "3", "AC_RATE_REPUTATION_GAIN_WSG": "5"}),
])
def test_xp_rate_prompt_writes_the_extra_rates_and_x5_matches_the_live_server(tmp_path, rate, expected):
    yaml = pytest.importorskip("yaml")
    text, result = _xp_block(tmp_path, rate)
    assert result.returncode == 0, result.stdout + result.stderr
    env = yaml.safe_load(text)["environment"]
    assert {key: env.get(key) for key in expected} == expected
    assert len(env) == 12 + len(LIVE_XP5_EXTRAS)


def test_xp_rate_x1_writes_no_rates_at_all(tmp_path):
    text, result = _xp_block(tmp_path, "x1")
    assert result.returncode == 0, result.stdout + result.stderr
    assert "AC_" not in text


def test_xp_rate_extra_keys_match_in_installer_and_verifier():
    install_keys = _array(INSTALL, r"XP_RATE_EXTRA_KEYS")
    assert install_keys == set(LIVE_XP5_EXTRAS)
    assert _array(VERIFY, r"XP_EXTRA_KEYS") == install_keys
