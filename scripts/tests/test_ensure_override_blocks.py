"""ensure-override-blocks.sh: installer-owned blocks added to a live override."""

import os
import re
import stat
import subprocess
from pathlib import Path

import pytest

yaml = pytest.importorskip("yaml")

SCRIPTS_DIR = Path("/src") if Path("/src/ensure-override-blocks.sh").is_file() else Path(__file__).resolve().parents[1]
ENSURE = SCRIPTS_DIR / "ensure-override-blocks.sh"
INSTALL = SCRIPTS_DIR / "install-azerothcore.sh"

ROOT_GUARD = (
    'if [ "${EUID:-$(id -u)}" -eq 0 ]; then\n'
    '    echo "ERROR: do not run as root; the override must stay owned by your user." >&2\n'
    '    exit 1\n'
    'fi\n'
)

# The shape of a live override written by the Phase 2.5 heredoc before the log
# cap (prompt answers substituted, XP rates inserted, LAN IP set).
OLD_OVERRIDE = """\
# AzerothCore + mod-playerbots + mod-ah-bot-plus override
# Applies automatically on top of docker-compose.yml — no -f flag needed

services:

  # NOTE: The upstream docker-compose.yml already sets explicit container_name
  # values on every service, so we do NOT need to set them here.

  ac-database:
    volumes:
      - ./data/mysql:/var/lib/mysql
      - ./configs/mysql/custom.cnf:/etc/mysql/conf.d/custom.cnf:ro

  ac-worldserver:
    # Starts only on request (the admin app's Start button).
    restart: "no"
    ports:
      # Direct-LAN play (optional LAN_IP prompt).
      - "192.168.0.11:8085:8085"
    volumes:
      - ./modules:/azerothcore/modules:ro
      - ./configs/modules:/azerothcore/env/dist/etc/modules:rw
      - ./logs:/azerothcore/env/dist/logs:rw
    environment:
      # ----- mod-playerbots -----
      AC_PLAYERBOTS_DATABASE_INFO: "ac-database;3306;root;${DOCKER_DB_ROOT_PASSWORD:-password};acore_playerbots"
      AC_PLAYERBOTS_ENABLED: "1"
      AC_PLAYERBOTS_MIN_RANDOM_BOTS: "1500"
      AC_PLAYERBOTS_MAX_RANDOM_BOTS: "1500"

      # Conservative performance settings.
      AC_MAP_UPDATE_THREADS: "4"
      AC_AUCTION_HOUSE_BOT_ENABLE_SELLER: "true"
      AC_GAME_TYPE: "0"
      AC_RESPAWN_DYNAMIC_RATE_GAME_OBJECT: "20"

      # ----- progression rate overrides -----
      AC_RATE_XP_KILL: "3"
      AC_RATE_XP_QUEST: "3"

  ac-authserver:
    ports:
      # Direct-LAN play -- see the ac-worldserver ports note above.
      - "192.168.0.11:3724:3724"

  ac-db-import:
    volumes:
      - ./data/sql/custom/db_characters:/azerothcore/data/sql/custom/db_characters:ro
      - ./data/sql/custom/db_world:/azerothcore/data/sql/custom/db_world:ro
      - ./data/sql/custom/db_auth:/azerothcore/data/sql/custom/db_auth:ro
"""
LOG_SERVICES = ("ac-database", "ac-worldserver", "ac-authserver", "ac-db-import")
CAP = {"driver": "json-file", "options": {"max-size": "100m", "max-file": "10"}}


def _script(tmp_path: Path) -> Path:
    """The script without its root guard (the sandbox runs tests as root)."""
    text = ENSURE.read_text()
    assert ROOT_GUARD in text
    script = tmp_path / "ensure-override-blocks.sh"
    if not script.exists():
        script.write_text(text.replace(ROOT_GUARD, "", 1))
    return script


def _stack(tmp_path: Path, text: str = OLD_OVERRIDE) -> Path:
    stack = tmp_path / "stack"
    stack.mkdir(exist_ok=True)
    (stack / "docker-compose.override.yml").write_text(text)
    return stack


def _run(tmp_path: Path, stack: Path, *args: str, backup: bool = True) -> subprocess.CompletedProcess[str]:
    extra = ["--backup-dir", str(tmp_path / "backup")] if backup else []
    return subprocess.run(
        ["bash", str(_script(tmp_path)), "--stack-dir", str(stack), *extra, *args],
        capture_output=True, text=True, timeout=30,
    )


def _override(stack: Path) -> Path:
    return stack / "docker-compose.override.yml"


def _services(stack: Path) -> dict:
    return yaml.safe_load(_override(stack).read_text())["services"]


def test_adds_logging_to_the_four_services_and_a_grace_period_to_the_database(tmp_path):
    stack = _stack(tmp_path)
    inode = _override(stack).stat().st_ino
    r = _run(tmp_path, stack, "--logging")
    assert r.returncode == 0, r.stdout + r.stderr
    services = _services(stack)
    for name in LOG_SERVICES:
        assert services[name]["logging"] == CAP, name
    assert services["ac-database"]["stop_grace_period"] == "120s"
    assert all("stop_grace_period" not in services[name] for name in LOG_SERVICES[1:])
    assert _override(stack).stat().st_ino == inode  # rewritten in place
    lines = _override(stack).read_text().splitlines()
    for name in LOG_SERVICES:  # right under the service header, indent +2
        assert lines[lines.index(f"  {name}:") + 1] in ("    logging:", "    stop_grace_period: 120s")


def test_a_second_run_is_byte_identical(tmp_path):
    stack = _stack(tmp_path)
    assert _run(tmp_path, stack, "--logging", "--env-file", "ac-worldserver=./secrets/x.env",
                "--env", "AC_X=1").returncode == 0
    first = _override(stack).read_bytes()
    r = _run(tmp_path, stack, "--logging", "--env-file", "ac-worldserver=./secrets/x.env", "--env", "AC_X=1")
    assert r.returncode == 0, r.stdout + r.stderr
    assert _override(stack).read_bytes() == first
    assert "nothing to do" in r.stdout
    assert _override(stack).read_text().count("logging:") == 4
    assert _override(stack).read_text().count("env_file:") == 1


def test_result_parses_and_keeps_every_pre_existing_key_and_value(tmp_path):
    stack = _stack(tmp_path)
    before = yaml.safe_load(OLD_OVERRIDE)
    r = _run(tmp_path, stack, "--logging", "--env-file", "ac-worldserver=${OLLAMA_CHAT_ENV_FILE:-./secrets/a.env}",
             "--env", "AC_OLLAMA_CHAT_URL=https://api.anthropic.com/v1/messages")
    assert r.returncode == 0, r.stdout + r.stderr
    after = yaml.safe_load(_override(stack).read_text())
    added = {"logging", "stop_grace_period", "env_file"}
    assert after.keys() == before.keys()
    for name, service in before["services"].items():
        assert {k: v for k, v in after["services"][name].items() if k not in added} == {
            k: v for k, v in service.items() if k != "environment"} | (
            {"environment": {**service["environment"],
                             "AC_OLLAMA_CHAT_URL": "https://api.anthropic.com/v1/messages"}}
            if "environment" in service else {})
    # Comments and blank lines all survive.
    kept = [line for line in OLD_OVERRIDE.splitlines() if line.strip().startswith("#") or not line.strip()]
    text = _override(stack).read_text().splitlines()
    assert all(text.count(line) >= kept.count(line) for line in kept)


@pytest.mark.parametrize("existing", [
    "    logging:\n      driver: json-file\n      options:\n        max-size: \"50m\"\n        max-file: \"10\"\n",
    "    logging:\n      driver: local\n",
    "    logging: {driver: json-file}\n",
    "    stop_grace_period: 30s\n",
])
def test_refuses_conflicting_values_and_writes_nothing(tmp_path, existing):
    text = OLD_OVERRIDE.replace("  ac-database:\n", "  ac-database:\n" + existing, 1)
    stack = _stack(tmp_path, text)
    r = _run(tmp_path, stack, "--logging")
    assert r.returncode == 1
    assert "Nothing was written" in r.stderr
    assert _override(stack).read_text() == text
    assert not (tmp_path / "backup").exists()


def test_identical_existing_values_are_a_no_op(tmp_path):
    text = OLD_OVERRIDE.replace(
        "  ac-authserver:\n",
        "  ac-authserver:\n    logging:\n      driver: 'json-file'\n      options:\n"
        "        max-file: '10'\n        max-size: 100m   # cap\n", 1)
    stack = _stack(tmp_path, text)
    r = _run(tmp_path, stack, "--logging")
    assert r.returncode == 0, r.stdout + r.stderr
    assert "ac-authserver: logging already capped" in r.stdout
    assert _override(stack).read_text().count("logging:") == 4


def test_refuses_a_missing_service(tmp_path):
    text = OLD_OVERRIDE.split("  ac-db-import:\n")[0]
    stack = _stack(tmp_path, text)
    for args in (("--logging",), ("--logging", "--check")):
        r = _run(tmp_path, stack, *args)
        assert r.returncode == 1
        assert "service ac-db-import not found" in r.stderr
    assert _override(stack).read_text() == text


def test_check_reports_and_writes_nothing(tmp_path):
    stack = _stack(tmp_path)
    r = _run(tmp_path, stack, "--logging", "--check", backup=False)
    assert r.returncode == 0, r.stdout + r.stderr
    assert "would ac-db-import: add logging" in r.stdout
    assert "would ac-database: add stop_grace_period 120s" in r.stdout
    assert _override(stack).read_text() == OLD_OVERRIDE
    assert not (tmp_path / "backup").exists()
    _run(tmp_path, stack, "--logging")
    r = _run(tmp_path, stack, "--logging", "--check", backup=False)
    assert r.returncode == 0 and "nothing to do" in r.stdout


def test_dry_run_prints_a_diff_and_writes_nothing(tmp_path):
    stack = _stack(tmp_path)
    r = _run(tmp_path, stack, "--logging", "--dry-run", backup=False)
    assert r.returncode == 0, r.stdout + r.stderr
    assert "+    logging:" in r.stdout and '+        max-file: "10"' in r.stdout
    assert _override(stack).read_text() == OLD_OVERRIDE
    assert not (tmp_path / "backup").exists()


def test_backup_dir_is_required_for_a_real_run(tmp_path):
    stack = _stack(tmp_path)
    r = _run(tmp_path, stack, "--logging", backup=False)
    assert r.returncode == 2
    assert _override(stack).read_text() == OLD_OVERRIDE


def test_backup_copy_is_written_once_in_a_mode_700_dir(tmp_path):
    stack = _stack(tmp_path)
    assert _run(tmp_path, stack, "--logging").returncode == 0
    backup = tmp_path / "backup" / "docker-compose.override.yml.pre-blocks"
    assert backup.read_text() == OLD_OVERRIDE
    assert stat.S_IMODE((tmp_path / "backup").stat().st_mode) == 0o700
    r = _run(tmp_path, stack, "--env", "AC_NEW=1")  # a later change keeps the true original
    assert r.returncode == 0, r.stdout + r.stderr
    assert "Keeping the existing backup" in r.stdout
    assert backup.read_text() == OLD_OVERRIDE


def test_override_option_replaces_the_stack_dir_path(tmp_path):
    copy = tmp_path / "copy.yml"
    copy.write_text(OLD_OVERRIDE)
    r = subprocess.run(["bash", str(_script(tmp_path)), "--override", str(copy),
                        "--backup-dir", str(tmp_path / "b"), "--logging"],
                       capture_output=True, text=True, timeout=30)
    assert r.returncode == 0, r.stdout + r.stderr
    assert yaml.safe_load(copy.read_text())["services"]["ac-db-import"]["logging"] == CAP


def test_env_file_is_added_once_with_required_false(tmp_path):
    stack = _stack(tmp_path)
    path = "${OLLAMA_CHAT_ENV_FILE:-./secrets/ollama-chat.env}"
    for _ in range(2):
        r = _run(tmp_path, stack, "--env-file", f"ac-worldserver={path}")
        assert r.returncode == 0, r.stdout + r.stderr
    text = _override(stack).read_text()
    assert f'      - path: "{path}"\n        required: false\n' in text
    assert text.count("env_file:") == 1
    assert _services(stack)["ac-worldserver"]["env_file"] == [{"path": path, "required": False}]


def test_env_file_keeps_an_existing_scalar_and_list_entries(tmp_path):
    text = OLD_OVERRIDE.replace("  ac-worldserver:\n", "  ac-worldserver:\n    env_file: ./old.env\n", 1)
    text = text.replace("  ac-authserver:\n", "  ac-authserver:\n    env_file:\n      - path: ./a.env\n"
                        "        required: true\n", 1)
    stack = _stack(tmp_path, text)
    r = _run(tmp_path, stack, "--env-file", "ac-worldserver=./new.env", "--env-file", "ac-authserver=./new.env",
             "--env-file", "ac-authserver=./a.env")
    assert r.returncode == 0, r.stdout + r.stderr
    services = _services(stack)
    assert services["ac-worldserver"]["env_file"] == ["./old.env", {"path": "./new.env", "required": False}]
    assert services["ac-authserver"]["env_file"] == [{"path": "./a.env", "required": True},
                                                     {"path": "./new.env", "required": False}]
    again = _override(stack).read_bytes()
    assert _run(tmp_path, stack, "--env-file", "ac-worldserver=./new.env",
                "--env-file", "ac-worldserver=./old.env").returncode == 0
    assert _override(stack).read_bytes() == again


def test_env_adds_a_missing_key_and_never_changes_an_existing_one(tmp_path):
    stack = _stack(tmp_path)
    url = "https://api.anthropic.com/v1/messages"
    r = _run(tmp_path, stack, "--env", f"AC_OLLAMA_CHAT_URL={url}", "--env", "AC_GAME_TYPE=1",
             "--env", "AC_PLAYERBOTS_ENABLED=1")
    assert r.returncode == 0, r.stdout + r.stderr
    env = _services(stack)["ac-worldserver"]["environment"]
    assert env["AC_OLLAMA_CHAT_URL"] == url
    assert env["AC_GAME_TYPE"] == "0"
    assert "AC_GAME_TYPE is already '0'; keeping it" in r.stdout
    assert f'      AC_OLLAMA_CHAT_URL: "{url}"\n' in _override(stack).read_text()
    # Appended at the end of the environment mapping, after its last entry.
    lines = _override(stack).read_text().splitlines()
    assert lines.index(f'      AC_OLLAMA_CHAT_URL: "{url}"') == lines.index('      AC_RATE_XP_QUEST: "3"') + 1


@pytest.mark.parametrize("text", [
    OLD_OVERRIDE.replace("    environment:\n", "    labels:\n", 1),
    re.sub(r"    environment:\n(?:      .*\n|\n)*", "    environment:\n      - AC_A=1\n", OLD_OVERRIDE, count=1),
])
def test_env_refuses_without_an_environment_mapping(tmp_path, text):
    stack = _stack(tmp_path, text)
    r = _run(tmp_path, stack, "--env", "AC_X=1")
    assert r.returncode == 1
    assert "environment" in r.stderr
    assert _override(stack).read_text() == text


@pytest.mark.parametrize("spec", ["AC_X=a  b", "AC_X= a", "AC_X=a ", "AC_X=$HOME", 'AC_X=a"b', "ac_x=1", "AC_X"])
def test_env_refuses_unsafe_values(tmp_path, spec):
    stack = _stack(tmp_path)
    r = _run(tmp_path, stack, "--env", spec)
    assert r.returncode == 1
    assert _override(stack).read_text() == OLD_OVERRIDE


def test_env_writes_a_value_with_inner_spaces_quoted_and_a_rerun_keeps_it(tmp_path):
    # OllamaChat.BlacklistCommands is a comma list with multi-word commands.
    stack = _stack(tmp_path)
    value = "autogear,reset botAI,give leader"
    r = _run(tmp_path, stack, "--env", f"AC_OLLAMA_CHAT_BLACKLIST_COMMANDS={value}")
    assert r.returncode == 0, r.stdout + r.stderr
    assert f'      AC_OLLAMA_CHAT_BLACKLIST_COMMANDS: "{value}"\n' in _override(stack).read_text()
    assert _services(stack)["ac-worldserver"]["environment"]["AC_OLLAMA_CHAT_BLACKLIST_COMMANDS"] == value
    first = _override(stack).read_text()
    r = _run(tmp_path, stack, "--env", f"AC_OLLAMA_CHAT_BLACKLIST_COMMANDS={value}")
    assert r.returncode == 0 and _override(stack).read_text() == first
    assert f"AC_OLLAMA_CHAT_BLACKLIST_COMMANDS already '{value}'" in r.stdout


def test_the_installer_heredoc_already_carries_every_block(tmp_path):
    heredoc = re.search(r"cat > docker-compose\.override\.yml <<'EOF'\n(.*?)\nEOF\n", INSTALL.read_text(), re.S)
    assert heredoc
    stack = _stack(tmp_path, heredoc.group(1) + "\n")
    r = _run(tmp_path, stack, "--logging", "--check", backup=False)
    assert r.returncode == 0, r.stdout + r.stderr
    assert "nothing to do" in r.stdout and "would " not in r.stdout
