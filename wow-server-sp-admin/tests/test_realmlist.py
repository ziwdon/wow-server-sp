"""Realm addresses for the dashboard's realmlist chip (Server Status card).

The chip shows what the server really hands to players: acore_auth.realmlist
row 1 (installer Phase 5 writes ``address`` = Tailscale IP and
``localAddress`` = the optional LAN IP, or 127.0.0.1 when LAN play is off).
"""

import re
import threading
from unittest.mock import MagicMock, patch

import pytest
from fastapi.testclient import TestClient

from app.main import app
from app.services.docker_client import ContainerInfo
from app.services.realmlist import RealmAddresses, RealmAddressCache, read_realm_addresses


def _connect_returning(mock_connect, row):
    cursor = MagicMock()
    cursor.fetchone.return_value = row
    mock_connect.return_value.cursor.return_value.__enter__.return_value = cursor
    return cursor


CREDS = {"host": "ac-database", "port": 3306, "user": "root", "password": "secret"}


@patch("app.services.realmlist.mysql.connector.connect")
def test_reads_remote_and_lan_address_of_realm_1(mock_connect):
    cursor = _connect_returning(mock_connect, ("100.97.217.79", "192.168.0.11"))

    assert read_realm_addresses(**CREDS) == RealmAddresses("100.97.217.79", "192.168.0.11")
    sql = cursor.execute.call_args.args[0]
    assert "acore_auth.realmlist" in sql
    assert "id = 1" in sql
    assert "MAX_EXECUTION_TIME" in sql
    assert mock_connect.call_args.kwargs["connection_timeout"] == 2
    mock_connect.return_value.close.assert_called_once()


@pytest.mark.parametrize("local", ["127.0.0.1", "0.0.0.0", "", None, "100.97.217.79"])
@patch("app.services.realmlist.mysql.connector.connect")
def test_lan_address_is_hidden_when_lan_play_is_off(mock_connect, local):
    # Phase 5 restores 127.0.0.1 when there is no LAN IP; an equal address adds nothing.
    _connect_returning(mock_connect, ("100.97.217.79", local))

    assert read_realm_addresses(**CREDS) == RealmAddresses("100.97.217.79", None)


@pytest.mark.parametrize("row", [None, ("", "192.168.0.11"), (None, None), ("1.2.3.4 x", None),
                                 ("<b>", None), ("a" * 256, None)])
@patch("app.services.realmlist.mysql.connector.connect")
def test_no_usable_remote_address_means_no_chip(mock_connect, row):
    _connect_returning(mock_connect, row)

    assert read_realm_addresses(**CREDS) is None


@pytest.mark.parametrize("remote", ["127.0.0.1", "0.0.0.0", "localhost", "::1"])
@patch("app.services.realmlist.mysql.connector.connect")
def test_a_loopback_remote_address_means_no_chip(mock_connect, remote):
    # AC's default before Phase 5 (or an adopted install): no remote client can use it.
    _connect_returning(mock_connect, (remote, "192.168.0.11"))

    assert read_realm_addresses(**CREDS) is None


@patch("app.services.realmlist.mysql.connector.connect")
def test_a_malformed_lan_address_is_dropped_but_the_remote_one_kept(mock_connect):
    _connect_returning(mock_connect, ("realm.example.net", "192.168.0.11; rm"))

    assert read_realm_addresses(**CREDS) == RealmAddresses("realm.example.net", None)


def test_cache_reuses_a_success_for_five_minutes():
    clock = [1000.0]
    reader = MagicMock(return_value=RealmAddresses("100.97.217.79", None))
    cache = RealmAddressCache(reader, now=lambda: clock[0])

    assert cache.get(CREDS) == RealmAddresses("100.97.217.79", None)
    clock[0] += 299
    cache.get(CREDS)
    assert reader.call_count == 1
    clock[0] += 2
    cache.get(CREDS)
    assert reader.call_count == 2


def test_cache_retries_a_failure_after_a_minute_and_never_raises():
    clock = [1000.0]
    reader = MagicMock(side_effect=OSError("database down"))
    cache = RealmAddressCache(reader, now=lambda: clock[0])

    assert cache.get(CREDS) is None
    clock[0] += 59
    assert cache.get(CREDS) is None
    assert reader.call_count == 1
    clock[0] += 2
    reader.side_effect = None
    reader.return_value = RealmAddresses("100.97.217.79", None)
    assert cache.get(CREDS) == RealmAddresses("100.97.217.79", None)


def test_a_slow_lookup_never_blocks_other_callers():
    # The reader runs outside the lock: while one caller waits on MySQL, the
    # others get the last known value (here: none yet) at once.
    started, release = threading.Event(), threading.Event()

    def slow_reader(**_):
        started.set()
        release.wait(5)
        return RealmAddresses("100.97.217.79", None)

    cache = RealmAddressCache(slow_reader)
    first = threading.Thread(target=cache.get, args=(CREDS,))
    first.start()
    assert started.wait(5)
    other = []
    second = threading.Thread(target=lambda: other.append(cache.get(CREDS)))
    second.start()
    second.join(1)
    alive = second.is_alive()
    release.set()
    first.join(5)
    second.join(5)

    assert not alive, "second caller waited for the slow lookup"
    assert other == [None]
    assert cache.get(CREDS) == RealmAddresses("100.97.217.79", None)


def test_a_stale_value_is_served_while_it_is_being_refreshed():
    clock = [1000.0]
    started, release = threading.Event(), threading.Event()
    calls = []

    def reader(**_):
        calls.append(1)
        if len(calls) == 2:
            started.set()
            release.wait(5)
        return RealmAddresses(f"10.0.0.{len(calls)}", None)

    cache = RealmAddressCache(reader, now=lambda: clock[0])
    assert cache.get(CREDS) == RealmAddresses("10.0.0.1", None)
    clock[0] += 301
    refresher = threading.Thread(target=cache.get, args=(CREDS,))
    refresher.start()
    assert started.wait(5)
    assert cache.get(CREDS) == RealmAddresses("10.0.0.1", None)
    release.set()
    refresher.join(5)
    assert cache.get(CREDS) == RealmAddresses("10.0.0.2", None)
    assert len(calls) == 2


# ── Route + card ──────────────────────────────────────────────────────────


def _status(realm, headers=None):
    info = ContainerInfo("running", "2026-12-21T05:00:00Z", 0, None)
    with patch("app.main.docker_client.inspect_worldserver", return_value=info), \
         patch("app.main.realm_addresses.get", return_value=realm) as get:
        resp = TestClient(app).get("/api/status", headers=headers or {})
    assert resp.status_code == 200
    return resp.text, get


def test_card_shows_the_remote_address_as_a_chip_with_both_copy_lines():
    body, _ = _status(RealmAddresses("100.97.217.79", "192.168.0.11"))

    chip = re.search(r'<button[^>]*class="realm-chip"[^>]*>([^<]*)</button>', body)
    assert chip and chip.group(1).strip() == "100.97.217.79"
    assert 'aria-expanded="false"' in chip.group(0)
    assert 'aria-controls="realm-pop"' in chip.group(0)
    assert "set realmlist 100.97.217.79" in body
    assert "set realmlist 192.168.0.11" in body
    assert "Tailscale" in body
    assert "realmlist.wtf" in body
    assert re.search(r'id="realm-pop"[^>]*hidden', body)


def test_card_has_only_the_remote_line_when_lan_play_is_off():
    body, _ = _status(RealmAddresses("100.97.217.79", None))

    assert "set realmlist 100.97.217.79" in body
    assert body.count("set realmlist") == 1
    assert "At home" not in body


def test_card_has_no_chip_when_the_address_is_unknown():
    body, _ = _status(None)

    assert "realm-chip" not in body
    assert "realm-pop" not in body
    assert "RUNNING" in body


def test_nav_pill_poll_skips_the_realm_lookup():
    # base.html's pill polls /api/status on every page; only the dashboard card needs the realm.
    body, get = _status(RealmAddresses("100.97.217.79", None), headers={"HX-Trigger": "nav-status-pill"})

    get.assert_not_called()
    assert "realm-chip" not in body


def test_nav_pill_still_reads_the_status_value_first():
    # base.html's pill takes the FIRST element whose class contains "status-";
    # the chip sits before the value, so none of its classes may match.
    body, _ = _status(RealmAddresses("100.97.217.79", "192.168.0.11"))

    first = re.search(r'class="([^"]*status-[^"]*)"', body)
    assert first and first.group(1) == "stat-value status-running"
