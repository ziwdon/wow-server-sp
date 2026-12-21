"""AI chat failure card: classifier, scanner, inputs and the dashboard route (spec 6.5)."""

from __future__ import annotations

import builtins
import io
import json
import logging
import os
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from app.services import ai_chat_status as acs

SAMPLES_FILE = Path(__file__).resolve().parent / "data" / "ai_chat_samples.tsv"
SECRET = "sk-ant-test-SECRET"
PROVIDER_MESSAGE = "invalid x-api-key"

GEN_401 = "[Ollama Chat] Generation failed (model 'claude-haiku-5-5', 812ms): HTTP 401: invalid x-api-key"
CRED_401 = (
    "[Ollama Chat] The provider rejected the credentials (HTTP 401). Check that OllamaChat.ApiKey is a "
    "valid key for this provider and that OllamaChat.ApiKeyHeader (if set) is the header it expects."
)
GEN_429 = "[Ollama Chat] Generation failed (model 'claude-haiku-5-5', 140ms): HTTP 429: rate limited"
GEN_529 = "[Ollama Chat] Generation failed (model 'claude-haiku-5-5', 3302ms): HTTP 529: Overloaded"
GEN_CONN = "[Ollama Chat] Generation failed (model 'claude-haiku-5-5', 10004ms): Could not establish connection"
POST_CONN = "[Ollama Chat] HTTP POST to api.anthropic.com:443/v1/messages failed: Could not establish connection"
CLIENT_EXC = "[Ollama Chat] HTTP client exception: std::bad_alloc"
GEN_BAD_ALLOC = "[Ollama Chat] Generation failed (model 'claude-haiku-5-5', 3ms): std::bad_alloc"
NOSSL_TEXT = "HTTPS requested but the module was built without OpenSSL support."
POST_NOSSL = f"[Ollama Chat] HTTP POST to api.anthropic.com:443/v1/messages failed: {NOSSL_TEXT}"
GEN_NOSSL = f"[Ollama Chat] Generation failed (model 'claude-haiku-5-5', 0ms): {NOSSL_TEXT}"
REASONING = (
    "[Ollama Chat] Model 'claude-haiku-5-5' returned 2043 characters of reasoning and no answer. "
    "NumPredict=0 plus ReasoningTokenReserve=512 was not enough to finish reasoning and reply; raise one "
    "of them, or set NumPredict = 0."
)
FILLER = "WORLD: World Initialized"

T0 = datetime(2026, 12, 20, 10, 0, tzinfo=timezone.utc)


def load_samples() -> list[tuple[str | None, int | None, str]]:
    rows = []
    for raw in SAMPLES_FILE.read_text().splitlines():
        if not raw or raw.startswith("#"):
            continue
        reason, status, line = raw.split("\t", 2)
        rows.append((None if reason == "-" else reason, None if status == "-" else int(status), line))
    return rows


class Clock:
    def __init__(self, start: datetime = T0) -> None:
        self.value = start

    def __call__(self) -> datetime:
        return self.value

    def advance(self, **delta) -> None:
        self.value += timedelta(**delta)


def write(path: Path, *lines: str, newline: bool = True) -> None:
    path.write_text("\n".join(lines) + ("\n" if newline else ""))


def append(path: Path, text: str) -> None:
    with path.open("a") as handle:
        handle.write(text)


def on(scanner: acs.AiChatScanner, **kw) -> acs.AiChatStatus:
    args = {"enabled": True, "installed": True, "running": True, "key_present": True}
    args.update(kw)
    return scanner.snapshot(**args)


# --- classifier ---


@pytest.mark.parametrize("reason,status,line", load_samples())
def test_every_sample_line_classifies_to_its_reason(reason, status, line):
    result = acs.classify(line)
    if reason is None:
        assert result is None
    else:
        assert result == (reason, status)


@pytest.mark.parametrize(
    "status,reason",
    [
        (401, "key rejected"),
        (403, "key rejected"),
        (429, "spend limit or rate limit"),
        (500, "Anthropic unavailable"),
        (529, "Anthropic unavailable"),
        (599, "Anthropic unavailable"),
        (402, "spend limit or rate limit"),
        (400, "request rejected"),
        (413, "request rejected"),
        (499, "request rejected"),
        (302, "other"),
    ],
)
def test_http_status_maps_to_reason(status, reason):
    line = f"[Ollama Chat] Generation failed (model 'm', 1ms): HTTP {status}: body"
    assert acs.classify(line) == (reason, status)


def test_transport_error_is_a_network_error():
    assert acs.classify(GEN_CONN) == ("network error", None)
    assert acs.classify(POST_CONN) == ("network error", None)


def test_non_matching_lines_are_none():
    assert acs.classify(FILLER) is None
    assert acs.classify("") is None
    assert acs.classify("[Ollama Chat] Generation ok in 512ms (think=no), 40 chars.") is None


def test_a_provider_message_cannot_forge_the_status():
    line = "[Ollama Chat] Generation failed (model 'm', 5ms): HTTP 400: x (model 'y', 1ms): HTTP 401: z"
    assert acs.classify(line) == ("request rejected", 400)


def test_patterns_are_in_the_grep_and_python_common_subset():
    keys = [key for key, _ in acs.AI_CHAT_FAILURE_PATTERNS]
    assert len(keys) == len(set(keys))
    assert set(keys) == acs.EVENT_KINDS | acs.BEFORE_KINDS | acs.AFTER_KINDS
    # Event patterns first: a line matching any event pattern is an event (grep -c parity).
    assert set(keys[: len(acs.EVENT_KINDS)]) == acs.EVENT_KINDS
    for _, pattern in acs.AI_CHAT_FAILURE_PATTERNS:
        assert "'" not in pattern
        assert "\\d" not in pattern and "\\s" not in pattern and "(?" not in pattern


# --- scanner ---


def test_counts_accumulate_across_ticks(tmp_path):
    log_file = tmp_path / "Server.log"
    write(log_file, FILLER, GEN_429)
    scanner = acs.AiChatScanner(log_file, now=Clock())
    scanner.tick("boot-1")
    assert on(scanner).count == 1
    append(log_file, GEN_529 + "\n" + FILLER + "\n")
    scanner.tick("boot-1")
    status = on(scanner)
    assert status.count == 2
    assert (status.last_reason, status.last_status) == ("Anthropic unavailable", 529)


def test_credentials_line_refines_but_does_not_double_count(tmp_path):
    log_file = tmp_path / "Server.log"
    write(log_file, GEN_401, CRED_401)
    scanner = acs.AiChatScanner(log_file, now=Clock())
    scanner.tick("b")
    status = on(scanner)
    assert status.count == 1
    assert (status.last_reason, status.last_status) == ("key rejected", 401)


@pytest.mark.parametrize(
    "lines,reason",
    [
        ((POST_CONN, GEN_CONN), "network error"),
        ((CLIENT_EXC, GEN_BAD_ALLOC), "network error"),  # refined from "other"
        ((POST_NOSSL, GEN_NOSSL), "no HTTPS support in this build"),
    ],
)
def test_accompanying_lines_before_an_event_refine_it_once(tmp_path, lines, reason):
    log_file = tmp_path / "Server.log"
    write(log_file, *lines)
    scanner = acs.AiChatScanner(log_file, now=Clock())
    scanner.tick("b")
    status = on(scanner)
    assert status.count == 1
    assert status.last_reason == reason


def test_accompanying_lines_alone_are_not_failures(tmp_path):
    log_file = tmp_path / "Server.log"
    write(log_file, POST_CONN, CLIENT_EXC, CRED_401)
    scanner = acs.AiChatScanner(log_file, now=Clock())
    scanner.tick("b")
    assert on(scanner).state == "ok"


def test_a_credentials_line_only_refines_the_event_just_before_it(tmp_path):
    log_file = tmp_path / "Server.log"
    write(log_file, GEN_429, POST_CONN, CRED_401)
    scanner = acs.AiChatScanner(log_file, now=Clock())
    scanner.tick("b")
    status = on(scanner)
    assert (status.count, status.last_reason, status.last_status) == (1, "spend limit or rate limit", 429)


def test_standalone_events_count_one_each(tmp_path):
    log_file = tmp_path / "Server.log"
    write(
        log_file,
        REASONING,
        "[Ollama Chat] Worker exception: x",
        "[Ollama Chat] Unknown worker exception.",
        "[Ollama Chat] Delivery exception: y",
    )
    scanner = acs.AiChatScanner(log_file, now=Clock())
    scanner.tick("b")
    status = on(scanner)
    assert status.count == 4
    assert status.last_reason == "network error"


def test_partial_last_line_waits_until_complete(tmp_path):
    log_file = tmp_path / "Server.log"
    head = "[Ollama Chat] Generation failed (model 'claude-haiku-5-5', 812ms): HTTP 4"
    write(log_file, FILLER, head, newline=False)
    scanner = acs.AiChatScanner(log_file, now=Clock())
    scanner.tick("b")
    assert on(scanner).count == 0
    append(log_file, "29: slow down\n")
    scanner.tick("b")
    status = on(scanner)
    assert (status.count, status.last_reason, status.last_status) == (1, "spend limit or rate limit", 429)


def test_shrink_resets_counters(tmp_path):
    log_file = tmp_path / "Server.log"
    write(log_file, GEN_401, GEN_401, GEN_401)
    clock = Clock()
    scanner = acs.AiChatScanner(log_file, now=clock)
    scanner.tick("b")
    assert on(scanner).count == 3
    clock.advance(minutes=5)
    write(log_file, GEN_429)  # truncated and rewritten, smaller
    scanner.tick("b")
    status = on(scanner)
    assert (status.count, status.last_reason) == (1, "spend limit or rate limit")
    assert status.times_since == clock.value
    assert status.approximate is False


def test_started_at_change_resets_even_when_the_file_grew(tmp_path):
    log_file = tmp_path / "Server.log"
    write(log_file, GEN_401)
    scanner = acs.AiChatScanner(log_file, now=Clock())
    scanner.tick("boot-1")
    assert on(scanner).count == 1
    # New boot: truncated, then more written than the old offset before the next tick.
    write(log_file, *([FILLER] * 50), GEN_529)
    scanner.tick("boot-2")
    status = on(scanner)
    assert (status.count, status.last_reason) == (1, "Anthropic unavailable")


def test_started_at_none_never_resets(tmp_path):
    log_file = tmp_path / "Server.log"
    write(log_file, GEN_401)
    scanner = acs.AiChatScanner(log_file, now=Clock())
    scanner.tick("boot-1")
    scanner.tick(None)
    scanner.tick("boot-1")
    assert on(scanner).count == 1


def test_reads_at_most_4_mib_per_tick(tmp_path):
    log_file = tmp_path / "Server.log"
    filler = (FILLER + "\n") * ((acs.MAX_READ_BYTES // (len(FILLER) + 1)) + 10)
    log_file.write_text(filler + GEN_401 + "\n")
    clock = Clock()
    scanner = acs.AiChatScanner(log_file, now=clock)
    scanner.tick("b")
    assert scanner._offset == acs.MAX_READ_BYTES
    assert on(scanner).count == 0
    clock.advance(minutes=1)
    scanner.tick("b")
    status = on(scanner)
    assert status.count == 1
    assert status.approximate is True  # still catching up after the admin start


def test_failures_seen_by_the_first_scan_are_approximate_later_ones_are_not(tmp_path):
    log_file = tmp_path / "Server.log"
    write(log_file, GEN_429)
    clock = Clock()
    scanner = acs.AiChatScanner(log_file, now=clock)
    scanner.tick("b")
    first = on(scanner)
    assert first.approximate is True
    assert first.times_since == T0
    clock.advance(minutes=3)
    append(log_file, GEN_529 + "\n")
    scanner.tick("b")
    later = on(scanner)
    assert later.approximate is False
    assert later.last_seen == T0 + timedelta(minutes=3)


def test_missing_file_is_unknown_without_raising(tmp_path):
    scanner = acs.AiChatScanner(tmp_path / "nope" / "Server.log", now=Clock())
    scanner.tick("b")
    status = on(scanner)
    assert status.state == "unknown"
    assert status.detail == "Server.log not found"


def test_unreadable_file_is_unknown_without_raising(tmp_path):
    log_dir = tmp_path / "Server.log"
    log_dir.mkdir()  # open() raises IsADirectoryError, also as root
    scanner = acs.AiChatScanner(log_dir, now=Clock())
    scanner.tick("b")
    status = on(scanner)
    assert status.state == "unknown"
    assert status.detail == "Server.log could not be read"


def test_file_that_disappears_and_returns_recovers(tmp_path):
    log_file = tmp_path / "Server.log"
    write(log_file, GEN_401)
    scanner = acs.AiChatScanner(log_file, now=Clock())
    scanner.tick("b")
    log_file.unlink()
    scanner.tick("b")
    assert on(scanner).state == "unknown"
    write(log_file, GEN_429)
    scanner.tick("b")
    status = on(scanner)
    assert status.state == "red"
    assert status.last_reason == "spend limit or rate limit"


def test_a_scan_bug_is_logged_not_raised(tmp_path, monkeypatch, caplog):
    log_file = tmp_path / "Server.log"
    write(log_file, GEN_401)
    scanner = acs.AiChatScanner(log_file, now=Clock())
    monkeypatch.setattr(scanner, "_consume", lambda *a: (_ for _ in ()).throw(RuntimeError("boom")))
    scanner.tick("b")
    assert on(scanner).state == "unknown"


# --- snapshot rules ---


def _scanner_with(tmp_path, *lines, clock=None):
    log_file = tmp_path / "Server.log"
    write(log_file, FILLER, *lines)
    scanner = acs.AiChatScanner(log_file, now=clock or Clock())
    scanner.tick("b")
    return scanner


def test_snapshot_precedence(tmp_path):
    scanner = _scanner_with(tmp_path, GEN_429)
    assert on(scanner, installed=False, running=False, enabled=False).state == "not_installed"
    assert on(scanner, running=None).state == "unknown"
    assert on(scanner, running=False, enabled=False).state == "not_running"
    assert on(scanner, enabled=False, key_present=False).state == "off"
    assert on(scanner, key_present=False).state == "key_missing"
    assert on(scanner, enabled=None).state == "red"  # unknown Enable is treated as on
    grey = on(scanner, enabled=False)
    assert (grey.count, grey.last_reason, grey.last_status) == (0, None, None)


def test_no_failures_is_ok(tmp_path):
    assert on(_scanner_with(tmp_path)).state == "ok"


def test_red_under_15_minutes_then_amber(tmp_path):
    clock = Clock()
    scanner = _scanner_with(tmp_path, GEN_429, clock=clock)
    clock.advance(minutes=14, seconds=59)
    assert on(scanner).state == "red"
    clock.advance(seconds=1)  # exactly 15 minutes
    assert on(scanner).state == "amber"


@pytest.mark.parametrize("line", [GEN_401, GEN_NOSSL])
def test_key_rejected_and_no_https_stay_red(tmp_path, line):
    clock = Clock()
    scanner = _scanner_with(tmp_path, line, clock=clock)
    clock.advance(days=2)
    assert on(scanner).state == "red"


# --- inputs ---


class _NotFound(Exception):
    pass


_NotFound.__name__ = "NotFound"


class FakeContainer:
    def __init__(self, attrs):
        self.attrs = attrs


class FakeContainers:
    def __init__(self, result):
        self._result = result

    def get(self, name):
        assert name == "ac-worldserver"
        if isinstance(self._result, BaseException):
            raise self._result
        return self._result


class FakeDocker:
    def __init__(self, result):
        self.containers = FakeContainers(result)


# Long before any test writes its Server.log: the scanner accepts a log only when its
# mtime is after StartedAt (a fresh boot has not truncated the old session's file yet).
STARTED = "2020-01-01T09:00:00.000000000Z"


def _attrs(env, status="running", started=STARTED):
    return {
        "State": {"Status": status, "StartedAt": started},
        "Config": {"Env": env},
    }


def _ac_root(tmp_path, *, installed=True, key=True, conf=None) -> Path:
    root = tmp_path / "ac"
    (root / "logs").mkdir(parents=True)
    (root / "configs" / "modules").mkdir(parents=True)
    if installed:
        (root / "modules" / "mod-ollama-chat").mkdir(parents=True)
    if key:
        (root / "secrets").mkdir()
        (root / "secrets" / "ollama-chat.env").write_text(f"AC_OLLAMA_CHAT_API_KEY={SECRET}\n")
        os.chmod(root / "secrets" / "ollama-chat.env", 0o600)
    if conf is not None:
        (root / "configs" / "modules" / "mod_ollama_chat.conf").write_text(conf)
    return root


ENV_WITH_SECRET = [
    "PATH=/usr/bin",
    f"AC_OLLAMA_CHAT_API_KEY={SECRET}",
    "AC_OLLAMA_CHAT_ENABLE=1",
    "AC_OLLAMA_CHAT_ENABLE_EXTRA=0",
]


def test_collect_inputs_reads_only_the_enable_variable(tmp_path, caplog):
    caplog.set_level(logging.DEBUG)
    root = _ac_root(tmp_path)
    inputs = acs.collect_inputs(FakeDocker(FakeContainer(_attrs(ENV_WITH_SECRET))), root)
    assert inputs == {
        "installed": True,
        "running": True,
        "started_at": STARTED,
        "enabled": True,
        "key_present": True,
        "key_state": "ok",
    }
    assert SECRET not in repr(inputs)
    assert SECRET not in caplog.text


@pytest.mark.parametrize("value,expected", [("0", False), ("1", True), ("yes", None)])
def test_collect_inputs_enable_values(tmp_path, value, expected):
    root = _ac_root(tmp_path, conf="OllamaChat.Enable = 1\n")
    env = [f"AC_OLLAMA_CHAT_API_KEY={SECRET}", f"AC_OLLAMA_CHAT_ENABLE={value}"]
    assert acs.collect_inputs(FakeDocker(FakeContainer(_attrs(env))), root)["enabled"] is expected


@pytest.mark.parametrize(
    "conf,expected",
    [("OllamaChat.Enable = 0\n", False), ('x = 1\nOllamaChat.Enable = "1"\n', True), ("# nothing\n", None), (None, None)],
)
def test_collect_inputs_falls_back_to_the_conf_file(tmp_path, conf, expected):
    root = _ac_root(tmp_path, conf=conf)
    env = [f"AC_OLLAMA_CHAT_API_KEY={SECRET}"]
    assert acs.collect_inputs(FakeDocker(FakeContainer(_attrs(env))), root)["enabled"] is expected


def test_collect_inputs_container_states(tmp_path, caplog):
    root = _ac_root(tmp_path, installed=False, key=False)
    stopped = acs.collect_inputs(FakeDocker(FakeContainer(_attrs([], status="exited"))), root)
    assert (stopped["installed"], stopped["running"], stopped["started_at"], stopped["key_present"]) == (
        False, False, None, False,
    )
    assert acs.collect_inputs(FakeDocker(_NotFound("gone")), root)["running"] is False
    caplog.set_level(logging.DEBUG)
    broken = acs.collect_inputs(FakeDocker(RuntimeError(f"boom {SECRET}")), root)
    assert broken["running"] is None
    assert SECRET not in caplog.text
    assert acs.collect_inputs(None, root)["running"] is None


def test_collect_inputs_only_scans_the_key_file_in_binary_and_keeps_nothing(tmp_path, monkeypatch, caplog):
    caplog.set_level(logging.DEBUG)
    root = _ac_root(tmp_path, conf="OllamaChat.Enable = 1\n")
    opened: list[tuple[str, str]] = []
    real_open = builtins.open

    def spy(file, *args, **kwargs):
        opened.append((str(file), args[0] if args else kwargs.get("mode", "r")))
        return real_open(file, *args, **kwargs)

    monkeypatch.setattr(builtins, "open", spy)
    monkeypatch.setattr(io, "open", spy)
    inputs = acs.collect_inputs(FakeDocker(FakeContainer(_attrs([f"AC_OLLAMA_CHAT_API_KEY={SECRET}"]))), root)
    assert (inputs["key_present"], inputs["key_state"]) == (True, "ok")
    assert [mode for path, mode in opened if path.endswith("ollama-chat.env")] == ["rb"]
    assert SECRET not in repr(inputs) + caplog.text


@pytest.mark.parametrize("content, state", [
    (f"AC_OLLAMA_CHAT_API_KEY={SECRET}\n", "ok"),
    (f"# my key\n\nAC_OLLAMA_CHAT_API_KEY={SECRET}\n  \n", "ok"),
    (f"AC_OLLAMA_CHAT_API_KEY={SECRET}", "ok"),
    (f'AC_OLLAMA_CHAT_API_KEY="{SECRET}\n', "unusable"),
    (f"AC_OLLAMA_CHAT_API_KEY='{SECRET}'\n", "unusable"),
    (f"AC_OLLAMA_CHAT_API_KEY={SECRET} x\n", "unusable"),
    (f"AC_OLLAMA_CHAT_API_KEY={SECRET}\r\n", "unusable"),
    (f"AC_OLLAMA_CHAT_API_KEY={SECRET}\nAC_OLLAMA_CHAT_API_KEY={SECRET}\n", "unusable"),
    (f"AC_OLLAMA_CHAT_API_KEY={SECRET}\nOTHER=1\n", "unusable"),
    ("", "unusable"),
    ("# nothing yet\n", "unusable"),
    (None, "missing"),
])
def test_key_file_state_is_a_line_shape_scan(tmp_path, content, state):
    path = tmp_path / "ollama-chat.env"
    if content is not None:
        path.write_text(content)
    assert acs.key_file_state(path) == state


def test_key_file_state_unreadable_or_oversized_is_unusable(tmp_path):
    path = tmp_path / "ollama-chat.env"
    path.write_text("AC_OLLAMA_CHAT_API_KEY=" + "a" * (acs.KEY_FILE_MAX_BYTES + 10) + "\n")
    assert acs.key_file_state(path) == "unusable"
    (tmp_path / "dir.env").mkdir()
    assert acs.key_file_state(tmp_path / "dir.env") == "unusable"
    if os.geteuid() != 0:
        path.write_text(f"AC_OLLAMA_CHAT_API_KEY={SECRET}\n")
        path.chmod(0)
        assert acs.key_file_state(path) == "unusable"


def test_an_unusable_key_file_wins_over_every_state_but_not_installed(tmp_path):
    scanner = acs.AiChatScanner(tmp_path / "Server.log", now=Clock())
    for kw in ({}, {"running": False}, {"running": None}, {"enabled": False}, {"key_present": True}):
        assert on(scanner, key_unusable=True, **kw).state == "key_unusable", kw
    assert on(scanner, key_unusable=True, installed=False).state == "not_installed"
    view = acs.card_view(on(scanner, key_unusable=True))
    assert (view["badge"], view["line_tone"]) == ("ERROR", "red")
    assert view["line"] == "Key file unusable — fix it (one line, no quotes, no spaces)"
    assert "AC_OLLAMA_CHAT_API_KEY=<key>" in view["line_title"]


# --- the previous boot's Server.log is not counted after a restart ---


def test_started_epoch_parses_dockers_timestamps():
    assert acs.started_epoch("2026-12-20T09:00:00.500000000Z") == pytest.approx(
        datetime(2026, 12, 20, 9, tzinfo=timezone.utc).timestamp() + 0.5)
    assert acs.started_epoch("2026-12-20T09:00:00Z") == datetime(2026, 12, 20, 9, tzinfo=timezone.utc).timestamp()
    for value in ("0001-01-01T00:00:00Z", "boot", "", None):
        assert acs.started_epoch(value) is None


def test_after_a_restart_the_old_sessions_log_is_not_counted_until_this_boot_writes_it(tmp_path):
    log_file = tmp_path / "Server.log"
    write(log_file, GEN_401, GEN_401)
    first = datetime(2026, 12, 20, 8, tzinfo=timezone.utc)
    os.utime(log_file, (first.timestamp() + 60, first.timestamp() + 60))
    scanner = acs.AiChatScanner(log_file, now=Clock())
    scanner.tick(first.isoformat().replace("+00:00", "Z"))
    assert on(scanner).count == 2
    # The world server restarted; Server.log still holds the old session (mtime before the start).
    second = first + timedelta(hours=1)
    os.utime(log_file, (second.timestamp() - 1, second.timestamp() - 1))
    started = second.isoformat().replace("+00:00", "Z")
    scanner.tick(started)
    status = on(scanner)
    assert (status.state, status.count) == ("unknown", 0)
    assert status.detail == "Server.log not yet written by this world-server boot"
    # Same second is not "after" either.
    os.utime(log_file, (second.timestamp(), second.timestamp()))
    scanner.tick(started)
    assert on(scanner).state == "unknown"
    # The new boot truncates and writes it: only its own lines count.
    write(log_file, FILLER, GEN_529)
    os.utime(log_file, (second.timestamp() + 5, second.timestamp() + 5))
    scanner.tick(started)
    status = on(scanner)
    assert (status.count, status.last_reason) == (1, "Anthropic unavailable")


# --- card copy ---


def _status(state, **kw):
    base = dict(
        state=state, count=0, last_reason=None, last_status=None, last_seen=None,
        times_since=T0, detail=None, approximate=False,
    )
    base.update(kw)
    return acs.AiChatStatus(**base)


def _usage(cost=3.4249, requests=12, unpriced=(), updated=T0 + timedelta(hours=3, minutes=7), save_failed=False):
    from app.services.ai_chat_usage import UsageView

    return UsageView(
        month="2026-12", cost_usd=cost, requests=requests, unpriced_models=tuple(unpriced),
        counting_since=T0, updated_at=updated, save_failed=save_failed,
    )


def _card(state, usage=None, **kw):
    return acs.card_view(_status(state, **kw), _usage() if usage is None else usage, now=T0 + timedelta(hours=4))


def test_card_badges_and_lines_for_each_state():
    seen = T0 + timedelta(hours=2, minutes=55)
    cases = {
        "ok": (_card("ok"), "ON", "on", "Updated 13:07 UTC", ""),
        "amber": (_card("amber", count=3, last_reason="spend limit or rate limit", last_status=429, last_seen=seen),
                  "ON", "on", "3 failures earlier · updated 13:07 UTC", "amber"),
        "red": (_card("red", count=1, last_reason="network error", last_seen=seen),
                "ERROR", "bad", "network error · updated 13:07 UTC", "red"),
        "key_unusable": (_card("key_unusable"), "ERROR", "bad",
                         "Key file unusable — fix it (one line, no quotes, no spaces)", "red"),
        "key_missing": (_card("key_missing"), "ERROR", "bad", "Key file missing · updated 13:07 UTC", "red"),
        "off": (_card("off"), "OFF", "off", "Updated 13:07 UTC", ""),
        "not_running": (_card("not_running"), "OFF", "off", "World server not running · updated 13:07 UTC", ""),
        "not_installed": (_card("not_installed"), "OFF", "off", "Not installed", ""),
        "unknown": (_card("unknown", detail="Server.log not found"), "UNKNOWN", "off", "Server.log not found", ""),
    }
    for state, (card, badge, tone, line, line_tone) in cases.items():
        assert (card["badge"], card["badge_tone"], card["line"], card["line_tone"]) == (badge, tone, line, line_tone), state
    assert cases["amber"][0]["line_title"] == "Last failure 12:55 UTC: spend limit or rate limit, HTTP 429"
    assert cases["red"][0]["line_title"] == "Last failure 12:55 UTC: network error"
    assert cases["key_unusable"][0]["line_title"] == acs.KEY_UNUSABLE_HINT
    assert cases["ok"][0]["line_title"] is None
    none = acs.card_view(None, None, now=T0)
    assert (none["badge"], none["line"], none["cost"]) == ("UNKNOWN", "Status unknown", "—")


def test_card_cost_is_an_estimate():
    card = _card("ok")
    assert card["cost"] == "≈ $3.42"
    title = card["cost_title"]
    for text in ("Estimate", "since 2026-12-20", "list prices", "console.anthropic.com", "12 requests this month"):
        assert text in title
    assert _card("ok", _usage(cost=0.004))["cost"] == "< $0.01"
    assert "1 request this month" in _card("ok", _usage(requests=1))["cost_title"]
    unpriced = _card("ok", _usage(unpriced=("claude-future-9",)))
    assert unpriced["cost"] == "≈ $3.42+"
    assert "Not priced: claude-future-9." in unpriced["cost_title"]


def test_card_without_a_scan_or_a_saved_file():
    assert _card("ok", _usage(updated=None))["line"] == "Not updated yet"
    assert _card("not_running", _usage(updated=None))["line"] == "World server not running · not updated yet"
    assert _card("ok")["note"] is None
    assert _card("ok", _usage(save_failed=True))["note"] == (
        "Could not save the usage file — check that the admin data folder is writable."
    )


# --- route ---


@pytest.fixture
def card_client():
    from app.main import app

    return TestClient(app)


def _install_monitor(root: Path, docker_result, clock: Clock) -> acs.AiChatMonitor:
    monitor = acs.AiChatMonitor(root, data_dir=root.parent / "data", docker_factory=lambda: FakeDocker(docker_result), now=clock)
    acs._monitor = monitor
    return monitor


def _planted_log(root: Path) -> None:
    write(root / "logs" / "Server.log", FILLER, GEN_401, CRED_401, f"[Ollama Chat] Delivery exception: {SECRET}")


@pytest.mark.parametrize(
    "case,expected",
    [
        ("not_installed", ("OFF", "Not installed")),
        ("not_running", ("OFF", "World server not running · not updated yet")),
        ("off", ("OFF", "Updated 10:00 UTC")),
        ("key_missing", ("ERROR", "Key file missing · updated 10:00 UTC")),
        ("key_unusable", ("ERROR", "Key file unusable — fix it (one line, no quotes, no spaces)")),
        ("ok", ("ON", "Updated 10:00 UTC")),
        ("amber", ("ON", "2 failures earlier · updated 10:20 UTC")),
        ("red", ("ERROR", "network error · updated 10:00 UTC")),
        ("unknown", ("UNKNOWN", "Server.log not found")),
    ],
)
def test_card_route_states_never_show_the_key_or_a_provider_message(tmp_path, card_client, caplog, monkeypatch, case, expected):
    caplog.set_level(logging.DEBUG)
    root = _ac_root(tmp_path, installed=case != "not_installed", key=case != "key_missing")
    _planted_log(root)
    env = list(ENV_WITH_SECRET)
    status = "running"
    clock = Clock()
    # The route's card_view compares the update time with utcnow(): keep it on the monitor's
    # clock, or the expected "Updated HH:MM UTC" gains a date once the wall clock leaves T0's day.
    monkeypatch.setattr(acs, "utcnow", clock)
    if case == "off":
        env = [f"AC_OLLAMA_CHAT_API_KEY={SECRET}", "AC_OLLAMA_CHAT_ENABLE=0"]
    elif case == "not_running":
        status = "exited"
    elif case == "ok":
        write(root / "logs" / "Server.log", FILLER, f"[Ollama Chat] Generation ok ({PROVIDER_MESSAGE})")
    elif case == "amber":
        write(root / "logs" / "Server.log", FILLER, GEN_429.replace("rate limited", PROVIDER_MESSAGE), GEN_429)
    elif case == "unknown":
        (root / "logs" / "Server.log").unlink()
    elif case == "key_unusable":
        (root / "secrets" / "ollama-chat.env").write_text(f'AC_OLLAMA_CHAT_API_KEY="{SECRET}\n')
    docker_result = FakeContainer(_attrs(env, status=status))
    monitor = _install_monitor(root, docker_result, clock)
    if case == "amber":
        monitor.refresh()
        clock.advance(minutes=20)
    response = card_client.get("/api/ai-chat/card")
    assert response.status_code == 200
    body = response.text
    for text in expected:
        assert text in body
    assert "$0.00" in body
    assert "this month · est." in body
    assert SECRET not in body
    assert PROVIDER_MESSAGE not in body
    assert "[Ollama Chat]" not in body
    assert SECRET not in caplog.text


def test_card_route_survives_docker_being_unreachable(tmp_path, card_client):
    root = _ac_root(tmp_path)
    _planted_log(root)

    def no_docker():
        raise RuntimeError("no socket")

    acs._monitor = acs.AiChatMonitor(root, data_dir=root.parent / "data", docker_factory=no_docker, now=Clock())
    response = card_client.get("/api/ai-chat/card")
    assert response.status_code == 200
    assert "UNKNOWN" in response.text
    assert "Could not ask Docker" in response.text


def _init_app_state(tmp_path, monkeypatch):
    from app.state import init_state

    monkeypatch.setenv("ADMIN_DATA_DIR", str(tmp_path / "admin-data"))
    dist = tmp_path / "dist"
    dist.mkdir()
    for name in ("worldserver", "playerbots", "mod_ahbot", "individualProgression"):
        (dist / f"{name}.conf.dist").write_text("")
    init_state(
        dist_dir=dist,
        admin_yml=tmp_path / "docker-compose.admin.yml",
        override_yml=tmp_path / "docker-compose.override.yml",
        configs_dir=tmp_path / "configs",
        snapshots_dir=tmp_path / "snap",
    )


def test_dashboard_loads_the_card_next_to_the_other_stat_cards(card_client, tmp_path, monkeypatch):
    _init_app_state(tmp_path, monkeypatch)
    body = card_client.get("/").text
    assert 'hx-get="/api/ai-chat/card"' in body
    assert body.index('id="backups"') < body.index('id="ai-chat"')


def test_lifespan_starts_and_stops_the_monitor(tmp_path, monkeypatch):
    from app.main import app
    from app.services import cloud_backup

    _init_app_state(tmp_path, monkeypatch)

    class CloudStub:
        async def start(self):
            pass

        async def stop(self):
            pass

    monkeypatch.setattr(cloud_backup, "get_service", lambda: CloudStub())
    root = _ac_root(tmp_path)
    _planted_log(root)
    monitor = acs.AiChatMonitor(root, data_dir=root.parent / "data", docker_factory=lambda: FakeDocker(FakeContainer(_attrs(ENV_WITH_SECRET))))
    acs._monitor = monitor
    with TestClient(app):
        assert app.state.ai_chat_monitor is monitor
        assert app.state.ai_chat_scanner is monitor.scanner
        assert monitor._task is not None
    assert monitor._task is None


# --- token usage (ai_chat_usage) ---

USAGE = "[Ollama Chat] Usage (model claude-haiku-5-5): input 512, output 40, cache write 0, cache read 0."


def _usage_scanner(tmp_path, log):
    from app.services.ai_chat_usage import UsageLedger

    led = UsageLedger(tmp_path / "ai-chat-usage.json", Clock())
    return acs.AiChatScanner(log, Clock(), ledger=led), led


def test_usage_lines_are_not_failures():
    assert acs.classify(USAGE) is None


def test_scanner_feeds_usage_lines_to_the_ledger(tmp_path):
    log = tmp_path / "Server.log"
    write(log, FILLER, USAGE)
    scanner, led = _usage_scanner(tmp_path, log)
    scanner.tick(STARTED)
    assert led.view().requests == 1
    saved = json.loads((tmp_path / "ai-chat-usage.json").read_text())
    assert saved["cursor"] == {"boot": STARTED, "offset": log.stat().st_size}
    append(log, USAGE)  # no newline yet: not a complete line
    scanner.tick(STARTED)
    assert led.view().requests == 1
    append(log, "\n")
    scanner.tick(STARTED)
    assert led.view().requests == 2
    assert led.view().updated_at == T0
    assert on(scanner).state == "ok"


def test_an_admin_restart_does_not_recount_usage(tmp_path):
    log = tmp_path / "Server.log"
    write(log, FILLER, USAGE, USAGE)
    scanner, _ = _usage_scanner(tmp_path, log)
    scanner.tick(STARTED)
    again, led = _usage_scanner(tmp_path, log)
    again.tick(STARTED)
    assert led.view().requests == 2
    append(log, USAGE + "\n")
    again.tick(STARTED)
    assert led.view().requests == 3


def test_a_truncated_log_counts_from_the_start_again(tmp_path):
    log = tmp_path / "Server.log"
    write(log, FILLER, FILLER, FILLER, USAGE)
    scanner, led = _usage_scanner(tmp_path, log)
    scanner.tick(STARTED)
    write(log, USAGE)  # shorter: truncated within the same boot
    scanner.tick(STARTED)
    assert led.view().requests == 2


def test_the_monitor_keeps_its_ledger_in_the_admin_data_dir(tmp_path):
    monitor = acs.AiChatMonitor(tmp_path / "ac", data_dir=tmp_path / "data")
    assert monitor.ledger.path == tmp_path / "data" / "ai-chat-usage.json"
    assert monitor.scanner.ledger is monitor.ledger


def test_crlf_usage_line_split_across_reads_counts_once(tmp_path, monkeypatch):
    monkeypatch.setattr(acs, "MAX_READ_BYTES", 20)
    log = tmp_path / "Server.log"
    log.write_bytes((FILLER + "\r\n" + USAGE + "\r\n").encode())
    scanner, led = _usage_scanner(tmp_path, log)
    for _ in range(20):
        scanner.tick(STARTED)
    assert led.view().requests == 1
    saved = json.loads((tmp_path / "ai-chat-usage.json").read_text())
    assert saved["cursor"]["offset"] == log.stat().st_size


def test_a_new_boot_counts_its_log_even_with_an_old_cursor(tmp_path):
    log = tmp_path / "Server.log"
    write(log, FILLER, FILLER, FILLER, USAGE, USAGE)
    scanner, led = _usage_scanner(tmp_path, log)
    scanner.tick(STARTED)
    write(log, USAGE)  # the next boot truncated it
    later = "2020-01-01T09:30:00.000000000Z"
    again, led = _usage_scanner(tmp_path, log)  # admin restarted too
    again.tick(later)
    assert led.view().requests == 3


def test_card_says_when_a_failure_time_is_approximate():
    seen = T0 + timedelta(hours=2, minutes=55)
    card = _card("red", count=1, last_reason="network error", last_seen=seen, approximate=True)
    assert card["line_title"] == "Last failure 12:55 UTC (approximate: found after an admin restart): network error"


def test_card_shows_the_date_of_an_old_update():
    old = _usage(updated=T0 - timedelta(days=3))
    card = acs.card_view(_status("not_running"), old, now=T0)
    assert card["line"] == "World server not running · updated 2026-12-17 10:00 UTC"
    today = acs.card_view(_status("ok"), _usage(updated=T0), now=T0 + timedelta(hours=1))
    assert today["line"] == "Updated 10:00 UTC"


def test_an_empty_month_is_exactly_zero():
    assert _card("ok", _usage(cost=0.0, requests=0))["cost"] == "$0.00"
