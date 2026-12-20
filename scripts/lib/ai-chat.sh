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
# $STACK_DIR/secrets/ollama-chat.env (dir 700, file 600, written by the owner:
# one line AC_OLLAMA_CHAT_API_KEY=<key>, no quotes, no spaces), which Compose
# reads for ac-worldserver through the env_file below. Only test/stat and the
# line-shape match of ai_chat_key_file_shape_problems (grep -c / grep -n | cut:
# counts and line numbers, never a line's text) ever look at that file.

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
    AC_OLLAMA_CHAT_PLAYER_REPLY_CHANCE_CHANNEL=10
    AC_OLLAMA_CHAT_PLAYER_REPLY_CHANCE_GUILD=90
    AC_OLLAMA_CHAT_MAX_CONCURRENT_QUERIES=2
    AC_OLLAMA_CHAT_RATE_LIMIT_GLOBAL_PER_MINUTE=20
    AC_OLLAMA_CHAT_BUFF_ENABLE=0
    AC_OLLAMA_CHAT_ENABLE_WHISPER_REPLIES=1
    AC_OLLAMA_CHAT_DISABLE_REPLIES_IN_COMBAT=0
    "AC_OLLAMA_CHAT_BLACKLIST_COMMANDS=autogear,talents,reset botAI,summon,release,revive,leave,attack,follow,flee,stay,runaway,grind,disperse,give leader,cast,reset,ss,trainer,rti,rtsc,ll,e,ue,nc,destroy,s,b,bank,gb,u,co,ELVUI_VERSIONCHK,Asked,DPSMate_,LibGroupTalents,BLT,oRA3,Skada,HealBot,hbComms,questie,pfQuest,DBMv4-Ver,BWVQ3,reset ai,tank,offtank,healer,cc,defensive,aggressive,stance,formation,rpg,attackers,reset instances,pos,tele,teleport,homebind,unfollow,invite,uninvite,reset talents,ah,ahscan,ahbid,ahbuy,ahsell,ahcancel,reset spells,unlearn,uncast,use,followleader,stayleader,moveleader,reset path,reset state,reset all,reset dungeon,reset raid,zone info,LHC40,RECOUNT,GTFO_v,Altoholic,DS_,DataStore"
    AC_OLLAMA_CHAT_ENABLE_RPPERSONALITIES=1
    AC_OLLAMA_CHAT_WORKER_THREADS=2
    AC_OLLAMA_CHAT_RANDOM_CHATTER_REAL_PLAYER_DISTANCE=80
    AC_OLLAMA_CHAT_NUM_PREDICT=256
    AC_OLLAMA_CHAT_HTTP_TIMEOUT_SECONDS=30
    AC_OLLAMA_CHAT_ENABLE_CHAT_BOT_SNAPSHOT_TEMPLATE=1
    AC_OLLAMA_CHAT_MAX_CONVERSATION_HISTORY=12
    AC_OLLAMA_CHAT_MEMORY_HISTORY_TOKEN_LIMIT=250
    AC_OLLAMA_CHAT_EVENT_TYPE_GOT_ITEM__CHANCE=25
    AC_PLAYERBOTS_ENABLE_BROADCASTS=0
    AC_PLAYERBOTS_RANDOM_BOT_TALK=0
    AC_PLAYERBOTS_RANDOM_BOT_SUGGEST_DUNGEONS=0
    AC_PLAYERBOTS_GUILD_REPLIES_RATE=0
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

# The key file's only accepted shape: exactly one line
# AC_OLLAMA_CHAT_API_KEY=<key> (letters, digits, _ and - only: no quotes, no
# spaces), plus blank or #-comment lines. Compose parses this env_file for every
# command of the stack (also when the chat is off), and on a line it cannot
# parse (an unterminated quote) it fails that command and prints the value in
# its error; so anything else is refused before it can get that far.
AI_CHAT_KEY_LINE_RE='^AC_OLLAMA_CHAT_API_KEY=[A-Za-z0-9_-]+$'
AI_CHAT_KEY_IGNORED_RE='^[[:space:]]*(#.*)?$'
AI_CHAT_KEY_SHAPE_HINT='one line AC_OLLAMA_CHAT_API_KEY=<key>: no quotes, no spaces'

# ai_chat_key_file_shape_problems FILE — one line per problem with FILE's
# content shape (unreadable, "line N malformed", no key line, more than one),
# nothing when it has the accepted shape above. The content is only matched:
# grep -c counts and grep -n | cut -d: -f1 line numbers; no line's text is ever
# printed, stored or sourced.
ai_chat_key_file_shape_problems() {
    local file="$1" n bad shown=0 line_no
    if [ ! -r "$file" ] || [ -d "$file" ]; then
        echo "$file is not readable by $(id -un 2>/dev/null || echo "uid $EUID") (every docker compose command of the stack fails)"
        return 0
    fi
    bad="$(grep -a -c -v -E -e "$AI_CHAT_KEY_LINE_RE" -e "$AI_CHAT_KEY_IGNORED_RE" -- "$file" 2>/dev/null || true)"
    if [ "${bad:-0}" != 0 ]; then
        while IFS= read -r line_no; do
            if [[ $line_no =~ ^[0-9]+$ ]]; then
                echo "$file line $line_no is malformed (want $AI_CHAT_KEY_SHAPE_HINT)"
                shown=$((shown + 1))
            fi
        done < <(grep -a -n -v -E -e "$AI_CHAT_KEY_LINE_RE" -e "$AI_CHAT_KEY_IGNORED_RE" -- "$file" 2>/dev/null | cut -d: -f1 | head -n 5)
        # Without cut/head the count alone still names the problem.
        if [ "$shown" -eq 0 ]; then
            echo "$file has ${bad} malformed line(s) (want $AI_CHAT_KEY_SHAPE_HINT)"
        fi
    fi
    n="$(grep -a -c -E -e "$AI_CHAT_KEY_LINE_RE" -- "$file" 2>/dev/null || true)"
    if [ "${n:-0}" = 0 ]; then
        echo "$file has no AC_OLLAMA_CHAT_API_KEY= line (want $AI_CHAT_KEY_SHAPE_HINT)"
    elif [ "$n" != 1 ]; then
        echo "$file has more than one AC_OLLAMA_CHAT_API_KEY= line (want $AI_CHAT_KEY_SHAPE_HINT)"
    fi
}

# ai_chat_key_file_unusable STACK_DIR — the problems that break every compose
# command of the stack when the key file exists (unreadable or malformed);
# nothing when it is absent (Compose skips an absent optional env_file) or usable.
ai_chat_key_file_unusable() {
    local file="$1/$AI_CHAT_KEY_FILE_REL"
    if [ -e "$file" ] || [ -L "$file" ]; then
        ai_chat_key_file_shape_problems "$file"
    fi
}

# ai_chat_key_file_problems STACK_DIR — one line per problem with the key file
# and its directory, nothing when it is ready (exists, readable by this user,
# owned by this user, mode 600, dir mode 700, the accepted shape). Uses
# test/stat and ai_chat_key_file_shape_problems only.
ai_chat_key_file_problems() {
    local dir="$1/$AI_CHAT_SECRETS_DIR_REL" file="$1/$AI_CHAT_KEY_FILE_REL" uid="$EUID" me mode
    me="$(id -un 2>/dev/null || echo "uid $uid")"
    if [ ! -d "$dir" ] || [ -L "$dir" ]; then
        echo "$dir is missing (create it: mkdir -m 700 $dir)"
    elif [ "$(stat -c %a "$dir" 2>/dev/null)" != 700 ]; then
        echo "$dir has mode $(stat -c %a "$dir" 2>/dev/null || echo unknown) (want 700: chmod 700 $dir)"
    fi
    if [ ! -f "$file" ] || [ -L "$file" ]; then
        echo "$file is missing (write $AI_CHAT_KEY_SHAPE_HINT into it, mode 600)"
        return 0
    fi
    if [ ! -r "$file" ]; then
        echo "$file is not readable by $me (Compose, the boot unit and the admin app read it as this user)"
    else
        ai_chat_key_file_shape_problems "$file"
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

# redact_secrets — copy stdin to stdout with the AI chat key, and whatever
# Compose quotes from an env_file it cannot parse, replaced by [redacted]:
# an Anthropic key (the pattern is spelled sk-an[t]- so that no key prefix
# appears in the repository), the tail after "unterminated quoted value", the
# tail of any "ollama-chat.env: line N:" message, and the value of an
# AC_OLLAMA_CHAT_API_KEY* assignment. Unbuffered, so long output streams.
# Used on every docker compose stderr the scripts print (with_redacted_stderr).
redact_secrets() {
    sed -u -E \
        -e 's/sk-an[t]-[A-Za-z0-9_-]+/[redacted]/g' \
        -e 's/(unterminated quoted value).*/\1 [redacted]/' \
        -e '/unterminated quoted value \[redacted\]$/!s/(ollama-chat\.env: line [0-9]+: ).*/\1[redacted]/' \
        -e 's/(AC_OLLAMA_CHAT_API_KEY(_HEADER)?["'"'"']?[[:space:]]*[=:][[:space:]]*)[^<[:space:]].*/\1[redacted]/'
}

# with_redacted_stderr CMD... — run CMD with its stderr passed through
# redact_secrets (stdout untouched); returns CMD's exit status, with or
# without pipefail.
with_redacted_stderr() {
    { "$@" 2>&1 1>&3 3>&- | redact_secrets >&2; return "${PIPESTATUS[0]}"; } 3>&1
}
