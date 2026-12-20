#!/bin/bash
set -euo pipefail

# ============================================================================
# ensure-override-blocks.sh
# ----------------------------------------------------------------------------
# Add installer-owned blocks to an existing docker-compose.override.yml that
# the installer's Phase 2.5 heredoc would write today, without regenerating
# the file (a live override carries prompt answers and hand edits). Used by
# upgrade-azerothcore.sh's cutover (switch_config) and rehearsal.
#
#   --logging          for ac-database, ac-worldserver, ac-authserver and
#                      ac-db-import: the Docker json-file log cap
#                        logging: {driver: json-file,
#                                  options: {max-size: "100m", max-file: "10"}}
#                      and for ac-database also `stop_grace_period: 120s`
#                      (a recreate then gives MySQL time for a clean shutdown).
#   --env-file S=PATH  add `- path: "PATH"` / `required: false` to service S's
#                      env_file list (a scalar env_file becomes a list that
#                      keeps it). PATH is written literally (${VAR:-x} stays).
#   --env KEY=VALUE    add `KEY: "VALUE"` to ac-worldserver's environment
#                      mapping when KEY is absent. An existing KEY keeps its
#                      value, whatever it is (a note says so).
#
# Each block is added right under its service header (indent +2) only when the
# service lacks the key. A key that is already there with identical values is
# left alone, so a second run changes nothing (byte-identical). A key there with
# other values, a missing service header or a layout this line-based editor
# cannot read is refused: exit 1, nothing written.
#
# The file is rewritten IN PLACE (open + truncate; keeps the inode). Before the
# first write it is copied to --backup-dir/docker-compose.override.yml.pre-blocks
# (dir mode 700); an existing copy is never overwritten, so a re-run after a
# partial upgrade keeps the true original.
#
# Usage:
#   ensure-override-blocks.sh --stack-dir DIR [--override FILE] --backup-dir DIR \
#       [--logging] [--env-file SERVICE=PATH]... [--env KEY=VALUE]... [--check] [--dry-run]
#   --override FILE replaces DIR/docker-compose.override.yml (then --stack-dir
#   may be left out). --check reports what would change and writes nothing;
#   --dry-run prints a unified diff and writes nothing (neither needs --backup-dir).
# Exit: 0 applied (or nothing to do; with --check: it can be applied), 1 refused/failed, 2 usage.
# ============================================================================

if [ "${EUID:-$(id -u)}" -eq 0 ]; then
    echo "ERROR: do not run as root; the override must stay owned by your user." >&2
    exit 1
fi

STACK_DIR=""
OVERRIDE=""
BACKUP_DIR=""
LOGGING=false
CHECK=false
DRY_RUN=false
ENV_FILES=()
ENVS=()

usage() {
    sed -n '/^# Usage:/,/^# Exit:/p' "${BASH_SOURCE[0]}" | sed 's/^# \{0,1\}//' >&2
    exit 2
}

while [ $# -gt 0 ]; do
    case "$1" in
        --stack-dir) STACK_DIR="${2:?}"; shift 2 ;;
        --override) OVERRIDE="${2:?}"; shift 2 ;;
        --backup-dir) BACKUP_DIR="${2:?}"; shift 2 ;;
        --logging) LOGGING=true; shift ;;
        --env-file) ENV_FILES+=("${2:?}"); shift 2 ;;
        --env) ENVS+=("${2:?}"); shift 2 ;;
        --check) CHECK=true; shift ;;
        --dry-run) DRY_RUN=true; shift ;;
        -h|--help) usage ;;
        *) echo "Unknown argument: $1" >&2; usage ;;
    esac
done

if [ -z "$OVERRIDE" ] && [ -n "$STACK_DIR" ]; then
    OVERRIDE="$STACK_DIR/docker-compose.override.yml"
fi
[ -n "$OVERRIDE" ] || usage
if [ "$CHECK" != true ] && [ "$DRY_RUN" != true ] && [ -z "$BACKUP_DIR" ]; then
    echo "ERROR: --backup-dir is required unless --check or --dry-run." >&2
    exit 2
fi
[ -f "$OVERRIDE" ] || { echo "ERROR: override file not found: $OVERRIDE" >&2; exit 1; }

python3 -I - "$OVERRIDE" "$BACKUP_DIR" "$LOGGING" "$CHECK" "$DRY_RUN" \
    "${#ENV_FILES[@]}" ${ENV_FILES[@]+"${ENV_FILES[@]}"} ${ENVS[@]+"${ENVS[@]}"} <<'PY'
import difflib
import os
import re
import shutil
import sys

override, backup_dir, logging_flag, check, dry_run, n_env_files = sys.argv[1:7]
env_files = sys.argv[7:7 + int(n_env_files)]
envs = sys.argv[7 + int(n_env_files):]
logging_flag, check, dry_run = logging_flag == "true", check == "true", dry_run == "true"

LOG_SERVICES = ("ac-database", "ac-worldserver", "ac-authserver", "ac-db-import")
LOGGING = {"driver": "json-file", "options": {"max-size": "100m", "max-file": "10"}}
GRACE = ("ac-database", "120s")
ENV_SERVICE = "ac-worldserver"
KEY_LINE = re.compile(r"^( *)([A-Za-z0-9_.-]+|\"[^\"]*\"|'[^']*')[ \t]*:(?:[ \t]+(.*?))?[ \t]*$")
ENV_KEY = re.compile(r"^[A-Z_][A-Z0-9_]*$")
# Written inside YAML double quotes, and Compose interpolates `$`: no quote,
# backslash, `$`, space or control character.
ENV_VALUE = re.compile(r"^(?:[A-Za-z0-9._,:/@%+=~?&-]+(?: [A-Za-z0-9._,:/@%+=~?&-]+)*)?$")  # inner single spaces (e.g. a command list)
SERVICE_NAME = re.compile(r"^[A-Za-z0-9._-]+$")


class Refused(Exception):
    pass


def indent_of(line):
    return len(line) - len(line.lstrip(" "))


def is_content(line):
    """Not blank and not a comment line."""
    stripped = line.strip()
    return bool(stripped) and not stripped.startswith("#")


def unquote(value):
    value = (value or "").strip()
    if len(value) >= 2 and value[0] == value[-1] and value[0] in "\"'":
        return value[1:-1]
    if " #" in value:
        value = value.split(" #", 1)[0].rstrip()
    return value


def scalar(value):
    """A plain scalar value of `key: value` (comment stripped), None for none."""
    if value is None or value.startswith("#"):
        return None
    if value[:1] in "\"'":
        quote = value[0]
        end = value.find(quote, 1)
        if end > 0:
            rest = value[end + 1:].strip()
            if rest and not rest.startswith("#"):
                raise Refused(f"cannot read the value {value!r}")
            return value[1:end]
    return unquote(value)


def block_end(lines, start, indent):
    """Index after the block of lines[start]: until the next content line at <= indent."""
    end = start + 1
    while end < len(lines) and (not is_content(lines[end]) or indent_of(lines[end]) > indent):
        end += 1
    # Trailing blank lines and shallow comments belong to whatever follows.
    while end > start + 1 and (not is_content(lines[end - 1]) and
                               (not lines[end - 1].strip() or indent_of(lines[end - 1]) <= indent)):
        end -= 1
    return end


def child_keys(lines, start, end):
    """{key: (index, indent)} of the direct children of the block lines[start+1:end]."""
    child_indent = None
    found = {}
    for i in range(start + 1, end):
        if not is_content(lines[i]):
            continue
        if child_indent is None:
            child_indent = indent_of(lines[i])
        if indent_of(lines[i]) != child_indent:
            continue
        m = KEY_LINE.match(lines[i].rstrip("\n"))
        if m:
            found[unquote(m.group(2))] = i
    return found, child_indent


def parse_mapping(lines, start, end, what):
    """A nested block mapping of plain scalars -> dict; anything else is refused."""
    root = {}
    stack = [(-1, root)]
    for i in range(start, end):
        if not is_content(lines[i]):
            continue
        m = KEY_LINE.match(lines[i].rstrip("\n"))
        if not m:
            raise Refused(f"{what}: line {i + 1} is not a plain `key: value` line ({lines[i].strip()!r}); check it by hand")
        indent = indent_of(lines[i])
        while stack and indent <= stack[-1][0]:
            stack.pop()
        if not stack:
            raise Refused(f"{what}: unexpected indentation at line {i + 1}")
        value = scalar(m.group(3))
        key = unquote(m.group(2))
        if value is None or value == "":
            child = {}
            stack[-1][1][key] = child
            stack.append((indent, child))
        elif value.startswith(("{", "[", "|", ">", "&", "*")):
            raise Refused(f"{what}: line {i + 1} uses a YAML form this script does not read; check it by hand")
        else:
            stack[-1][1][key] = value
    return root


class Override:
    def __init__(self, lines):
        self.lines = lines
        if any(re.match(r"^ *\t", line) for line in lines):
            raise Refused("tab indentation; this script edits space-indented YAML only")

    def services_block(self):
        for i, line in enumerate(self.lines):
            if re.match(r"^services:[ \t]*(#.*)?$", line.rstrip("\n")):
                return i, block_end(self.lines, i, 0)
            if re.match(r"^services:", line):
                raise Refused("`services:` is not a block mapping")
        raise Refused("no top-level `services:` mapping")

    def service(self, name):
        """(header index, block end, indent of the header's children)."""
        start, end = self.services_block()
        keys, s_indent = child_keys(self.lines, start, end)
        if name not in keys:
            raise Refused(f"service {name} not found (no `{name}:` header under services:)")
        header = keys[name]
        m = KEY_LINE.match(self.lines[header].rstrip("\n"))
        if scalar(m.group(3)) not in (None, ""):
            raise Refused(f"service {name} is not a block mapping ({self.lines[header].strip()!r})")
        s_end = block_end(self.lines, header, s_indent)
        _, c_indent = child_keys(self.lines, header, s_end)
        return header, s_end, c_indent if c_indent is not None else s_indent + 2

    def key(self, service, key):
        header, end, c_indent = self.service(service)
        keys, _ = child_keys(self.lines, header, end)
        if key not in keys:
            return header, c_indent, None, None
        i = keys[key]
        return header, c_indent, i, block_end(self.lines, i, c_indent)

    def insert(self, at, new_lines):
        if at > 0 and not self.lines[at - 1].endswith("\n"):
            self.lines[at - 1] += "\n"
        self.lines[at:at] = new_lines


def ensure_logging(doc, notes, changes):
    for service in LOG_SERVICES:
        header, c, i, end = doc.key(service, "logging")
        step = max(c - indent_of(doc.lines[header]), 2)
        if i is None:
            doc.insert(header + 1, [
                f"{' ' * c}logging:\n",
                f"{' ' * (c + step)}driver: json-file\n",
                f"{' ' * (c + step)}options:\n",
                f"{' ' * (c + 2 * step)}max-size: \"100m\"\n",
                f"{' ' * (c + 2 * step)}max-file: \"10\"\n",
            ])
            changes.append(f"{service}: add logging (json-file, max-size 100m, max-file 10)")
        else:
            m = KEY_LINE.match(doc.lines[i].rstrip("\n"))
            if scalar(m.group(3)) not in (None, ""):
                raise Refused(f"{service}: logging is set inline ({doc.lines[i].strip()!r}); "
                              "expected the json-file 100m x 10 block, check it by hand")
            found = parse_mapping(doc.lines, i + 1, end, f"{service} logging")
            if found != LOGGING:
                raise Refused(f"{service}: logging is already set to {found}; refusing to replace it "
                              "with json-file max-size 100m max-file 10")
            notes.append(f"{service}: logging already capped")
        if service == GRACE[0]:
            header, c, i, end = doc.key(service, "stop_grace_period")
            if i is None:
                doc.insert(header + 1, [f"{' ' * c}stop_grace_period: {GRACE[1]}\n"])
                changes.append(f"{service}: add stop_grace_period {GRACE[1]}")
            else:
                value = scalar(KEY_LINE.match(doc.lines[i].rstrip("\n")).group(3))
                if value != GRACE[1]:
                    raise Refused(f"{service}: stop_grace_period is already {value!r}; refusing to replace it with {GRACE[1]}")
                notes.append(f"{service}: stop_grace_period already {GRACE[1]}")


def ensure_env_file(doc, spec, notes, changes):
    service, sep, path = spec.partition("=")
    if not sep or not SERVICE_NAME.match(service) or not path or any(c in path for c in "\"\\\n\r"):
        raise Refused(f"invalid --env-file {spec!r} (expected SERVICE=PATH, no quotes or backslashes)")
    header, c, i, end = doc.key(service, "env_file")
    step = max(c - indent_of(doc.lines[header]), 2)
    item = [f"{' ' * (c + step)}- path: \"{path}\"\n", f"{' ' * (c + step)}  required: false\n"]
    if i is None:
        doc.insert(header + 1, [f"{' ' * c}env_file:\n"] + item)
        changes.append(f"{service}: add env_file {path} (required: false)")
        return
    m = KEY_LINE.match(doc.lines[i].rstrip("\n"))
    inline = scalar(m.group(3))
    if inline not in (None, ""):
        if inline.startswith(("[", "{", "|", ">")):
            raise Refused(f"{service}: env_file uses a YAML form this script does not read; check it by hand")
        if inline == path:
            notes.append(f"{service}: env_file {path} already present")
            return
        doc.lines[i:i + 1] = [f"{' ' * c}env_file:\n", f"{' ' * (c + step)}- {m.group(3).strip()}\n"] + item
        changes.append(f"{service}: env_file {inline} becomes a list; add {path} (required: false)")
        return
    paths, item_indent = [], None
    for j in range(i + 1, end):
        if not is_content(doc.lines[j]):
            continue
        stripped = doc.lines[j].strip()
        if stripped.startswith("- "):
            item_indent = indent_of(doc.lines[j]) if item_indent is None else item_indent
            entry = stripped[2:].strip()
            pm = KEY_LINE.match(entry)
            if pm and unquote(pm.group(2)) == "path":
                paths.append(scalar(pm.group(3)))
            elif pm:
                continue  # `- required: …` before `path:`; its path line follows
            else:
                paths.append(scalar(entry))
        else:
            pm = KEY_LINE.match(stripped)
            if pm and unquote(pm.group(2)) == "path":
                paths.append(scalar(pm.group(3)))
            elif not pm:
                raise Refused(f"{service}: env_file line {j + 1} is not readable ({stripped!r}); check it by hand")
    if item_indent is None:
        raise Refused(f"{service}: env_file has no list entries; check it by hand")
    if path in paths:
        notes.append(f"{service}: env_file {path} already present")
        return
    pad = " " * item_indent
    doc.insert(end, [f"{pad}- path: \"{path}\"\n", f"{pad}  required: false\n"])
    changes.append(f"{service}: add env_file {path} (required: false)")


def ensure_env(doc, spec, notes, changes):
    key, sep, value = spec.partition("=")
    if not sep or not ENV_KEY.match(key) or not ENV_VALUE.match(value):
        raise Refused(f"invalid --env {spec!r} (expected KEY=VALUE; KEY upper-case, VALUE without quotes, "
                      "backslashes, $, leading/trailing or double spaces)")
    header, c, i, end = doc.key(ENV_SERVICE, "environment")
    if i is None:
        raise Refused(f"{ENV_SERVICE} has no environment mapping; refusing to guess its layout")
    m = KEY_LINE.match(doc.lines[i].rstrip("\n"))
    if scalar(m.group(3)) not in (None, ""):
        raise Refused(f"{ENV_SERVICE}: environment is not a block mapping ({doc.lines[i].strip()!r})")
    entries, e_indent = child_keys(doc.lines, i, end)
    if e_indent is None:
        raise Refused(f"{ENV_SERVICE}: environment is empty; refusing to guess its layout")
    if any(doc.lines[j].lstrip().startswith("-") for j in range(i + 1, end)
           if is_content(doc.lines[j]) and indent_of(doc.lines[j]) == e_indent):
        raise Refused(f"{ENV_SERVICE}: environment is a list, not a mapping; refusing to guess its layout")
    if key in entries:
        current = scalar(KEY_LINE.match(doc.lines[entries[key]].rstrip("\n")).group(3))
        if current != value:
            notes.append(f"NOTE: {ENV_SERVICE}: {key} is already '{current}'; keeping it (not '{value}')")
        else:
            notes.append(f"{ENV_SERVICE}: {key} already '{value}'")
        return
    last = max(j for j in range(i + 1, end) if is_content(doc.lines[j]) or
               (doc.lines[j].strip() and indent_of(doc.lines[j]) >= e_indent))
    doc.insert(last + 1, [f"{' ' * e_indent}{key}: \"{value}\"\n"])
    changes.append(f"{ENV_SERVICE}: add {key}")


with open(override, encoding="utf-8") as handle:
    old = handle.read().splitlines(keepends=True)
notes, changes = [], []
try:
    doc = Override(list(old))
    if logging_flag:
        ensure_logging(doc, notes, changes)
    for spec in env_files:
        ensure_env_file(doc, spec, notes, changes)
    for spec in envs:
        ensure_env(doc, spec, notes, changes)
except Refused as exc:
    print(f"ERROR: {override}: {exc}. Nothing was written.", file=sys.stderr)
    raise SystemExit(1)
new = doc.lines

for note in notes:
    print(note)
if check:
    for change in changes:
        print(f"would {change}")
    print(f"{override}: {'nothing to do' if not changes else f'{len(changes)} change(s) can be applied'}")
    raise SystemExit(0)
if dry_run:
    sys.stdout.writelines(difflib.unified_diff(old, new, override, f"{override} (ensured)"))
    raise SystemExit(0)
if new == old:
    print(f"{override}: nothing to do")
    raise SystemExit(0)

os.makedirs(backup_dir, exist_ok=True)
os.chmod(backup_dir, 0o700)
backup = os.path.join(backup_dir, "docker-compose.override.yml.pre-blocks")
if os.path.lexists(backup):
    print(f"Keeping the existing backup {backup} (from an earlier run).")
else:
    shutil.copy2(override, backup)
# In-place write: keeps the inode.
with open(override, "a+", encoding="utf-8") as handle:
    handle.seek(0)
    handle.truncate()
    handle.write("".join(new))
    handle.flush()
for change in changes:
    print(change)
PY
