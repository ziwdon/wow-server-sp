"""AI chat (mod-ollama-chat) token usage per month, for the dashboard card's cost estimate.

The local module patch ``scripts/patches/mod-ollama-chat/0002-log-anthropic-token-usage.patch``
logs one line per billed Anthropic response to ``Server.log``::

    [Ollama Chat] Usage (model claude-haiku-5-5): input 512, output 40, cache write 0, cache read 7.

``AiChatScanner`` (``ai_chat_status``) already reads that file incrementally; it hands each
complete usage line to ``UsageLedger.record`` with the byte offset where the line ends. The
ledger adds the tokens to the current UTC month (the time the line was seen: the lines carry
no timestamp) and remembers how far into which boot's ``Server.log`` it has counted, so an
admin restart, which rescans the file from the start, never counts a line twice.

The cost is an **estimate**: list prices (``PRICES``) times the logged tokens, computed when
the card renders, so correcting a price re-prices the month. Discounts, credits and taxes are
not known here; the Anthropic Console has the billed figure. A model missing from the table
is counted but not priced (``UsageView.unpriced_models``).

State lives in ``<ADMIN_DATA_DIR>/ai-chat-usage.json`` (a regular file: tmp + ``os.replace``,
mode 0600). Writes are advisory: a failed write keeps the counts in memory and is reported by
``UsageView.save_failed``; an unreadable or invalid file starts a fresh ledger. Only model ids
and integers are stored; no log text, prompt, reply or key ever reaches this module.
"""

from __future__ import annotations

import json
import logging
import os
import re
import tempfile
import threading
from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

log = logging.getLogger(__name__)

FILE_NAME = "ai-chat-usage.json"
VERSION = 1
KEEP_MONTHS = 13
TOKEN_FIELDS = ("input", "output", "cache_write", "cache_read")

_MODEL = r"[A-Za-z0-9._:@/-]{1,100}"
_N = r"([0-9]{1,20})"  # up to uint64 max
# Anchored: only a line that *starts* with the module's usage text (after an optional log
# prefix without "["), so usage-looking text inside a debug-logged prompt or reply never counts.
USAGE_LINE = re.compile(
    r"^[^\[]*\[Ollama Chat\] Usage \(model (" + _MODEL + r")\): input " + _N + r", output " + _N
    + r", cache write " + _N + r", cache read " + _N + r"\.$"
)
_MODEL_KEY = re.compile(_MODEL)
_MONTH_KEY = re.compile(r"[0-9]{4}-[0-9]{2}")


@dataclass(frozen=True)
class Usage:
    model: str
    input: int
    output: int
    cache_write: int
    cache_read: int


@dataclass(frozen=True)
class Price:
    """USD per million tokens."""

    input: float
    output: float
    cache_write: float
    cache_read: float


# Anthropic list prices as of 2026-12 (USD per million tokens). Cache writes are priced at
# 1.25x input and cache reads per Anthropic's table; the module sends no cache_control, so
# both normally stay 0. Haiku 5.5's higher tier for prompts over 100K tokens is ignored:
# the module's prompts are far smaller.
PRICES: dict[str, Price] = {
    "claude-haiku-5-5": Price(0.10, 0.50, 0.125, 0.01),
    "claude-haiku-4-5": Price(1.00, 5.00, 1.25, 0.10),
    "claude-sonnet-5-5": Price(2.00, 10.00, 2.50, 0.10),
    "claude-sonnet-5": Price(2.00, 10.00, 2.50, 0.20),
    "claude-opus-5-5": Price(4.00, 20.00, 5.00, 0.20),
}


@dataclass(frozen=True)
class UsageView:
    month: str
    cost_usd: float
    requests: int
    unpriced_models: tuple[str, ...]
    counting_since: datetime | None
    updated_at: datetime | None
    save_failed: bool


def parse_usage_line(line: str) -> Usage | None:
    """The ``Usage`` of one module usage line, or ``None`` for anything else."""
    m = USAGE_LINE.search(line)
    if not m:
        return None
    return Usage(m.group(1), int(m.group(2)), int(m.group(3)), int(m.group(4)), int(m.group(5)))


def _month(value: datetime) -> str:
    return value.astimezone(timezone.utc).strftime("%Y-%m")


def _iso(value: datetime | None) -> str | None:
    return value.astimezone(timezone.utc).isoformat() if value is not None else None


def _parse_iso(value: Any) -> datetime | None:
    if not isinstance(value, str):
        return None
    try:
        stamp = datetime.fromisoformat(value)
    except ValueError:
        return None
    return stamp if stamp.tzinfo is not None else None


def _count(value: Any) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or value < 0:
        raise ValueError("not a count")
    return value


def _valid_months(raw: Any) -> dict[str, dict[str, dict[str, int]]]:
    if not isinstance(raw, dict):
        raise ValueError("months")
    months: dict[str, dict[str, dict[str, int]]] = {}
    for month, models in raw.items():
        if not isinstance(month, str) or not _MONTH_KEY.fullmatch(month) or not isinstance(models, dict):
            raise ValueError("month")
        months[month] = {}
        for model, row in models.items():
            if not isinstance(model, str) or not _MODEL_KEY.fullmatch(model) or not isinstance(row, dict):
                raise ValueError("model")
            months[month][model] = {key: _count(row.get(key)) for key in ("requests", *TOKEN_FIELDS)}
    return months


class UsageLedger:
    """Per-month token counts with a persisted (boot, byte offset) cursor. Thread-safe."""

    def __init__(self, path: Path, now: Callable[[], datetime]) -> None:
        self.path = Path(path)
        self._now = now
        self._lock = threading.Lock()
        self._loaded = False
        self._months: dict[str, dict[str, dict[str, int]]] = {}
        self._cursor_boot = ""
        self._cursor_offset = 0
        self._counting_since: datetime | None = None
        self._updated_at: datetime | None = None
        self._dirty = False
        self._save_failed = False
        self._read_only = False

    # -- loading --

    def _ensure_loaded(self) -> None:
        if self._loaded:
            return
        self._loaded = True
        try:
            raw = json.loads(self.path.read_text(encoding="utf-8"))
        except FileNotFoundError:
            self._start_fresh()
            return
        except OSError as exc:
            # Unreadable (permissions, I/O error) is not invalid: count in memory only and never
            # overwrite the file, which may hold the month's totals.
            log.warning("ai chat usage: cannot read %s (%s); not saving until it is readable",
                        self.path, type(exc).__name__)
            self._start_fresh()
            self._read_only = True
            return
        except ValueError:
            log.warning("ai chat usage: %s is not valid JSON; starting a new count", self.path)
            self._start_fresh()
            return
        try:
            if not isinstance(raw, dict) or raw.get("version") != VERSION:
                raise ValueError("version")
            months = _valid_months(raw.get("months", {}))
            cursor = raw.get("cursor") or {}
            if not isinstance(cursor, dict) or not isinstance(cursor.get("boot", ""), str):
                raise ValueError("cursor")
            offset = _count(cursor.get("offset", 0))
        except ValueError:
            log.warning("ai chat usage: %s has an unexpected shape; starting a new count", self.path)
            self._start_fresh()
            return
        self._months = months
        self._cursor_boot = cursor.get("boot", "")
        self._cursor_offset = offset
        self._counting_since = _parse_iso(raw.get("counting_since")) or self._now()
        self._updated_at = _parse_iso(raw.get("updated_at"))

    def _start_fresh(self) -> None:
        self._months = {}
        self._cursor_boot = ""
        self._cursor_offset = 0
        self._counting_since = self._now()
        self._updated_at = None
        self._dirty = True  # written once, so counting_since survives an admin restart

    # -- updates (called by the scanner) --

    def record(self, usage: Usage, boot: str, end_offset: int) -> None:
        """Count ``usage`` unless this boot's log was already counted past ``end_offset``."""
        with self._lock:
            self._ensure_loaded()
            if boot != self._cursor_boot:
                self._cursor_boot, self._cursor_offset = boot, 0
                self._dirty = True
            if end_offset <= self._cursor_offset:
                return
            self._cursor_offset = end_offset
            month = _month(self._now())
            row = self._months.setdefault(month, {}).setdefault(
                usage.model, {key: 0 for key in ("requests", *TOKEN_FIELDS)}
            )
            row["requests"] += 1
            for key in TOKEN_FIELDS:
                row[key] += getattr(usage, key)
            for old in sorted(self._months)[:-KEEP_MONTHS]:
                del self._months[old]
            self._dirty = True

    def file_reset(self, boot: str) -> None:
        """This boot's ``Server.log`` was truncated or replaced: count it from the start."""
        with self._lock:
            self._ensure_loaded()
            if boot == self._cursor_boot and self._cursor_offset:
                self._cursor_offset = 0
                self._dirty = True

    def mark_scanned(self) -> None:
        with self._lock:
            self._ensure_loaded()
            self._updated_at = self._now()

    def save(self) -> None:
        """Write the file when anything was counted since the last write. Never raises."""
        with self._lock:
            self._ensure_loaded()
            if not self._dirty:
                return
            if self._read_only:
                if os.path.lexists(self.path):
                    self._save_failed = True
                    return
                self._read_only = False  # gone now: nothing left to overwrite
            data = {
                "version": VERSION,
                "counting_since": _iso(self._counting_since),
                "updated_at": _iso(self._updated_at),
                "cursor": {"boot": self._cursor_boot, "offset": self._cursor_offset},
                "months": self._months,
            }
            tmp_name = None
            try:
                self.path.parent.mkdir(parents=True, exist_ok=True)
                fd, tmp_name = tempfile.mkstemp(prefix=".ai-chat-usage.", dir=self.path.parent)
                with os.fdopen(fd, "w", encoding="utf-8") as handle:
                    os.fchmod(handle.fileno(), 0o600)
                    json.dump(data, handle, sort_keys=True)
                    handle.flush()
                    os.fsync(handle.fileno())
                os.replace(tmp_name, self.path)
                tmp_name = None
            except OSError as exc:
                if not self._save_failed:
                    log.warning("ai chat usage: could not write %s (%s)", self.path, type(exc).__name__)
                self._save_failed = True
                return
            finally:
                if tmp_name is not None:
                    try:
                        os.unlink(tmp_name)
                    except OSError:
                        pass
            self._dirty = False
            self._save_failed = False

    # -- reading (the card) --

    def view(self) -> UsageView:
        with self._lock:
            self._ensure_loaded()
            month = _month(self._now())
            cost = 0.0
            requests = 0
            unpriced: list[str] = []
            for model, row in sorted(self._months.get(month, {}).items()):
                requests += row["requests"]
                price = PRICES.get(model)
                if price is None:
                    if any(row[key] for key in TOKEN_FIELDS):
                        unpriced.append(model)
                    continue
                cost += sum(row[key] * getattr(price, key) for key in TOKEN_FIELDS) / 1_000_000
            return UsageView(
                month=month,
                cost_usd=cost,
                requests=requests,
                unpriced_models=tuple(unpriced),
                counting_since=self._counting_since,
                updated_at=self._updated_at,
                save_failed=self._save_failed,
            )
