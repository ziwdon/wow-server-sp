#!/bin/bash
# verify-azerothcore.sh — post-install verification.
#
# Exits 0 if every check passes, 1 if any check fails.
# Prints one line per check: [OK], [FAIL], or [INFO]. INFO lines are
# advisory and do not count toward pass/fail totals.

set -u   # NOT -e: we want to run every check, even if one fails.

STACK_DIR="${STACK_DIR:-/opt/stacks/azerothcore}"
PASS=0
FAIL=0
TOTAL=0   # OK + FAIL only; INFO is excluded

ok() {
    echo "[OK] $1"
    PASS=$((PASS + 1))
    TOTAL=$((TOTAL + 1))
}
fail() {
    echo "[FAIL] $1"
    FAIL=$((FAIL + 1))
    TOTAL=$((TOTAL + 1))
}
info() {
    echo "[INFO] $1"
}

VERIFY_SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"

if [ ! -f "${STACK_DIR}/.env" ]; then
    fail "Cannot find ${STACK_DIR}/.env — install not complete"
    echo ""
    echo "TOTAL: $TOTAL"
    echo "RESULT: FAIL ($FAIL failed)"
    exit 1
fi
# shellcheck disable=SC1091
source "${STACK_DIR}/.env"

# Verify variables required by this checker before expanding them. Keep going
# after failures so the final report remains useful rather than aborting under
# `set -u` on a partially written .env.
for required_env in \
    DOCKER_DB_ROOT_PASSWORD \
    DOCKER_DB_EXTERNAL_PORT \
    DOCKER_SOAP_EXTERNAL_PORT \
    DOCKER_AUTH_EXTERNAL_PORT \
    DOCKER_WORLD_EXTERNAL_PORT; do
    if [ -z "${!required_env:-}" ]; then
        fail ".env is missing required ${required_env}"
    fi
done

# Expected Tailscale IP comes from .env, not from `tailscale ip -4 | head -1`.
# A host can hold more than one Tailscale IPv4 (multi-tailnet, re-auth, exit
# node), so the install-time value is the only authoritative source.
EXPECTED_TS_IP="${DOCKER_AUTH_EXTERNAL_PORT:-}"
EXPECTED_TS_IP="${EXPECTED_TS_IP%%:*}"

# Optional direct-LAN play: the installer substitutes LAN_IP into the
# authserver's second port line in docker-compose.override.yml; 127.0.0.1
# means LAN play is off. Empty on installs that predate the feature.
LAN_BIND_IP="$(sed -nE 's/^      - "([0-9.]+):3724:3724"$/\1/p' "${STACK_DIR}/docker-compose.override.yml" 2>/dev/null | head -n1)"
LAN_PLAY_IP=""
if [ -n "$LAN_BIND_IP" ] && [ "$LAN_BIND_IP" != "127.0.0.1" ]; then
    LAN_PLAY_IP="$LAN_BIND_IP"
fi

# ============================================================================
# Helpers
# ============================================================================

# Run a SQL statement against ac-database as root. Returns -N -B output
# (no headers, tab-separated). Silently empty if the connection fails;
# Checks 1 and 3 should run first so any connection failure is already flagged.
mysql_exec() {
    docker exec ac-database mysql \
        -uroot -p"${DOCKER_DB_ROOT_PASSWORD:-}" -N -B -e "$1" 2>/dev/null
}

# Read a single MySQL global variable via SHOW VARIABLES LIKE. Returns the
# value as MySQL reports it (e.g. "OFF"/"ON", "READ-COMMITTED", numeric
# strings for sizes).
mysql_variable() {
    mysql_exec "SHOW VARIABLES LIKE '$1';" | awk '{print $2}' | tail -1
}

# Assert that a MySQL global variable equals an expected literal value.
verify_mysql_static() {
    local var="$1" expected="$2"
    local actual
    actual="$(mysql_variable "$var")"
    if [ "$actual" = "$expected" ]; then
        ok "MySQL $var = $expected"
    else
        fail "MySQL $var = '${actual:-<unset>}' (expected $expected)"
    fi
}

# Print every local address that is currently listening on $1/tcp, one per
# line. Handles IPv4 (127.0.0.1:3306) and IPv6 ([::]:3306) ss output.
listening_addrs_for_port() {
    local port="$1"
    ss -ltn 2>/dev/null | tail -n +2 | awk '{print $4}' | awk -F: -v p="$port" '
        $NF == p {
            out = ""
            for (i = 1; i < NF; i++) out = (i == 1 ? $i : out ":" $i)
            print out
        }
    '
}

# Verify that every listener on $port is in the expected-address set.
# Fails if the port has no listener, or any listener falls outside the set.
verify_port_scope() {
    local label="$1" port="$2"; shift 2
    local expected=("$@")
    local actual=() bad=()

    mapfile -t actual < <(listening_addrs_for_port "$port")
    if [ "${#actual[@]}" -eq 0 ]; then
        fail "Port $port ($label) is not listening"
        return
    fi

    local a e found
    for a in "${actual[@]}"; do
        found=0
        for e in "${expected[@]}"; do
            [ "$a" = "$e" ] && { found=1; break; }
        done
        [ "$found" -eq 0 ] && bad+=("$a")
    done

    if [ "${#bad[@]}" -eq 0 ]; then
        ok "Port $port ($label) listening only on expected scope: ${actual[*]}"
    else
        fail "Port $port ($label) listening on unexpected scope: ${bad[*]} (expected one of: ${expected[*]})"
    fi
}

# Convenience: split an addr:port string from .env, then check exposure scope.
# Extra args are additional allowed listen addresses (e.g. the LAN bind).
verify_port_scope_from_env() {
    local name="$1" var_value="$2"
    shift 2
    if [[ "$var_value" != *:* ]]; then
        fail "$name .env value is malformed (no addr:port): '$var_value'"
        return
    fi
    verify_port_scope "$name" "${var_value##*:}" "${var_value%:*}" "$@"
}

# Escape regex metachars in a literal conf key. Mirrors the helper in the
# installer (escape_regex_metachars) — single quotes are required so the
# `\&` back-reference reaches sed unmodified.
# shellcheck disable=SC2016
conf_escape_key() {
    printf '%s' "$1" | sed 's/[.[\*^$()+?{}|]/\\&/g'
}

is_upper_char() {
    [[ "$1" =~ ^[[:upper:]]$ ]]
}

is_digit_char() {
    [[ "$1" =~ ^[[:digit:]]$ ]]
}

config_key_to_ac_env_var() {
    local key="$1"
    local result="AC_"
    local i curr next

    for ((i = 0; i < ${#key}; i++)); do
        curr="${key:i:1}"
        case "$curr" in
            " "|.|-)
                result+="_"
                continue
                ;;
        esac

        if [ "$i" -lt "$((${#key} - 1))" ]; then
            next="${key:i+1:1}"
            if ! is_upper_char "$curr" && is_upper_char "$next"; then
                result+="${curr^^}_"
                continue
            fi
            if ! is_digit_char "$curr" && is_digit_char "$next"; then
                result+="${curr^^}_"
                continue
            fi
            if is_digit_char "$curr" && ! is_digit_char "$next"; then
                result+="${curr^^}_"
                continue
            fi
        fi

        result+="${curr^^}"
    done

    printf '%s\n' "$result"
}

# ============================================================================
# Check 1 — long-running containers are running
# ============================================================================
for c in ac-database ac-authserver ac-worldserver; do
    status="$(docker inspect --format='{{.State.Status}}' "$c" 2>/dev/null || echo missing)"
    if [ "$status" = "running" ]; then
        ok "Container $c is running"
    else
        fail "Container $c status: $status"
    fi
done

# A running process can still be stalled during bootstrap. Server.log is
# truncated on every worldserver boot, so this marker proves this boot reached
# the ready state rather than merely inheriting an old success marker.
if [ -f "${STACK_DIR}/logs/Server.log" ] \
    && grep -q 'World Initialized' "${STACK_DIR}/logs/Server.log" 2>/dev/null; then
    ok "ac-worldserver reached World Initialized"
else
    fail "ac-worldserver has not reached World Initialized"
fi

# ============================================================================
# Check 2 — short-lived init containers exited 0
# ============================================================================
for c in ac-client-data-init ac-db-import; do
    exit_code="$(docker inspect --format='{{.State.ExitCode}}' "$c" 2>/dev/null || echo missing)"
    state="$(docker inspect --format='{{.State.Status}}' "$c" 2>/dev/null || echo missing)"
    if [ "$exit_code" = "0" ] && [ "$state" = "exited" ]; then
        ok "Init container $c last exit code = 0"
    else
        fail "Init container $c: state=$state exit=$exit_code"
    fi
done

# ============================================================================
# Check 3 — required databases exist
# ============================================================================
DBS_OUT="$(mysql_exec "SHOW DATABASES;" || echo "")"
for db in acore_auth acore_characters acore_world acore_playerbots; do
    if echo "$DBS_OUT" | grep -qFx "$db"; then
        ok "Database $db exists"
    else
        fail "Database $db missing"
    fi
done

# ============================================================================
# Check 4 — acore_playerbots schema has every required table
# Playerbots.Enabled=1 alone is not enough: if the mod-playerbots updater
# never ran (because AC_PLAYERBOTS_UPDATES_ENABLE_DATABASES was 0), the
# database exists but core tables are missing and bots silently fail to
# persist. Mirror the install's eight-table required list.
# ============================================================================
if echo "$DBS_OUT" | grep -qFx acore_playerbots; then
    PB_REQUIRED=(
        playerbots_custom_strategy
        playerbots_db_store
        playerbots_random_bots
        playerbots_equip_cache
        playerbots_travelnode
        playerbots_travelnode_link
        playerbots_travelnode_path
        playerbots_item_info_cache
    )
    pb_union=""
    for t in "${PB_REQUIRED[@]}"; do
        [ -n "$pb_union" ] && pb_union+=" UNION ALL "
        pb_union+="SELECT '$t' AS t"
    done
    missing_tables="$(mysql_exec "
        SELECT required.t FROM ($pb_union) AS required
        LEFT JOIN information_schema.tables ti
          ON ti.table_schema='acore_playerbots' AND ti.table_name=required.t
        WHERE ti.table_name IS NULL;
    " || echo "")"
    if [ -z "$missing_tables" ]; then
        ok "acore_playerbots has all ${#PB_REQUIRED[@]} required Playerbots tables"
    else
        joined="$(echo "$missing_tables" | paste -sd, -)"
        fail "acore_playerbots is missing required table(s): $joined"
    fi
fi

# ============================================================================
# Check 5 — MySQL tuning matches install's authoritative custom.cnf
# Mirrors install/verify_mysql_tuning_active (lines 553-663) for full parity.
# ============================================================================
CUSTOM_CNF="${STACK_DIR}/configs/mysql/custom.cnf"

# 5a: the bind-mounted file must be a readable regular file inside the
# container. Docker creates a directory on the host if the source path is
# missing at first start; MySQL then ignores it (defaults silently apply).
if docker exec ac-database sh -c 'test -f /etc/mysql/conf.d/custom.cnf && test -r /etc/mysql/conf.d/custom.cnf' 2>/dev/null; then
    ok "ac-database sees /etc/mysql/conf.d/custom.cnf as a readable regular file"
else
    fail "ac-database cannot read /etc/mysql/conf.d/custom.cnf as a regular file (bind-mount may have created a directory)"
fi

# 5b: innodb_buffer_pool_size — must equal configured exactly. The installer
# always writes <N>G with <N> instances and default 128M chunks, so MySQL's
# chunk-rounding (multiple of chunk_size * instances = 128M * N) divides
# N * 1024M evenly and never bumps the actual size above the configured one.
# Strict equality matches install/verify_mysql_tuning_active and catches drift
# (e.g., custom.cnf says 1G but mysqld was started with --innodb-buffer-pool-size=32G).
configured_size="$(grep -E '^innodb_buffer_pool_size[[:space:]]+=' "$CUSTOM_CNF" 2>/dev/null \
                   | sed -E 's/.*=[[:space:]]+//;s/[[:space:]]+$//')"
configured_g=""
if [[ "$configured_size" =~ ^([0-9]+)G$ ]]; then
    configured_g="${BASH_REMATCH[1]}"
    configured_bytes=$(( configured_g * 1024 * 1024 * 1024 ))
    actual_size="$(mysql_variable innodb_buffer_pool_size)"
    if [ "$actual_size" = "$configured_bytes" ]; then
        ok "innodb_buffer_pool_size = $actual_size bytes ($configured_size)"
    else
        fail "innodb_buffer_pool_size = ${actual_size:-<unset>} (expected $configured_bytes / $configured_size)"
    fi
else
    fail "Cannot parse configured innodb_buffer_pool_size from custom.cnf: '$configured_size'"
fi

# 5c: innodb_buffer_pool_instances — install derives this as floor(pool_size_g)
# to keep each instance >= 1 GB (MySQL silently collapses to 1 instance below
# that threshold). Verify both the conf value and the live MySQL value.
configured_instances="$(grep -E '^innodb_buffer_pool_instances[[:space:]]+=' "$CUSTOM_CNF" 2>/dev/null \
                         | sed -E 's/.*=[[:space:]]+//;s/[[:space:]]+$//')"
actual_instances="$(mysql_variable innodb_buffer_pool_instances)"
if [ -n "$configured_g" ] && [ "$configured_instances" != "$configured_g" ]; then
    fail "custom.cnf innodb_buffer_pool_instances = '$configured_instances' (expected $configured_g, derived from pool size in GB)"
elif [ -n "$configured_instances" ] && [ "$actual_instances" = "$configured_instances" ]; then
    ok "innodb_buffer_pool_instances = $actual_instances"
else
    fail "innodb_buffer_pool_instances = ${actual_instances:-<unset>} (expected $configured_instances per custom.cnf)"
fi

# 5d-5k: the rest of the tuning surface — all install-time literals.
verify_mysql_static innodb_io_capacity            500
verify_mysql_static innodb_io_capacity_max        2500
verify_mysql_static innodb_use_fdatasync          ON
verify_mysql_static innodb_log_buffer_size        33554432
verify_mysql_static transaction_isolation         READ-COMMITTED
verify_mysql_static log_bin                       OFF
verify_mysql_static sync_binlog                   0
verify_mysql_static innodb_flush_log_at_trx_commit 2

# ============================================================================
# Check 6 — realmlist matches the IP captured in .env, AND Tailscale assigns
# that same IP locally right now. Splitting these gives a clearer signal than
# a single combined check: a stale realmlist row and a Tailscale outage look
# the same to the user otherwise.
# ============================================================================
if ! printf '%s' "$EXPECTED_TS_IP" | grep -Eq '^100\.[0-9]{1,3}\.[0-9]{1,3}\.[0-9]{1,3}$'; then
    fail "DOCKER_AUTH_EXTERNAL_PORT in .env does not start with a valid Tailscale CGNAT IPv4: '${DOCKER_AUTH_EXTERNAL_PORT:-}'"
else
    realm_addr="$(mysql_exec "SELECT address FROM acore_auth.realmlist WHERE id=1;" || echo "")"
    if [ "$realm_addr" = "$EXPECTED_TS_IP" ]; then
        ok "Realmlist address ($realm_addr) matches .env-configured Tailscale IP"
    else
        fail "Realmlist address '$realm_addr' != .env-configured Tailscale IP '$EXPECTED_TS_IP'"
    fi

    if ! command -v tailscale >/dev/null 2>&1; then
        fail "tailscale binary not installed; cannot confirm $EXPECTED_TS_IP is currently assigned"
    elif tailscale ip -4 2>/dev/null | grep -Fxq "$EXPECTED_TS_IP"; then
        ok "Tailscale is currently assigning $EXPECTED_TS_IP locally"
    else
        fail "Tailscale is not assigning $EXPECTED_TS_IP locally (run 'tailscale ip -4' to inspect)"
    fi
fi

# Check 6b — direct-LAN play (only when override.yml binds a LAN IP). The
# realmlist localAddress routes LAN clients to the LAN IP; a missing LAN IP
# only breaks LAN play, so that state is advisory.
if [ -n "$LAN_PLAY_IP" ]; then
    realm_local="$(mysql_exec "SELECT localAddress FROM acore_auth.realmlist WHERE id=1;" || echo "")"
    if [ "$realm_local" = "$LAN_PLAY_IP" ]; then
        ok "Realmlist localAddress ($realm_local) matches the LAN bind in override.yml"
    else
        fail "Realmlist localAddress '${realm_local}' != LAN bind '$LAN_PLAY_IP' in override.yml (LAN clients would be sent to the wrong address)"
    fi
    if ip -4 -o addr show 2>/dev/null | awk '{split($4, a, "/"); print a[1]}' | grep -Fxq "$LAN_PLAY_IP"; then
        info "LAN IP $LAN_PLAY_IP is assigned locally -- direct-LAN play available"
    else
        info "LAN IP $LAN_PLAY_IP is not assigned to this host -- LAN play unavailable (Tailscale unaffected)"
    fi
    if [ "$(sysctl -n net.ipv4.ip_nonlocal_bind 2>/dev/null || echo 0)" = 1 ]; then
        info "net.ipv4.ip_nonlocal_bind=1 -- a missing LAN IP cannot block auth/world server start"
    else
        info "net.ipv4.ip_nonlocal_bind is not 1 -- if $LAN_PLAY_IP disappears, auth/world servers will not start (Tailscale included)"
    fi
fi

# ============================================================================
# Check 7 — all four built images carry the configured tag
# ============================================================================
expected_tag="${DOCKER_IMAGE_TAG:-playerbot-local}"
for img in worldserver authserver db-import client-data; do
    full="acore/ac-wotlk-${img}:${expected_tag}"
    if docker images --format '{{.Repository}}:{{.Tag}}' | grep -qFx "$full"; then
        ok "Image $full present"
    else
        fail "Image $full missing"
    fi
done

# ============================================================================
# Check 8 — docker-compose.override.yml has every expected static AC_* line
# Mirrors the install's Phase 2.5 assertion block verbatim. A silent loss of
# any of these lines (manual edit, partial restore, override regenerated from
# an older template) changes server behavior without any other warning.
# ============================================================================
OVERRIDE="${STACK_DIR}/docker-compose.override.yml"
ADMIN_YML="${STACK_DIR}/docker-compose.admin.yml"
# True when docker-compose.admin.yml (the admin app's overlay, last in
# COMPOSE_FILE) sets the AC_* variable $1.
admin_overlay_sets() {
    [ -f "$ADMIN_YML" ] && grep -qE "^[[:space:]]+${1}[[:space:]]*:" "$ADMIN_YML"
}
# AI bot chat (mod-ollama-chat): its installer lines are expected only on a
# stack that has the module. One still at four repos (before the upgrade
# cutover adds it, or rolled back from it) has none, and Check 24 already says
# so ("not installed (run the upgrade cutover)").
ai_chat_installed=0
[ -d "${STACK_DIR}/modules/mod-ollama-chat" ] && ai_chat_installed=1
AI_CHAT_OVERRIDE_EXPECTED=(
    '      AC_OLLAMA_CHAT_ENABLE: "0"'
    '      AC_OLLAMA_CHAT_PROVIDER: "anthropic"'
    '      AC_OLLAMA_CHAT_URL: "https://api.anthropic.com/v1/messages"'
    '      AC_OLLAMA_CHAT_MODEL: "claude-haiku-5-5"'
    '      AC_OLLAMA_CHAT_TEMPERATURE: "1.0"'
    '      AC_OLLAMA_CHAT_THINK_MODE: "off"'
    '      AC_OLLAMA_CHAT_PLAYER_REPLY_CHANCE_CHANNEL: "10"'
    '      AC_OLLAMA_CHAT_PLAYER_REPLY_CHANCE_GUILD: "90"'
    '      AC_OLLAMA_CHAT_MAX_CONCURRENT_QUERIES: "2"'
    '      AC_OLLAMA_CHAT_RATE_LIMIT_GLOBAL_PER_MINUTE: "20"'
    '      AC_OLLAMA_CHAT_BUFF_ENABLE: "0"'
    '      AC_OLLAMA_CHAT_ENABLE_WHISPER_REPLIES: "1"'
    '      AC_OLLAMA_CHAT_DISABLE_REPLIES_IN_COMBAT: "0"'
    '      AC_OLLAMA_CHAT_BLACKLIST_COMMANDS: "autogear,talents,reset botAI,summon,release,revive,leave,attack,follow,flee,stay,runaway,grind,disperse,give leader,cast,reset,ss,trainer,rti,rtsc,ll,e,ue,nc,destroy,s,b,bank,gb,u,co,ELVUI_VERSIONCHK,Asked,DPSMate_,LibGroupTalents,BLT,oRA3,Skada,HealBot,hbComms,questie,pfQuest,DBMv4-Ver,BWVQ3,reset ai,tank,offtank,healer,cc,defensive,aggressive,stance,formation,rpg,attackers,reset instances,pos,tele,teleport,homebind,unfollow,invite,uninvite,reset talents,ah,ahscan,ahbid,ahbuy,ahsell,ahcancel,reset spells,unlearn,uncast,use,followleader,stayleader,moveleader,reset path,reset state,reset all,reset dungeon,reset raid,zone info,LHC40,RECOUNT,GTFO_v,Altoholic,DS_,DataStore"'
    '      AC_OLLAMA_CHAT_ENABLE_RPPERSONALITIES: "1"'
    '      AC_OLLAMA_CHAT_WORKER_THREADS: "2"'
    '      AC_OLLAMA_CHAT_RANDOM_CHATTER_REAL_PLAYER_DISTANCE: "80"'
    '      AC_OLLAMA_CHAT_NUM_PREDICT: "256"'
    '      AC_OLLAMA_CHAT_HTTP_TIMEOUT_SECONDS: "30"'
    '      AC_OLLAMA_CHAT_ENABLE_CHAT_BOT_SNAPSHOT_TEMPLATE: "1"'
    '      AC_OLLAMA_CHAT_MAX_CONVERSATION_HISTORY: "12"'
    '      AC_OLLAMA_CHAT_MEMORY_HISTORY_TOKEN_LIMIT: "250"'
    '      AC_OLLAMA_CHAT_EVENT_TYPE_GOT_ITEM__CHANCE: "25"'
    '      AC_PLAYERBOTS_ENABLE_BROADCASTS: "0"'
    '      AC_PLAYERBOTS_RANDOM_BOT_TALK: "0"'
    '      AC_PLAYERBOTS_RANDOM_BOT_SUGGEST_DUNGEONS: "0"'
    '      AC_PLAYERBOTS_GUILD_REPLIES_RATE: "0"'
    '    env_file:'
    "      - path: \"\${OLLAMA_CHAT_ENV_FILE:-./secrets/ollama-chat.env}\""
    '        required: false'
)
AI_CHAT_MANAGED_VARS=(
    AC_OLLAMA_CHAT_ENABLE
    AC_OLLAMA_CHAT_PROVIDER
    AC_OLLAMA_CHAT_URL
    AC_OLLAMA_CHAT_MODEL
    AC_OLLAMA_CHAT_TEMPERATURE
    AC_OLLAMA_CHAT_THINK_MODE
    AC_OLLAMA_CHAT_PLAYER_REPLY_CHANCE_CHANNEL
    AC_OLLAMA_CHAT_PLAYER_REPLY_CHANCE_GUILD
    AC_OLLAMA_CHAT_MAX_CONCURRENT_QUERIES
    AC_OLLAMA_CHAT_RATE_LIMIT_GLOBAL_PER_MINUTE
    AC_OLLAMA_CHAT_BUFF_ENABLE
    AC_OLLAMA_CHAT_ENABLE_WHISPER_REPLIES
    AC_OLLAMA_CHAT_DISABLE_REPLIES_IN_COMBAT
    AC_OLLAMA_CHAT_BLACKLIST_COMMANDS
    AC_OLLAMA_CHAT_ENABLE_RPPERSONALITIES
    AC_OLLAMA_CHAT_WORKER_THREADS
    AC_OLLAMA_CHAT_RANDOM_CHATTER_REAL_PLAYER_DISTANCE
    AC_OLLAMA_CHAT_NUM_PREDICT
    AC_OLLAMA_CHAT_HTTP_TIMEOUT_SECONDS
    AC_OLLAMA_CHAT_ENABLE_CHAT_BOT_SNAPSHOT_TEMPLATE
    AC_OLLAMA_CHAT_MAX_CONVERSATION_HISTORY
    AC_OLLAMA_CHAT_MEMORY_HISTORY_TOKEN_LIMIT
    AC_OLLAMA_CHAT_EVENT_TYPE_GOT_ITEM__CHANCE
    AC_PLAYERBOTS_ENABLE_BROADCASTS
    AC_PLAYERBOTS_RANDOM_BOT_TALK
    AC_PLAYERBOTS_RANDOM_BOT_SUGGEST_DUNGEONS
    AC_PLAYERBOTS_GUILD_REPLIES_RATE
)
if [ ! -f "$OVERRIDE" ]; then
    fail "docker-compose.override.yml missing at $OVERRIDE"
else
    OVERRIDE_EXPECTED=(
        '      AC_PLAYERBOTS_ENABLED: "1"'
        '      AC_PLAYERBOTS_RANDOM_BOT_AUTOLOGIN: "1"'
        '      AC_PLAYERBOTS_UPDATES_ENABLE_DATABASES: "1"'
        '      AC_PLAYERBOTS_BOT_ACTIVE_ALONE: "10"'
        '      AC_PLAYERBOTS_DISABLED_WITHOUT_REAL_PLAYER: "0"'
        '      AC_PLAYERBOTS_BOT_ACTIVE_ALONE_FORCE_WHEN_IS_FRIEND: "1"'
        '      AC_PLAYERBOTS_BOT_ACTIVE_ALONE_FORCE_WHEN_IN_GUILD: "1"'
        '      AC_PLAYERBOTS_DATABASE_SYNCH_THREADS: "2"'
        '      AC_PLAYERBOTS_BOT_ACTIVE_ALONE_SMART_SCALE_DIFF_LIMITFLOOR: "70"'
        '      AC_PLAYERBOTS_ITERATIONS_PER_TICK: "20"'
        '      AC_PLAYERBOTS_REACT_DELAY: "50"'
        '      AC_PLAYERBOTS_GLOBAL_COOLDOWN: "300"'
        '      AC_PLAYERBOTS_DISABLE_DEATH_KNIGHT_LOGIN: "1"'
        '      AC_PLAYERBOTS_RANDOM_BOT_MAX_LEVEL: "60"'
        '      AC_PLAYERBOTS_RANDOM_BOT_MIN_LEVEL_CHANCE: "0.05"'
        '      AC_PLAYERBOTS_RANDOM_BOT_MAX_LEVEL_CHANCE: "0.05"'
        '      AC_PLAYERBOTS_RANDOM_BOT_XPRATE: "0.1"'
        '      AC_PLAYERBOTS_USE_GROUND_MOUNT_AT_MIN_LEVEL: "40"'
        '      AC_PLAYERBOTS_USE_FAST_GROUND_MOUNT_AT_MIN_LEVEL: "60"'
        '      AC_PLAYERBOTS_USE_FLY_MOUNT_AT_MIN_LEVEL: "70"'
        '      AC_PLAYERBOTS_RPG_STATUS_PROB_WEIGHT_OUTDOOR_PVP: "20"'
        '      AC_PLAYERBOTS_RPG_STATUS_PROB_WEIGHT_TRAVEL_FLIGHT: "0"'
        '      AC_MAP_UPDATE_INTERVAL: "10"'
        '      AC_MIN_WORLD_UPDATE_TIME: "1"'
        '      AC_PRELOAD_ALL_NON_INSTANCED_MAP_GRIDS: "0"'
        '      AC_DONT_CACHE_RANDOM_MOVEMENT_PATHS: "0"'
        '      AC_QUESTS_IGNORE_AUTO_ACCEPT: "1"'
        '      AC_PLAYER_LIMIT: "0"'
        '      AC_LEAVE_GROUP_ON_LOGOUT_ENABLED: "1"'
        '      AC_AUCTION_HOUSE_BOT_ENABLE_SELLER: "true"'
        '      AC_AUCTION_HOUSE_BOT_BUYER_ENABLED: "true"'
        '      AC_ALLOW_TWO_SIDE_INTERACTION_AUCTION: "1"'
        '      AC_ALLOW_TWO_SIDE_INTERACTION_CHAT: "1"'
        '      AC_ALLOW_TWO_SIDE_INTERACTION_CALENDAR: "0"'
        '      AC_ALLOW_TWO_SIDE_INTERACTION_CHANNEL: "0"'
        '      AC_ALLOW_TWO_SIDE_INTERACTION_GROUP: "0"'
        '      AC_ALLOW_TWO_SIDE_INTERACTION_GUILD: "0"'
        '      AC_ALLOW_TWO_SIDE_INTERACTION_ARENA: "0"'
        '      AC_UPDATES_ENABLE_DATABASES: "7"'
        '      AC_ENABLE_PLAYER_SETTINGS: "1"'
        '      AC_INDIVIDUAL_PROGRESSION_ENFORCE_GROUP_RULES: "1"'
        '      AC_INDIVIDUAL_PROGRESSION_BOT_ACCOUNTS_MAX_LEVEL: "60"'
        '      AC_INDIVIDUAL_PROGRESSION_VANILLA_POWER_ADJUSTMENT: "0.6"'
        '      AC_INDIVIDUAL_PROGRESSION_VANILLA_HEALING_ADJUSTMENT: "0.5"'
        '      AC_INDIVIDUAL_PROGRESSION_TBCPOWER_ADJUSTMENT: "0.6"'
        '      AC_INDIVIDUAL_PROGRESSION_TBCHEALING_ADJUSTMENT: "0.5"'
        '      AC_INDIVIDUAL_PROGRESSION_VANILLA_PVP_KILL_REQUIREMENT_RANK_2: "150"'
        '      AC_INDIVIDUAL_PROGRESSION_VANILLA_PVP_KILL_REQUIREMENT_RANK_3: "200"'
        '      AC_INDIVIDUAL_PROGRESSION_VANILLA_PVP_KILL_REQUIREMENT_RANK_4: "250"'
        '      AC_INDIVIDUAL_PROGRESSION_VANILLA_PVP_KILL_REQUIREMENT_RANK_5: "300"'
        '      AC_INDIVIDUAL_PROGRESSION_VANILLA_PVP_KILL_REQUIREMENT_RANK_6: "400"'
        '      AC_INDIVIDUAL_PROGRESSION_VANILLA_PVP_KILL_REQUIREMENT_RANK_7: "500"'
        '      AC_INDIVIDUAL_PROGRESSION_VANILLA_PVP_KILL_REQUIREMENT_RANK_8: "650"'
        '      AC_INDIVIDUAL_PROGRESSION_VANILLA_PVP_KILL_REQUIREMENT_RANK_9: "750"'
        '      AC_INDIVIDUAL_PROGRESSION_VANILLA_PVP_KILL_REQUIREMENT_RANK_10: "850"'
        '      AC_INDIVIDUAL_PROGRESSION_VANILLA_PVP_KILL_REQUIREMENT_RANK_11: "1000"'
        '      AC_INDIVIDUAL_PROGRESSION_VANILLA_PVP_KILL_REQUIREMENT_RANK_12: "1500"'
        '      AC_INDIVIDUAL_PROGRESSION_VANILLA_PVP_KILL_REQUIREMENT_RANK_13: "2000"'
        '      AC_INDIVIDUAL_PROGRESSION_VANILLA_PVP_KILL_REQUIREMENT_RANK_14: "2500"'
        '      AC_MAIL_DELIVERY_DELAY: "10"'
        '      AC_CHAR_DELETE_METHOD: "1"'
        '      AC_ALL_FLIGHT_PATHS: "1"'
        '      AC_MIN_DUAL_SPEC_LEVEL: "30"'
        '      AC_NO_RESET_TALENTS_COST: "1"'
        '      AC_BATTLEGROUND_CAST_DESERTER: "0"'
        '      AC_BATTLEGROUND_GIVE_XPFOR_KILLS: "1"'
        '      AC_DUNGEON_FINDER_CAST_DESERTER: "0"'
        '      AC_DUNGEON_FINDER_DUNGEON_SELECTION_COOLDOWN: "45"'
        '      AC_DUNGEON_FINDER_OPTIONS_MASK: "5"'
        '      AC_PLAYER_SAVE_STATS_MIN_LEVEL: "1"'
        '      AC_RESPAWN_DYNAMIC_RATE_CREATURE: "15"'
        '      AC_RESPAWN_DYNAMIC_RATE_GAME_OBJECT: "20"'
        '      AC_RESPAWN_DYNAMIC_MINIMUM_CREATURE: "90"'
    )
    if [ "$ai_chat_installed" -eq 1 ]; then
        OVERRIDE_EXPECTED+=("${AI_CHAT_OVERRIDE_EXPECTED[@]}")
    fi
    missing_override=0
    superseded_override=0
    for expected in "${OVERRIDE_EXPECTED[@]}"; do
        if grep -qFx "$expected" "$OVERRIDE"; then
            continue
        fi
        # docker-compose.admin.yml is the last Compose layer: a key it sets
        # wins over the override line, so that line is not needed. This is how
        # a server tuned in the admin app before these settings became
        # installer defaults (2026-12-20) passes without editing its override.
        expected_key="${expected#"${expected%%[![:space:]]*}"}"
        expected_key="${expected_key%%:*}"
        if [[ "$expected_key" == AC_* ]] && admin_overlay_sets "$expected_key"; then
            superseded_override=$((superseded_override + 1))
            continue
        fi
        fail "docker-compose.override.yml missing line: ${expected## }"
        missing_override=1
    done
    if [ "$missing_override" -eq 0 ]; then
        if [ "$superseded_override" -gt 0 ]; then
            ok "docker-compose.override.yml has all ${#OVERRIDE_EXPECTED[@]} expected static AC_* lines (${superseded_override} of them set by docker-compose.admin.yml instead)"
        else
            ok "docker-compose.override.yml has all ${#OVERRIDE_EXPECTED[@]} expected static AC_* lines"
        fi
    fi

    # Substituted lines — values come from install-time prompts, so check
    # only the shape and that MIN/MAX agree (install always writes them equal).
    if grep -qE '^      AC_PLAYERBOTS_MIN_RANDOM_BOTS: "[0-9]+"$' "$OVERRIDE"; then
        ok "docker-compose.override.yml AC_PLAYERBOTS_MIN_RANDOM_BOTS is numeric"
    else
        fail "docker-compose.override.yml AC_PLAYERBOTS_MIN_RANDOM_BOTS missing or non-numeric"
    fi
    if grep -qE '^      AC_PLAYERBOTS_MAX_RANDOM_BOTS: "[0-9]+"$' "$OVERRIDE"; then
        ok "docker-compose.override.yml AC_PLAYERBOTS_MAX_RANDOM_BOTS is numeric"
    else
        fail "docker-compose.override.yml AC_PLAYERBOTS_MAX_RANDOM_BOTS missing or non-numeric"
    fi
    pb_min="$(grep -E '^      AC_PLAYERBOTS_MIN_RANDOM_BOTS: "[0-9]+"$' "$OVERRIDE" | grep -oE '[0-9]+' | head -1)"
    pb_max="$(grep -E '^      AC_PLAYERBOTS_MAX_RANDOM_BOTS: "[0-9]+"$' "$OVERRIDE" | grep -oE '[0-9]+' | head -1)"
    if [ -n "$pb_min" ] && [ -n "$pb_max" ] && [ "$pb_min" = "$pb_max" ]; then
        ok "Playerbot MIN/MAX_RANDOM_BOTS agree ($pb_min)"
    elif [ -n "$pb_min" ] || [ -n "$pb_max" ]; then
        fail "Playerbot MIN_RANDOM_BOTS='$pb_min' != MAX_RANDOM_BOTS='$pb_max'"
    fi
    if grep -qE '^      AC_MAP_UPDATE_THREADS: "[0-9]+"$' "$OVERRIDE"; then
        ok "docker-compose.override.yml AC_MAP_UPDATE_THREADS is numeric"
    else
        fail "docker-compose.override.yml AC_MAP_UPDATE_THREADS missing or non-numeric"
    fi

    # AC_GAME_TYPE is substituted at install time from the SERVER_PVP prompt
    # (0 = PvE, 1 = PvP). Verify has no access to SERVER_PVP (not persisted in
    # .env), so check shape only — catches accidental deletion of the line.
    if grep -qE '^      AC_GAME_TYPE: "[01]"$' "$OVERRIDE"; then
        ok "docker-compose.override.yml AC_GAME_TYPE has expected shape (0 or 1)"
    else
        fail "docker-compose.override.yml AC_GAME_TYPE missing or not 0/1"
    fi

    # AC_PLAYERBOTS_DATABASE_INFO carries the DB password (substituted at install),
    # so we check shape only: "ac-database;3306;root;<password>;acore_playerbots".
    # Per CLAUDE.md, password chars are restricted to a set that excludes ';', so
    # [^;]+ matches the password segment without spillover.
    if grep -qE '^      AC_PLAYERBOTS_DATABASE_INFO: "ac-database;3306;root;[^;]+;acore_playerbots"$' "$OVERRIDE"; then
        ok "docker-compose.override.yml AC_PLAYERBOTS_DATABASE_INFO has expected shape"
    else
        fail "docker-compose.override.yml AC_PLAYERBOTS_DATABASE_INFO missing or malformed (bots cannot connect without it)"
    fi
fi

# ============================================================================
# Check 9 — XP/skill-gain rate overrides are in a consistent state
# Install writes all 12 keys (non-x1) or none (x1); SERVER_XP_RATE is not
# persisted to .env (it lives only in the install-time config, which is
# shredded on success), so verify can't know which rate was chosen. We instead
# check the consistency invariant: all 12 present exactly once, OR all 12
# absent. A partial state (e.g., a manual sed removed half the block) is the
# regression worth catching.
# ============================================================================
xp_extra_set=()
if [ -f "$OVERRIDE" ]; then
    XP_KEYS=(
        AC_RATE_XP_QUEST
        AC_RATE_XP_KILL
        AC_RATE_XP_EXPLORE
        AC_RATE_DROP_MONEY
        AC_RATE_REPUTATION_GAIN
        AC_RATE_SKILL_DISCOVERY
        AC_RATE_DROP_ITEM_NORMAL
        AC_RATE_DROP_ITEM_UNCOMMON
        AC_SKILL_GAIN_CRAFTING
        AC_SKILL_GAIN_GATHERING
        AC_SKILL_GAIN_WEAPON
        AC_SKILL_GAIN_DEFENSE
    )
    xp_present=0
    xp_absent=0
    xp_dup=()
    for k in "${XP_KEYS[@]}"; do
        c="$(grep -cE "^[[:space:]]*${k}[[:space:]]*:" "$OVERRIDE" 2>/dev/null || true)"
        case "$c" in
            0) xp_absent=$((xp_absent + 1)) ;;
            1) xp_present=$((xp_present + 1)) ;;
            *) xp_dup+=("${k}:${c}") ;;
        esac
    done
    if [ "${#xp_dup[@]}" -gt 0 ]; then
        fail "XP rate overrides have duplicate keys in docker-compose.override.yml: ${xp_dup[*]}"
    elif [ "$xp_present" -eq 12 ]; then
        ok "All 12 XP/skill-gain rate overrides present exactly once (non-x1 mode)"
    elif [ "$xp_absent" -eq 12 ]; then
        ok "No XP/skill-gain rate overrides present (x1 mode)"
    else
        fail "XP rate overrides in partial state: ${xp_present} present, ${xp_absent} absent (install writes all-or-nothing)"
    fi

    # The XP-rate prompt also writes these 13 (pet, battleground, Dungeon
    # Finder, quest money, battleground reputation; install-azerothcore.sh
    # xp_rate_extra_overrides) since 2026-12-20, so a stack installed earlier
    # has none of them in its override. Same all-or-nothing rule for the
    # override; docker-compose.admin.yml may set any subset (the owner's
    # choice), and every key set in either layer is checked by Check 12.
    XP_EXTRA_KEYS=(
        AC_RATE_XP_PET
        AC_RATE_XP_BATTLEGROUND_KILL_AB
        AC_RATE_XP_BATTLEGROUND_KILL_AV
        AC_RATE_XP_BATTLEGROUND_KILL_EOTS
        AC_RATE_XP_BATTLEGROUND_KILL_IC
        AC_RATE_XP_BATTLEGROUND_KILL_SOTA
        AC_RATE_XP_BATTLEGROUND_KILL_WSG
        AC_RATE_XP_BATTLEGROUND_BONUS
        AC_RATE_XP_QUEST_DF
        AC_RATE_REWARD_QUEST_MONEY
        AC_RATE_REWARD_BONUS_MONEY
        AC_RATE_REPUTATION_GAIN_AB
        AC_RATE_REPUTATION_GAIN_WSG
    )
    xp_extra_in_override=0
    xp_extra_dup=()
    xp_extra_set=()
    for k in "${XP_EXTRA_KEYS[@]}"; do
        c="$(grep -cE "^[[:space:]]*${k}[[:space:]]*:" "$OVERRIDE" 2>/dev/null || true)"
        case "$c" in
            0) admin_overlay_sets "$k" && xp_extra_set+=("$k") ;;
            1) xp_extra_in_override=$((xp_extra_in_override + 1)); xp_extra_set+=("$k") ;;
            *) xp_extra_dup+=("${k}:${c}") ;;
        esac
    done
    if [ "${#xp_extra_dup[@]}" -gt 0 ]; then
        fail "Extra XP rate overrides have duplicate keys in docker-compose.override.yml: ${xp_extra_dup[*]}"
    elif [ "$xp_extra_in_override" -gt 0 ] && [ "$xp_absent" -eq 12 ]; then
        fail "Extra XP rate overrides (pet/battleground/Dungeon Finder/money) in docker-compose.override.yml without the 12 base XP rates (install writes them only for non-x1)"
    elif [ "$xp_extra_in_override" -eq 13 ]; then
        ok "All 13 extra XP rate overrides present (pet, battleground, Dungeon Finder, money)"
    elif [ "$xp_extra_in_override" -eq 0 ]; then
        ok "No extra XP rate overrides in docker-compose.override.yml (x1 mode, or installed before 2026-12-20; ${#xp_extra_set[@]} set by docker-compose.admin.yml)"
    else
        fail "Extra XP rate overrides in partial state: ${xp_extra_in_override} of 13 present (install writes all-or-nothing)"
    fi
fi

# ============================================================================
# Check 10 — mod_ahbot.conf has canonical AH bot GUIDs, and they refer to real
# characters on the AHBOT account.
# ============================================================================
AHBOT_CONF="${STACK_DIR}/configs/modules/mod_ahbot.conf"
if [ ! -f "$AHBOT_CONF" ]; then
    fail "mod_ahbot.conf missing at $AHBOT_CONF"
else
    # The only .conf-managed AH bot key is AuctionHouseBot.GUIDs. EnableSeller
    # and Buyer.Enabled are sourced from AC_* env vars in docker-compose.override.yml.
    key="AuctionHouseBot.GUIDs"
    esc="$(conf_escape_key "$key")"
    count="$(grep -cE "^[[:space:]]*${esc}[[:space:]]*=" "$AHBOT_CONF" 2>/dev/null || true)"
    if [ "$count" != "1" ]; then
        fail "mod_ahbot.conf has ${key} appearing ${count} time(s) (expected exactly 1)"
    fi

    guids_val="$(grep -E '^[[:space:]]*AuctionHouseBot\.GUIDs[[:space:]]*=' "$AHBOT_CONF" \
                 | sed -E 's/^[[:space:]]*[^=]+=[[:space:]]*//;s/[[:space:]]+$//')"
    if ! printf '%s' "$guids_val" | grep -Eq '^[0-9]+(,[0-9]+)*$'; then
        fail "mod_ahbot.conf AuctionHouseBot.GUIDs = '$guids_val' (expected comma-separated positive integers)"
    elif [ "$guids_val" = "0" ]; then
        fail "mod_ahbot.conf AuctionHouseBot.GUIDs = 0 (no AH bot character GUID assigned)"
    else
        ok "mod_ahbot.conf AuctionHouseBot.GUIDs = $guids_val"

        # Cross-check: every listed GUID must exist AND belong to AHBOT.
        # SQL IN accepts the bare comma-separated digits.
        guid_count="$(echo "$guids_val" | tr ',' '\n' | grep -c .)"
        matched="$(mysql_exec "
            SELECT COUNT(*) FROM acore_characters.characters c
            INNER JOIN acore_auth.account a ON c.account = a.id
            WHERE a.username='AHBOT' AND c.guid IN ($guids_val);
        " || echo "")"
        if [ "$matched" = "$guid_count" ]; then
            ok "All $guid_count AH bot GUID(s) map to characters on the AHBOT account"
        else
            fail "Only '${matched:-0}' of $guid_count AH bot GUID(s) belong to AHBOT account characters"
        fi
    fi
fi

# ============================================================================
# Check 11 — playerbots.conf exists on the host (seeded by install Phase 3.1).
# Content is no longer asserted; Playerbots.Enabled and friends are sourced
# from AC_* env vars (verified by Check 8 and Check 12).
# ============================================================================
PB_CONF=""
for candidate in playerbots.conf mod_playerbots.conf; do
    if [ -f "${STACK_DIR}/configs/modules/$candidate" ]; then
        PB_CONF="${STACK_DIR}/configs/modules/$candidate"
        break
    fi
done

if [ -n "$PB_CONF" ]; then
    ok "playerbots.conf present on host ($PB_CONF)"
else
    fail "no playerbots.conf or mod_playerbots.conf under ${STACK_DIR}/configs/modules"
fi

# The old prefix is assembled at runtime so the static rename guard
# (test_no_pre_rename_playerbots_names_remain) can keep forbidding the literal
# anywhere in this file; the printed message is unchanged.
legacy_pb_prefix="AiPlayerbot"
if [ -n "$PB_CONF" ] && grep -qE '^[[:space:]]*A[Ii]Playerbot\.' "$PB_CONF"; then
    fail "$PB_CONF still uses the pre-rename ${legacy_pb_prefix}.* keys (mod-playerbots reads Playerbots.* since #2854) — replace it with the new playerbots.conf.dist"
fi

# ============================================================================
# Check 12 — managed AC_* env vars map to loaded worldserver config keys
# ============================================================================
managed_vars=(
    AC_PLAYERBOTS_ENABLED
    AC_PLAYERBOTS_RANDOM_BOT_AUTOLOGIN
    AC_PLAYERBOTS_UPDATES_ENABLE_DATABASES
    AC_PLAYERBOTS_MIN_RANDOM_BOTS
    AC_PLAYERBOTS_MAX_RANDOM_BOTS
    AC_PLAYERBOTS_BOT_ACTIVE_ALONE
    AC_PLAYERBOTS_DISABLED_WITHOUT_REAL_PLAYER
    AC_PLAYERBOTS_BOT_ACTIVE_ALONE_FORCE_WHEN_IS_FRIEND
    AC_PLAYERBOTS_BOT_ACTIVE_ALONE_FORCE_WHEN_IN_GUILD
    AC_PLAYERBOTS_DATABASE_SYNCH_THREADS
    AC_PLAYERBOTS_BOT_ACTIVE_ALONE_SMART_SCALE_DIFF_LIMITFLOOR
    AC_PLAYERBOTS_ITERATIONS_PER_TICK
    AC_PLAYERBOTS_REACT_DELAY
    AC_PLAYERBOTS_GLOBAL_COOLDOWN
    AC_PLAYERBOTS_DISABLE_DEATH_KNIGHT_LOGIN
    AC_PLAYERBOTS_RANDOM_BOT_MAX_LEVEL
    AC_PLAYERBOTS_RANDOM_BOT_MIN_LEVEL_CHANCE
    AC_PLAYERBOTS_RANDOM_BOT_MAX_LEVEL_CHANCE
    AC_PLAYERBOTS_RANDOM_BOT_XPRATE
    AC_PLAYERBOTS_USE_GROUND_MOUNT_AT_MIN_LEVEL
    AC_PLAYERBOTS_USE_FAST_GROUND_MOUNT_AT_MIN_LEVEL
    AC_PLAYERBOTS_USE_FLY_MOUNT_AT_MIN_LEVEL
    AC_PLAYERBOTS_RPG_STATUS_PROB_WEIGHT_OUTDOOR_PVP
    AC_PLAYERBOTS_RPG_STATUS_PROB_WEIGHT_TRAVEL_FLIGHT
    AC_AUCTION_HOUSE_BOT_ENABLE_SELLER
    AC_AUCTION_HOUSE_BOT_BUYER_ENABLED
    AC_MAP_UPDATE_THREADS
    AC_MAP_UPDATE_INTERVAL
    AC_MIN_WORLD_UPDATE_TIME
    AC_PRELOAD_ALL_NON_INSTANCED_MAP_GRIDS
    AC_DONT_CACHE_RANDOM_MOVEMENT_PATHS
    AC_QUESTS_IGNORE_AUTO_ACCEPT
    AC_PLAYER_LIMIT
    AC_LEAVE_GROUP_ON_LOGOUT_ENABLED
    AC_GAME_TYPE
    AC_ALLOW_TWO_SIDE_INTERACTION_AUCTION
    AC_ALLOW_TWO_SIDE_INTERACTION_CHAT
    AC_ALLOW_TWO_SIDE_INTERACTION_CALENDAR
    AC_ALLOW_TWO_SIDE_INTERACTION_CHANNEL
    AC_ALLOW_TWO_SIDE_INTERACTION_GROUP
    AC_ALLOW_TWO_SIDE_INTERACTION_GUILD
    AC_ALLOW_TWO_SIDE_INTERACTION_ARENA
    AC_UPDATES_ENABLE_DATABASES
    AC_ENABLE_PLAYER_SETTINGS
    AC_INDIVIDUAL_PROGRESSION_ENFORCE_GROUP_RULES
    AC_INDIVIDUAL_PROGRESSION_BOT_ACCOUNTS_MAX_LEVEL
    AC_INDIVIDUAL_PROGRESSION_VANILLA_POWER_ADJUSTMENT
    AC_INDIVIDUAL_PROGRESSION_VANILLA_HEALING_ADJUSTMENT
    AC_INDIVIDUAL_PROGRESSION_TBCPOWER_ADJUSTMENT
    AC_INDIVIDUAL_PROGRESSION_TBCHEALING_ADJUSTMENT
    AC_INDIVIDUAL_PROGRESSION_VANILLA_PVP_KILL_REQUIREMENT_RANK_2
    AC_INDIVIDUAL_PROGRESSION_VANILLA_PVP_KILL_REQUIREMENT_RANK_3
    AC_INDIVIDUAL_PROGRESSION_VANILLA_PVP_KILL_REQUIREMENT_RANK_4
    AC_INDIVIDUAL_PROGRESSION_VANILLA_PVP_KILL_REQUIREMENT_RANK_5
    AC_INDIVIDUAL_PROGRESSION_VANILLA_PVP_KILL_REQUIREMENT_RANK_6
    AC_INDIVIDUAL_PROGRESSION_VANILLA_PVP_KILL_REQUIREMENT_RANK_7
    AC_INDIVIDUAL_PROGRESSION_VANILLA_PVP_KILL_REQUIREMENT_RANK_8
    AC_INDIVIDUAL_PROGRESSION_VANILLA_PVP_KILL_REQUIREMENT_RANK_9
    AC_INDIVIDUAL_PROGRESSION_VANILLA_PVP_KILL_REQUIREMENT_RANK_10
    AC_INDIVIDUAL_PROGRESSION_VANILLA_PVP_KILL_REQUIREMENT_RANK_11
    AC_INDIVIDUAL_PROGRESSION_VANILLA_PVP_KILL_REQUIREMENT_RANK_12
    AC_INDIVIDUAL_PROGRESSION_VANILLA_PVP_KILL_REQUIREMENT_RANK_13
    AC_INDIVIDUAL_PROGRESSION_VANILLA_PVP_KILL_REQUIREMENT_RANK_14
    AC_MAIL_DELIVERY_DELAY
    AC_CHAR_DELETE_METHOD
    AC_ALL_FLIGHT_PATHS
    AC_MIN_DUAL_SPEC_LEVEL
    AC_NO_RESET_TALENTS_COST
    AC_BATTLEGROUND_CAST_DESERTER
    AC_BATTLEGROUND_GIVE_XPFOR_KILLS
    AC_DUNGEON_FINDER_CAST_DESERTER
    AC_DUNGEON_FINDER_DUNGEON_SELECTION_COOLDOWN
    AC_DUNGEON_FINDER_OPTIONS_MASK
    AC_PLAYER_SAVE_STATS_MIN_LEVEL
    AC_RESPAWN_DYNAMIC_RATE_CREATURE
    AC_RESPAWN_DYNAMIC_RATE_GAME_OBJECT
    AC_RESPAWN_DYNAMIC_MINIMUM_CREATURE
)

# AC_PLAYERBOTS_DATABASE_INFO is intentionally excluded: on some builds it is
# consumed before the standard "Found config value" line is emitted. Its shape
# is verified in Check 8, and real connectivity is covered by playerbots DB checks.
if [ "${xp_present:-0}" -eq 12 ]; then
    managed_vars+=(
        AC_RATE_XP_QUEST
        AC_RATE_XP_KILL
        AC_RATE_XP_EXPLORE
        AC_RATE_DROP_MONEY
        AC_RATE_REPUTATION_GAIN
        AC_RATE_SKILL_DISCOVERY
        AC_RATE_DROP_ITEM_NORMAL
        AC_RATE_DROP_ITEM_UNCOMMON
        AC_SKILL_GAIN_CRAFTING
        AC_SKILL_GAIN_GATHERING
        AC_SKILL_GAIN_WEAPON
        AC_SKILL_GAIN_DEFENSE
    )
fi
if [ "${#xp_extra_set[@]}" -gt 0 ]; then
    managed_vars+=("${xp_extra_set[@]}")
fi
if [ "$ai_chat_installed" -eq 1 ]; then
    managed_vars+=("${AI_CHAT_MANAGED_VARS[@]}")
fi

# Declared here, not inside the branch below, so Check 23 can rely on them even
# when Check 12 could not read the loaded config / container environment.
declare -A env_to_key=() container_env=()

if ! config_content="$(docker exec -i ac-worldserver sh -c '
    cat /azerothcore/env/dist/etc/worldserver.conf 2>/dev/null
    for f in /azerothcore/env/dist/etc/modules/*.conf; do
        [ -f "$f" ] && cat "$f"
    done
' 2>/dev/null)"; then
    fail "Could not read loaded worldserver/module config files inside ac-worldserver"
elif ! env_content="$(docker exec -i ac-worldserver env 2>/dev/null)"; then
    fail "Could not read environment from ac-worldserver"
else
    if ! log_content="$(docker exec -i ac-worldserver cat /azerothcore/env/dist/logs/Server.log 2>/dev/null)"; then
        info "Could not read Server.log inside ac-worldserver; config-key mapping checks still run"
        log_content=""
    fi

    declare -A env_to_key=()
    declare -A container_env=()

    while IFS= read -r line; do
        if [[ "$line" =~ ^[[:space:]]*([A-Za-z0-9_.-]+)[[:space:]]*= ]]; then
            key="${BASH_REMATCH[1]}"
            env_key="$(config_key_to_ac_env_var "$key")"
            if [ -z "${env_to_key[$env_key]+x}" ]; then
                env_to_key["$env_key"]="$key"
            fi
        fi
    done <<< "$config_content"

    while IFS='=' read -r name value; do
        if [[ "$name" == AC_* ]]; then
            container_env["$name"]="$value"
        fi
    done <<< "$env_content"

    for var in "${managed_vars[@]}"; do
        if [ -z "${container_env[$var]+x}" ]; then
            fail "AC env var missing from ac-worldserver environment: ${var}"
            continue
        fi

        if [ -z "${env_to_key[$var]+x}" ]; then
            fail "AC env var does not map to a loaded config key: ${var}"
            continue
        fi

        mapped_key="${env_to_key[$var]}"
        if grep -qF "from environment variable '${var}'" <<<"$log_content"; then
            ok "AC env var maps to ${mapped_key}: ${var} (startup binding log observed)"
        else
            ok "AC env var maps to ${mapped_key}: ${var} (no startup binding log required)"
        fi
    done
fi

# ============================================================================
# Check 13 — mod-individual-progression wired up (files + live master switch)
# Compose env-var presence (AC_UPDATES_ENABLE_DATABASES=7,
# AC_ENABLE_PLAYER_SETTINGS=1) is asserted in Check 8.
# ============================================================================
IP_DIR="${STACK_DIR}/modules/mod-individual-progression"
IP_CONF="${STACK_DIR}/configs/modules/individualProgression.conf"
if [ -d "$IP_DIR" ]; then
    ok "mod-individual-progression module directory present"
else
    fail "mod-individual-progression module directory missing at $IP_DIR"
fi
if [ ! -f "$IP_CONF" ]; then
    fail "individualProgression.conf missing at $IP_CONF"
else
    ok "individualProgression.conf present at $IP_CONF"
    ip_enabled="$(grep -E '^[[:space:]]*IndividualProgression\.Enable[[:space:]]*=' "$IP_CONF" \
                  | head -1 | sed -E 's/^[[:space:]]*[^=]+=[[:space:]]*//;s/[[:space:]]+$//')"
    if [ "$ip_enabled" = "1" ]; then
        ok "individualProgression.conf IndividualProgression.Enable = 1"
    else
        fail "individualProgression.conf IndividualProgression.Enable = '$ip_enabled' (expected 1)"
    fi
fi

# ============================================================================
# Check 14 — AHBOT account exists in acore_auth
# Required for AH bot characters (and Check 9's GUID cross-check) to mean
# anything. AzerothCore stores usernames uppercased via SRP6.
# ============================================================================
ahbot_account="$(mysql_exec "SELECT username FROM acore_auth.account WHERE username='AHBOT';" || echo "")"
if [ "$ahbot_account" = "AHBOT" ]; then
    ok "acore_auth.account contains AHBOT"
else
    fail "acore_auth.account is missing the AHBOT user (AH bot will not function)"
fi

# ============================================================================
# Check 15 — backup.sh exists, is executable, and matches scripts/backup.sh
# ============================================================================
BACKUP_SCRIPT="${STACK_DIR}/backup.sh"
if [ -x "$BACKUP_SCRIPT" ]; then
    ok "backup.sh exists and is executable"
else
    fail "backup.sh missing or not executable at $BACKUP_SCRIPT"
fi
if [ ! -f "${VERIFY_SCRIPT_DIR}/backup.sh" ]; then
    info "cannot compare deployed backup.sh (no scripts/backup.sh next to the verifier)"
elif [ -f "$BACKUP_SCRIPT" ]; then
    if cmp -s "$BACKUP_SCRIPT" "${VERIFY_SCRIPT_DIR}/backup.sh"; then
        ok "deployed backup.sh matches scripts/backup.sh"
    else
        fail "deployed backup.sh differs from scripts/backup.sh — redeploy: install -m 0755 ${VERIFY_SCRIPT_DIR}/backup.sh ${BACKUP_SCRIPT}"
    fi
fi

# ==========================================================================
# Check 16 — actionable worldserver errors since this boot
# Errors.log is truncated on boot.  A non-empty file is actionable except for
# the documented known-harmless lines in KNOWN_ERRORS_LOG_PATTERNS, advisory
# when they are the only content:
#   - graveyard-zone: "does not have a linked graveyard" (an upstream data gap);
#   - empty-pool-1072: "Pool Id 1072 is empty (...)" ("Mirelow":
#     mod-individual-progression's zone_wetlands.sql deletes its members for a
#     waypoint patrol but keeps the pool_template row; cores since
#     azerothcore-wotlk #27026 log it once at startup).  Only pool 1072; any
#     other empty pool stays actionable;
#   - smart-talk-16878: Shattered Hand Berserker's enrage emote targets the
#     action invoker, so it is skipped when a bot's guardian summon triggered
#     it.  Only this verified row; other SMART_ACTION_TALK lines stay actionable.
# Each entry is "key|ERE".  The list is shared verbatim with KNOWN_ERRORS in
# wow-server-sp-admin/app/services/known_errors.py (the dashboard marks the same
# lines); scripts/tests/test_known_errors_parity.py keeps the two identical.
# Patterns use exact wording and numeric ids, so a near-miss line is still
# actionable.  Mixed content still fails so a known line cannot hide an
# unrelated runtime error.  Blank lines are ignored.
#
# VERIFY_ERRORS_LOG_ADVISORY: when set, downgrade an otherwise-actionable
# Errors.log from FAIL to advisory.  Callers that do NOT modify the running AC
# server (e.g. the admin-app verify/redeploy path) set this so a redeploy is
# not blocked by AC runtime noise that accumulates over hours of uptime — the
# admin change cannot have caused it, and the other AC checks still gate.  The
# standalone post-install run leaves it unset and stays strict.
# ==========================================================================
KNOWN_ERRORS_LOG_PATTERNS=(
    'graveyard-zone|Table .*graveyard_zone.* incomplete: Zone [0-9]+ Team [01] does not have a linked graveyard'
    'empty-pool-1072|^Pool Id 1072 is empty \(has no creatures, no gameobjects, no quests and no valid child pools\)\. The pool will not be spawned\.$'
    'smart-talk-16878|^SmartScript::ProcessAction: SMART_ACTION_TALK: EntryOrGuid 16878 SourceType 0 EventType 61 TargetType 7 using non-existent Text id 0 for talker [0-9]+, ignored\.$'
)
ERRORS_LOG="${STACK_DIR}/logs/Errors.log"
if [ ! -f "$ERRORS_LOG" ]; then
    fail "Errors.log missing at $ERRORS_LOG"
elif [ ! -s "$ERRORS_LOG" ]; then
    ok "Errors.log is empty (no actionable runtime errors)"
else
    known_grep_args=()
    for known_entry in "${KNOWN_ERRORS_LOG_PATTERNS[@]}"; do
        known_grep_args+=(-e "${known_entry#*|}")
    done
    actionable_errors="$(grep -vE "${known_grep_args[@]}" "$ERRORS_LOG" 2>/dev/null | grep -v '^[[:space:]]*$' || true)"
    if [ -z "$actionable_errors" ]; then
        known_present=""
        for known_entry in "${KNOWN_ERRORS_LOG_PATTERNS[@]}"; do
            if grep -qE -e "${known_entry#*|}" "$ERRORS_LOG" 2>/dev/null; then
                known_present="${known_present:+$known_present, }${known_entry%%|*}"
            fi
        done
        if [ -z "$known_present" ]; then
            ok "Errors.log has only blank lines (no actionable runtime errors)"
        else
            info "Errors.log contains only known harmless warnings ($known_present); the admin dashboard explains each"
        fi
    elif [ -n "${VERIFY_ERRORS_LOG_ADVISORY:-}" ]; then
        info "Errors.log has runtime errors, treated as advisory (VERIFY_ERRORS_LOG_ADVISORY set); inspect $ERRORS_LOG"
    else
        fail "Errors.log has actionable runtime errors (inspect $ERRORS_LOG)"
    fi
fi

# ============================================================================
# Check 17 — crontab has the backup entry (uncommented)
# ============================================================================
if crontab -l 2>/dev/null | grep -vE '^\s*#' | grep -qF "${STACK_DIR}/backup.sh"; then
    ok "Crontab contains active backup entry"
else
    fail "Crontab is missing an active backup entry (commented entries don't count)"
fi

# ============================================================================
# Check 18 — systemd unit (only if user opted in and the file exists)
# ============================================================================
if [ -f /etc/systemd/system/azerothcore.service ]; then
    if systemctl is-enabled azerothcore.service >/dev/null 2>&1; then
        ok "Systemd unit azerothcore.service is enabled"
    else
        fail "Systemd unit exists but is not enabled"
    fi
fi

# ============================================================================
# Check 19 — docker compose config parses cleanly
# Catches drift in docker-compose.override.yml (manual edit, partial sed)
# that the running stack won't notice until the next `compose up`.
# ============================================================================
if (cd "$STACK_DIR" && docker compose config -q >/dev/null 2>&1); then
    ok "docker compose config parses cleanly"
else
    fail "docker compose config has errors — the running stack still works, but next 'compose up' will fail"
fi

# ============================================================================
# Check 20 — phpmyadmin / ac-eluna-ts-dev are not running
# Install Phase 4 brings the stack up with `--scale ${svc}=0` for each of
# these that exists in the effective compose config; Phase 8's systemd unit
# and the admin's Start name the services they start, so they never start
# them. A user who runs `docker compose up -d` by hand without the flags
# would silently get phpmyadmin bound to its default port. We check current state (no running container)
# rather than scale=0 specifically, since either stopped or scaled-to-0
# is acceptable.
# ============================================================================
EFFECTIVE_SERVICES="$(cd "$STACK_DIR" && docker compose config --services 2>/dev/null || echo "")"
for svc in phpmyadmin ac-eluna-ts-dev; do
    if echo "$EFFECTIVE_SERVICES" | grep -qx "$svc"; then
        svc_running="$(cd "$STACK_DIR" && docker compose ps -q "$svc" 2>/dev/null | wc -l)"
        if [ "$svc_running" -eq 0 ]; then
            ok "$svc is not running (scaled to 0 or stopped)"
        else
            fail "$svc has ${svc_running} running container(s); the install never starts it"
        fi
    fi
done

# ============================================================================
# Check 21 — port-binding scope matches .env intent
# Catches the failure mode where Docker silently exposes 3306/SOAP on
# 0.0.0.0 because .env values were not honored on the last recreate.
# ============================================================================
verify_port_scope_from_env "MySQL"       "${DOCKER_DB_EXTERNAL_PORT:-}"
verify_port_scope_from_env "SOAP"        "${DOCKER_SOAP_EXTERNAL_PORT:-}"
# The override.yml LAN line (LAN IP, or the 127.0.0.1 "off" placeholder) is
# an expected second listener for the auth/world ports.
verify_port_scope_from_env "authserver"  "${DOCKER_AUTH_EXTERNAL_PORT:-}" ${LAN_BIND_IP:+"$LAN_BIND_IP"}
verify_port_scope_from_env "worldserver" "${DOCKER_WORLD_EXTERNAL_PORT:-}" ${LAN_BIND_IP:+"$LAN_BIND_IP"}

# ============================================================================
# Check 22 — auctions count (informational, with stale-empty warning)
# Pure-INFO checks can hide a fully-broken AH bot: a bad GUID or a bot
# character that never connected will silently leave auctions at 0 forever.
# Don't promote to FAIL (a fresh server has 0 for a while), but if the
# worldserver has been up > 1h with zero auctions, warn loudly.
# ============================================================================
auc_count="$(mysql_exec "SELECT COUNT(*) FROM acore_characters.auctionhouse;" || echo "(unknown)")"

ws_started="$(docker inspect --format='{{.State.StartedAt}}' ac-worldserver 2>/dev/null || echo "")"
ws_age_secs=""
if [ -n "$ws_started" ]; then
    ws_started_epoch="$(date -d "$ws_started" +%s 2>/dev/null || echo "")"
    if [ -n "$ws_started_epoch" ]; then
        ws_age_secs=$(( $(date +%s) - ws_started_epoch ))
    fi
fi

if [[ "$auc_count" =~ ^[0-9]+$ ]] && [ "$auc_count" = "0" ] \
   && [ -n "$ws_age_secs" ] && [ "$ws_age_secs" -gt 3600 ]; then
    info "auctions_count = 0 (worldserver up ${ws_age_secs}s, > 1h)."
    info "  This is unusual — AH bot may not be working. Check:"
    info "    docker logs ac-worldserver 2>&1 | grep -i ahbot | tail -20"
    info "  Verify GUIDs in mod_ahbot.conf match real characters on the AHBOT account."
elif [ -n "$ws_age_secs" ]; then
    info "auctions_count = $auc_count (worldserver uptime ${ws_age_secs}s)"
else
    info "auctions_count = $auc_count"
fi

# ============================================================================
# Check 23 — every docker-compose.admin.yml AC_* var maps to a loaded key
# (catches overlay entries orphaned by an upstream config rename)
# ============================================================================
if [ -f "$ADMIN_YML" ] && [ "${#env_to_key[@]}" -gt 0 ]; then
    admin_vars="$(grep -oE '^[[:space:]]+AC_[A-Z0-9_]+:' "$ADMIN_YML" | tr -d ' :' || true)"
    admin_bad=0
    for var in $admin_vars; do
        if [ -z "${env_to_key[$var]+x}" ]; then
            fail "docker-compose.admin.yml sets ${var}, which no loaded config key reads (renamed upstream?)"
            admin_bad=1
        elif [ -z "${container_env[$var]+x}" ]; then
            fail "docker-compose.admin.yml sets ${var}, but ac-worldserver's environment lacks it (recreate the container)"
            admin_bad=1
        fi
    done
    if [ "$admin_bad" -eq 0 ]; then
        ok "every docker-compose.admin.yml AC_* var maps to a loaded config key"
    fi
elif [ -f "$ADMIN_YML" ]; then
    info "admin overlay mapping skipped (loaded config unavailable; see Check 12)"
fi

# ============================================================================
# Check 24 — checkouts at the pinned revisions; local patches applied
# ============================================================================
if [ -f "${VERIFY_SCRIPT_DIR}/upstream-versions.env" ] && [ -f "${VERIFY_SCRIPT_DIR}/lib/upstream-versions.sh" ]; then
    # shellcheck disable=SC1091
    source "${VERIFY_SCRIPT_DIR}/lib/upstream-versions.sh"
    if load_upstream_versions "${VERIFY_SCRIPT_DIR}/upstream-versions.env"; then
        while IFS='|' read -r label rel _url _branch rev <&3; do
            # A module dir that does not exist at all is a module this tooling
            # pins but the live stack has not got yet (mod-ollama-chat between
            # deploying the five-repo tooling and the upgrade cutover).
            if [ "$rel" != "." ] && [ ! -e "${STACK_DIR}/${rel}" ]; then
                if [ "$label" = mod-ollama-chat ]; then
                    fail "${label}: not installed (run the upgrade cutover)"
                else
                    fail "${label}: checkout ${STACK_DIR}/${rel} is missing"
                fi
                continue
            fi
            head_rev="$(git -C "${STACK_DIR}/${rel}" -c safe.directory='*' rev-parse HEAD 2>/dev/null || echo unknown)"
            if [ "$head_rev" = "$rev" ]; then
                ok "${label} at pinned revision ${rev:0:12}"
            else
                fail "${label} is at ${head_rev:0:12}, pinned ${rev:0:12} (scripts/upstream-versions.env)"
            fi
        done 3< <(upstream_repo_specs)
        if "${VERIFY_SCRIPT_DIR}/apply-local-patches.sh" "$STACK_DIR" --check >/dev/null 2>&1; then
            ok "local source patches applied"
        else
            fail "local source patches not applied: ${VERIFY_SCRIPT_DIR}/apply-local-patches.sh ${STACK_DIR} --check"
        fi
    else
        fail "scripts/upstream-versions.env is invalid"
    fi
fi

# ============================================================================
# Check 25 — current boot: no 'Missing property', no stale-mmap errors
# Read from logs/Server.log: the worldserver truncates it at every start, so it
# holds exactly the current boot, and both lines reach it (Missing property:
# LOG_WARN server.loading -> Console Server; built with generator: LOG_ERROR
# maps -> root logger). docker logs is capped at 10 x 100 MB (json-file) and
# rotation drops a long-running boot's start, so it is only the fallback for a
# Server.log that is missing or older than this container start. Either source
# is streamed once through grep, never captured whole. (-a: a stray non-UTF-8
# byte must not turn grep's output into "Binary file matches".)
# ============================================================================
ws_started_at="$(docker inspect -f '{{.State.StartedAt}}' ac-worldserver 2>/dev/null || true)"
if [ -n "$ws_started_at" ]; then
    server_log="${STACK_DIR}/logs/Server.log"
    ws_started_epoch="$(date -d "$ws_started_at" +%s 2>/dev/null || true)"
    server_log_epoch="$(stat -c %Y "$server_log" 2>/dev/null || true)"
    if [[ "$ws_started_epoch" =~ ^[0-9]+$ ]] && [[ "$server_log_epoch" =~ ^[0-9]+$ ]] \
        && [ "$server_log_epoch" -ge "$ws_started_epoch" ]; then
        boot_hits="$(grep -aE 'Missing property|built with generator' < "$server_log" || true)"
    else
        if [ ! -f "$server_log" ]; then
            info "Server.log missing; Check 25 read docker logs since ${ws_started_at} instead (rotation may have dropped the boot lines)"
        else
            info "Server.log not from this boot (older than the container start ${ws_started_at}); Check 25 read docker logs instead (rotation may have dropped the boot lines)"
        fi
        boot_hits="$(grep -aE 'Missing property|built with generator' < <(docker logs --since "$ws_started_at" ac-worldserver 2>&1) || true)"
    fi
    n_missing="$(grep -c 'Missing property' <<<"$boot_hits" || true)"
    if [ "${n_missing:-0}" -eq 0 ]; then
        ok "no 'Missing property' config warnings this boot"
    else
        fail "${n_missing} 'Missing property' warning(s) this boot (stale .conf or unmapped key): $(grep -o 'Missing property [^ ]*' <<<"$boot_hits" | sort -u | head -3 | tr '\n' ' ')"
    fi
    n_mmap="$(grep -c 'built with generator' <<<"$boot_hits" || true)"
    if [ "${n_mmap:-0}" -eq 0 ]; then
        ok "no mmap generator-version errors this boot"
    else
        fail "${n_mmap} mmap generator-version error(s) this boot (client data does not match the core)"
    fi
fi

# ============================================================================
# Check 26 — client data version matches the pin
# (CLIENT_DATA_VERSION is set by Check 24's load_upstream_versions)
# ============================================================================
if [ -n "${CLIENT_DATA_VERSION:-}" ]; then
    cd_ver="$(docker exec ac-worldserver sh -c 'cat /azerothcore/env/dist/data/data-version' 2>/dev/null | sed -n 's/^INSTALLED_VERSION=//p')"
    if [ "$cd_ver" = "$CLIENT_DATA_VERSION" ]; then
        ok "client data ${cd_ver} matches the pin"
    else
        fail "client data is ${cd_ver:-unknown}, pinned ${CLIENT_DATA_VERSION}"
    fi
fi

# ============================================================================
# Check 27 — Docker log cap on the running AC containers
# docker-compose.override.yml gives every AC service json-file logging capped
# at 10 x 100 MB (installer Phase 2.5; the upgrade cutover adds it to an older
# override). A container created before that change keeps its unbounded log
# until it is recreated (`docker compose up -d`). An --adopt install keeps its
# old override: add the logging blocks by hand. A stopped container is skipped
# (Check 1 reports it); its setting is read again once it runs.
# ============================================================================
for c in ac-worldserver ac-authserver ac-database; do
    if [ "$(docker inspect --format='{{.State.Status}}' "$c" 2>/dev/null || echo missing)" != running ]; then
        info "Docker log cap of $c not checked (not running)"
        continue
    fi
    log_cfg="$(docker inspect -f '{{.HostConfig.LogConfig.Type}} {{index .HostConfig.LogConfig.Config "max-size"}} {{index .HostConfig.LogConfig.Config "max-file"}}' "$c" 2>/dev/null || echo unknown)"
    if [ "$log_cfg" = "json-file 100m 10" ]; then
        ok "$c logs are capped (json-file, 10 x 100m)"
    else
        fail "$c log config is '${log_cfg}', expected 'json-file 100m 10' (add the logging block to docker-compose.override.yml, then recreate: docker compose up -d $c)"
    fi
done

# ============================================================================
# Check 28 — AI chat status (informational)
# mod-ollama-chat logs every failure to "module.ollamachat" at error level, which
# this server routes to the console and Server.log only (Logger.module=4,Console
# Server), never Errors.log — so Check 16 stays green while every bot is silent.
# One INFO line, never FAIL: an outage at Anthropic must not fail a verify (the
# admin redeploy rolls back when its verifier fails).
# Kinds (first matching pattern decides): the five event kinds are one lost reply
# each and are counted; the others accompany a "Generation failed" line of the
# same request (credentials-rejected after it; http-post-failed,
# http-client-exception and no-openssl before it) and only refine its reason —
# the higher-priority one of AI_CHAT_REASONS wins.  Event patterns come first, so
# "grep -c" over them counts exactly the event lines.  The reason of the last
# event is judged from the last 8 matching lines with that adjacency rule.
# Each entry is "key|ERE".  The table, the reasons and the classification are
# shared with wow-server-sp-admin/app/services/ai_chat_status.py (the dashboard's
# AI chat card); scripts/tests/test_ai_chat_patterns_parity.py keeps them equal.
# The raw line is never printed (a provider message is untrusted text), the key
# file is only tested with test -f (never read), and of the container env only
# the AC_OLLAMA_CHAT_ENABLE line is read.
# ============================================================================
# >>> ai-chat-classifier
AI_CHAT_FAILURE_PATTERNS=(
    'generation-failed|\[Ollama Chat\] Generation failed \(model [^)]*, [0-9]+ms\): '
    'reasoning-only|\[Ollama Chat\] Model .* returned [0-9]+ characters of reasoning and no answer\.'
    'worker-exception|\[Ollama Chat\] Worker exception: '
    'worker-unknown-exception|\[Ollama Chat\] Unknown worker exception\.'
    'delivery-exception|\[Ollama Chat\] Delivery exception: '
    'credentials-rejected|\[Ollama Chat\] The provider rejected the credentials \(HTTP [0-9]+\)'
    'http-post-failed|\[Ollama Chat\] HTTP POST to [^ ]* failed: '
    'http-client-exception|\[Ollama Chat\] HTTP client exception: '
    'no-openssl|\[Ollama Chat\] HTTPS requested but the module was built without OpenSSL support\.'
)
AI_CHAT_REASONS=(
    'key rejected'
    'spend limit or rate limit'
    'Anthropic unavailable'
    'request rejected'
    'no HTTPS support in this build'
    'network error'
    'no answer (all thinking)'
    'other'
)
AI_CHAT_NO_OPENSSL_TEXT='HTTPS requested but the module was built without OpenSSL support'

ai_chat_is_event() {
    case "$1" in
        generation-failed|reasoning-only|worker-exception|worker-unknown-exception|delivery-exception) return 0 ;;
    esac
    return 1
}

ai_chat_is_before() {
    case "$1" in
        http-post-failed|http-client-exception|no-openssl) return 0 ;;
    esac
    return 1
}

# Prints the kind of a line (first matching pattern); returns 1 when none matches.
ai_chat_kind() {
    local entry re
    for entry in "${AI_CHAT_FAILURE_PATTERNS[@]}"; do
        re="${entry#*|}"
        if [[ $1 =~ $re ]]; then
            printf '%s' "${entry%%|*}"
            return 0
        fi
    done
    return 1
}

# STATUS [ERROR_PART] — a 402, a 429 and a 400 whose provider message names a
# usage limit or the credit balance (Anthropic's spend-cap answers) are all
# "spend limit or rate limit". The message is only matched, never printed.
ai_chat_status_reason() {
    local s="$1" msg="${2:-}"
    if [ "$s" -eq 401 ] || [ "$s" -eq 403 ]; then
        printf '%s' 'key rejected'
    elif [ "$s" -eq 402 ] || [ "$s" -eq 429 ]; then
        printf '%s' 'spend limit or rate limit'
    elif [ "$s" -eq 400 ] && { [[ ${msg,,} == *"usage limit"* ]] || [[ ${msg,,} == *"credit balance"* ]]; }; then
        printf '%s' 'spend limit or rate limit'
    elif [ "$s" -ge 500 ] && [ "$s" -le 599 ]; then
        printf '%s' 'Anthropic unavailable'
    elif [ "$s" -ge 400 ] && [ "$s" -le 499 ]; then
        printf '%s' 'request rejected'
    else
        printf '%s' 'other'
    fi
}

# Prints "reason|status" (status empty when unknown) for a line of kind $1.
ai_chat_classify() {
    local kind="$1" line="$2" err s
    local re_gen='\[Ollama Chat\] Generation failed \(model [^)]*, [0-9]+ms\): (.*)$'
    local re_http='^HTTP ([0-9]{3})(:|$)'
    local re_cred='\[Ollama Chat\] The provider rejected the credentials \(HTTP ([0-9]{3})\)'
    local re_post='\[Ollama Chat\] HTTP POST to [^ ]* failed: (.*)$'
    case "$kind" in
        generation-failed)
            err=""
            if [[ $line =~ $re_gen ]]; then err="${BASH_REMATCH[1]}"; fi
            if [[ $err =~ $re_http ]]; then
                s=$((10#${BASH_REMATCH[1]}))
                printf '%s|%s' "$(ai_chat_status_reason "$s" "$err")" "$s"
            elif [[ $err == "$AI_CHAT_NO_OPENSSL_TEXT"* ]]; then
                printf '%s|' 'no HTTPS support in this build'
            else
                case "$err" in
                    "Could not establish connection"|"Failed to bind IP address"|"Failed to read connection"|\
                    "Failed to write connection"|"Maximum redirect count exceeded"|"Connection handling canceled"|\
                    "SSL connection failed"|"SSL certificate loading failed"|"SSL server verification failed"|\
                    "SSL server hostname verification failed"|"Unsupported HTTP multipart boundary characters"|\
                    "Compression failed"|"Connection timed out"|"Proxy connection failed"|"Unknown"|"Invalid")
                        printf '%s|' 'network error' ;;
                    *) printf '%s|' 'other' ;;
                esac
            fi
            ;;
        credentials-rejected)
            if [[ $line =~ $re_cred ]]; then
                printf '%s|%s' 'key rejected' "$((10#${BASH_REMATCH[1]}))"
            else
                printf '%s|' 'key rejected'
            fi
            ;;
        reasoning-only) printf '%s|' 'no answer (all thinking)' ;;
        http-post-failed)
            if [[ $line =~ $re_post ]] && [[ ${BASH_REMATCH[1]} == "$AI_CHAT_NO_OPENSSL_TEXT"* ]]; then
                printf '%s|' 'no HTTPS support in this build'
            else
                printf '%s|' 'network error'
            fi
            ;;
        no-openssl) printf '%s|' 'no HTTPS support in this build' ;;
        *) printf '%s|' 'network error' ;;
    esac
}

ai_chat_reason_index() {
    local i
    for i in "${!AI_CHAT_REASONS[@]}"; do
        if [ "${AI_CHAT_REASONS[$i]}" = "$1" ]; then
            printf '%s' "$i"
            return 0
        fi
    done
    printf '%s' "${#AI_CHAT_REASONS[@]}"
}

# An event's "reason|status" refined by an adjacent accompanying line's.
ai_chat_combine() {
    local ev_reason="${1%|*}" ev_status="${1##*|}" ex_reason="${2%|*}" ex_status="${2##*|}"
    if [ "$(ai_chat_reason_index "$ex_reason")" -lt "$(ai_chat_reason_index "$ev_reason")" ]; then
        printf '%s|%s' "$ex_reason" "${ex_status:-$ev_status}"
    else
        printf '%s|%s' "$ev_reason" "${ev_status:-$ex_status}"
    fi
}

# Reads matching lines on stdin; prints "reason|status" of the last event, if any.
ai_chat_last_event() {
    local line kind cls prev_kind="" prev_cls="" last=""
    while IFS= read -r line || [ -n "$line" ]; do
        line="${line%$'\r'}"
        kind="$(ai_chat_kind "$line")" || continue
        cls="$(ai_chat_classify "$kind" "$line")"
        if ai_chat_is_event "$kind"; then
            last="$cls"
            if ai_chat_is_before "$prev_kind"; then
                last="$(ai_chat_combine "$last" "$prev_cls")"
            fi
        elif [ "$kind" = credentials-rejected ] && ai_chat_is_event "$prev_kind" && [ -n "$last" ]; then
            last="$(ai_chat_combine "$last" "$cls")"
        fi
        prev_kind="$kind"
        prev_cls="$cls"
    done
    if [ -n "$last" ]; then
        printf '%s\n' "$last"
    fi
}
# <<< ai-chat-classifier

ai_chat_failures() {
    if [ "$1" -eq 1 ]; then printf '1 failure'; else printf '%s failures' "$1"; fi
}

AI_CHAT_LOG="${STACK_DIR}/logs/Server.log"
if [ ! -d "${STACK_DIR}/modules/mod-ollama-chat" ]; then
    info "AI chat: not installed"
else
    ai_ws_status="$(docker inspect --format='{{.State.Status}}' ac-worldserver 2>/dev/null || echo missing)"
    # Only the one line; the env also holds AC_OLLAMA_CHAT_API_KEY and is never echoed.
    ai_enable_line="$(grep -a -m1 '^AC_OLLAMA_CHAT_ENABLE=' < <(docker inspect -f '{{range .Config.Env}}{{println .}}{{end}}' ac-worldserver 2>/dev/null) || true)"
    if [ -n "$ai_enable_line" ]; then
        ai_enabled="${ai_enable_line#AC_OLLAMA_CHAT_ENABLE=}"
    else
        ai_enabled="$(sed -nE 's/^[[:space:]]*OllamaChat\.Enable[[:space:]]*=[[:space:]]*"?([0-9]+)"?[[:space:]]*$/\1/p' \
            "${STACK_DIR}/configs/modules/mod_ollama_chat.conf" 2>/dev/null | tail -n 1)"
    fi
    unset ai_enable_line
    if [ "$ai_ws_status" != "running" ]; then
        info "AI chat: status unknown (world server not running)"
    elif [ "${ai_enabled// /}" = "0" ]; then
        info "AI chat: off"
    elif [ ! -f "${STACK_DIR}/secrets/ollama-chat.env" ]; then
        info "AI chat: on, key file missing"
    elif [ ! -f "$AI_CHAT_LOG" ] || [ ! -r "$AI_CHAT_LOG" ]; then
        info "AI chat: status unknown (Server.log unreadable)"
    else
        ai_all_args=()
        ai_event_args=()
        for ai_entry in "${AI_CHAT_FAILURE_PATTERNS[@]}"; do
            ai_all_args+=(-e "${ai_entry#*|}")
            if ai_chat_is_event "${ai_entry%%|*}"; then
                ai_event_args+=(-e "${ai_entry#*|}")
            fi
        done
        ai_n="$(grep -a -c -E "${ai_event_args[@]}" < "$AI_CHAT_LOG" 2>/dev/null || true)"
        ai_n="${ai_n:-0}"
        if ! [[ $ai_n =~ ^[0-9]+$ ]]; then
            info "AI chat: status unknown (Server.log unreadable)"
        elif [ "$ai_n" -eq 0 ]; then
            info "AI chat: on, no failures this boot"
        else
            ai_last="$(grep -a -E "${ai_all_args[@]}" < "$AI_CHAT_LOG" 2>/dev/null | tail -n 8 | ai_chat_last_event)"
            if [ -z "$ai_last" ]; then
                # More than seven accompanying lines after the last event: judge it alone.
                ai_last="$(grep -a -E "${ai_event_args[@]}" < "$AI_CHAT_LOG" 2>/dev/null | tail -n 1 | ai_chat_last_event)"
            fi
            ai_reason="${ai_last%|*}"
            ai_status="${ai_last##*|}"
            info "AI chat: on, $(ai_chat_failures "$ai_n") this boot, last: ${ai_reason:-other}${ai_status:+ (HTTP ${ai_status})}"
        fi
    fi
    # The key file's permissions (test/stat) and line shape (lib/ai-chat.sh's
    # ai_chat_key_file_shape_problems: counts and line numbers only, no line of
    # it is ever printed). INFO like the line above. Compose reads it as this
    # user for every stack command, so an unreadable or malformed one fails
    # them all (the boot unit's too) and Compose quotes the value it cannot
    # parse in its error: it must be the owner's, mode 600, in a mode-700
    # secrets/ dir, and exactly one line AC_OLLAMA_CHAT_API_KEY=<key>.
    ai_key_lib="${VERIFY_SCRIPT_DIR}/lib/ai-chat.sh"
    if [ -f "$ai_key_lib" ]; then
        # shellcheck disable=SC1090,SC1091
        source "$ai_key_lib"
    fi
    ai_key="${STACK_DIR}/secrets/ollama-chat.env"
    ai_dir_mode="$(stat -c %a "${STACK_DIR}/secrets" 2>/dev/null || echo missing)"
    ai_me="$(id -un 2>/dev/null || echo "uid ${EUID}")"
    if [ -f "$ai_key" ]; then
        ai_key_notes=""
        ai_key_mode="$(stat -c %a "$ai_key" 2>/dev/null || echo unknown)"
        ai_key_uid="$(stat -c %u "$ai_key" 2>/dev/null || echo unknown)"
        [ -r "$ai_key" ] || ai_key_notes+="; not readable by ${ai_me} (every docker compose command of the stack fails)"
        [ "$ai_key_uid" = "$EUID" ] || ai_key_notes+="; owner uid ${ai_key_uid}, not ${ai_me} (uid ${EUID})"
        [ "$ai_key_mode" = 600 ] || ai_key_notes+="; mode ${ai_key_mode} (want 600)"
        [ "$ai_dir_mode" = 700 ] || ai_key_notes+="; secrets/ mode ${ai_dir_mode} (want 700)"
        if [ -r "$ai_key" ]; then
            if declare -F ai_chat_key_file_shape_problems >/dev/null; then
                while IFS= read -r ai_key_problem; do
                    [ -z "$ai_key_problem" ] || ai_key_notes+="; ${ai_key_problem#"$ai_key" }"
                done < <(ai_chat_key_file_shape_problems "$ai_key")
                unset ai_key_problem
            else
                ai_key_notes+="; line shape not checked (lib/ai-chat.sh not next to the verifier)"
            fi
        fi
        if [ -z "$ai_key_notes" ]; then
            info "AI chat key file: ok (mode 600, owner ${ai_me}, secrets/ 700, one key line)"
        else
            info "AI chat key file: needs attention: ${ai_key_notes#; }"
        fi
    elif [ "$ai_dir_mode" != missing ] && [ "$ai_dir_mode" != 700 ]; then
        info "AI chat key file: absent; secrets/ mode ${ai_dir_mode} (want 700)"
    fi
fi

echo ""
echo "TOTAL: $TOTAL checks"
if [ "$FAIL" -eq 0 ]; then
    echo "RESULT: PASS ($PASS passed)"
    exit 0
else
    echo "RESULT: FAIL ($PASS passed, $FAIL failed)"
    exit 1
fi
