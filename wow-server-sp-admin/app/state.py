"""Process-wide singleton for the admin app's runtime state."""

from __future__ import annotations

import os
import re
import threading
from dataclasses import dataclass, field
from pathlib import Path

import yaml

from app.services.compose_admin import AdminCompose
from app.services.config_index import KeyEntry, build_key_index
from app.services.config_policy import is_secret, read_only_reason, redact
from app.services.resolver import EffectiveValue, resolve_effective


@dataclass
class _State:
    dist_dir: Path
    admin_yml: Path
    override_yml: Path
    configs_dir: Path
    snapshots_dir: Path
    key_index: dict[str, KeyEntry]
    admin: AdminCompose
    _lock: threading.Lock
    _mtimes: dict[Path, float]
    _keys_cache: list[dict] | None = None
    _keys_cache_mtimes: dict[str, float] = field(default_factory=dict)


_state: _State | None = None


def init_state(
    *,
    dist_dir: Path,
    admin_yml: Path,
    override_yml: Path,
    configs_dir: Path,
    snapshots_dir: Path,
) -> None:
    global _state
    index = build_key_index(dist_dir)
    _state = _State(
        dist_dir=dist_dir,
        admin_yml=admin_yml,
        override_yml=override_yml,
        configs_dir=configs_dir,
        snapshots_dir=snapshots_dir,
        key_index=index,
        admin=AdminCompose(admin_yml, snapshots_dir=snapshots_dir),
        _lock=threading.Lock(),
        _mtimes={},
    )


def get_state() -> _State:
    if _state is None:
        raise RuntimeError("admin state not initialized; call init_state()")
    return _state


def _parse_override_env(path: Path) -> dict[str, str]:
    if not path.exists():
        return {}
    data = yaml.safe_load(path.read_text()) or {}
    env = (
        (data.get("services") or {})
        .get("ac-worldserver", {})
        .get("environment")
        or {}
    )
    if isinstance(env, list):
        out: dict[str, str] = {}
        for item in env:
            if "=" in item:
                k, _, v = item.partition("=")
                out[k] = v
        return out
    return {str(k): str(v) for k, v in env.items()}


def _parse_conf_values(configs_dir: Path) -> dict[str, str]:
    """Best-effort: scan .conf files for Key = Value lines."""
    kv_re = re.compile(r"^([A-Za-z][A-Za-z0-9_.]*)\s*=\s*(.*?)\s*$")
    values: dict[str, str] = {}
    if not configs_dir.exists():
        return values
    for path in configs_dir.rglob("*.conf"):
        for raw in path.read_text(errors="replace").splitlines():
            line = raw.strip()
            if not line or line.startswith("#"):
                continue
            m = kv_re.match(line)
            if m:
                key, value = m.groups()
                if value.startswith('"') and value.endswith('"') and len(value) >= 2:
                    value = value[1:-1]
                values.setdefault(key, value)
    return values


def list_keys_resolved() -> list[dict]:
    """Return serializable list of all indexed keys with effective values."""
    s = get_state()

    # mtime-based cache: recompute only when override_yml or admin_yml changes.
    # conf files under configs_dir are intentionally excluded — the admin
    # container mounts /ac/ read-only (except admin.yml and backups/), so
    # conf files can only change via the host installer, which requires a
    # full restart anyway.
    current_mtimes = {
        str(s.override_yml): (
            s.override_yml.stat().st_mtime if s.override_yml.exists() else 0.0
        ),
        str(s.admin_yml): (
            s.admin_yml.stat().st_mtime if s.admin_yml.exists() else 0.0
        ),
    }
    if s._keys_cache is not None and current_mtimes == s._keys_cache_mtimes:
        return s._keys_cache

    override_env = _parse_override_env(s.override_yml)
    admin_env = s.admin.read_env()
    conf_values = _parse_conf_values(s.configs_dir)
    out: list[dict] = []
    for key, entry in s.key_index.items():
        ev = resolve_effective(
            key=key,
            env_var=entry.env_var,
            dist_default=entry.default,
            conf_value=conf_values.get(key),
            override_env=override_env,
            admin_env=admin_env,
        )
        reason = read_only_reason(key)
        # A credential (the AI chat key) is shown only as set / not set, from
        # wherever it resolved (a hand-edited .conf or overlay included).
        secret = is_secret(key) or is_secret(entry.env_var)
        value = redact(entry.env_var, ev.value) if secret else ev.value
        default = redact(entry.env_var, entry.default) if secret else entry.default
        out.append(
            {
                "key": key,
                "env_var": entry.env_var,
                "effective_value": value,
                "source": ev.source,
                "default": default,
                "default_value": default,
                "inferred_type": entry.inferred_type,
                "comment": entry.comment,
                "source_file": entry.source_file,
                "read_only": bool(reason),
                "read_only_reason": reason,
            }
        )

    # Two separate assignments are not atomic under multi-worker deployments,
    # but the worst case (concurrent recompute) is a harmless redundant read.
    # The app runs as a single uvicorn worker; no lock needed here.
    s._keys_cache = out
    s._keys_cache_mtimes = current_mtimes
    return out


def db_credentials() -> dict[str, str | int]:
    """Read DB credentials from /<AC_STACK_DIR>/.env (DOCKER_DB_ROOT_PASSWORD)."""
    ac_stack = Path(os.environ.get("AC_STACK_DIR", "/ac"))
    env_file = ac_stack / ".env"
    creds: dict[str, str | int] = {
        "host": "ac-database",
        "port": 3306,
        "user": "root",
        "password": "",
    }
    if env_file.exists():
        for line in env_file.read_text().splitlines():
            if line.startswith("DOCKER_DB_ROOT_PASSWORD="):
                creds["password"] = (
                    line.split("=", 1)[1].strip().strip('"').strip("'")
                )
                break
    return creds
