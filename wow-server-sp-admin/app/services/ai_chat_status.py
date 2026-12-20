"""AI chat (mod-ollama-chat) failure status for the dashboard card.

mod-ollama-chat logs every failure to ``module.ollamachat`` at error level, which this
server routes to the console and ``Server.log`` only (``Logger.module=4,Console Server``),
never ``Errors.log``: a rejected key or an Anthropic outage would otherwise leave the
dashboard green while every bot is silent. ``Server.log`` is truncated at every world-server
start and its lines carry no timestamp here (``Appender.Server=2,5,0,…``), so a failure is
stamped with the time the scanner first saw it.

Line kinds (``AI_CHAT_FAILURE_PATTERNS``; the first matching pattern decides a line's kind):

* *events* (``EVENT_KINDS``), one lost reply each, counted: ``Generation failed``,
  ``returned … characters of reasoning and no answer``, ``Worker exception``,
  ``Unknown worker exception``, ``Delivery exception``. They come first in the list, so a
  line that matches any event pattern is an event (``grep -c`` over the event patterns in
  ``verify-azerothcore.sh`` Check 28 counts the same lines).
* *accompanying* lines, never counted, which only refine the reason of the event they
  belong to: the module writes ``HTTP POST … failed``, ``HTTP client exception`` and the
  bare ``HTTPS requested …`` line *before* the request's ``Generation failed`` line
  (``BEFORE_KINDS``), and ``The provider rejected the credentials`` *after* it
  (``AFTER_KINDS``). Adjacency is among matching lines only. The refined reason is the
  higher-priority one of the two (``REASONS`` order).

The verifier holds the same pattern table and the same adjacency rule over the last few
matching lines; ``scripts/tests/test_ai_chat_patterns_parity.py`` keeps both equal. Only the
reason, the count and the HTTP status ever leave this module: a raw line (it can carry a
provider message, which is untrusted text) is never stored or rendered. Of the world server's
environment only ``AC_OLLAMA_CHAT_ENABLE`` is read (the list also holds
``AC_OLLAMA_CHAT_API_KEY``). The key file is only line-shape scanned (``key_file_state``:
exactly one ``AC_OLLAMA_CHAT_API_KEY=<key>`` line, the same rule as
``scripts/lib/ai-chat.sh``), because Compose parses it for every command of the stack and a
malformed one makes Start, Restart and Apply fail; its bytes are never stored, logged or
returned, only ``missing`` / ``ok`` / ``unusable``.

A new world-server boot (``StartedAt`` changed) truncates ``Server.log`` a moment after the
container starts, so the scanner accepts the file only once its mtime is strictly after
``StartedAt`` (the rule of ``upgrade-azerothcore.sh``'s ``server_log_is_current``); until then
the previous session's failures are not counted again.

Standard library only (docker is imported lazily): the parity test imports this file by path.
"""

from __future__ import annotations

import asyncio
import logging
import os
import re
import threading
from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

from app.services.ai_chat_usage import FILE_NAME as USAGE_FILE_NAME
from app.services.ai_chat_usage import UsageLedger, parse_usage_line

log = logging.getLogger(__name__)

WORLDSERVER = "ac-worldserver"
ENABLE_ENV_PREFIX = "AC_OLLAMA_CHAT_ENABLE="
MAX_READ_BYTES = 4 * 1024 * 1024
MAX_PARTIAL_LINE_BYTES = 64 * 1024
RED_WINDOW = timedelta(minutes=15)
SCAN_INTERVAL_SECONDS = 60

# (key, ERE). Common subset of grep -E and Python re only: literals, [...], +/*, escaped
# \[ \] \( \) \., no single quote (the verifier holds each entry in single quotes).
AI_CHAT_FAILURE_PATTERNS: list[tuple[str, str]] = [
    ("generation-failed", r"\[Ollama Chat\] Generation failed \(model [^)]*, [0-9]+ms\): "),
    ("reasoning-only", r"\[Ollama Chat\] Model .* returned [0-9]+ characters of reasoning and no answer\."),
    ("worker-exception", r"\[Ollama Chat\] Worker exception: "),
    ("worker-unknown-exception", r"\[Ollama Chat\] Unknown worker exception\."),
    ("delivery-exception", r"\[Ollama Chat\] Delivery exception: "),
    ("credentials-rejected", r"\[Ollama Chat\] The provider rejected the credentials \(HTTP [0-9]+\)"),
    ("http-post-failed", r"\[Ollama Chat\] HTTP POST to [^ ]* failed: "),
    ("http-client-exception", r"\[Ollama Chat\] HTTP client exception: "),
    ("no-openssl", r"\[Ollama Chat\] HTTPS requested but the module was built without OpenSSL support\."),
]

EVENT_KINDS = frozenset(
    {"generation-failed", "reasoning-only", "worker-exception", "worker-unknown-exception", "delivery-exception"}
)
BEFORE_KINDS = frozenset({"http-post-failed", "http-client-exception", "no-openssl"})
AFTER_KINDS = frozenset({"credentials-rejected"})

KEY_REJECTED = "key rejected"
RATE_LIMIT = "spend limit or rate limit"
UNAVAILABLE = "Anthropic unavailable"
REQUEST_REJECTED = "request rejected"
NO_HTTPS = "no HTTPS support in this build"
NETWORK = "network error"
NO_ANSWER = "no answer (all thinking)"
OTHER = "other"
# Priority order: when an accompanying line refines an event, the earlier reason wins.
REASONS: tuple[str, ...] = (
    KEY_REJECTED, RATE_LIMIT, UNAVAILABLE, REQUEST_REJECTED, NO_HTTPS, NETWORK, NO_ANSWER, OTHER,
)
# They never recover by themselves, so the card stays red however old the last one is.
ALWAYS_RED = frozenset({KEY_REJECTED, NO_HTTPS})

NO_OPENSSL_TEXT = "HTTPS requested but the module was built without OpenSSL support"
# cpp-httplib's to_string(Error) texts (all but "Success (no error)"): the transport errors a
# Generation failed line carries as its whole error part.
TRANSPORT_ERRORS = frozenset({
    "Could not establish connection",
    "Failed to bind IP address",
    "Failed to read connection",
    "Failed to write connection",
    "Maximum redirect count exceeded",
    "Connection handling canceled",
    "SSL connection failed",
    "SSL certificate loading failed",
    "SSL server verification failed",
    "SSL server hostname verification failed",
    "Unsupported HTTP multipart boundary characters",
    "Compression failed",
    "Connection timed out",
    "Proxy connection failed",
    "Unknown",
    "Invalid",
})

_COMPILED = [(key, re.compile(pattern)) for key, pattern in AI_CHAT_FAILURE_PATTERNS]
_GENERATION_ERROR = re.compile(r"\[Ollama Chat\] Generation failed \(model [^)]*, [0-9]+ms\): (.*)$")
_HTTP_STATUS = re.compile(r"HTTP ([0-9]{3})(:|$)")
_CREDENTIALS_STATUS = re.compile(r"\[Ollama Chat\] The provider rejected the credentials \(HTTP ([0-9]{3})\)")
_POST_ERROR = re.compile(r"\[Ollama Chat\] HTTP POST to [^ ]* failed: (.*)$")
_CONF_ENABLE = re.compile(r'^[ \t]*OllamaChat\.Enable[ \t]*=[ \t]*"?([0-9]+)"?[ \t]*$')
# The key file's accepted shape (scripts/lib/ai-chat.sh AI_CHAT_KEY_LINE_RE / _IGNORED_RE).
_KEY_LINE = re.compile(rb"AC_OLLAMA_CHAT_API_KEY=[A-Za-z0-9_-]+")
KEY_FILE_MAX_BYTES = 64 * 1024
_STARTED_AT = re.compile(r"^([0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2})(\.[0-9]+)?(Z|[+-][0-9]{2}:[0-9]{2})$")


def utcnow() -> datetime:
    return datetime.now(timezone.utc)


def started_epoch(value: str | None) -> float | None:
    """Docker's ``State.StartedAt`` (RFC 3339, nanoseconds) as epoch seconds, or ``None``
    when it is missing, unparseable or Docker's zero time."""
    m = _STARTED_AT.match(value or "")
    if not m:
        return None
    zone = "+00:00" if m.group(3) == "Z" else m.group(3)
    try:
        stamp = datetime.fromisoformat(m.group(1) + zone)
    except ValueError:
        return None
    if stamp.year < 2000:
        return None
    fraction = float("0" + m.group(2)) if m.group(2) else 0.0
    return stamp.timestamp() + fraction


def key_file_state(path: Path) -> str:
    """``missing``, ``ok`` or ``unusable`` (unreadable, over 64 KiB, or not exactly one
    ``AC_OLLAMA_CHAT_API_KEY=<key>`` line besides blank and ``#`` lines).

    A line-shape scan only: the bytes stay in this function and are never stored,
    logged or returned.
    """
    if not os.path.exists(path):
        return "missing"
    try:
        with open(path, "rb") as handle:  # noqa: PTH123 - binary scan, nothing kept
            data = handle.read(KEY_FILE_MAX_BYTES + 1)
    except OSError:
        return "unusable"
    try:
        if len(data) > KEY_FILE_MAX_BYTES:
            return "unusable"
        keys = 0
        lines = data.split(b"\n")
        if lines and lines[-1] == b"":
            lines.pop()
        for line in lines:
            if not line.strip() or line.lstrip().startswith(b"#"):
                continue
            if not _KEY_LINE.fullmatch(line):
                return "unusable"
            keys += 1
        return "ok" if keys == 1 else "unusable"
    finally:
        del data


def line_kind(line: str) -> str | None:
    """The key of the first pattern that matches ``line``, or ``None``."""
    for key, regex in _COMPILED:
        if regex.search(line):
            return key
    return None


# A 400 whose provider message names one of these (case-insensitive) is Anthropic's
# spend-cap answer ("Your credit balance is too low …", "You have reached your specified
# API usage limits …"), like a 402. The message is only matched, never kept.
SPEND_CAP_MESSAGES = ("usage limit", "credit balance")


def _status_reason(status: int, message: str = "") -> str:
    if status in (401, 403):
        return KEY_REJECTED
    if status in (402, 429):
        return RATE_LIMIT
    if status == 400 and any(text in message.lower() for text in SPEND_CAP_MESSAGES):
        return RATE_LIMIT
    if 500 <= status <= 599:
        return UNAVAILABLE
    if 400 <= status <= 499:
        return REQUEST_REJECTED
    return OTHER


def _error_part_reason(error: str) -> tuple[str, int | None]:
    m = _HTTP_STATUS.match(error)
    if m:
        status = int(m.group(1))
        return _status_reason(status, error), status
    if error.startswith(NO_OPENSSL_TEXT):
        return NO_HTTPS, None
    if error in TRANSPORT_ERRORS:
        return NETWORK, None
    return OTHER, None


def _classify_kind(kind: str, line: str) -> tuple[str, int | None]:
    if kind == "generation-failed":
        m = _GENERATION_ERROR.search(line)
        return _error_part_reason(m.group(1) if m else "")
    if kind == "credentials-rejected":
        m = _CREDENTIALS_STATUS.search(line)
        return KEY_REJECTED, int(m.group(1)) if m else None
    if kind == "reasoning-only":
        return NO_ANSWER, None
    if kind == "http-post-failed":
        m = _POST_ERROR.search(line)
        if m and m.group(1).startswith(NO_OPENSSL_TEXT):
            return NO_HTTPS, None
        return NETWORK, None
    if kind == "no-openssl":
        return NO_HTTPS, None
    return NETWORK, None  # the exception kinds


def classify(line: str) -> tuple[str, int | None] | None:
    """(reason, HTTP status or None) of one module line, or ``None`` when it is no failure line."""
    line = line.rstrip("\r\n")
    kind = line_kind(line)
    if kind is None:
        return None
    return _classify_kind(kind, line)


def combine(event: tuple[str, int | None], extra: tuple[str, int | None]) -> tuple[str, int | None]:
    """An event's reason refined by an adjacent accompanying line: the higher-priority reason wins."""
    if REASONS.index(extra[0]) < REASONS.index(event[0]):
        return extra[0], extra[1] if extra[1] is not None else event[1]
    return event[0], event[1] if event[1] is not None else extra[1]


@dataclass(frozen=True)
class AiChatStatus:
    state: str  # off | not_installed | key_unusable | not_running | key_missing | ok | amber | red | unknown
    count: int
    last_reason: str | None
    last_status: int | None
    last_seen: datetime | None
    times_since: datetime
    detail: str | None
    approximate: bool = False  # last_seen is the time an admin (re)start caught up, not when it happened


class AiChatScanner:
    """Incremental, truncate-aware reader of the current boot's ``Server.log``.

    Keeps only counts and the last classified failure. Thread-safe: ``tick`` runs on a
    worker thread, ``snapshot`` on any thread. With a ``ledger``, every complete usage line
    (``ai_chat_usage``) is handed to it with the byte offset where the line ends.
    """

    def __init__(
        self, log_path: Path, now: Callable[[], datetime] = utcnow, ledger: UsageLedger | None = None
    ) -> None:
        self._path = Path(log_path)
        self._now = now
        self.ledger = ledger
        self._lock = threading.Lock()
        self._started_at: str | None = None
        self._readable: bool | None = None  # None: never read
        self._read_detail: str | None = "Server.log not read yet"
        self._catching_up = True  # until the first scan after admin start reaches the end
        self._times_since = now()
        self._reset_counters()

    def _reset_counters(self) -> None:
        self._offset = 0
        self._ino: int | None = None
        self._partial = b""
        self._skip_partial = False
        self._count = 0
        self._last: tuple[str, int | None] | None = None
        self._last_seen: datetime | None = None
        self._last_approximate = False
        self._prev_kind: str | None = None
        self._prev_class: tuple[str, int | None] | None = None

    def _reset(self) -> None:
        self._reset_counters()
        self._catching_up = False
        self._times_since = self._now()

    def tick(self, started_at: str | None) -> None:
        """Read what was appended since the last tick (at most ``MAX_READ_BYTES``). Never raises."""
        try:
            self._tick(started_at)
        except Exception:  # noqa: BLE001 - the card must never take the admin down
            log.exception("ai chat: Server.log scan failed")
            with self._lock:
                self._readable = False
                self._read_detail = "Server.log could not be scanned"

    def _tick(self, started_at: str | None) -> None:
        with self._lock:
            if started_at is not None:
                if self._started_at is not None and started_at != self._started_at:
                    self._reset()  # a new world-server boot truncates Server.log
                self._started_at = started_at
            boot_epoch = started_epoch(self._started_at)
            try:
                handle = open(self._path, "rb")  # noqa: SIM115 - closed below
            except FileNotFoundError:
                self._readable = False
                self._read_detail = "Server.log not found"
                return
            except OSError:
                self._readable = False
                self._read_detail = "Server.log could not be read"
                return
            with handle:
                st = os.fstat(handle.fileno())
                if boot_epoch is not None and st.st_mtime <= boot_epoch:
                    # Still the previous session's file: this boot has not truncated it yet.
                    self._readable = False
                    self._read_detail = "Server.log not yet written by this world-server boot"
                    return
                if (self._ino is not None and st.st_ino != self._ino) or st.st_size < self._offset:
                    self._reset()  # replaced or truncated
                    if self.ledger is not None:
                        self.ledger.file_reset(self._started_at or "")
                self._ino = st.st_ino
                want = min(st.st_size - self._offset, MAX_READ_BYTES)
                data = b""
                if want > 0:
                    handle.seek(self._offset)
                    data = handle.read(want)
                read_from = self._offset
                self._offset += len(data)
                at_end = self._offset >= st.st_size
            self._readable = True
            self._read_detail = None
            self._consume(data, self._now(), read_from)
            if at_end:
                self._catching_up = False
            if self.ledger is not None:
                self.ledger.mark_scanned()
                self.ledger.save()

    def _consume(self, data: bytes, seen: datetime, read_from: int = 0) -> None:
        if not data:
            return
        # Byte offset in the file where the first chunk starts (the kept partial line first).
        end = read_from - len(self._partial)
        chunks = (self._partial + data).split(b"\n")
        self._partial = chunks.pop()
        skip_first = False
        if self._skip_partial and chunks:
            skip_first = True  # the rest of an over-long line whose start was dropped
            self._skip_partial = False
        if len(self._partial) > MAX_PARTIAL_LINE_BYTES:
            self._partial = b""
            self._skip_partial = True
        for index, raw in enumerate(chunks):
            end += len(raw) + 1
            if skip_first and index == 0:
                continue
            line = raw.decode("utf-8", errors="replace").rstrip("\r")
            if self.ledger is not None:
                usage = parse_usage_line(line)
                if usage is not None:
                    self.ledger.record(usage, self._started_at or "", end)
                    continue
            self._observe(line, seen)

    def _observe(self, line: str, seen: datetime) -> None:
        kind = line_kind(line)
        if kind is None:
            return
        cls = _classify_kind(kind, line)
        if kind in EVENT_KINDS:
            self._count += 1
            last = cls
            if self._prev_kind in BEFORE_KINDS and self._prev_class is not None:
                last = combine(last, self._prev_class)
            self._last = last
            self._last_seen = seen
            self._last_approximate = self._catching_up
        elif kind in AFTER_KINDS and self._prev_kind in EVENT_KINDS and self._last is not None:
            self._last = combine(self._last, cls)
        self._prev_kind = kind
        self._prev_class = cls

    def snapshot(
        self,
        enabled: bool | None,
        installed: bool,
        running: bool | None,
        key_present: bool,
        key_unusable: bool = False,
    ) -> AiChatStatus:
        """The card state. ``running=None`` means Docker could not be asked. An unusable key
        file comes right after "not installed": it breaks every compose command (Start too),
        whether the chat is on or off."""
        with self._lock:
            now = self._now()

            def status(state: str, detail: str | None = None, *, failures: bool = False) -> AiChatStatus:
                return AiChatStatus(
                    state=state,
                    count=self._count if failures else 0,
                    last_reason=self._last[0] if failures and self._last else None,
                    last_status=self._last[1] if failures and self._last else None,
                    last_seen=self._last_seen if failures else None,
                    times_since=self._times_since,
                    detail=detail,
                    approximate=self._last_approximate if failures else False,
                )

            if not installed:
                return status("not_installed")
            if key_unusable:
                return status("key_unusable")
            if running is None:
                return status("unknown", "Could not ask Docker about the world server")
            if not running:
                return status("not_running")
            if enabled is False:
                return status("off")
            if not key_present:
                return status("key_missing")
            if self._readable is not True:
                return status("unknown", self._read_detail or "Server.log could not be read")
            if self._count == 0 or self._last is None or self._last_seen is None:
                return status("ok")
            red = self._last[0] in ALWAYS_RED or now - self._last_seen < RED_WINDOW
            return status("red" if red else "amber", failures=True)


def _enabled_from_env(config: Any) -> tuple[bool, bool | None]:
    """(found, value) of ``AC_OLLAMA_CHAT_ENABLE`` only; every other entry is skipped unread."""
    entries = config.get("Env") if isinstance(config, dict) else None
    for entry in entries or ():
        if isinstance(entry, str) and entry.startswith(ENABLE_ENV_PREFIX):
            return True, _parse_flag(entry[len(ENABLE_ENV_PREFIX):])
    return False, None


def _parse_flag(value: str) -> bool | None:
    value = value.strip()
    if value == "1":
        return True
    if value == "0":
        return False
    return None


def _enabled_from_conf(conf: Path) -> bool | None:
    try:
        text = conf.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return None
    value: bool | None = None
    for line in text.splitlines():
        m = _CONF_ENABLE.match(line)
        if m:
            value = _parse_flag(m.group(1))
    return value


def collect_inputs(docker_client: Any, ac_root: Path) -> dict:
    """The card's inputs: ``installed``, ``running`` (``None`` = Docker unreachable),
    ``started_at``, ``enabled`` (``None`` = unknown), ``key_present`` and ``key_state``
    (``missing`` / ``ok`` / ``unusable``).

    Reads only ``AC_OLLAMA_CHAT_ENABLE`` out of the container's ``Config.Env``; the env list
    is never stored, logged or returned. The key file is only line-shape scanned
    (``key_file_state``); none of its bytes leave that function.
    """
    ac_root = Path(ac_root)
    installed = (ac_root / "modules" / "mod-ollama-chat").is_dir()
    key_state = key_file_state(ac_root / "secrets" / "ollama-chat.env")
    key_present = key_state != "missing"
    running: bool | None = None
    started_at: str | None = None
    env_found, enabled = False, None
    if docker_client is not None:
        try:
            container = docker_client.containers.get(WORLDSERVER)
            attrs = container.attrs or {}
            state = attrs.get("State") or {}
            running = state.get("Status") == "running"
            started_at = state.get("StartedAt") if running else None
            env_found, enabled = _enabled_from_env(attrs.get("Config") or {})
        except Exception as exc:  # noqa: BLE001
            if type(exc).__name__ == "NotFound":
                running = False
            else:
                # The type name only: an exception text could quote the container config.
                log.warning("ai chat: could not inspect %s (%s)", WORLDSERVER, type(exc).__name__)
                running = None
    if not env_found:
        enabled = _enabled_from_conf(ac_root / "configs" / "modules" / "mod_ollama_chat.conf")
    return {
        "installed": installed,
        "running": running,
        "started_at": started_at,
        "enabled": enabled,
        "key_present": key_present,
        "key_state": key_state,
    }


def _docker_from_env():
    import docker  # noqa: PLC0415 - keeps this module importable without the docker SDK

    return docker.from_env()


class AiChatMonitor:
    """The background scan (every ``SCAN_INTERVAL_SECONDS``) plus the card's on-demand refresh."""

    def __init__(
        self,
        ac_root: Path,
        *,
        data_dir: Path | None = None,
        docker_factory: Callable[[], Any] = _docker_from_env,
        now: Callable[[], datetime] = utcnow,
        interval_seconds: int = SCAN_INTERVAL_SECONDS,
    ) -> None:
        self.ac_root = Path(ac_root)
        if data_dir is None:
            data_dir = Path(os.environ.get("ADMIN_DATA_DIR", "/admin-data"))
        self.ledger = UsageLedger(Path(data_dir) / USAGE_FILE_NAME, now)
        self.scanner = AiChatScanner(self.ac_root / "logs" / "Server.log", now, ledger=self.ledger)
        self._docker_factory = docker_factory
        self.interval_seconds = interval_seconds
        self._task: asyncio.Task | None = None

    def refresh(self) -> AiChatStatus:
        """Gather the inputs, scan when the module is installed and the server runs, snapshot."""
        try:
            client = self._docker_factory()
        except Exception as exc:  # noqa: BLE001
            log.warning("ai chat: Docker is not reachable (%s)", type(exc).__name__)
            client = None
        inputs = collect_inputs(client, self.ac_root)
        if inputs["installed"] and inputs["running"]:
            self.scanner.tick(inputs["started_at"])
        return self.scanner.snapshot(
            enabled=inputs["enabled"],
            installed=inputs["installed"],
            running=inputs["running"],
            key_present=inputs["key_present"],
            key_unusable=inputs["key_state"] == "unusable",
        )

    def start(self) -> None:
        if self._task is None or self._task.done():
            self._task = asyncio.create_task(self._run_loop())

    async def stop(self) -> None:
        if self._task is None:
            return
        self._task.cancel()
        try:
            await self._task
        except asyncio.CancelledError:
            pass
        self._task = None

    async def _run_loop(self) -> None:
        while True:
            try:
                await asyncio.to_thread(self.refresh)
            except Exception:  # noqa: BLE001
                log.exception("ai chat scan failed")
            await asyncio.sleep(self.interval_seconds)


_monitor: AiChatMonitor | None = None
_monitor_mu = threading.Lock()


def get_monitor() -> AiChatMonitor:
    """The process-wide monitor over ``AC_STACK_DIR`` (default ``/ac``)."""
    global _monitor
    with _monitor_mu:
        if _monitor is None:
            _monitor = AiChatMonitor(Path(os.environ.get("AC_STACK_DIR", "/ac")))
        return _monitor


def reset_monitor() -> None:
    global _monitor
    with _monitor_mu:
        _monitor = None


# --- card copy (spec 6.5; status badge + cost estimate: 2026-12-20 design) ---

KEY_UNUSABLE_VALUE = "Key file unusable — fix it (one line, no quotes, no spaces)"
KEY_UNUSABLE_HINT = (
    "secrets/ollama-chat.env must hold exactly one line AC_OLLAMA_CHAT_API_KEY=<key>; "
    "until then every Start, Restart and Apply fails"
)
SAVE_FAILED_NOTE = "Could not save the usage file — check that the admin data folder is writable."


def _hhmm(value: datetime) -> str:
    return value.astimezone(timezone.utc).strftime("%H:%M UTC")


def _failures(count: int) -> str:
    return f"{count} failure" if count == 1 else f"{count} failures"


def _reason_text(status: AiChatStatus) -> str:
    reason = status.last_reason or OTHER
    if status.last_status is not None:
        return f"{reason}, HTTP {status.last_status}"
    return reason


def _with_updated(prefix: str | None, usage: Any, now: datetime) -> str:
    """``<prefix> · updated HH:MM UTC`` (or ``Updated …`` alone); ``not updated yet`` before a scan.

    The date is added when the update is not from today (UTC): the scan stops while the world
    server is down, so a stopped server can show a days-old update.
    """
    updated_at = getattr(usage, "updated_at", None)
    if updated_at is None:
        when = "not updated yet"
    elif updated_at.astimezone(timezone.utc).date() != now.astimezone(timezone.utc).date():
        when = "updated " + updated_at.astimezone(timezone.utc).strftime("%Y-%m-%d %H:%M UTC")
    else:
        when = f"updated {_hhmm(updated_at)}"
    return f"{prefix} · {when}" if prefix else when[0].upper() + when[1:]


def _cost_text(usage: Any) -> tuple[str, str]:
    if usage is None:
        return "—", "Cost estimate unavailable"
    cost = usage.cost_usd
    if cost == 0:
        text = "$0.00"
    elif cost < 0.005:
        text = "< $0.01"
    else:
        text = f"≈ ${cost:.2f}"
    if usage.unpriced_models:
        text += "+"
    since = usage.counting_since.astimezone(timezone.utc).strftime("%Y-%m-%d") if usage.counting_since else "today"
    plural = "request" if usage.requests == 1 else "requests"
    title = (
        f"Estimate from the token counts the chat module logged since {since}, at list prices (USD). "
        f"Not Anthropic's bill: console.anthropic.com has the exact figure. "
        f"{usage.requests} {plural} this month."
    )
    if usage.unpriced_models:
        title += f" Not priced: {', '.join(usage.unpriced_models)}."
    return text, title


def card_view(status: AiChatStatus | None, usage: Any = None, now: datetime | None = None) -> dict:
    """What the card shows: ``badge`` (ON/ERROR/OFF/UNKNOWN), ``badge_tone`` (on/bad/off),
    ``cost`` + ``cost_title`` (this month's estimate), ``line`` + ``line_tone`` (""/red/amber)
    + ``line_title``, and ``note``. ``usage`` is an ``ai_chat_usage.UsageView`` or ``None``.

    Built from the reason, the count, the HTTP status, times and token totals only, never from a
    log line.
    """
    now = now or utcnow()
    cost, cost_title = _cost_text(usage)
    view = {
        "badge": "UNKNOWN", "badge_tone": "off", "cost": cost, "cost_title": cost_title,
        "line": "Status unknown", "line_tone": "", "line_title": None,
        "note": SAVE_FAILED_NOTE if getattr(usage, "save_failed", False) else None,
    }
    if status is None:
        return view
    state = status.state
    if state == "ok":
        view.update(badge="ON", badge_tone="on", line=_with_updated(None, usage, now))
    elif state in ("amber", "red") and status.last_seen is not None:
        approx = " (approximate: found after an admin restart)" if status.approximate else ""
        last = f"Last failure {_hhmm(status.last_seen)}{approx}: {_reason_text(status)}"
        if state == "amber":
            view.update(badge="ON", badge_tone="on", line_tone="amber", line_title=last,
                        line=_with_updated(f"{_failures(status.count)} earlier", usage, now))
        else:
            view.update(badge="ERROR", badge_tone="bad", line_tone="red", line_title=last,
                        line=_with_updated(_reason_text(status), usage, now))
    elif state == "key_unusable":
        view.update(badge="ERROR", badge_tone="bad", line=KEY_UNUSABLE_VALUE, line_tone="red",
                    line_title=KEY_UNUSABLE_HINT)
    elif state == "key_missing":
        view.update(badge="ERROR", badge_tone="bad", line_tone="red", line=_with_updated("Key file missing", usage, now))
    elif state == "off":
        view.update(badge="OFF", line=_with_updated(None, usage, now))
    elif state == "not_running":
        view.update(badge="OFF", line=_with_updated("World server not running", usage, now))
    elif state == "not_installed":
        view.update(badge="OFF", line="Not installed")
    else:
        view.update(line=status.detail or "Status unknown")
    return view
