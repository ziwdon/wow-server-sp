import os
import re
import shlex
import shutil
import stat
import subprocess
from pathlib import Path

import pytest


SCRIPTS_DIR = Path("/src") if Path("/src/verify-azerothcore.sh").is_file() else Path(__file__).resolve().parents[1]
VERIFY_SH = SCRIPTS_DIR / "verify-azerothcore.sh"


def _executable(path: Path, body: str) -> None:
    path.write_text(body)
    path.chmod(path.stat().st_mode | stat.S_IXUSR)


def _stack(tmp_path: Path) -> Path:
    stack = tmp_path / "stack"
    (stack / "logs").mkdir(parents=True)
    (stack / "backups").mkdir()
    (stack / "configs" / "mysql").mkdir(parents=True)
    (stack / "configs" / "modules").mkdir()
    stack.joinpath(".env").write_text(
        "DOCKER_DB_ROOT_PASSWORD=test\n"
        "DOCKER_DB_EXTERNAL_PORT=127.0.0.1:3306\n"
        "DOCKER_SOAP_EXTERNAL_PORT=127.0.0.1:7878\n"
        "DOCKER_AUTH_EXTERNAL_PORT=100.64.0.5:3724\n"
        "DOCKER_WORLD_EXTERNAL_PORT=100.64.0.5:8085\n"
    )
    stack.joinpath("logs", "Server.log").write_text("WORLD: World Initialized\n")
    stack.joinpath("logs", "Errors.log").write_text("")
    stack.joinpath("configs", "mysql", "custom.cnf").write_text(
        "innodb_buffer_pool_size = 1G\ninnodb_buffer_pool_instances = 1\n"
    )
    stack.joinpath("configs", "modules", "mod_ahbot.conf").write_text("AuctionHouseBot.GUIDs = 1\n")
    stack.joinpath("configs", "modules", "playerbots.conf").write_text("# seeded\n")
    stack.joinpath("docker-compose.override.yml").write_text("services: {}\n")
    _executable(stack / "backup.sh", "#!/bin/sh\nexit 0\n")
    return stack


def _stubs(tmp_path: Path, *, ss_output: str = "", include_tailscale: bool = True) -> Path:
    bind = tmp_path / "bin"
    bind.mkdir(exist_ok=True)
    _executable(bind / "docker", """#!/bin/bash
printf 'docker %s\\n' "$*" >> "${VERIFY_CALL_LOG:-/dev/null}"
case "$1" in
  inspect)
    last="${@: -1}"
    case "$*" in
      *Config.Env*) printf '%b' "${FAKE_WS_ENV:-}" ;;
      *ExitCode*) echo 0 ;;
      *StartedAt*) echo "${FAKE_STARTED_AT:-2026-07-12T00:00:00Z}" ;;
      *LogConfig*) echo "${FAKE_LOG_CONFIG:-json-file 100m 10}" ;;
      *State.Status*) case " ${FAKE_NOT_RUNNING:-} " in *" $last "*) echo exited ;; *) echo "${FAKE_WS_STATUS:-running}" ;; esac ;;
      *) echo "${FAKE_WS_STATUS:-running}" ;;
    esac ;;
  exec) case "$*" in
    *"ac-worldserver env") printf '%b' "${FAKE_EXEC_ENV:-}" ;;
    *localAddress*) echo "${FAKE_REALM_LOCAL:-}" ;;
    *data-version*) echo "INSTALLED_VERSION=${FAKE_CLIENT_DATA:-v20.0}" ;;
    *worldserver.conf*) printf '%s\\n' "${FAKE_LOADED_CONF-Playerbots.Enabled = 1}" ;;
  esac; exit 0 ;;
  logs) printf '%b' "${FAKE_BOOT_LOG:-WORLD: World Initialized\\n}" ;;
  compose) exit 0 ;;
  images) exit 0 ;;
esac
""")
    if include_tailscale:
        _executable(bind / "tailscale", "#!/bin/sh\necho 100.64.0.5\n")
    _executable(bind / "crontab", "#!/bin/sh\necho '0 3 * * * /opt/stacks/azerothcore/backup.sh'\n")
    _executable(bind / "ss", f"#!/bin/sh\nprintf '%s\\n' {shlex.quote(ss_output)}\n")
    _executable(bind / "systemctl", "#!/bin/sh\nexit 0\n")
    for command in ("awk", "cut", "date", "find", "grep", "gzip", "head", "ls", "paste", "python3", "sed", "sort", "stat", "tail", "tar", "tr", "wc"):
        target = shutil.which(command)
        assert target, f"test prerequisite missing: {command}"
        if not (bind / command).exists():
            (bind / command).symlink_to(target)
    # Tools added for the deployed-backup.sh comparison; git may be absent.
    for command in ("cmp", "sha256sum", "git", "dirname"):
        target = shutil.which(command)
        if target and not (bind / command).exists():
            (bind / command).symlink_to(target)
    return bind


def _run(stack: Path, bind: Path, verify_sh: Path = VERIFY_SH, **extra_env: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        ["/bin/bash", str(verify_sh)],
        env={
            **os.environ,
            "STACK_DIR": str(stack),
            "PATH": str(bind),
            "VERIFY_CALL_LOG": str(bind.parent / "calls.log"),
            **extra_env,
        },
        capture_output=True,
        text=True,
    )


def _assert_complete_summary(result: subprocess.CompletedProcess[str]) -> None:
    assert "TOTAL:" in result.stdout
    counted = result.stdout.count("[OK]") + result.stdout.count("[FAIL]")
    reported = int(result.stdout.rsplit("TOTAL: ", 1)[1].split()[0])
    assert reported == counted


def test_missing_required_env_key_reports_failure_and_summary(tmp_path):
    stack = _stack(tmp_path)
    stack.joinpath(".env").write_text("DOCKER_DB_ROOT_PASSWORD=test\n")
    result = _run(stack, _stubs(tmp_path))

    assert result.returncode == 1
    assert ".env is missing required DOCKER_AUTH_EXTERNAL_PORT" in result.stdout
    assert "unbound variable" not in result.stderr
    _assert_complete_summary(result)


def test_failure_paths_accumulate_through_malformed_bindings_and_missing_tools(tmp_path):
    stack = _stack(tmp_path)
    stack.joinpath(".env").write_text(
        "DOCKER_DB_ROOT_PASSWORD=\n"
        "DOCKER_DB_EXTERNAL_PORT=127.0.0.1:3306\n"
        "DOCKER_SOAP_EXTERNAL_PORT=not-an-address\n"
        "DOCKER_AUTH_EXTERNAL_PORT=100.64.0.5:3724\n"
        "DOCKER_WORLD_EXTERNAL_PORT=100.64.0.5:8085\n"
    )
    bind = _stubs(
        tmp_path,
        ss_output="State Recv-Q Send-Q Local Address:Port Peer Address:Port\nLISTEN 0 0 0.0.0.0:3306 0.0.0.0:*",
        include_tailscale=False,
    )

    result = _run(stack, bind)

    assert result.returncode == 1
    assert ".env is missing required DOCKER_DB_ROOT_PASSWORD" in result.stdout
    assert "tailscale binary not installed" in result.stdout
    assert "SOAP .env value is malformed (no addr:port): 'not-an-address'" in result.stdout
    assert "Port 3306 (MySQL) listening on unexpected scope: 0.0.0.0" in result.stdout
    assert "RESULT: FAIL" in result.stdout
    _assert_complete_summary(result)
    assert "docker inspect --format={{.State.Status}} ac-database" in (tmp_path / "calls.log").read_text()


def test_running_worldserver_without_current_boot_readiness_fails(tmp_path):
    stack = _stack(tmp_path)
    stack.joinpath("logs", "Server.log").write_text("booting\n")
    result = _run(stack, _stubs(tmp_path))

    assert result.returncode == 1
    assert "ac-worldserver has not reached World Initialized" in result.stdout
    _assert_complete_summary(result)


@pytest.mark.parametrize("backup_setup", ["missing_dir", "empty", "corrupt"])
def test_general_verification_does_not_read_or_require_backup_archives(tmp_path, backup_setup):
    control_stack = _stack(tmp_path / "control")
    control = _run(control_stack, _stubs(tmp_path / "control"))

    stack = _stack(tmp_path / "case")
    if backup_setup == "missing_dir":
        shutil.rmtree(stack / "backups")
    elif backup_setup == "corrupt":
        (stack / "backups" / "azerothcore-backup-daily-corrupt.tar.gz").write_bytes(b"not gzip")

    bind = _stubs(tmp_path / "case")
    python_log = tmp_path / "python.log"
    real_python = shutil.which("python3")
    assert real_python
    (bind / "python3").unlink()
    _executable(
        bind / "python3",
        f"#!/bin/sh\nprintf '%s\\n' \"$*\" >> \"$VERIFY_PYTHON_LOG\"\nexec {real_python} \"$@\"\n",
    )

    result = _run(stack, bind, VERIFY_PYTHON_LOG=str(python_log))

    assert result.returncode == control.returncode
    assert result.stdout.count("[FAIL]") == control.stdout.count("[FAIL]")
    assert "fresh complete canonical archive" not in result.stdout
    assert not python_log.exists() or str(stack / "backups") not in python_log.read_text()
    _assert_complete_summary(result)


def test_actionable_errors_log_fails_but_known_graveyard_noise_is_advisory(tmp_path):
    stack = _stack(tmp_path)
    errors = stack / "logs" / "Errors.log"
    errors.write_text("[ERROR] database connection lost\n")
    failed = _run(stack, _stubs(tmp_path))
    assert "Errors.log has actionable runtime errors" in failed.stdout
    _assert_complete_summary(failed)

    errors.write_text(
        "Table `graveyard_zone` incomplete: Zone 2037 Team 0 does not have a linked graveyard\n"
    )
    advisory = _run(stack, _stubs(tmp_path))
    assert "only known harmless warnings (graveyard-zone)" in advisory.stdout
    _assert_complete_summary(advisory)


EMPTY_POOL_LINE = (
    "Pool Id 1072 is empty (has no creatures, no gameobjects, no quests and no valid child pools). "
    "The pool will not be spawned.\n"
)
GRAVEYARD_LINE = "Table `graveyard_zone` incomplete: Zone 2037 Team 0 does not have a linked graveyard\n"


def _errors_log_lines(result: subprocess.CompletedProcess[str]) -> list[str]:
    return [line for line in result.stdout.splitlines() if "Errors.log" in line]


def test_empty_pool_warning_alone_is_advisory_not_a_failure(tmp_path):
    stack = _stack(tmp_path)
    stack.joinpath("logs", "Errors.log").write_text(EMPTY_POOL_LINE * 2)

    result = _run(stack, _stubs(tmp_path))

    lines = _errors_log_lines(result)
    assert any(line.startswith("[INFO]") and "empty-pool-1072" in line for line in lines), lines
    assert not any(line.startswith("[FAIL]") for line in lines), lines
    assert "Errors.log has actionable runtime errors" not in result.stdout
    _assert_complete_summary(result)


def test_empty_pool_plus_graveyard_warnings_are_both_advisory(tmp_path):
    stack = _stack(tmp_path)
    stack.joinpath("logs", "Errors.log").write_text(EMPTY_POOL_LINE + GRAVEYARD_LINE)

    result = _run(stack, _stubs(tmp_path))

    lines = _errors_log_lines(result)
    assert any(
        line.startswith("[INFO]") and "(graveyard-zone, empty-pool-1072)" in line for line in lines
    ), lines
    assert not any(line.startswith("[FAIL]") for line in lines), lines
    _assert_complete_summary(result)


def test_empty_pool_warning_does_not_hide_other_errors(tmp_path):
    stack = _stack(tmp_path)
    errors = stack / "logs" / "Errors.log"
    errors.write_text(EMPTY_POOL_LINE + "[ERROR] database connection lost\n")

    mixed = _run(stack, _stubs(tmp_path))
    assert "[FAIL] Errors.log has actionable runtime errors" in mixed.stdout
    _assert_complete_summary(mixed)

    # A near-miss pool line (different wording / trailing text) is NOT allow-listed.
    errors.write_text(EMPTY_POOL_LINE.rstrip("\n") + " Extra unexpected text.\n")
    near_miss = _run(stack, _stubs(tmp_path))
    assert "[FAIL] Errors.log has actionable runtime errors" in near_miss.stdout

    errors.write_text(EMPTY_POOL_LINE.replace("1072", "1073"))
    other_pool = _run(stack, _stubs(tmp_path))
    assert "[FAIL] Errors.log has actionable runtime errors" in other_pool.stdout

    errors.write_text("Pool Id abc is empty (has no creatures, no gameobjects, no quests and no valid child pools). The pool will not be spawned.\n")
    non_numeric = _run(stack, _stubs(tmp_path))
    assert "[FAIL] Errors.log has actionable runtime errors" in non_numeric.stdout


SMART_TALK_16878_LINE = (
    "SmartScript::ProcessAction: SMART_ACTION_TALK: EntryOrGuid 16878 SourceType 0 EventType 61 "
    "TargetType 7 using non-existent Text id 0 for talker 29264, ignored.\n"
)


def test_known_smart_talk_16878_with_empty_pool_is_advisory(tmp_path):
    stack = _stack(tmp_path)
    stack.joinpath("logs", "Errors.log").write_text(
        SMART_TALK_16878_LINE * 3 + EMPTY_POOL_LINE + SMART_TALK_16878_LINE.replace("29264", "19668")
    )

    result = _run(stack, _stubs(tmp_path))

    lines = _errors_log_lines(result)
    assert any(
        line.startswith("[INFO]") and "(empty-pool-1072, smart-talk-16878)" in line for line in lines
    ), lines
    assert not any(line.startswith("[FAIL]") for line in lines), lines
    _assert_complete_summary(result)


def test_other_smart_talk_lines_stay_actionable(tmp_path):
    stack = _stack(tmp_path)
    errors = stack / "logs" / "Errors.log"
    for line in (
        SMART_TALK_16878_LINE.replace("EntryOrGuid 16878", "EntryOrGuid 17000"),
        SMART_TALK_16878_LINE.replace("Text id 0", "Text id 2"),
        SMART_TALK_16878_LINE.replace("TargetType 7", "TargetType 1"),
    ):
        errors.write_text(line)
        result = _run(stack, _stubs(tmp_path))
        assert "[FAIL] Errors.log has actionable runtime errors" in result.stdout, line


def test_blank_only_errors_log_is_not_reported_as_known_warnings(tmp_path):
    stack = _stack(tmp_path)
    stack.joinpath("logs", "Errors.log").write_text("\n\n")

    result = _run(stack, _stubs(tmp_path))

    lines = _errors_log_lines(result)
    assert any(line.startswith("[OK]") for line in lines), lines
    assert not any("known harmless" in line for line in lines), lines


def test_errors_log_advisory_flag_downgrades_actionable_errors(tmp_path):
    stack = _stack(tmp_path)
    errors = stack / "logs" / "Errors.log"
    # A graveyard-family line the single whitelist pattern does not match — would
    # fail by default, but the admin verify/redeploy path sets the advisory flag.
    errors.write_text(
        "GetClosestGraveyard: unable to find zoneId and areaId for map 1 coords (-26.6, 368.7, 98.4)\n"
    )

    strict = _run(stack, _stubs(tmp_path))
    assert "Errors.log has actionable runtime errors" in strict.stdout

    advisory = _run(stack, _stubs(tmp_path), VERIFY_ERRORS_LOG_ADVISORY="1")
    assert "Errors.log has actionable runtime errors" not in advisory.stdout
    assert "treated as advisory" in advisory.stdout
    _assert_complete_summary(advisory)


LAN_OVERRIDE = (
    "services:\n"
    "  ac-worldserver:\n    ports:\n      - \"192.168.0.11:8085:8085\"\n"
    "  ac-authserver:\n    ports:\n      - \"192.168.0.11:3724:3724\"\n"
)
LAN_SS = (
    "State Recv-Q Send-Q Local Address:Port Peer Address:Port\n"
    "LISTEN 0 0 100.64.0.5:3724 0.0.0.0:*\n"
    "LISTEN 0 0 192.168.0.11:3724 0.0.0.0:*\n"
    "LISTEN 0 0 100.64.0.5:8085 0.0.0.0:*\n"
    "LISTEN 0 0 192.168.0.11:8085 0.0.0.0:*"
)


def test_lan_play_bind_is_an_expected_listener_and_realmlist_local_address_is_checked(tmp_path):
    stack = _stack(tmp_path)
    stack.joinpath("docker-compose.override.yml").write_text(LAN_OVERRIDE)
    bind = _stubs(tmp_path, ss_output=LAN_SS)
    _executable(bind / "ip", "#!/bin/sh\nprintf '2: enp2s0    inet 192.168.0.11/24 scope global enp2s0\\n'\n")
    _executable(bind / "sysctl", "#!/bin/sh\necho 1\n")

    good = _run(stack, bind, FAKE_REALM_LOCAL="192.168.0.11")
    assert "[OK] Realmlist localAddress (192.168.0.11) matches the LAN bind" in good.stdout
    assert "Port 3724 (authserver) listening only on expected scope: 100.64.0.5 192.168.0.11" in good.stdout
    assert "Port 8085 (worldserver) listening only on expected scope: 100.64.0.5 192.168.0.11" in good.stdout
    assert "LAN IP 192.168.0.11 is assigned locally" in good.stdout
    assert "net.ipv4.ip_nonlocal_bind=1" in good.stdout

    stale = _run(stack, bind, FAKE_REALM_LOCAL="127.0.0.1")
    assert "Realmlist localAddress '127.0.0.1' != LAN bind '192.168.0.11'" in stale.stdout
    _assert_complete_summary(stale)


def test_lan_play_missing_lan_ip_is_advisory(tmp_path):
    stack = _stack(tmp_path)
    stack.joinpath("docker-compose.override.yml").write_text(LAN_OVERRIDE)
    bind = _stubs(tmp_path, ss_output=LAN_SS)
    _executable(bind / "ip", "#!/bin/sh\nexit 0\n")

    result = _run(stack, bind, FAKE_REALM_LOCAL="192.168.0.11")

    assert "[INFO] LAN IP 192.168.0.11 is not assigned to this host -- LAN play unavailable" in result.stdout
    assert "[INFO] net.ipv4.ip_nonlocal_bind is not 1" in result.stdout
    assert "Realmlist localAddress '" not in result.stdout


def test_lan_play_off_placeholder_allows_loopback_listener_without_realm_check(tmp_path):
    stack = _stack(tmp_path)
    stack.joinpath("docker-compose.override.yml").write_text(LAN_OVERRIDE.replace("192.168.0.11", "127.0.0.1"))
    bind = _stubs(tmp_path, ss_output=LAN_SS.replace("192.168.0.11", "127.0.0.1"))

    result = _run(stack, bind)

    assert "Port 3724 (authserver) listening only on expected scope: 100.64.0.5 127.0.0.1" in result.stdout
    assert "Realmlist localAddress" not in result.stdout
    assert "LAN IP" not in result.stdout


def test_deployed_backup_script_must_match_the_repository(tmp_path):
    stack, bind = _stack(tmp_path), _stubs(tmp_path)
    stale = _run(stack, bind)
    assert "[FAIL] deployed backup.sh differs from scripts/backup.sh" in stale.stdout
    shutil.copy(SCRIPTS_DIR / "backup.sh", stack / "backup.sh")
    fresh = _run(stack, bind)
    assert "[OK] deployed backup.sh matches scripts/backup.sh" in fresh.stdout


def test_verifier_without_a_repository_backup_script_says_it_cannot_compare(tmp_path):
    stack, bind = _stack(tmp_path), _stubs(tmp_path)
    lonely = tmp_path / "lonely" / "verify-azerothcore.sh"
    lonely.parent.mkdir()
    shutil.copy(VERIFY_SH, lonely)
    result = _run(stack, bind, lonely)
    assert "[INFO] cannot compare deployed backup.sh (no scripts/backup.sh next to the verifier)" in result.stdout
    assert "deployed backup.sh differs" not in result.stdout


def test_legacy_playerbots_conf_keys_fail(tmp_path):
    stack, bind = _stack(tmp_path), _stubs(tmp_path)
    (stack / "configs" / "modules" / "playerbots.conf").write_text("AiPlayerbot.Enabled = 1\n")
    r = _run(stack, bind)
    assert "still uses the pre-rename AiPlayerbot.* keys" in r.stdout


def test_admin_overlay_var_without_a_loaded_key_fails(tmp_path):
    stack, bind = _stack(tmp_path), _stubs(tmp_path)
    (stack / "docker-compose.admin.yml").write_text(
        "services:\n  ac-worldserver:\n    environment:\n      AC_AI_PLAYERBOT_ENABLED: '1'\n")
    r = _run(stack, bind)
    assert "docker-compose.admin.yml sets AC_AI_PLAYERBOT_ENABLED, which no loaded config key reads" in r.stdout


BOOT_HITS = ("> Config: Missing property Playerbots.Enabled in config file\n"
             "mmap tile 0001 was built with generator v19, expected v20\nWORLD: World Initialized\n")


def test_missing_property_and_stale_mmaps_in_the_current_boots_server_log_fail(tmp_path):
    stack, bind = _stack(tmp_path), _stubs(tmp_path)
    (stack / "logs" / "Server.log").write_text(BOOT_HITS)
    r = _run(stack, bind)
    assert "[FAIL] 1 'Missing property' warning(s) this boot" in r.stdout
    assert "Missing property Playerbots.Enabled" in r.stdout
    assert "[FAIL] 1 mmap generator-version error(s) this boot" in r.stdout
    assert "docker logs" not in (tmp_path / "calls.log").read_text()


def test_a_clean_server_log_passes_even_when_the_docker_log_has_old_hits(tmp_path):
    # A rotated json-file log is not this boot's evidence; Server.log is.
    stack, bind = _stack(tmp_path), _stubs(tmp_path)
    r = _run(stack, bind, FAKE_BOOT_LOG=BOOT_HITS.replace("\n", "\\n"))
    assert "[OK] no 'Missing property' config warnings this boot" in r.stdout
    assert "[OK] no mmap generator-version errors this boot" in r.stdout
    assert "Server.log not from this boot" not in r.stdout


def test_a_stale_server_log_falls_back_to_docker_logs_since_the_start(tmp_path):
    stack, bind = _stack(tmp_path), _stubs(tmp_path)
    os.utime(stack / "logs" / "Server.log", (1_700_000_000, 1_700_000_000))  # 2023: before the start
    r = _run(stack, bind, FAKE_BOOT_LOG=BOOT_HITS.replace("\n", "\\n"))
    assert "[INFO] Server.log not from this boot" in r.stdout
    assert "[FAIL] 1 'Missing property' warning(s) this boot" in r.stdout
    assert "[FAIL] 1 mmap generator-version error(s) this boot" in r.stdout
    assert "docker logs --since 2026-07-12T00:00:00Z ac-worldserver" in (tmp_path / "calls.log").read_text()


def test_a_missing_server_log_falls_back_to_docker_logs(tmp_path):
    stack, bind = _stack(tmp_path), _stubs(tmp_path)
    (stack / "logs" / "Server.log").unlink()
    r = _run(stack, bind, FAKE_BOOT_LOG="WORLD: World Initialized\\n")
    assert "[INFO] Server.log missing; Check 25 read docker logs" in r.stdout
    assert "[OK] no 'Missing property' config warnings this boot" in r.stdout


def test_running_containers_must_carry_the_docker_log_cap(tmp_path):
    stack, bind = _stack(tmp_path), _stubs(tmp_path)
    r = _run(stack, bind)
    for name in ("ac-worldserver", "ac-authserver", "ac-database"):
        assert f"[OK] {name} logs are capped (json-file, 10 x 100m)" in r.stdout
    assert "{{.HostConfig.LogConfig.Type}} {{index .HostConfig.LogConfig.Config \"max-size\"}} " \
        "{{index .HostConfig.LogConfig.Config \"max-file\"}}" in (tmp_path / "calls.log").read_text()


def test_an_uncapped_container_log_fails(tmp_path):
    stack, bind = _stack(tmp_path), _stubs(tmp_path)
    r = _run(stack, bind, FAKE_LOG_CONFIG="json-file <no value> <no value>")
    assert "[FAIL] ac-database log config is 'json-file <no value> <no value>', expected 'json-file 100m 10'" in r.stdout
    assert r.returncode == 1
    _assert_complete_summary(r)


def test_the_log_cap_check_skips_a_container_that_is_not_running(tmp_path):
    stack, bind = _stack(tmp_path), _stubs(tmp_path)
    r = _run(stack, bind, FAKE_NOT_RUNNING="ac-authserver", FAKE_LOG_CONFIG="local")
    assert "[INFO] Docker log cap of ac-authserver not checked (not running)" in r.stdout
    assert "[FAIL] ac-authserver log config" not in r.stdout
    assert "[FAIL] ac-worldserver log config is 'local'" in r.stdout


def test_client_data_version_must_match_the_pin(tmp_path):
    stack, bind = _stack(tmp_path), _stubs(tmp_path)
    r = _run(stack, bind, FAKE_CLIENT_DATA="v19")
    assert "client data is v19, pinned v20.0" in r.stdout


def test_unpinned_checkouts_fail(tmp_path):
    stack, bind = _stack(tmp_path), _stubs(tmp_path)
    r = _run(stack, bind)
    versions = (Path(__file__).resolve().parents[1] / "upstream-versions.env").read_text()
    core_rev = next(line.split("=", 1)[1] for line in versions.splitlines() if line.startswith("AC_CORE_REV="))
    assert f"pinned {core_rev[:12]}" in r.stdout


def _pinned_revs() -> dict[str, str]:
    versions = (Path(__file__).resolve().parents[1] / "upstream-versions.env").read_text()
    return dict(line.split("=", 1) for line in versions.splitlines() if "=" in line and not line.startswith("#"))


def _fake_git_heads(stack: Path, bind: Path, heads: dict[str, str]) -> None:
    """Replace git with a stub answering `git -C DIR ... rev-parse HEAD` from DIR/.fake-head."""
    for rel, rev in heads.items():
        (stack / rel).mkdir(parents=True, exist_ok=True)
        (stack / rel / ".fake-head").write_text(rev + "\n")
    (bind / "git").unlink(missing_ok=True)
    _executable(bind / "git", """#!/bin/bash
if [ "$1" = -C ] && [[ " $* " == *" rev-parse HEAD "* ]] && [ -f "$2/.fake-head" ]; then read -r head < "$2/.fake-head"; echo "$head"; exit 0; fi
exit 1
""")


FIVE_DIRS = {
    ".": "AC_CORE_REV", "modules/mod-playerbots": "MOD_PLAYERBOTS_REV", "modules/mod-ah-bot-plus": "MOD_AHBOT_REV",
    "modules/mod-individual-progression": "MOD_IP_REV", "modules/mod-ollama-chat": "MOD_OLLAMA_CHAT_REV",
}


def test_check_24_passes_five_checkouts_at_their_pins(tmp_path):
    stack, bind = _stack(tmp_path), _stubs(tmp_path)
    pins = _pinned_revs()
    _fake_git_heads(stack, bind, {rel: pins[key] for rel, key in FIVE_DIRS.items()})
    r = _run(stack, bind)
    for label, key in (("core", "AC_CORE_REV"), ("mod-playerbots", "MOD_PLAYERBOTS_REV"),
                       ("mod-ah-bot-plus", "MOD_AHBOT_REV"),
                       ("mod-individual-progression", "MOD_IP_REV"), ("mod-ollama-chat", "MOD_OLLAMA_CHAT_REV")):
        assert f"[OK] {label} at pinned revision {pins[key][:12]}" in r.stdout, label
    assert "not installed (run the upgrade cutover)" not in r.stdout


def test_check_24_fails_clearly_on_a_four_repo_stack_without_mod_ollama_chat(tmp_path):
    stack, bind = _stack(tmp_path), _stubs(tmp_path)
    pins = _pinned_revs()
    _fake_git_heads(stack, bind, {rel: pins[key] for rel, key in FIVE_DIRS.items() if "ollama" not in rel})
    r = _run(stack, bind)
    assert "[FAIL] mod-ollama-chat: not installed (run the upgrade cutover)" in r.stdout
    assert "mod-ollama-chat is at" not in r.stdout
    assert f"[OK] mod-individual-progression at pinned revision {pins['MOD_IP_REV'][:12]}" in r.stdout
    # Check 26 still runs after it (the load succeeded).
    assert "client data v20.0 matches the pin" in r.stdout
    _assert_complete_summary(r)


def test_check_24_reports_an_empty_mod_ollama_chat_dir_as_an_unknown_head(tmp_path):
    stack, bind = _stack(tmp_path), _stubs(tmp_path)
    (stack / "modules" / "mod-ollama-chat").mkdir(parents=True)
    r = _run(stack, bind)
    assert "[FAIL] mod-ollama-chat is at unknown" in r.stdout


AI_SECRET = "sk-ant-test-SECRET"
AI_GEN_401 = "[Ollama Chat] Generation failed (model 'claude-haiku-5-5', 812ms): HTTP 401: invalid x-api-key"
AI_CRED = (
    "[Ollama Chat] The provider rejected the credentials (HTTP 401). Check that OllamaChat.ApiKey is a valid "
    "key for this provider and that OllamaChat.ApiKeyHeader (if set) is the header it expects."
)
AI_GEN_429 = "[Ollama Chat] Generation failed (model 'claude-haiku-5-5', 140ms): HTTP 429: slow down"
AI_POST = "[Ollama Chat] HTTP POST to api.anthropic.com:443/v1/messages failed: Could not establish connection"
AI_GEN_CONN = "[Ollama Chat] Generation failed (model 'claude-haiku-5-5', 10004ms): Could not establish connection"
AI_ENV_ON = f"PATH=/usr/bin\\nAC_OLLAMA_CHAT_API_KEY={AI_SECRET}\\nAC_OLLAMA_CHAT_ENABLE=1\\n"


def _ai_stack(tmp_path: Path, *, installed=True, key=True, log_lines=(), conf=None) -> Path:
    stack = _stack(tmp_path)
    if installed:
        (stack / "modules" / "mod-ollama-chat").mkdir(parents=True)
    if key:
        (stack / "secrets").mkdir()
        (stack / "secrets" / "ollama-chat.env").write_text(f"AC_OLLAMA_CHAT_API_KEY={AI_SECRET}\n")
    if conf is not None:
        (stack / "configs" / "modules" / "mod_ollama_chat.conf").write_text(conf)
    (stack / "logs" / "Server.log").write_text("".join(f"{line}\n" for line in ("WORLD: World Initialized", *log_lines)))
    return stack


def _ai_lines(result: subprocess.CompletedProcess[str]) -> list[str]:
    """Check 28's status line(s); the key-file permission line is separate."""
    return [line for line in result.stdout.splitlines() if "AI chat" in line and "AI chat key file" not in line]


@pytest.mark.parametrize(
    "setup,env,expected",
    [
        ({"installed": False}, {}, "[INFO] AI chat: not installed"),
        ({}, {"FAKE_WS_ENV": f"AC_OLLAMA_CHAT_API_KEY={AI_SECRET}\\nAC_OLLAMA_CHAT_ENABLE=0\\n"}, "[INFO] AI chat: off"),
        ({"conf": "OllamaChat.Enable = 0\n"}, {"FAKE_WS_ENV": f"AC_OLLAMA_CHAT_API_KEY={AI_SECRET}\\n"}, "[INFO] AI chat: off"),
        ({"key": False}, {"FAKE_WS_ENV": AI_ENV_ON}, "[INFO] AI chat: on, key file missing"),
        ({}, {"FAKE_WS_ENV": AI_ENV_ON}, "[INFO] AI chat: on, no failures this boot"),
        (
            {"log_lines": (AI_GEN_401, AI_CRED, AI_GEN_429)},
            {"FAKE_WS_ENV": AI_ENV_ON},
            "[INFO] AI chat: on, 2 failures this boot, last: spend limit or rate limit (HTTP 429)",
        ),
        (
            {"log_lines": (AI_GEN_401, AI_CRED)},
            {"FAKE_WS_ENV": AI_ENV_ON},
            "[INFO] AI chat: on, 1 failure this boot, last: key rejected (HTTP 401)",
        ),
        (
            {"log_lines": (AI_POST, AI_GEN_CONN)},
            {"FAKE_WS_ENV": AI_ENV_ON},
            "[INFO] AI chat: on, 1 failure this boot, last: network error",
        ),
        (
            {"log_lines": (AI_GEN_401,)},
            {"FAKE_WS_ENV": AI_ENV_ON, "FAKE_WS_STATUS": "exited"},
            "[INFO] AI chat: status unknown (world server not running)",
        ),
    ],
)
def test_ai_chat_status_is_one_info_line(tmp_path, setup, env, expected):
    stack = _ai_stack(tmp_path, **setup)
    result = _run(stack, _stubs(tmp_path), **env)
    assert _ai_lines(result) == [expected]
    _assert_complete_summary(result)


def test_ai_chat_unreadable_server_log_is_status_unknown(tmp_path):
    stack = _ai_stack(tmp_path)
    (stack / "logs" / "Server.log").unlink()
    (stack / "logs" / "Server.log").mkdir()
    result = _run(stack, _stubs(tmp_path), FAKE_WS_ENV=AI_ENV_ON)
    assert _ai_lines(result) == ["[INFO] AI chat: status unknown (Server.log unreadable)"]


def test_ai_chat_line_never_fails_and_never_prints_the_key_or_a_provider_message(tmp_path):
    # Same stack shape (module installed, key file present), no failure lines.
    control = _run(_ai_stack(tmp_path / "control"), _stubs(tmp_path / "control"), FAKE_WS_ENV=AI_ENV_ON)
    stack = _ai_stack(
        tmp_path / "case",
        log_lines=(AI_GEN_401, AI_CRED, f"[Ollama Chat] Delivery exception: {AI_SECRET}"),
    )
    result = _run(stack, _stubs(tmp_path / "case"), FAKE_WS_ENV=AI_ENV_ON)
    assert _ai_lines(result) == ["[INFO] AI chat: on, 2 failures this boot, last: network error"]
    assert result.stdout.count("[FAIL]") == control.stdout.count("[FAIL]")
    assert result.returncode == control.returncode
    for text in (result.stdout, result.stderr):
        assert AI_SECRET not in text
        assert "invalid x-api-key" not in text
        assert "[Ollama Chat]" not in text
    _assert_complete_summary(result)


# AI chat installer settings (Check 8 / Check 12), key-file permissions, redaction.

def _installer_override() -> str:
    install = (VERIFY_SH.parent / "install-azerothcore.sh").read_text()
    return re.search(r"cat > docker-compose\.override\.yml <<'EOF'\n(.*?)\nEOF\n", install, re.S).group(1) + "\n"


AI_CHAT_VARS = (
    "AC_OLLAMA_CHAT_ENABLE", "AC_OLLAMA_CHAT_PROVIDER", "AC_OLLAMA_CHAT_URL", "AC_OLLAMA_CHAT_MODEL",
    "AC_OLLAMA_CHAT_TEMPERATURE", "AC_OLLAMA_CHAT_THINK_MODE", "AC_OLLAMA_CHAT_PLAYER_REPLY_CHANCE_CHANNEL",
    "AC_OLLAMA_CHAT_PLAYER_REPLY_CHANCE_GUILD", "AC_OLLAMA_CHAT_MAX_CONCURRENT_QUERIES",
    "AC_OLLAMA_CHAT_RATE_LIMIT_GLOBAL_PER_MINUTE", "AC_OLLAMA_CHAT_BUFF_ENABLE",
    "AC_PLAYERBOTS_ENABLE_BROADCASTS", "AC_PLAYERBOTS_RANDOM_BOT_TALK", "AC_PLAYERBOTS_RANDOM_BOT_SUGGEST_DUNGEONS",
    "AC_OLLAMA_CHAT_ENABLE_WHISPER_REPLIES",
    "AC_OLLAMA_CHAT_DISABLE_REPLIES_IN_COMBAT",
    "AC_OLLAMA_CHAT_BLACKLIST_COMMANDS",
    "AC_OLLAMA_CHAT_ENABLE_RPPERSONALITIES",
    "AC_OLLAMA_CHAT_WORKER_THREADS",
    "AC_OLLAMA_CHAT_RANDOM_CHATTER_REAL_PLAYER_DISTANCE",
    "AC_OLLAMA_CHAT_NUM_PREDICT",
    "AC_OLLAMA_CHAT_HTTP_TIMEOUT_SECONDS",
    "AC_OLLAMA_CHAT_ENABLE_CHAT_BOT_SNAPSHOT_TEMPLATE",
    "AC_OLLAMA_CHAT_MAX_CONVERSATION_HISTORY",
    "AC_OLLAMA_CHAT_MEMORY_HISTORY_TOKEN_LIMIT",
    "AC_OLLAMA_CHAT_EVENT_TYPE_GOT_ITEM__CHANCE",
    "AC_PLAYERBOTS_GUILD_REPLIES_RATE",
)
AI_CHAT_CONF = (
    "OllamaChat.Enable = 1\nOllamaChat.Provider = ollama\nOllamaChat.Url = x\nOllamaChat.Model = m\n"
    "OllamaChat.Temperature = 0.8\nOllamaChat.ThinkMode = auto\nOllamaChat.PlayerReplyChance.Channel = 60\n"
    "OllamaChat.PlayerReplyChance.Guild = 70\nOllamaChat.MaxConcurrentQueries = 0\n"
    "OllamaChat.RateLimit.GlobalPerMinute = 40\nOllamaChat.Buff.Enable = 1\nOllamaChat.ApiKey =\n"
    "Playerbots.EnableBroadcasts = 1\nPlayerbots.RandomBotTalk = 1\nPlayerbots.RandomBotSuggestDungeons = 1\n"
    "OllamaChat.EnableWhisperReplies = 7\n"
    "OllamaChat.DisableRepliesInCombat = 7\n"
    "OllamaChat.BlacklistCommands = 7\n"
    "OllamaChat.EnableRPPersonalities = 7\n"
    "OllamaChat.WorkerThreads = 7\n"
    "OllamaChat.RandomChatterRealPlayerDistance = 7\n"
    "OllamaChat.NumPredict = 7\n"
    "OllamaChat.HttpTimeoutSeconds = 7\n"
    "OllamaChat.EnableChatBotSnapshotTemplate = 7\n"
    "OllamaChat.MaxConversationHistory = 7\n"
    "OllamaChat.Memory.HistoryTokenLimit = 7\n"
    "OllamaChat.EventTypeGotItem_Chance = 7\n"
    "Playerbots.GuildRepliesRate = 7\n"
)


def _chat_fail_lines(result) -> list[str]:
    return [line for line in result.stdout.splitlines()
            if line.startswith("[FAIL]") and any(var in line for var in AI_CHAT_VARS)]


def test_chat_settings_are_not_expected_on_a_stack_without_the_module(tmp_path):
    stack, bind = _stack(tmp_path), _stubs(tmp_path)
    r = _run(stack, bind)
    assert _chat_fail_lines(r) == []
    assert "OLLAMA_CHAT_ENV_FILE" not in r.stdout


def test_chat_settings_are_required_once_the_module_is_installed(tmp_path):
    stack, bind = _stack(tmp_path), _stubs(tmp_path)
    (stack / "modules" / "mod-ollama-chat").mkdir(parents=True)
    r = _run(stack, bind)
    fails = _chat_fail_lines(r)
    assert any(line.startswith("[FAIL] docker-compose.override.yml missing line:")
               and line.endswith(' AC_OLLAMA_CHAT_ENABLE: "0"') for line in fails), fails
    assert "[FAIL] AC env var missing from ac-worldserver environment: AC_PLAYERBOTS_RANDOM_BOT_TALK" in fails
    assert any("OLLAMA_CHAT_ENV_FILE" in line for line in r.stdout.splitlines() if line.startswith("[FAIL]"))
    _assert_complete_summary(r)


def test_chat_settings_pass_on_an_installed_stack_and_never_print_the_key(tmp_path):
    stack, bind = _stack(tmp_path), _stubs(tmp_path)
    (stack / "modules" / "mod-ollama-chat").mkdir(parents=True)
    stack.joinpath("docker-compose.override.yml").write_text(_installer_override())
    stack.joinpath("docker-compose.admin.yml").write_text(
        f"services:\n  ac-worldserver:\n    environment:\n      AC_OLLAMA_CHAT_ENABLE: '1'\n"
        f"      AC_OLLAMA_CHAT_API_KEY: '{AI_SECRET}'\n")
    env = "".join(f"{var}=1\\n" for var in AI_CHAT_VARS) + f"AC_OLLAMA_CHAT_API_KEY={AI_SECRET}\\n"
    r = _run(stack, bind, FAKE_EXEC_ENV=env, FAKE_LOADED_CONF=AI_CHAT_CONF)
    assert _chat_fail_lines(r) == []
    assert "[OK] AC env var maps to OllamaChat.Enable: AC_OLLAMA_CHAT_ENABLE" in r.stdout
    assert "[OK] AC env var maps to Playerbots.RandomBotTalk: AC_PLAYERBOTS_RANDOM_BOT_TALK" in r.stdout
    assert "OLLAMA_CHAT_ENV_FILE" not in "".join(line for line in r.stdout.splitlines() if "[FAIL]" in line)
    for text in (r.stdout, r.stderr):
        assert AI_SECRET not in text


def _key_lines(result) -> list[str]:
    return [line for line in result.stdout.splitlines() if "AI chat key file" in line]


def test_key_file_permissions_are_reported_as_info_only(tmp_path):
    stack = _ai_stack(tmp_path)
    (stack / "secrets").chmod(0o700)
    (stack / "secrets" / "ollama-chat.env").chmod(0o600)
    r = _run(stack, _stubs(tmp_path), FAKE_WS_ENV=AI_ENV_ON)
    assert len(_key_lines(r)) == 1 and _key_lines(r)[0].startswith("[INFO] AI chat key file: ok (mode 600, owner ")
    assert AI_SECRET not in r.stdout + r.stderr


def test_key_file_with_loose_permissions_needs_attention_but_never_fails(tmp_path):
    good = _ai_stack(tmp_path / "good")
    (good / "secrets").chmod(0o700)
    (good / "secrets" / "ollama-chat.env").chmod(0o600)
    control = _run(good, _stubs(tmp_path / "good"), FAKE_WS_ENV=AI_ENV_ON)
    stack = _ai_stack(tmp_path / "loose")
    (stack / "secrets" / "ollama-chat.env").chmod(0o644)
    (stack / "secrets").chmod(0o755)
    r = _run(stack, _stubs(tmp_path / "loose"), FAKE_WS_ENV=AI_ENV_ON)
    assert _key_lines(r) == ["[INFO] AI chat key file: needs attention: mode 644 (want 600); secrets/ mode 755 (want 700)"]
    assert r.stdout.count("[FAIL]") == control.stdout.count("[FAIL]")
    assert AI_SECRET not in r.stdout + r.stderr


def test_key_file_absent_reports_only_a_loose_secrets_dir(tmp_path):
    stack = _ai_stack(tmp_path, key=False)
    (stack / "secrets").mkdir(mode=0o755)
    (stack / "secrets").chmod(0o755)
    r = _run(stack, _stubs(tmp_path), FAKE_WS_ENV=AI_ENV_ON)
    assert _key_lines(r) == ["[INFO] AI chat key file: absent; secrets/ mode 755 (want 700)"]


@pytest.mark.parametrize("content, note", [
    (f'AC_OLLAMA_CHAT_API_KEY="{AI_SECRET}\n', "line 1 is malformed (want one line AC_OLLAMA_CHAT_API_KEY=<key>: "
                                               "no quotes, no spaces)"),
    (f"AC_OLLAMA_CHAT_API_KEY={AI_SECRET}\nAC_OLLAMA_CHAT_API_KEY={AI_SECRET}\n",
     "has more than one AC_OLLAMA_CHAT_API_KEY= line"),
])
def test_a_malformed_key_file_needs_attention_but_never_fails_and_is_never_printed(tmp_path, content, note):
    good = _ai_stack(tmp_path / "good")
    (good / "secrets").chmod(0o700)
    (good / "secrets" / "ollama-chat.env").chmod(0o600)
    control = _run(good, _stubs(tmp_path / "good"), FAKE_WS_ENV=AI_ENV_ON)
    stack = _ai_stack(tmp_path / "bad")
    (stack / "secrets").chmod(0o700)
    (stack / "secrets" / "ollama-chat.env").write_text(content)
    (stack / "secrets" / "ollama-chat.env").chmod(0o600)
    r = _run(stack, _stubs(tmp_path / "bad"), FAKE_WS_ENV=AI_ENV_ON)
    lines = _key_lines(r)
    assert len(lines) == 1 and lines[0].startswith("[INFO] AI chat key file: needs attention: ") and note in lines[0], lines
    assert r.stdout.count("[FAIL]") == control.stdout.count("[FAIL]")
    assert r.returncode == control.returncode
    assert AI_SECRET not in r.stdout + r.stderr


def test_a_spend_cap_400_is_reported_as_spend_limit(tmp_path):
    line = ("[Ollama Chat] Generation failed (model 'claude-haiku-5-5', 85ms): HTTP 400: Your credit balance "
            "is too low to access the Anthropic API.")
    stack = _ai_stack(tmp_path, log_lines=(line,))
    r = _run(stack, _stubs(tmp_path), FAKE_WS_ENV=AI_ENV_ON)
    assert _ai_lines(r) == ["[INFO] AI chat: on, 1 failure this boot, last: spend limit or rate limit (HTTP 400)"]
    assert "credit balance" not in r.stdout


# Live-tuned installer defaults (2026-12-20): Check 8 accepts a key that
# docker-compose.admin.yml sets instead (the last Compose layer wins), so a
# server tuned in the admin app before they became defaults passes untouched.

TUNED_CHANGED = {  # key: (value before 2026-12-20, installer value now)
    "AC_PLAYERBOTS_BOT_ACTIVE_ALONE": ("0", "10"),
    "AC_PLAYERBOTS_DISABLED_WITHOUT_REAL_PLAYER": ("1", "0"),
    "AC_PLAYERBOTS_BOT_ACTIVE_ALONE_FORCE_WHEN_IN_GUILD": ("0", "1"),
    "AC_RESPAWN_DYNAMIC_RATE_CREATURE": ("10", "15"),
}
TUNED_NEW = ("AC_ALL_FLIGHT_PATHS", "AC_PLAYERBOTS_REACT_DELAY", "AC_PLAYER_SAVE_STATS_MIN_LEVEL",
             "AC_INDIVIDUAL_PROGRESSION_VANILLA_PVP_KILL_REQUIREMENT_RANK_14",
             "AC_RESPAWN_DYNAMIC_MINIMUM_CREATURE")


def _pre_tuning_override() -> str:
    """The installer override as a server installed before 2026-12-20 has it:
    old values for the four changed keys, none of the new ones."""
    lines = []
    for line in _installer_override().splitlines():
        key = line.strip().split(":", 1)[0]
        if key in TUNED_CHANGED:
            old, new = TUNED_CHANGED[key]
            assert line.endswith(f'"{new}"'), line
            line = line[: -len(f'"{new}"')] + f'"{old}"'
        elif key in TUNED_NEW:
            continue
        lines.append(line)
    return "\n".join(lines) + "\n"


def _check8_fails(result) -> list[str]:
    return [line for line in result.stdout.splitlines()
            if line.startswith("[FAIL] docker-compose.override.yml missing line:")]


def test_check_8_passes_the_installer_override_as_written(tmp_path):
    stack, bind = _stack(tmp_path), _stubs(tmp_path)
    stack.joinpath("docker-compose.override.yml").write_text(_installer_override())
    r = _run(stack, bind)
    assert _check8_fails(r) == []
    assert re.search(r"\[OK\] docker-compose.override.yml has all \d+ expected static AC_\* lines$", r.stdout, re.M)


def test_check_8_accepts_tuned_settings_that_the_admin_overlay_sets(tmp_path):
    stack, bind = _stack(tmp_path), _stubs(tmp_path)
    stack.joinpath("docker-compose.override.yml").write_text(_pre_tuning_override())
    admin = "".join(f"      {key}: '{new}'\n" for key, (_, new) in TUNED_CHANGED.items())
    admin += "".join(f"      {key}: '1'\n" for key in TUNED_NEW)
    stack.joinpath("docker-compose.admin.yml").write_text(
        "services:\n  ac-worldserver:\n    environment:\n" + admin)
    r = _run(stack, bind)
    assert _check8_fails(r) == []
    count = len(TUNED_CHANGED) + len(TUNED_NEW)
    assert f"({count} of them set by docker-compose.admin.yml instead)" in r.stdout


def test_check_8_still_fails_a_tuned_line_that_neither_layer_sets(tmp_path):
    stack, bind = _stack(tmp_path), _stubs(tmp_path)
    stack.joinpath("docker-compose.override.yml").write_text(_pre_tuning_override())
    stack.joinpath("docker-compose.admin.yml").write_text(
        "services:\n  ac-worldserver:\n    environment:\n      AC_ALL_FLIGHT_PATHS: '1'\n")
    r = _run(stack, bind)
    fails = _check8_fails(r)
    assert not any("AC_ALL_FLIGHT_PATHS" in line for line in fails)
    assert any(line.endswith(' AC_PLAYERBOTS_REACT_DELAY: "50"') for line in fails), fails
    assert any(line.endswith(' AC_PLAYERBOTS_BOT_ACTIVE_ALONE: "10"') for line in fails), fails
    _assert_complete_summary(r)


XP_BASE = ("AC_RATE_XP_QUEST", "AC_RATE_XP_KILL", "AC_RATE_XP_EXPLORE", "AC_RATE_DROP_MONEY",
           "AC_RATE_REPUTATION_GAIN", "AC_RATE_SKILL_DISCOVERY", "AC_RATE_DROP_ITEM_NORMAL",
           "AC_RATE_DROP_ITEM_UNCOMMON", "AC_SKILL_GAIN_CRAFTING", "AC_SKILL_GAIN_GATHERING",
           "AC_SKILL_GAIN_WEAPON", "AC_SKILL_GAIN_DEFENSE")
XP_EXTRA = ("AC_RATE_XP_PET", "AC_RATE_XP_BATTLEGROUND_KILL_AB", "AC_RATE_XP_BATTLEGROUND_KILL_AV",
            "AC_RATE_XP_BATTLEGROUND_KILL_EOTS", "AC_RATE_XP_BATTLEGROUND_KILL_IC",
            "AC_RATE_XP_BATTLEGROUND_KILL_SOTA", "AC_RATE_XP_BATTLEGROUND_KILL_WSG",
            "AC_RATE_XP_BATTLEGROUND_BONUS", "AC_RATE_XP_QUEST_DF", "AC_RATE_REWARD_QUEST_MONEY",
            "AC_RATE_REWARD_BONUS_MONEY", "AC_RATE_REPUTATION_GAIN_AB", "AC_RATE_REPUTATION_GAIN_WSG")


def _env_block(keys) -> str:
    return "".join(f'      {key}: "3"\n' for key in keys)


def _xp_stack(tmp_path, override_keys, admin_keys=()) -> subprocess.CompletedProcess[str]:
    stack, bind = _stack(tmp_path), _stubs(tmp_path)
    stack.joinpath("docker-compose.override.yml").write_text(
        "services:\n  ac-worldserver:\n    environment:\n" + _env_block(override_keys))
    if admin_keys:
        stack.joinpath("docker-compose.admin.yml").write_text(
            "services:\n  ac-worldserver:\n    environment:\n" + _env_block(admin_keys))
    return _run(stack, bind)


def _xp_extra_lines(result) -> list[str]:
    return [line for line in result.stdout.splitlines() if "xtra XP rate overrides" in line]


@pytest.mark.parametrize(("override_keys", "admin_keys", "expected"), [
    (XP_BASE + XP_EXTRA, (), "[OK] All 13 extra XP rate overrides present (pet, battleground, Dungeon Finder, money)"),
    (XP_BASE, XP_EXTRA, "[OK] No extra XP rate overrides in docker-compose.override.yml (x1 mode, or installed before 2026-12-20; 13 set by docker-compose.admin.yml)"),
    # The owner may set any subset in the admin overlay.
    (XP_BASE, XP_EXTRA[:3], "[OK] No extra XP rate overrides in docker-compose.override.yml (x1 mode, or installed before 2026-12-20; 3 set by docker-compose.admin.yml)"),
    ((), XP_EXTRA[:1], "[OK] No extra XP rate overrides in docker-compose.override.yml (x1 mode, or installed before 2026-12-20; 1 set by docker-compose.admin.yml)"),
    (XP_BASE, (), "[OK] No extra XP rate overrides in docker-compose.override.yml (x1 mode, or installed before 2026-12-20; 0 set by docker-compose.admin.yml)"),
    ((), (), "[OK] No extra XP rate overrides in docker-compose.override.yml (x1 mode, or installed before 2026-12-20; 0 set by docker-compose.admin.yml)"),
    (XP_BASE + XP_EXTRA[:5], (), "[FAIL] Extra XP rate overrides in partial state: 5 of 13 present (install writes all-or-nothing)"),
    (XP_EXTRA, (), "[FAIL] Extra XP rate overrides (pet/battleground/Dungeon Finder/money) in docker-compose.override.yml without the 12 base XP rates (install writes them only for non-x1)"),
    (XP_BASE + XP_EXTRA + XP_EXTRA[:1], (), "[FAIL] Extra XP rate overrides have duplicate keys in docker-compose.override.yml: AC_RATE_XP_PET:2"),
])
def test_check_9_extra_xp_rates_are_all_or_nothing(tmp_path, override_keys, admin_keys, expected):
    r = _xp_stack(tmp_path, override_keys, admin_keys)
    assert _xp_extra_lines(r) == [expected]


def test_check_12_expects_the_extra_xp_rates_in_the_container_once_present(tmp_path):
    r = _xp_stack(tmp_path, XP_BASE, XP_EXTRA)
    assert "[FAIL] AC env var missing from ac-worldserver environment: AC_RATE_XP_PET" in r.stdout
    r = _xp_stack(tmp_path / "none", XP_BASE)
    assert "AC_RATE_XP_PET" not in r.stdout
    r = _xp_stack(tmp_path / "subset", XP_BASE, XP_EXTRA[:1])
    assert "[FAIL] AC env var missing from ac-worldserver environment: AC_RATE_XP_PET" in r.stdout
    assert "AC_RATE_XP_BATTLEGROUND_KILL_AB" not in r.stdout
