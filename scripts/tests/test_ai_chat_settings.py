"""AI bot chat (mod-ollama-chat): installer settings, key file and its protection.

No test here reads, creates or prints a real key: fixtures use a fake value in
tmp dirs, and key files are only checked with test/stat by the scripts.
"""

import os
import re
import shutil
import subprocess
from pathlib import Path

import pytest

SCRIPTS = Path("/src") if Path("/src/install-azerothcore.sh").is_file() else Path(__file__).resolve().parents[1]
REPO = SCRIPTS.parent
INSTALL = (SCRIPTS / "install-azerothcore.sh").read_text()
VERIFY = (SCRIPTS / "verify-azerothcore.sh").read_text()
UPGRADE = (SCRIPTS / "upgrade-azerothcore.sh").read_text()
LIB = SCRIPTS / "lib" / "ai-chat.sh"
GOLDEN = REPO / "wow-server-sp-admin" / "tests" / "data" / "env_var_golden.txt"
FAKE_KEY = "sk-ant-test-SECRET"

# Spec §6.3 / plan "Global Constraints" (verbatim), as AC_* env vars, plus the
# owner-approved tuning of 2026-12-20 (docs/ai-chat-settings-review). Enable is
# 0: a fresh install ships off (owner decision 3a).
BLACKLIST = ("autogear,talents,reset botAI,summon,release,revive,leave,attack,follow,flee,stay,runaway,grind,disperse,give leader,cast,reset,ss,trainer,rti,rtsc,ll,e,ue,nc,destroy,s,b,bank,gb,u,co,ELVUI_VERSIONCHK,Asked,DPSMate_,LibGroupTalents,BLT,oRA3,Skada,HealBot,hbComms,questie,pfQuest,DBMv4-Ver,BWVQ3,reset ai,tank,offtank,healer,cc,defensive,aggressive,stance,formation,rpg,attackers,reset instances,pos,tele,teleport,homebind,unfollow,invite,uninvite,reset talents,ah,ahscan,ahbid,ahbuy,ahsell,ahcancel,reset spells,unlearn,uncast,use,followleader,stayleader,moveleader,reset path,reset state,reset all,reset dungeon,reset raid,zone info,LHC40,RECOUNT,GTFO_v,Altoholic,DS_,DataStore")
CHAT_SETTINGS = {
    "AC_OLLAMA_CHAT_ENABLE": "0",
    "AC_OLLAMA_CHAT_PROVIDER": "anthropic",
    "AC_OLLAMA_CHAT_URL": "https://api.anthropic.com/v1/messages",
    "AC_OLLAMA_CHAT_MODEL": "claude-haiku-5-5",
    "AC_OLLAMA_CHAT_TEMPERATURE": "1.0",
    "AC_OLLAMA_CHAT_THINK_MODE": "off",
    "AC_OLLAMA_CHAT_PLAYER_REPLY_CHANCE_CHANNEL": "10",
    "AC_OLLAMA_CHAT_PLAYER_REPLY_CHANCE_GUILD": "90",
    "AC_OLLAMA_CHAT_MAX_CONCURRENT_QUERIES": "2",
    "AC_OLLAMA_CHAT_RATE_LIMIT_GLOBAL_PER_MINUTE": "20",
    "AC_OLLAMA_CHAT_BUFF_ENABLE": "0",
    "AC_OLLAMA_CHAT_ENABLE_WHISPER_REPLIES": "1",
    "AC_OLLAMA_CHAT_DISABLE_REPLIES_IN_COMBAT": "0",
    "AC_OLLAMA_CHAT_BLACKLIST_COMMANDS": BLACKLIST,
    "AC_OLLAMA_CHAT_ENABLE_RPPERSONALITIES": "1",
    "AC_OLLAMA_CHAT_WORKER_THREADS": "2",
    "AC_OLLAMA_CHAT_RANDOM_CHATTER_REAL_PLAYER_DISTANCE": "80",
    "AC_OLLAMA_CHAT_NUM_PREDICT": "256",
    "AC_OLLAMA_CHAT_HTTP_TIMEOUT_SECONDS": "30",
    "AC_OLLAMA_CHAT_ENABLE_CHAT_BOT_SNAPSHOT_TEMPLATE": "1",
    "AC_OLLAMA_CHAT_MAX_CONVERSATION_HISTORY": "12",
    "AC_OLLAMA_CHAT_MEMORY_HISTORY_TOKEN_LIMIT": "250",
    "AC_OLLAMA_CHAT_EVENT_TYPE_GOT_ITEM__CHANCE": "25",
    "AC_PLAYERBOTS_ENABLE_BROADCASTS": "0",
    "AC_PLAYERBOTS_RANDOM_BOT_TALK": "0",
    "AC_PLAYERBOTS_RANDOM_BOT_SUGGEST_DUNGEONS": "0",
    "AC_PLAYERBOTS_GUILD_REPLIES_RATE": "0",
}
CONFIG_KEYS = {
    "AC_OLLAMA_CHAT_ENABLE": "OllamaChat.Enable",
    "AC_OLLAMA_CHAT_PROVIDER": "OllamaChat.Provider",
    "AC_OLLAMA_CHAT_URL": "OllamaChat.Url",
    "AC_OLLAMA_CHAT_MODEL": "OllamaChat.Model",
    "AC_OLLAMA_CHAT_TEMPERATURE": "OllamaChat.Temperature",
    "AC_OLLAMA_CHAT_THINK_MODE": "OllamaChat.ThinkMode",
    "AC_OLLAMA_CHAT_PLAYER_REPLY_CHANCE_CHANNEL": "OllamaChat.PlayerReplyChance.Channel",
    "AC_OLLAMA_CHAT_PLAYER_REPLY_CHANCE_GUILD": "OllamaChat.PlayerReplyChance.Guild",
    "AC_OLLAMA_CHAT_MAX_CONCURRENT_QUERIES": "OllamaChat.MaxConcurrentQueries",
    "AC_OLLAMA_CHAT_RATE_LIMIT_GLOBAL_PER_MINUTE": "OllamaChat.RateLimit.GlobalPerMinute",
    "AC_OLLAMA_CHAT_BUFF_ENABLE": "OllamaChat.Buff.Enable",
    "AC_PLAYERBOTS_ENABLE_BROADCASTS": "Playerbots.EnableBroadcasts",
    "AC_PLAYERBOTS_RANDOM_BOT_TALK": "Playerbots.RandomBotTalk",
    "AC_PLAYERBOTS_RANDOM_BOT_SUGGEST_DUNGEONS": "Playerbots.RandomBotSuggestDungeons",
    "AC_OLLAMA_CHAT_ENABLE_WHISPER_REPLIES": "OllamaChat.EnableWhisperReplies",
    "AC_OLLAMA_CHAT_DISABLE_REPLIES_IN_COMBAT": "OllamaChat.DisableRepliesInCombat",
    "AC_OLLAMA_CHAT_BLACKLIST_COMMANDS": "OllamaChat.BlacklistCommands",
    "AC_OLLAMA_CHAT_ENABLE_RPPERSONALITIES": "OllamaChat.EnableRPPersonalities",
    "AC_OLLAMA_CHAT_WORKER_THREADS": "OllamaChat.WorkerThreads",
    "AC_OLLAMA_CHAT_RANDOM_CHATTER_REAL_PLAYER_DISTANCE": "OllamaChat.RandomChatterRealPlayerDistance",
    "AC_OLLAMA_CHAT_NUM_PREDICT": "OllamaChat.NumPredict",
    "AC_OLLAMA_CHAT_HTTP_TIMEOUT_SECONDS": "OllamaChat.HttpTimeoutSeconds",
    "AC_OLLAMA_CHAT_ENABLE_CHAT_BOT_SNAPSHOT_TEMPLATE": "OllamaChat.EnableChatBotSnapshotTemplate",
    "AC_OLLAMA_CHAT_MAX_CONVERSATION_HISTORY": "OllamaChat.MaxConversationHistory",
    "AC_OLLAMA_CHAT_MEMORY_HISTORY_TOKEN_LIMIT": "OllamaChat.Memory.HistoryTokenLimit",
    "AC_OLLAMA_CHAT_EVENT_TYPE_GOT_ITEM__CHANCE": "OllamaChat.EventTypeGotItem_Chance",
    "AC_PLAYERBOTS_GUILD_REPLIES_RATE": "Playerbots.GuildRepliesRate",
}
ENV_FILE = "${OLLAMA_CHAT_ENV_FILE:-./secrets/ollama-chat.env}"


def _heredoc() -> str:
    match = re.search(r"cat > docker-compose\.override\.yml <<'EOF'\n(.*?)\nEOF\n", INSTALL, re.S)
    assert match, "override heredoc not found"
    return match.group(1)


def _lib(expr: str, *, env: dict | None = None, path: str | None = None) -> subprocess.CompletedProcess[str]:
    run_env = {**os.environ, **(env or {})}
    if path is not None:
        run_env["PATH"] = path
    return subprocess.run(["bash", "-c", f'source "{LIB}"; {expr}'], capture_output=True, text=True,
                          env=run_env, timeout=30)


def _lib_array(name: str) -> list[str]:
    r = _lib(f'printf "%s\\n" "${{{name}[@]}}"')
    assert r.returncode == 0, r.stderr
    return r.stdout.splitlines()


# --- installer heredoc and its sync points ----------------------------------

def test_heredoc_ships_exactly_the_approved_chat_settings_switched_off():
    yaml = pytest.importorskip("yaml")
    worldserver = yaml.safe_load(_heredoc())["services"]["ac-worldserver"]
    env = worldserver["environment"]
    shipped = {k: v for k, v in env.items() if k.startswith("AC_OLLAMA_CHAT_") or k in CHAT_SETTINGS}
    assert shipped == CHAT_SETTINGS
    assert "AC_OLLAMA_CHAT_API_KEY" not in env and "AC_OLLAMA_CHAT_API_KEY_HEADER" not in env
    assert worldserver["env_file"] == [{"path": ENV_FILE, "required": False}]


def test_every_chat_setting_is_in_all_five_sync_points():
    phase25 = INSTALL[INSTALL.index("# PHASE 2.5"):INSTALL.index("# PHASE 2.6")]
    phase26 = INSTALL[INSTALL.index("# Worldserver overrides must be present"):INSTALL.index("# PHASE 3 ")]
    managed = re.search(r"local managed_vars=\(\n(.*?)\n\s*\)", INSTALL, re.S).group(1)
    v_managed = re.search(r"AI_CHAT_MANAGED_VARS=\(\n(.*?)\n\)", VERIFY, re.S).group(1)
    v_expected = re.search(r"AI_CHAT_OVERRIDE_EXPECTED=\(\n(.*?)\n\)", VERIFY, re.S).group(1)
    for var, value in CHAT_SETTINGS.items():
        line = f'      {var}: "{value}"'
        assert f"'{line}'" in phase25, var
        assert re.search(rf"^\s+{var}( \\)?$", phase26, re.M), var
        assert re.search(rf"^\s+{var}$", managed, re.M), var
        assert re.search(rf"^\s+{var}$", v_managed, re.M), var
        assert f"'{line}'" in v_expected, var
    for text in (phase25, v_expected):
        assert '- path: \\"\\${OLLAMA_CHAT_ENV_FILE:-./secrets/ollama-chat.env}\\""' in text
        assert "'        required: false'" in text


def test_every_chat_setting_reverse_maps_to_a_key_of_the_pinned_dists():
    """The golden file is the five pinned .conf.dist files' keys through AC's rule."""
    golden = dict(line.split("\t")[::-1] for line in GOLDEN.read_text().splitlines() if "\t" in line)
    for var, key in CONFIG_KEYS.items():
        assert golden.get(var) == key, var
    assert golden["AC_OLLAMA_CHAT_API_KEY"] == "OllamaChat.ApiKey"


def test_the_lib_carries_the_same_settings_and_env_file_as_the_heredoc():
    assert _lib_array("AI_CHAT_OVERRIDE_ENV") == [f"{k}={v}" for k, v in CHAT_SETTINGS.items()]
    r = _lib('printf "%s|%s|%s" "$AI_CHAT_ENV_FILE" "$AI_CHAT_SECRETS_DIR_REL" "$AI_CHAT_KEY_FILE_REL"')
    assert r.stdout == f"{ENV_FILE}|secrets|secrets/ollama-chat.env"
    assert 'source "${SCRIPT_SOURCE_DIR}/lib/ai-chat.sh"' in INSTALL
    assert 'source "${SCRIPT_DIR}/lib/ai-chat.sh"' in UPGRADE


def test_ensure_override_blocks_finds_nothing_to_add_to_a_fresh_install_override(tmp_path):
    """The cutover/rehearsal arguments leave an installer-written override alone."""
    ensure = (SCRIPTS / "ensure-override-blocks.sh").read_text()
    guard = ensure[ensure.index('if [ "${EUID'):ensure.index("fi\n", ensure.index('if [ "${EUID')) + 3]
    script = tmp_path / "ensure.sh"
    script.write_text(ensure.replace(guard, "", 1))
    override = tmp_path / "docker-compose.override.yml"
    override.write_text(_heredoc() + "\n")
    args = ["--env-file", f"ac-worldserver={ENV_FILE}"]
    for setting in _lib_array("AI_CHAT_OVERRIDE_ENV"):
        args += ["--env", setting]
    r = subprocess.run(["bash", str(script), "--override", str(override), "--logging", *args, "--check"],
                       capture_output=True, text=True, timeout=30)
    assert r.returncode == 0, r.stdout + r.stderr
    assert "nothing to do" in r.stdout and "would " not in r.stdout


def test_phase_2_5_creates_an_empty_mode_700_secrets_dir_and_never_the_key_file():
    phase25 = INSTALL[INSTALL.index("# PHASE 2.5"):INSTALL.index("# PHASE 2.6")]
    assert phase25.index('mkdir -p "$STACK_DIR/secrets"') < phase25.index("cat > docker-compose.override.yml")
    assert 'chmod 700 "$STACK_DIR/secrets"' in phase25
    messages = ("echo", "log", "#", "info", "ok", "fail", "check_", "die")
    for script in [*SCRIPTS.glob("*.sh"), *(SCRIPTS / "lib").glob("*.sh")]:
        code = [line for line in script.read_text().splitlines() if not line.lstrip().startswith(messages)]
        # No script writes, copies or reads the key file's content.
        for line in code:
            assert not re.search(r"(>|\bcp\b|\bcat\b|\bsource\b|\bread\b)[^\n]*ollama-chat\.env", line), \
                (script.name, line)


def test_installer_requires_compose_2_24_and_prints_the_owner_steps():
    phase03 = INSTALL[INSTALL.index("# PHASE 0.3"):INSTALL.index("# PHASE 0.4")]
    assert "if ! compose_version_at_least 2 24; then" in phase03
    final = INSTALL[INSTALL.index("# Finalisation"):]
    assert "AI bot chat:     installed but OFF" in final
    assert "secrets/ollama-chat.env" in final and "AC_OLLAMA_CHAT_API_KEY=<your key>" in final
    assert "chmod 600" in final and "OllamaChat.Enable = 1" in final


# --- lib helpers ---------------------------------------------------------------

def _docker_stub(bind: Path, version: str) -> None:
    bind.mkdir(exist_ok=True)
    stub = bind / "docker"
    stub.write_text(f'#!/bin/bash\n[ "$*" = "compose version --short" ] && echo "{version}"\nexit 0\n')
    stub.chmod(0o755)


@pytest.mark.parametrize("version, ok", [
    ("2.24.0", True), ("v2.29.1", True), ("2.24.0-desktop.1", True), ("5.8.1", True), ("3.0.0", True),
    ("2.23.3", False), ("v1.29.2", False), ("", False), ("garbage", False),
])
def test_compose_version_at_least(tmp_path, version, ok):
    _docker_stub(tmp_path / "bin", version)
    r = _lib("compose_version_at_least 2 24", path=f"{tmp_path / 'bin'}:/usr/bin:/bin")
    assert (r.returncode == 0) is ok


def _key_stack(tmp_path: Path, *, dir_mode=0o700, file_mode=0o600, key=True) -> Path:
    stack = tmp_path / "stack"
    (stack / "secrets").mkdir(parents=True)
    if key:
        (stack / "secrets" / "ollama-chat.env").write_text(f"AC_OLLAMA_CHAT_API_KEY={FAKE_KEY}\n")
        (stack / "secrets" / "ollama-chat.env").chmod(file_mode)
    (stack / "secrets").chmod(dir_mode)
    return stack


@pytest.mark.parametrize("setup, expected", [
    ({}, []),
    ({"key": False}, ["ollama-chat.env is missing"]),
    ({"file_mode": 0o644}, ["has mode 644 (want 600"]),
    ({"dir_mode": 0o755}, ["secrets has mode 755 (want 700"]),
])
def test_key_file_problems_matrix(tmp_path, setup, expected):
    stack = _key_stack(tmp_path, **setup)
    r = _lib(f'ai_chat_key_file_problems "{stack}"')
    assert r.returncode == 0, r.stderr
    lines = r.stdout.splitlines()
    assert len(lines) == len(expected), lines
    for line, part in zip(lines, expected):
        assert part in line
    assert FAKE_KEY not in r.stdout + r.stderr


def test_key_file_problems_reports_a_missing_secrets_dir(tmp_path):
    r = _lib(f'ai_chat_key_file_problems "{tmp_path}"')
    assert "secrets is missing" in r.stdout and "ollama-chat.env is missing" in r.stdout


@pytest.mark.parametrize("pins, on", [
    ([], False), (["AC_OLLAMA_CHAT_ENABLE=1"], True), (["AC_OLLAMA_CHAT_ENABLE=0"], False),
    (["AC_X=1", "AC_OLLAMA_CHAT_ENABLE=true"], True), (["AC_OLLAMA_CHAT_ENABLE="], False),
    (["AC_OLLAMA_CHAT_ENABLED=1"], False),
])
def test_pins_enable(pins, on):
    r = _lib("ai_chat_pins_enable " + " ".join(f"'{p}'" for p in pins))
    assert (r.returncode == 0) is on


# --- acceptance: no key literal outside test fixtures (R21) --------------------

def test_no_key_literal_outside_test_fixtures():
    """Count only: never print a match. Fixtures may hold only the fake prefix."""
    needle = "sk-" + "ant-"
    skip_dirs = {".git", "docs", "__pycache__", "node_modules", ".venv", ".pytest_cache"}
    outside, fixtures = 0, 0
    for root, dirs, files in os.walk(REPO):
        dirs[:] = [d for d in dirs if d not in skip_dirs]
        in_tests = "tests" in Path(root).relative_to(REPO).parts
        for name in files:
            path = Path(root) / name
            try:
                text = path.read_text(errors="ignore")
            except OSError:
                continue
            count = text.count(needle)
            if not count:
                continue
            if in_tests:
                assert text.count(needle + "test-") == count, f"non-fake key literal in {path.relative_to(REPO)}"
                fixtures += count
            else:
                outside += count
    assert outside == 0, f"{outside} key literal(s) outside tests"
    assert fixtures > 0


def test_ai_chat_lib_never_prints_the_key_file():
    """The lib only matches the key file's lines: grep -c counts, and grep -n
    output reaches nothing but cut -d: -f1 (line numbers). Nothing cats,
    sources, copies or reads it into a variable."""
    text = LIB.read_text()
    code = [line for line in text.splitlines() if not line.lstrip().startswith("#")]
    for line in code:
        if "$file" not in line:
            continue
        assert not re.search(r"\b(cat|source|head|tail|cp|sed|awk)\b[^\n]*\$file", line), line
        assert not re.search(r"\bread\b[^\n]*<\s*\"?\$file", line), line
        if re.search(r"\bgrep\b[^\n]*\$file", line):
            assert re.search(r"\bgrep -a -c\b", line) or re.search(
                r"\bgrep -a -n -v\b.*\$file\" 2>/dev/null \| cut -d: -f1 \|", line), line


# --- key file shape (finding: a malformed key file leaks through Compose) ----

SHAPE_HINT = "want one line AC_OLLAMA_CHAT_API_KEY=<key>: no quotes, no spaces"


@pytest.mark.parametrize("content, expected", [
    (f"AC_OLLAMA_CHAT_API_KEY={FAKE_KEY}\n", []),
    (f"# my key\n\nAC_OLLAMA_CHAT_API_KEY={FAKE_KEY}\n  \n", []),
    (f"AC_OLLAMA_CHAT_API_KEY={FAKE_KEY}", []),  # no final newline
    (f'AC_OLLAMA_CHAT_API_KEY="{FAKE_KEY}\n', ["line 1 is malformed", "has no AC_OLLAMA_CHAT_API_KEY= line"]),
    (f"AC_OLLAMA_CHAT_API_KEY='{FAKE_KEY}'\n", ["line 1 is malformed", "has no AC_OLLAMA_CHAT_API_KEY= line"]),
    (f"# c\nAC_OLLAMA_CHAT_API_KEY={FAKE_KEY} x\n", ["line 2 is malformed", "has no AC_OLLAMA_CHAT_API_KEY= line"]),
    (f"AC_OLLAMA_CHAT_API_KEY={FAKE_KEY}\r\n", ["line 1 is malformed", "has no AC_OLLAMA_CHAT_API_KEY= line"]),
    (f"export AC_OLLAMA_CHAT_API_KEY={FAKE_KEY}\n", ["line 1 is malformed", "has no AC_OLLAMA_CHAT_API_KEY= line"]),
    (f"AC_OLLAMA_CHAT_API_KEY={FAKE_KEY}\nOTHER={FAKE_KEY}\n", ["line 2 is malformed"]),
    (f"AC_OLLAMA_CHAT_API_KEY={FAKE_KEY}\nAC_OLLAMA_CHAT_API_KEY={FAKE_KEY}\n", ["more than one AC_OLLAMA_CHAT_API_KEY= line"]),
    ("", ["has no AC_OLLAMA_CHAT_API_KEY= line"]),
    ("# nothing yet\n", ["has no AC_OLLAMA_CHAT_API_KEY= line"]),
])
def test_key_file_shape_problems_never_print_the_content(tmp_path, content, expected):
    key_file = tmp_path / "ollama-chat.env"
    key_file.write_text(content)
    r = _lib(f'set -euo pipefail; ai_chat_key_file_shape_problems "{key_file}"; echo "rc=$?"')
    assert r.returncode == 0, r.stderr
    lines = r.stdout.splitlines()
    assert lines[-1] == "rc=0"
    assert len(lines) - 1 == len(expected), lines
    for line, part in zip(lines, expected):
        assert line.startswith(f"{key_file} ") and part in line and SHAPE_HINT in line
    assert FAKE_KEY not in r.stdout + r.stderr


@pytest.mark.parametrize("how", ["directory", "mode 000"])
def test_key_file_shape_reports_an_unreadable_file(tmp_path, how):
    if how == "mode 000" and os.geteuid() == 0:
        pytest.skip("root ignores file permissions (the directory case covers it)")
    key_file = tmp_path / "ollama-chat.env"
    if how == "directory":
        key_file.mkdir()
    else:
        key_file.write_text(f'AC_OLLAMA_CHAT_API_KEY="{FAKE_KEY}\n')
        key_file.chmod(0)
    r = _lib(f'ai_chat_key_file_shape_problems "{key_file}"')
    lines = r.stdout.splitlines()
    assert len(lines) == 1 and lines[0].startswith(f"{key_file} is not readable by "), lines
    assert lines[0].endswith("(every docker compose command of the stack fails)")
    assert FAKE_KEY not in r.stdout + r.stderr


def test_key_file_shape_still_reports_a_malformed_file_without_cut(tmp_path):
    key_file = tmp_path / "ollama-chat.env"
    key_file.write_text(f'AC_OLLAMA_CHAT_API_KEY="{FAKE_KEY}\n')
    bind = tmp_path / "bin"
    bind.mkdir()
    for tool in ("bash", "grep", "head", "id"):
        (bind / tool).symlink_to(shutil.which(tool))
    r = _lib(f'ai_chat_key_file_shape_problems "{key_file}"', path=str(bind))
    assert f"{key_file} has 1 malformed line(s) ({SHAPE_HINT})" in r.stdout
    assert FAKE_KEY not in r.stdout + r.stderr


def test_key_file_unusable_is_silent_when_absent_or_usable_and_names_a_malformed_file(tmp_path):
    stack = _key_stack(tmp_path)
    assert _lib(f'ai_chat_key_file_unusable "{stack}"').stdout == ""
    (stack / "secrets" / "ollama-chat.env").unlink()
    assert _lib(f'ai_chat_key_file_unusable "{stack}"').stdout == ""
    (stack / "secrets" / "ollama-chat.env").write_text(f'AC_OLLAMA_CHAT_API_KEY="{FAKE_KEY}\n')
    r = _lib(f'ai_chat_key_file_unusable "{stack}"')
    assert "line 1 is malformed" in r.stdout
    assert FAKE_KEY not in r.stdout + r.stderr
    # ai_chat_key_file_problems (the Enable-pin check) includes the shape too.
    (stack / "secrets" / "ollama-chat.env").chmod(0o600)
    r = _lib(f'ai_chat_key_file_problems "{stack}"')
    assert "line 1 is malformed" in r.stdout and FAKE_KEY not in r.stdout + r.stderr


# --- redaction of compose errors --------------------------------------------

COMPOSE_ERRORS = [
    f'failed to read /opt/x/secrets/ollama-chat.env: line 2: unterminated quoted value "{FAKE_KEY}',
    f"failed to read /opt/x/secrets/ollama-chat.env: line 1: unterminated quoted value '{FAKE_KEY}",
    f"failed to read /ac/secrets/ollama-chat.env: line 3: unexpected character {FAKE_KEY}",
    f"error near {FAKE_KEY} and more",
    f"      AC_OLLAMA_CHAT_API_KEY: {FAKE_KEY}",
    f'      - AC_OLLAMA_CHAT_API_KEY="{FAKE_KEY}"',
]


def test_redact_secrets_removes_the_key_and_compose_quoted_values():
    r = subprocess.run(["bash", "-c", f'source "{LIB}"; redact_secrets'],
                       input="\n".join(COMPOSE_ERRORS) + "\nplain line\n", capture_output=True, text=True, timeout=30)
    out = r.stdout.splitlines()
    assert r.returncode == 0, r.stderr
    assert FAKE_KEY not in r.stdout and "sk-" not in r.stdout
    assert out[0] == "failed to read /opt/x/secrets/ollama-chat.env: line 2: unterminated quoted value [redacted]"
    assert out[2] == "failed to read /ac/secrets/ollama-chat.env: line 3: [redacted]"
    assert out[3] == "error near [redacted] and more"
    assert out[4] == "      AC_OLLAMA_CHAT_API_KEY: [redacted]"
    assert out[-1] == "plain line"
    # The scripts' own hints survive.
    r = subprocess.run(["bash", "-c", f'source "{LIB}"; redact_secrets'],
                       input="write AC_OLLAMA_CHAT_API_KEY=<key> into it\n", capture_output=True, text=True)
    assert r.stdout == "write AC_OLLAMA_CHAT_API_KEY=<key> into it\n"


@pytest.mark.parametrize("pipefail", [True, False])
def test_with_redacted_stderr_keeps_stdout_and_the_exit_status(pipefail):
    prelude = "set -o pipefail; " if pipefail else ""
    cmd = f"sh -c 'echo out; echo \"unterminated quoted value {FAKE_KEY}\" >&2; exit 3'"
    r = subprocess.run(["bash", "-c", f'{prelude}source "{LIB}"; with_redacted_stderr {cmd}; echo "rc=$?"'],
                       capture_output=True, text=True, timeout=30)
    assert r.stdout == "out\nrc=3\n"
    assert r.stderr == "unterminated quoted value [redacted]\n"


@pytest.mark.parametrize("script", ["upgrade-azerothcore.sh", "install-azerothcore.sh",
                                    "restore-azerothcore.sh", "redeploy-azerothcore.sh"])
def test_every_stack_compose_call_redacts_its_stderr(script):
    """A stack compose command parses the key file's env_file; its errors can quote the key."""
    text = (SCRIPTS / script).read_text()
    for number, line in enumerate(text.splitlines(), 1):
        stripped = line.strip()
        if stripped.startswith(("#", "echo", "log ", "die ", "check_", "ExecSt")) or "docker compose" not in line:
            continue
        if "version" in line or "-p azerothcore-upgrade-build" in line or "ADMIN_STACK_DIR" in line \
                or "2>/dev/null" in line:
            continue  # no stack key file, or stderr discarded
        assert "with_redacted_stderr docker compose" in line or "compose() {" in line, f"{script}:{number}: {line}"


@pytest.mark.parametrize("script", ["restore-azerothcore.sh", "redeploy-azerothcore.sh"])
def test_standalone_scripts_carry_the_libs_redactor_verbatim(script):
    """restore/redeploy run without lib/; their copies must equal the lib's."""
    def body(text, name):
        start = text.index(f"{name}() {{")
        return text[start:text.index("\n}\n", start) + 3]
    lib = LIB.read_text()
    text = (SCRIPTS / script).read_text()
    for name in ("redact_secrets", "with_redacted_stderr"):
        assert body(text, name) == body(lib, name), (script, name)


def test_the_admin_redactor_matches_the_shell_redactor():
    """config_policy.redact_secrets (admin) and redact_secrets (lib) agree line by line."""
    import importlib.util
    spec = importlib.util.spec_from_file_location(
        "config_policy_under_test", REPO / "wow-server-sp-admin" / "app" / "services" / "config_policy.py")
    policy = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(policy)
    samples = [*COMPOSE_ERRORS, "write AC_OLLAMA_CHAT_API_KEY=<key> into it", "open /x/ollama-chat.env: permission denied",
               "plain line"]
    r = subprocess.run(["bash", "-c", f'source "{LIB}"; redact_secrets'], input="\n".join(samples) + "\n",
                       capture_output=True, text=True, timeout=30)
    assert r.stdout.splitlines() == [policy.redact_secrets(line) for line in samples]
    assert FAKE_KEY not in r.stdout


def test_installer_end_note_says_one_line_no_quotes_and_checks_an_existing_key_file():
    final = INSTALL[INSTALL.index("# Finalisation"):]
    assert "(one line, no quotes, no spaces)" in final
    note = final[final.index("AI bot chat:"):final.index("Verify with:")]
    assert 'ai_key_problems="$(ai_chat_key_file_unusable "$STACK_DIR")"' in note
    assert "WARNING: ${STACK_DIR}/secrets/ollama-chat.env is unusable" in note
