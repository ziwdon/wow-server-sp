#!/bin/bash
set -euo pipefail

# ============================================================================
# migrate-ac-env.sh
# ----------------------------------------------------------------------------
# Migrate the AzerothCore Compose overlays across the mod-playerbots config
# rename (mod-playerbots PR #2854: AiPlayerbot.* -> Playerbots.*). Every
# AC_AI_PLAYERBOT_<X> env var becomes AC_PLAYERBOTS_<X>; the suffix never
# changed upstream, so the prefix swap is exact.
#
# Also deletes env vars whose config key upstream removed with no
# replacement name (REMOVED below): AzerothCore ignores an unknown AC_* var
# silently, so a leftover one only misleads (Check 12/23 would flag it).
#   AC_PLAYERBOTS_ENABLE_PERIODIC_ONLINE_OFFLINE: mod-playerbots #2774 replaced
#   the account-based periodic login rotation with Playerbots.RandomBotCountMode
#   (default 0 = static, the old behaviour with EnablePeriodicOnlineOffline = 0
#   or with Min/MaxRandomBots equal).
#
# Optionally pins extra AC_* values into docker-compose.admin.yml
# (--pin AC_KEY=VALUE) so an upstream default change cannot silently alter
# this server's behaviour.
#
# Files are rewritten IN PLACE (open + truncate). docker-compose.admin.yml is
# the bind-mount source of the admin container; rename(2) over it would leave
# the container on the old inode. Originals are copied to --backup-dir first;
# an existing *.pre-migrate copy is never overwritten (a re-run after a partial
# migration must keep the true originals). Nothing is written when any
# non-comment line would still name AC_AI_PLAYERBOT_ (a layout the rename
# cannot reach, e.g. a list-style or quoted entry): migrate those by hand.
#
# Usage:
#   migrate-ac-env.sh --stack-dir DIR --backup-dir DIR [--pin AC_K=V]... \
#                     [--validate-against FILE.conf.dist]... [--dry-run]
#   migrate-ac-env.sh --override FILE --admin FILE --backup-dir DIR ...
# Exit: 0 migrated (or nothing to do), 1 refused/failed, 2 usage.
# ============================================================================

if [ "${EUID:-$(id -u)}" -eq 0 ]; then
    echo "ERROR: do not run as root; the overlays must stay owned by your user." >&2
    exit 1
fi

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
ENV_VAR_PY="${ENV_VAR_PY:-${SCRIPT_DIR}/../wow-server-sp-admin/app/services/env_var.py}"

OVERRIDE=""
ADMIN=""
BACKUP_DIR=""
DRY_RUN=false
PINS=()
DISTS=()

usage() {
    sed -n '/^# Usage:/,/^# Exit:/p' "${BASH_SOURCE[0]}" | sed 's/^# \{0,1\}//' >&2
    exit 2
}

while [ $# -gt 0 ]; do
    case "$1" in
        --stack-dir) OVERRIDE="${2:?}/docker-compose.override.yml"; ADMIN="${2:?}/docker-compose.admin.yml"; shift 2 ;;
        --override) OVERRIDE="${2:?}"; shift 2 ;;
        --admin) ADMIN="${2:?}"; shift 2 ;;
        --backup-dir) BACKUP_DIR="${2:?}"; shift 2 ;;
        --pin) PINS+=("${2:?}"); shift 2 ;;
        --validate-against) DISTS+=("${2:?}"); shift 2 ;;
        --dry-run) DRY_RUN=true; shift ;;
        -h|--help) usage ;;
        *) echo "Unknown argument: $1" >&2; usage ;;
    esac
done

if [ -z "$OVERRIDE" ] || [ -z "$ADMIN" ]; then usage; fi
[ "$DRY_RUN" = true ] || [ -n "$BACKUP_DIR" ] || { echo "ERROR: --backup-dir is required unless --dry-run." >&2; exit 2; }
[ -f "$OVERRIDE" ] || { echo "ERROR: override file not found: $OVERRIDE" >&2; exit 1; }
for dist in ${DISTS[@]+"${DISTS[@]}"}; do
    [ -f "$dist" ] || { echo "ERROR: --validate-against file not found: $dist" >&2; exit 1; }
done

# backup_once SRC DEST — copy SRC to DEST unless DEST already exists (cp -n
# semantics, without depending on cp's version-specific -n exit status).
backup_once() {
    if [ -e "$2" ]; then
        echo "Keeping the existing backup $2 (from an earlier run)."
    else
        cp -p "$1" "$2"
    fi
}

if [ "$DRY_RUN" != true ]; then
    mkdir -p "$BACKUP_DIR"
    chmod 700 "$BACKUP_DIR"
    backup_once "$OVERRIDE" "$BACKUP_DIR/docker-compose.override.yml.pre-migrate"
    if [ -f "$ADMIN" ]; then
        backup_once "$ADMIN" "$BACKUP_DIR/docker-compose.admin.yml.pre-migrate"
    fi
fi

python3 -I - "$OVERRIDE" "$ADMIN" "$DRY_RUN" "$ENV_VAR_PY" \
    "${#PINS[@]}" ${PINS[@]+"${PINS[@]}"} ${DISTS[@]+"${DISTS[@]}"} <<'PY'
import difflib
import importlib.util
import re
import sys
from pathlib import Path

override, admin, dry_run, env_var_py, n_pins = sys.argv[1:6]
pins = sys.argv[6:6 + int(n_pins)]
dists = sys.argv[6 + int(n_pins):]
dry_run = dry_run == "true"

OLD, NEW = "AC_AI_PLAYERBOT_", "AC_PLAYERBOTS_"
REMOVED = frozenset({"AC_PLAYERBOTS_ENABLE_PERIODIC_ONLINE_OFFLINE"})
ENV_LINE = re.compile(r"^(\s+)(AC_[A-Z0-9_]+):(.*)$")
PIN = re.compile(r"^(AC_[A-Z0-9_]+)=([A-Za-z0-9._,:-]*)$")
INDENT = "      "


def fail(message: str) -> None:
    print(f"ERROR: {message}", file=sys.stderr)
    raise SystemExit(1)


def env_keys(lines: list[str]) -> dict[str, str]:
    found = {}
    for line in lines:
        m = ENV_LINE.match(line)
        if m:
            found[m.group(2)] = m.group(3).strip().strip("'\"")
    return found


def rename(path: Path) -> tuple[list[str], int]:
    lines = path.read_text(encoding="utf-8").splitlines(keepends=True)
    present = env_keys(lines)
    for key in present:
        if key.startswith(OLD) and NEW + key[len(OLD):] in present:
            fail(f"{path}: both {key} and {NEW + key[len(OLD):]} are set; resolve by hand")
    out, count = [], 0
    for line in lines:
        m = ENV_LINE.match(line)
        if m and m.group(2).startswith(OLD):
            line = f"{m.group(1)}{NEW}{m.group(2)[len(OLD):]}:{m.group(3)}" + ("\n" if line.endswith("\n") else "")
            count += 1
        out.append(line)
    return out, count


def drop_removed(lines: list[str]) -> tuple[list[str], int]:
    out = [line for line in lines if not ((m := ENV_LINE.match(line)) and m.group(2) in REMOVED)]
    return out, len(lines) - len(out)


def apply_pins(path: Path, lines: list[str]) -> tuple[list[str], int]:
    if not pins:
        return lines, 0
    text = "".join(lines).strip()
    if text in ("", "services: {}"):
        lines = ["services:\n", "  ac-worldserver:\n", "    environment:\n"]
    # An emptied mapping (yaml.safe_dump writes `environment: {}`) is an empty block.
    lines = ["    environment:\n" if line.rstrip() == "    environment: {}" else line for line in lines]
    if "    environment:\n" not in lines:
        fail(f"{path}: no ac-worldserver environment block; refusing to guess its layout")
    start = lines.index("    environment:\n")
    for line in lines[start + 1:]:
        if line.strip() and not line.startswith(INDENT):
            fail(f"{path}: content follows the environment block; refusing to guess its layout")
    present = env_keys(lines)
    added = 0
    for pin in pins:
        m = PIN.match(pin)
        if not m:
            fail(f"invalid --pin {pin!r} (expected AC_KEY=VALUE with a shell-safe value)")
        key, value = m.groups()
        if key in REMOVED:
            fail(f"--pin {key}: upstream removed this setting; it would be ignored")
        if key in present:
            if present[key] != value:
                fail(f"{path}: {key} is already '{present[key]}'; refusing to replace it with '{value}'")
            continue
        if lines and not lines[-1].endswith("\n"):
            lines[-1] += "\n"
        lines.append(f"{INDENT}{key}: '{value}'\n")
        present[key] = value
        added += 1
    return lines, added


def validate(paths: list[Path], new_lines: dict[Path, list[str]]) -> None:
    if not dists:
        return
    spec = importlib.util.spec_from_file_location("env_var", env_var_py)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    known = set()
    key_line = re.compile(r"^\s*([A-Za-z][A-Za-z0-9_.-]*)\s*=")
    for dist in dists:
        for line in Path(dist).read_text(encoding="utf-8", errors="replace").splitlines():
            m = key_line.match(line)
            if m:
                known.add(module.config_key_to_ac_env_var(m.group(1)))
    pinned = {pin.split("=", 1)[0] for pin in pins}
    unknown = sorted(
        key for path in paths for key in env_keys(new_lines[path])
        if (key.startswith(NEW) or key in pinned)
        and key not in known and key != "AC_PLAYERBOTS_DATABASE_INFO"
    )
    if unknown:
        fail("no config key in the new .conf.dist files for: " + ", ".join(unknown))


targets = [Path(override)] + ([Path(admin)] if Path(admin).is_file() or pins else [])
new_lines: dict[Path, list[str]] = {}
for path in targets:
    if path.is_file():
        lines, renamed = rename(path)
    else:
        lines, renamed = [], 0
    lines, dropped = drop_removed(lines)
    pinned = 0
    if path == Path(admin):
        lines, pinned = apply_pins(path, lines)
    new_lines[path] = lines
    print(f"{path}: {renamed} renamed, {dropped} removed, {pinned} pinned")

validate(targets, new_lines)

for path in targets:
    for number, line in enumerate(new_lines[path], 1):
        if OLD in line and not line.lstrip().startswith("#"):
            fail(f"{path}:{number} still names {OLD}* after the rename (a layout this script does not "
                 f"rewrite: {line.strip()!r}); migrate it by hand")

for path in targets:
    old = path.read_text(encoding="utf-8").splitlines(keepends=True) if path.is_file() else []
    new = new_lines[path]
    if old == new:
        continue
    if dry_run:
        sys.stdout.writelines(difflib.unified_diff(old, new, str(path), f"{path} (migrated)"))
        continue
    # In-place write: keeps the inode a bind mount may reference.
    with open(path, "a+", encoding="utf-8") as handle:
        handle.seek(0)
        handle.truncate()
        handle.write("".join(new))
        handle.flush()
PY
