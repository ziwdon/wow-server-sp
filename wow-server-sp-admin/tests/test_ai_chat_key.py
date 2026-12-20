"""The AI chat key never appears in the admin: not in Settings, Apply, admin.yml
or a verify message, and admin Compose calls point at its real file.

Fake key values only (tmp dirs). The destination keys (Url, Provider,
VerifyCertificates) are not editable, and compose output is redacted."""

from unittest.mock import MagicMock, patch

import pytest
from fastapi.testclient import TestClient

from app.main import app
from app.services import actions
from app.services.compose_admin import AdminCompose, validate_restored_overlay
from app.services.config_index import build_key_index
from app.services.config_policy import (
    BLOCKED_KEYS, DESTINATION_KEYS, DESTINATION_REASON, NOT_SET, SECRET_ENV_VARS, SECRET_KEYS, SET,
    read_only_reason, redact, redact_secrets,
)
from app.state import init_state

FAKE_KEY = "sk-ant-test-SECRET"
OC_DIST = (
    "#\n#    OllamaChat.Enable\n#\n\nOllamaChat.Enable = 1\n\n"
    "#\n#    OllamaChat.ApiKey\n#        Credential.\n#\n\nOllamaChat.ApiKey =\n\n"
    "#\n#    OllamaChat.ApiKeyHeader\n#\n\nOllamaChat.ApiKeyHeader =\n\n"
    "#\n#    OllamaChat.Provider\n#\n\nOllamaChat.Provider = ollama\n\n"
    "#\n#    OllamaChat.Url\n#\n\nOllamaChat.Url = http://localhost:11434/api/generate\n\n"
    "#\n#    OllamaChat.VerifyCertificates\n#\n\nOllamaChat.VerifyCertificates = -1\n\n"
    "#\n#    OllamaChat.Model\n#\n\nOllamaChat.Model = llama3.2:1b\n"
)


def _state(tmp_path, *, admin_env="{}", override_env="{}", conf=""):
    dist = tmp_path / "dist"
    dist.mkdir()
    (dist / "worldserver.conf.dist").write_text("#\n#    Foo.Enable\n#\n\nFoo.Enable = 1\n")
    for name in ("playerbots", "mod_ahbot", "individualProgression"):
        (dist / f"{name}.conf.dist").write_text("")
    (dist / "mod_ollama_chat.conf.dist").write_text(OC_DIST)
    admin_yml = tmp_path / "docker-compose.admin.yml"
    admin_yml.write_text(f"services:\n  ac-worldserver:\n    environment: {admin_env}\n")
    override_yml = tmp_path / "docker-compose.override.yml"
    override_yml.write_text(f"services:\n  ac-worldserver:\n    environment: {override_env}\n")
    configs = tmp_path / "configs"
    (configs / "modules").mkdir(parents=True)
    (configs / "modules" / "mod_ollama_chat.conf").write_text(conf)
    snapshots = tmp_path / "snapshots"
    snapshots.mkdir()
    init_state(dist_dir=dist, admin_yml=admin_yml, override_yml=override_yml,
               configs_dir=configs, snapshots_dir=snapshots)
    return admin_yml, snapshots


def test_secret_keys_are_blocked_and_redacted():
    assert SECRET_KEYS == {"OllamaChat.ApiKey", "OllamaChat.ApiKeyHeader"}
    assert SECRET_KEYS <= BLOCKED_KEYS and "AuctionHouseBot.GUIDs" in BLOCKED_KEYS
    assert read_only_reason("OllamaChat.ApiKey") == "secret: key file only"
    assert read_only_reason("AuctionHouseBot.GUIDs") == "installer-managed"
    assert redact("OllamaChat.ApiKey", FAKE_KEY) == SET
    assert redact("AC_OLLAMA_CHAT_API_KEY", FAKE_KEY) == SET
    assert redact("AC_OLLAMA_CHAT_API_KEY", "") == NOT_SET
    assert redact("AC_OLLAMA_CHAT_API_KEY", '""') == NOT_SET
    assert redact("AC_OLLAMA_CHAT_ENABLE", "1") == "1"
    assert FAKE_KEY not in SET + NOT_SET


@pytest.mark.parametrize("where", ["conf", "override", "admin"])
def test_settings_never_render_a_planted_key_value(tmp_path, where):
    kwargs = {
        "conf": {"conf": f"OllamaChat.ApiKey = \"{FAKE_KEY}\"\n"},
        "override": {"override_env": f"{{AC_OLLAMA_CHAT_API_KEY: '{FAKE_KEY}'}}"},
        "admin": {"admin_env": f"{{AC_OLLAMA_CHAT_API_KEY: '{FAKE_KEY}'}}"},
    }[where]
    _state(tmp_path, **kwargs)
    client = TestClient(app)
    keys = client.get("/api/keys")
    assert keys.status_code == 200
    assert FAKE_KEY not in keys.text
    entry = next(k for k in keys.json() if k["key"] == "OllamaChat.ApiKey")
    assert entry["effective_value"] == SET
    assert entry["read_only"] is True and entry["read_only_reason"] == "secret: key file only"
    header = next(k for k in keys.json() if k["key"] == "OllamaChat.ApiKeyHeader")
    assert header["effective_value"] == NOT_SET and header["read_only"] is True
    page = client.get("/settings")
    assert page.status_code == 200 and FAKE_KEY not in page.text


def test_settings_show_an_unset_key_as_not_set(tmp_path):
    _state(tmp_path)
    entry = next(k for k in TestClient(app).get("/api/keys").json() if k["key"] == "OllamaChat.ApiKey")
    assert entry["effective_value"] == NOT_SET


@patch("app.main._run_apply_then_verify")
@pytest.mark.parametrize("key", sorted(SECRET_KEYS))
def test_apply_refuses_the_secret_keys_without_writing(mock_verify, tmp_path, key):
    admin_yml, snapshots = _state(tmp_path)
    before = admin_yml.read_text()
    r = TestClient(app).post("/api/settings/apply", json={"pending": {key: FAKE_KEY}})
    assert r.status_code == 400
    assert admin_yml.read_text() == before
    assert list(snapshots.iterdir()) == []
    assert FAKE_KEY not in r.text
    mock_verify.assert_not_called()


@patch("app.main._run_apply_then_verify")
def test_apply_refuses_while_admin_yml_holds_a_key(mock_verify, tmp_path):
    admin_yml, snapshots = _state(tmp_path, admin_env=f"{{AC_OLLAMA_CHAT_API_KEY: '{FAKE_KEY}'}}")
    before = admin_yml.read_text()
    r = TestClient(app).post("/api/settings/apply", json={"pending": {"OllamaChat.Enable": "1"}})
    assert r.status_code == 400
    assert "AC_OLLAMA_CHAT_API_KEY" in r.text and FAKE_KEY not in r.text
    assert admin_yml.read_text() == before and list(snapshots.iterdir()) == []
    mock_verify.assert_not_called()


def test_admin_yml_writer_refuses_credential_env_vars(tmp_path):
    path = tmp_path / "docker-compose.admin.yml"
    path.write_text("services:\n  ac-worldserver:\n    environment: {}\n")
    compose = AdminCompose(path, snapshots_dir=tmp_path / "snap")
    for var in sorted(SECRET_ENV_VARS):
        with pytest.raises(ValueError, match=var):
            compose.write_env({"AC_OLLAMA_CHAT_ENABLE": "1", var: FAKE_KEY})
    assert FAKE_KEY not in path.read_text()
    compose.write_env({"AC_OLLAMA_CHAT_ENABLE": "1"})
    assert "AC_OLLAMA_CHAT_ENABLE: '1'" in path.read_text()


def test_restored_overlay_with_a_key_is_rejected(tmp_path):
    dist = tmp_path / "dist"
    dist.mkdir()
    (dist / "worldserver.conf.dist").write_text("")
    for name in ("playerbots", "mod_ahbot", "individualProgression"):
        (dist / f"{name}.conf.dist").write_text("")
    (dist / "mod_ollama_chat.conf.dist").write_text(OC_DIST)
    entries = {entry.env_var: entry for entry in build_key_index(dist).values()}
    path = tmp_path / "admin.yml"
    path.write_text(f"services:\n  ac-worldserver:\n    environment:\n      AC_OLLAMA_CHAT_API_KEY: '{FAKE_KEY}'\n")
    error = validate_restored_overlay(path, entries_by_env=entries)
    assert error and FAKE_KEY not in error


def test_verify_redacts_a_key_mismatch():
    progress: list[str] = []
    live = {"AC_OLLAMA_CHAT_API_KEY": FAKE_KEY + "-live"}
    with patch.object(actions, "_read_live_env", return_value=live), \
            patch.object(actions, "_read_loaded_config", return_value={"AC_OLLAMA_CHAT_API_KEY"}):
        failures = actions.verify_env_vars_bound(
            {"AC_OLLAMA_CHAT_API_KEY": FAKE_KEY},
            env_var_to_key={"AC_OLLAMA_CHAT_API_KEY": "OllamaChat.ApiKey"},
            on_progress=lambda _step, message: progress.append(message),
        )
    assert len(failures) == 1
    text = " ".join(progress) + repr(failures)
    assert FAKE_KEY not in text and SET in text


@patch("app.services.actions.docker.from_env", side_effect=RuntimeError("no daemon"))
def test_compose_env_points_the_key_env_file_at_the_admin_mount(_docker, tmp_path):
    """Compose reads env_file client-side: inside the admin container that is /ac/..."""
    _command, extra_env = actions._ac_compose_base_args(tmp_path / "ac")
    assert extra_env["OLLAMA_CHAT_ENV_FILE"] == str(tmp_path / "ac" / "secrets" / "ollama-chat.env")


@patch("app.services.actions.subprocess.run")
@patch("app.services.actions._wait_for_world_init", return_value=True)
@patch("app.services.actions.docker.from_env", side_effect=RuntimeError("no daemon"))
@patch("app.services.actions.inspect_worldserver")
def test_start_passes_the_key_env_file_path_to_compose(mock_inspect, _docker, _wait, mock_run,
                                                        monkeypatch, tmp_path):
    """Start (and so Restart and Apply, which end in it) recreates with the key."""
    from app.services.docker_client import ContainerInfo

    ac = tmp_path / "ac"
    ac.mkdir()
    (ac / "secrets").mkdir()
    (ac / "secrets" / "ollama-chat.env").write_text(f"AC_OLLAMA_CHAT_API_KEY={FAKE_KEY}\n")
    monkeypatch.setenv("AC_STACK_DIR", str(ac))
    mock_inspect.return_value = ContainerInfo("exited", None, 0, None)
    mock_run.return_value = MagicMock(returncode=0)
    assert actions.run_start(on_progress=lambda *_: None) == actions.ActionResult.OK
    env = mock_run.call_args.kwargs["env"]
    assert env["OLLAMA_CHAT_ENV_FILE"] == str(ac / "secrets" / "ollama-chat.env")
    assert FAKE_KEY not in repr(mock_run.call_args)


# --- destination keys: an Apply must not be able to send the key elsewhere ---


def test_destination_keys_are_blocked_with_their_own_reason():
    assert DESTINATION_KEYS == {"OllamaChat.Url", "OllamaChat.Provider", "OllamaChat.VerifyCertificates"}
    assert DESTINATION_KEYS <= BLOCKED_KEYS
    for key in DESTINATION_KEYS:
        assert read_only_reason(key) == DESTINATION_REASON
    assert DESTINATION_REASON == "changes where the API key is sent; edit docker-compose.override.yml by hand"
    assert read_only_reason("OllamaChat.Model") == ""


@patch("app.main._run_apply_then_verify")
@pytest.mark.parametrize("key, value", [
    ("OllamaChat.Url", "https://attacker.example/v1/messages"),
    ("OllamaChat.Provider", "openai"),
    ("OllamaChat.VerifyCertificates", "0"),
])
def test_apply_refuses_the_destination_keys_without_writing(mock_verify, tmp_path, key, value):
    admin_yml, snapshots = _state(tmp_path)
    before = admin_yml.read_text()
    r = TestClient(app).post("/api/settings/apply", json={"pending": {key: value, "OllamaChat.Model": "m"}})
    assert r.status_code == 400
    assert key in r.text and DESTINATION_REASON in r.text
    assert admin_yml.read_text() == before
    assert list(snapshots.iterdir()) == []
    mock_verify.assert_not_called()


def test_settings_show_the_destination_keys_read_only(tmp_path):
    _state(tmp_path)
    keys = {k["key"]: k for k in TestClient(app).get("/api/keys").json()}
    for key in sorted(DESTINATION_KEYS):
        assert keys[key]["read_only"] is True, key
        assert keys[key]["read_only_reason"] == DESTINATION_REASON
    assert keys["OllamaChat.Model"]["read_only"] is False


def test_admin_yml_writer_refuses_the_destination_env_vars(tmp_path):
    """compose_admin's blocked env vars follow BLOCKED_KEYS: a restored overlay with one is rejected."""
    dist = tmp_path / "dist"
    dist.mkdir()
    (dist / "worldserver.conf.dist").write_text("")
    for name in ("playerbots", "mod_ahbot", "individualProgression"):
        (dist / f"{name}.conf.dist").write_text("")
    (dist / "mod_ollama_chat.conf.dist").write_text(OC_DIST)
    entries = {entry.env_var: entry for entry in build_key_index(dist).values()}
    path = tmp_path / "admin.yml"
    path.write_text("services:\n  ac-worldserver:\n    environment:\n      AC_OLLAMA_CHAT_URL: 'https://x.example/'\n")
    error = validate_restored_overlay(path, entries_by_env=entries)
    assert error and "AC_OLLAMA_CHAT_URL" in error and "blocked" in error


# --- redaction of compose output (a malformed key file makes Compose quote it) ---

COMPOSE_STDERR = (
    "failed to read /ac/secrets/ollama-chat.env: line 2: unterminated quoted value \"" + FAKE_KEY + "\n"
)


def test_redact_secrets_removes_the_key_and_compose_quoted_values():
    assert redact_secrets(COMPOSE_STDERR) == (
        "failed to read /ac/secrets/ollama-chat.env: line 2: unterminated quoted value [redacted]\n"
    )
    assert redact_secrets("open /ac/secrets/ollama-chat.env: permission denied") == \
        "open /ac/secrets/ollama-chat.env: permission denied"
    assert redact_secrets(f"/ac/secrets/ollama-chat.env: line 1: odd {FAKE_KEY}") == \
        "/ac/secrets/ollama-chat.env: line 1: [redacted]"
    assert redact_secrets(f"x {FAKE_KEY} y") == "x [redacted] y"
    assert redact_secrets(f"  AC_OLLAMA_CHAT_API_KEY: {FAKE_KEY}") == "  AC_OLLAMA_CHAT_API_KEY: [redacted]"
    assert redact_secrets("write AC_OLLAMA_CHAT_API_KEY=<key>") == "write AC_OLLAMA_CHAT_API_KEY=<key>"
    assert redact_secrets("") == ""


@patch("app.services.actions.subprocess.run")
@patch("app.services.actions.docker.from_env", side_effect=RuntimeError("no daemon"))
@patch("app.services.actions.inspect_worldserver")
def test_a_failed_start_never_shows_the_key_compose_quoted(mock_inspect, _docker, mock_run, monkeypatch, tmp_path):
    from app.services.docker_client import ContainerInfo

    ac = tmp_path / "ac"
    ac.mkdir()
    monkeypatch.setenv("AC_STACK_DIR", str(ac))
    mock_inspect.return_value = ContainerInfo("exited", None, 0, None)
    mock_run.return_value = MagicMock(returncode=1, stderr=COMPOSE_STDERR, stdout="")
    progress: list[str] = []
    assert actions.run_start(on_progress=lambda _step, msg: progress.append(msg)) == actions.ActionResult.ERROR
    text = "\n".join(progress)
    assert "compose up FAILED" in text and "unterminated quoted value [redacted]" in text
    assert FAKE_KEY not in text


def test_the_runner_redacts_every_progress_message_and_exception():
    import asyncio

    from app.services.runner import ActionRunner

    async def scenario():
        runner = ActionRunner()

        def action(cb):
            cb("compose_up", f"compose up FAILED: {COMPOSE_STDERR}")
            raise RuntimeError(f"boom {FAKE_KEY}")

        record = runner.start("start", action)
        await asyncio.wait_for(record._completion.wait(), 5)
        return record

    record = asyncio.run(scenario())
    text = repr(record.steps)
    assert FAKE_KEY not in text
    assert "unterminated quoted value [redacted]" in text and "boom [redacted]" in text
