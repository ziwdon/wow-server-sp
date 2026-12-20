# shellcheck shell=bash
# AI bot chat (mod-ollama-chat) settings shared by install-azerothcore.sh and
# upgrade-azerothcore.sh. Functions and constants only; sourced, never run.
#
# The installer's Phase 2.5 heredoc writes the same lines literally (the repo
# rule: heredoc + grep array + Phase 2.6 list + managed_vars + verifier);
# scripts/tests/test_ai_chat_settings.py keeps AI_CHAT_OVERRIDE_ENV and
# AI_CHAT_ENV_FILE equal to it. The upgrade cutover adds them to a live
# override with ensure-override-blocks.sh (missing lines only).
#
# The API key itself is never handled here: it lives only in
# $STACK_DIR/secrets/ollama-chat.env (dir 700, file 600, written by the owner),
# which Compose reads for ac-worldserver through the env_file below. Only
# test/stat ever look at that file.

# ac-worldserver's env_file entry (written literally; Compose interpolates it).
# The admin app sets OLLAMA_CHAT_ENV_FILE to its own path of the same file
# (/ac/secrets/ollama-chat.env), because it runs Compose with the host path as
# --project-directory, where ./secrets would not be readable.
# The literal \${...} is for Compose to interpolate, not bash. The constants
# below are read by the scripts that source this file (SC2034).
# shellcheck disable=SC2034
AI_CHAT_ENV_FILE="\${OLLAMA_CHAT_ENV_FILE:-./secrets/ollama-chat.env}"
AI_CHAT_SECRETS_DIR_REL="secrets"
AI_CHAT_KEY_FILE_REL="secrets/ollama-chat.env"

# Installer defaults in override.yml (spec §6.3). Enable is 0 here: a fresh
# install ships off, and a live server is turned on in docker-compose.admin.yml
# (admin Settings, or the cutover's --pin AC_OLLAMA_CHAT_ENABLE=1).
# shellcheck disable=SC2034
AI_CHAT_OVERRIDE_ENV=(
    AC_OLLAMA_CHAT_ENABLE=0
    AC_OLLAMA_CHAT_PROVIDER=anthropic
    AC_OLLAMA_CHAT_URL=https://api.anthropic.com/v1/messages
    AC_OLLAMA_CHAT_MODEL=claude-haiku-5-5
    AC_OLLAMA_CHAT_TEMPERATURE=1.0
    AC_OLLAMA_CHAT_THINK_MODE=off
    AC_OLLAMA_CHAT_PLAYER_REPLY_CHANCE_CHANNEL=0
    AC_OLLAMA_CHAT_PLAYER_REPLY_CHANCE_GUILD=0
    AC_OLLAMA_CHAT_MAX_CONCURRENT_QUERIES=2
    AC_OLLAMA_CHAT_RATE_LIMIT_GLOBAL_PER_MINUTE=20
    AC_OLLAMA_CHAT_BUFF_ENABLE=0
    AC_PLAYERBOTS_ENABLE_BROADCASTS=0
    AC_PLAYERBOTS_RANDOM_BOT_TALK=0
    AC_PLAYERBOTS_RANDOM_BOT_SUGGEST_DUNGEONS=0
)

# compose_version_at_least MAJOR MINOR — true when `docker compose` is at least
# MAJOR.MINOR (e.g. "v2.29.1", "2.24.0-desktop.1", "5.8.1"). Unreadable = false.
compose_version_at_least() {
    local want_major="$1" want_minor="$2" version major minor
    version="$(docker compose version --short 2>/dev/null || true)"
    version="${version#v}"
    if ! [[ "$version" =~ ^([0-9]+)\.([0-9]+) ]]; then
        return 1
    fi
    major="${BASH_REMATCH[1]}"
    minor="${BASH_REMATCH[2]}"
    [ "$major" -gt "$want_major" ] || { [ "$major" -eq "$want_major" ] && [ "$minor" -ge "$want_minor" ]; }
}

# ai_chat_key_file_problems STACK_DIR — one line per problem with the key file
# and its directory, nothing when it is ready (exists, readable by this user,
# owned by this user, mode 600, dir mode 700). Uses test/stat only: the file's
# content is never read.
ai_chat_key_file_problems() {
    local dir="$1/$AI_CHAT_SECRETS_DIR_REL" file="$1/$AI_CHAT_KEY_FILE_REL" uid="$EUID" me mode
    me="$(id -un 2>/dev/null || echo "uid $uid")"
    if [ ! -d "$dir" ] || [ -L "$dir" ]; then
        echo "$dir is missing (create it: mkdir -m 700 $dir)"
    elif [ "$(stat -c %a "$dir" 2>/dev/null)" != 700 ]; then
        echo "$dir has mode $(stat -c %a "$dir" 2>/dev/null || echo unknown) (want 700: chmod 700 $dir)"
    fi
    if [ ! -f "$file" ] || [ -L "$file" ]; then
        echo "$file is missing (write AC_OLLAMA_CHAT_API_KEY=<key> into it, mode 600)"
        return 0
    fi
    if [ ! -r "$file" ]; then
        echo "$file is not readable by $me (Compose, the boot unit and the admin app read it as this user)"
    fi
    if [ "$(stat -c %u "$file" 2>/dev/null)" != "$uid" ]; then
        echo "$file is owned by uid $(stat -c %u "$file" 2>/dev/null || echo unknown), not $me (uid $uid)"
    fi
    mode="$(stat -c %a "$file" 2>/dev/null || echo unknown)"
    if [ "$mode" != 600 ]; then
        echo "$file has mode $mode (want 600: chmod 600 $file)"
    fi
}

# ai_chat_pins_enable PIN... — true when the --pin set turns the chat on
# (AC_OLLAMA_CHAT_ENABLE with any value but 0/false/empty).
ai_chat_pins_enable() {
    local pin value
    for pin in "$@"; do
        case "$pin" in
            AC_OLLAMA_CHAT_ENABLE=*)
                value="${pin#AC_OLLAMA_CHAT_ENABLE=}"
                case "${value,,}" in
                    ''|0|false|no|off) ;;
                    *) return 0 ;;
                esac
                ;;
        esac
    done
    return 1
}
