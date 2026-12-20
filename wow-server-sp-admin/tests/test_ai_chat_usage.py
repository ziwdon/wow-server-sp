"""The AI chat usage ledger: token counts from the module's Usage lines, per month, priced."""

from __future__ import annotations

import json
import os
import stat
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

from app.services import ai_chat_usage as acu

T0 = datetime(2026, 12, 20, 10, 0, tzinfo=timezone.utc)
LINE = "[Ollama Chat] Usage (model claude-haiku-5-5): input 512, output 40, cache write 0, cache read 7."


class Clock:
    def __init__(self, start: datetime = T0) -> None:
        self.value = start

    def __call__(self) -> datetime:
        return self.value


def usage(model="claude-haiku-5-5", i=1000, o=100, cw=0, cr=0) -> acu.Usage:
    return acu.Usage(model=model, input=i, output=o, cache_write=cw, cache_read=cr)


def ledger(tmp_path: Path, clock: Clock | None = None) -> acu.UsageLedger:
    return acu.UsageLedger(tmp_path / "ai-chat-usage.json", clock or Clock())


# --- parsing ---


def test_parse_usage_line_takes_any_uint64():
    big = LINE.replace("input 512", "input 18446744073709551615")
    assert acu.parse_usage_line(big).input == 18446744073709551615


def test_parse_usage_line():
    assert acu.parse_usage_line(LINE) == acu.Usage("claude-haiku-5-5", 512, 40, 0, 7)
    # AC's own log prefix in front of the module text still parses.
    assert acu.parse_usage_line("2026-12-20_10:00:00 INFO " + LINE) == acu.Usage("claude-haiku-5-5", 512, 40, 0, 7)


@pytest.mark.parametrize(
    "line",
    [
        LINE + " extra",
        LINE[:-1],
        LINE.replace("input 512", "input 123456789012345678901"),
        LINE.replace("claude-haiku-5-5", "claude haiku"),
        LINE.replace("claude-haiku-5-5", "x'y"),
        LINE.replace("claude-haiku-5-5", ""),
        LINE.replace(", cache read 7", ""),
        LINE.replace("input 512", "input -5"),
        "[Ollama Chat] Generation failed (model 'claude-haiku-5-5', 812ms): HTTP 401: invalid x-api-key",
        "",
    ],
)
def test_parse_usage_line_rejects_near_misses(line):
    assert acu.parse_usage_line(line) is None


# --- pricing ---


def test_cost_uses_the_price_table(tmp_path):
    led = ledger(tmp_path)
    led.record(usage(i=1_000_000, o=1_000_000), "boot", 10)
    view = led.view()
    assert view.cost_usd == pytest.approx(0.60)
    assert view.requests == 1
    assert view.unpriced_models == ()


def test_cache_tokens_are_priced(tmp_path):
    led = ledger(tmp_path)
    led.record(usage(i=0, o=0, cw=1_000_000, cr=1_000_000), "boot", 10)
    assert led.view().cost_usd == pytest.approx(0.125 + 0.01)


def test_unknown_model_is_unpriced(tmp_path):
    led = ledger(tmp_path)
    led.record(usage(model="claude-future-9", i=1_000_000), "boot", 10)
    led.record(usage(i=1_000_000, o=0), "boot", 20)
    view = led.view()
    assert view.unpriced_models == ("claude-future-9",)
    assert view.cost_usd == pytest.approx(0.10)
    assert view.requests == 2


# --- recording ---


def test_record_and_view_month(tmp_path):
    clock = Clock()
    led = ledger(tmp_path, clock)
    led.record(usage(), "boot", 100)
    led.record(usage(), "boot", 200)
    view = led.view()
    assert (view.month, view.requests) == ("2026-12", 2)
    assert view.counting_since == T0


def test_restart_does_not_recount(tmp_path):
    led = ledger(tmp_path)
    led.record(usage(), "boot", 100)
    led.record(usage(), "boot", 200)
    led.save()
    again = ledger(tmp_path)
    again.record(usage(), "boot", 100)
    again.record(usage(), "boot", 200)
    assert again.view().requests == 2
    again.record(usage(), "boot", 300)
    assert again.view().requests == 3


def test_new_boot_resets_cursor(tmp_path):
    led = ledger(tmp_path)
    led.record(usage(), "boot-1", 500)
    led.record(usage(), "boot-2", 100)
    assert led.view().requests == 2


def test_file_reset_same_boot(tmp_path):
    led = ledger(tmp_path)
    led.record(usage(), "boot", 500)
    led.file_reset("boot")
    led.record(usage(), "boot", 100)
    assert led.view().requests == 2
    # A reset for another boot leaves this boot's cursor alone.
    led.file_reset("other")
    led.record(usage(), "boot", 100)
    assert led.view().requests == 2


def test_month_rollover(tmp_path):
    clock = Clock(datetime(2026, 12, 31, 23, 59, tzinfo=timezone.utc))
    led = ledger(tmp_path, clock)
    led.record(usage(i=1_000_000, o=0), "boot", 100)
    clock.value = datetime(2027, 1, 1, 0, 1, tzinfo=timezone.utc)
    assert (led.view().month, led.view().requests, led.view().cost_usd) == ("2027-01", 0, 0.0)
    led.record(usage(), "boot", 200)
    led.save()
    data = json.loads((tmp_path / "ai-chat-usage.json").read_text())
    assert data["months"]["2026-12"]["claude-haiku-5-5"]["requests"] == 1
    assert data["months"]["2027-01"]["claude-haiku-5-5"]["requests"] == 1


def test_keeps_13_months(tmp_path):
    clock = Clock(datetime(2026, 1, 15, tzinfo=timezone.utc))
    led = ledger(tmp_path, clock)
    for n in range(15):
        clock.value = datetime(2026 + (n // 12), n % 12 + 1, 15, tzinfo=timezone.utc)
        led.record(usage(), "boot", 100 * (n + 1))
    led.save()
    months = sorted(json.loads((tmp_path / "ai-chat-usage.json").read_text())["months"])
    assert len(months) == 13
    assert months[0] == "2026-03" and months[-1] == "2027-03"


def test_mark_scanned_sets_updated_at(tmp_path):
    clock = Clock()
    led = ledger(tmp_path, clock)
    assert led.view().updated_at is None
    clock.value = T0 + timedelta(minutes=5)
    led.mark_scanned()
    assert led.view().updated_at == T0 + timedelta(minutes=5)


# --- persistence ---


def test_corrupt_file_starts_fresh(tmp_path):
    path = tmp_path / "ai-chat-usage.json"
    for content in ("not json", "[]", json.dumps({"version": 1, "months": {"2026-12": {"m": {"requests": -1}}}})):
        path.write_text(content)
        led = acu.UsageLedger(path, Clock())
        led.record(usage(), "boot", 10)
        assert led.view().requests == 1


def test_save_failure_is_reported(tmp_path):
    path = tmp_path / "ai-chat-usage.json"
    path.mkdir()  # a directory where the file should be: every write fails
    led = acu.UsageLedger(path, Clock())
    led.record(usage(), "boot", 10)
    led.save()
    assert led.view().save_failed is True
    assert led.view().requests == 1  # the count survives in memory
    path.rmdir()
    led.save()
    assert led.view().save_failed is False
    assert json.loads(path.read_text())["months"]["2026-12"]["claude-haiku-5-5"]["requests"] == 1


def test_file_is_0600_and_written_atomically(tmp_path):
    led = ledger(tmp_path)
    led.record(usage(), "boot", 10)
    led.save()
    path = tmp_path / "ai-chat-usage.json"
    assert stat.S_IMODE(os.stat(path).st_mode) == 0o600
    assert [p.name for p in tmp_path.iterdir()] == ["ai-chat-usage.json"]
    data = json.loads(path.read_text())
    assert data["version"] == 1
    assert data["cursor"] == {"boot": "boot", "offset": 10}
    assert data["counting_since"].startswith("2026-12-20T10:00:00")


def test_save_without_changes_writes_nothing(tmp_path):
    led = ledger(tmp_path)
    led.view()
    led.save()  # a fresh ledger is written once, so counting_since survives restarts
    path = tmp_path / "ai-chat-usage.json"
    first = path.stat().st_mtime_ns
    os.utime(path, ns=(1, 1))
    led.save()
    assert path.stat().st_mtime_ns == 1
    assert first != 1


def test_an_unreadable_file_is_never_overwritten(tmp_path, monkeypatch):
    path = tmp_path / "ai-chat-usage.json"
    original = '{"version": 1, "months": {"2026-12": {"claude-haiku-5-5": {"requests": 40, "input": 1, "output": 1, "cache_write": 0, "cache_read": 0}}}}'
    path.write_text(original)
    real_read_text = Path.read_text

    def denied(self, *args, **kwargs):
        if self == path:
            raise PermissionError(13, "Permission denied")
        return real_read_text(self, *args, **kwargs)

    monkeypatch.setattr(Path, "read_text", denied)
    led = acu.UsageLedger(path, Clock())
    led.record(usage(), "boot", 10)
    led.save()
    assert path.read_bytes().decode() == original
    view = led.view()
    assert (view.requests, view.save_failed) == (1, True)


def test_usage_text_inside_another_module_line_does_not_count():
    assert acu.parse_usage_line("[Ollama Chat] Prompt: say " + LINE) is None
    assert acu.parse_usage_line("[Ollama Chat] Reply: " + LINE) is None
