"""The addresses players put in their realmlist.wtf (dashboard Server Status chip).

Read from what the server really hands out: ``acore_auth.realmlist`` row 1,
which installer Phase 5 writes (``address`` = the Tailscale IP;
``localAddress`` = the optional LAN IP, or 127.0.0.1 when LAN play is off).
The status card polls every 10 s, so lookups go through a small cache.
"""

from __future__ import annotations

import re
import threading
import time
from dataclasses import dataclass
from typing import Callable

import mysql.connector


@dataclass(frozen=True)
class RealmAddresses:
    remote: str
    lan: str | None


REALM_QUERY = """
SELECT /*+ MAX_EXECUTION_TIME(2000) */ address, localAddress
FROM acore_auth.realmlist
WHERE id = 1
"""

# An IPv4/IPv6 address or a host name; anything else is not shown.
_ADDRESS_RE = re.compile(r"^[A-Za-z0-9.:-]{1,253}$")
# Not reachable from another machine: no chip (remote) or no LAN line.
_LOCAL_ONLY = {"127.0.0.1", "0.0.0.0", "::1", "localhost"}

SUCCESS_TTL_SECONDS = 300.0
FAILURE_TTL_SECONDS = 60.0


def _clean(value: object) -> str | None:
    text = str(value).strip() if value is not None else ""
    return text if _ADDRESS_RE.match(text) else None


def read_realm_addresses(*, host: str, port: int, user: str, password: str) -> RealmAddresses | None:
    conn = mysql.connector.connect(
        host=host,
        port=port,
        user=user,
        password=password,
        connection_timeout=2,
        autocommit=True,
    )
    try:
        with conn.cursor() as cur:
            cur.execute(REALM_QUERY)
            row = cur.fetchone()
    finally:
        try:
            conn.close()
        except Exception:
            pass
    if not row:
        return None
    remote = _clean(row[0])
    if remote is None or remote in _LOCAL_ONLY:
        return None
    lan = _clean(row[1])
    if lan in _LOCAL_ONLY or lan == remote:
        lan = None
    return RealmAddresses(remote, lan)


class RealmAddressCache:
    """Remembers the last answer (5 min) or failure (1 min); ``get`` never raises.

    One caller refreshes at a time, outside the lock: the others get the last
    known value (None before the first answer) instead of waiting on MySQL.
    """

    def __init__(
        self,
        reader: Callable[..., RealmAddresses | None] = read_realm_addresses,
        now: Callable[[], float] = time.monotonic,
    ) -> None:
        self._reader = reader
        self._now = now
        self._lock = threading.Lock()
        self._value: RealmAddresses | None = None
        self._expires = float("-inf")
        self._refreshing = False

    def get(self, creds: dict) -> RealmAddresses | None:
        with self._lock:
            if self._now() < self._expires or self._refreshing:
                return self._value
            self._refreshing = True
        value, ttl = None, FAILURE_TTL_SECONDS
        try:
            value = self._reader(**creds)
            if value is not None:
                ttl = SUCCESS_TTL_SECONDS
        except Exception:  # noqa: BLE001 — DB down: no chip, the card still renders
            pass
        finally:
            with self._lock:
                self._value = value
                self._expires = self._now() + ttl
                self._refreshing = False
        return value


cache = RealmAddressCache()
