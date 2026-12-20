"""Edit policy for config keys exposed by the settings UI."""

# Credentials: never editable, never stored in docker-compose.admin.yml, never
# shown. The AI chat key lives only in the AC stack's secrets/ollama-chat.env
# (written by the owner, read by Compose for ac-worldserver); the admin app
# never opens that file.
SECRET_KEYS = frozenset({"OllamaChat.ApiKey", "OllamaChat.ApiKeyHeader"})
SECRET_ENV_VARS = frozenset({"AC_OLLAMA_CHAT_API_KEY", "AC_OLLAMA_CHAT_API_KEY_HEADER"})
# The key file, relative to the AC stack dir (/ac in the admin container).
AI_CHAT_KEY_FILE = "secrets/ollama-chat.env"

BLOCKED_KEYS = frozenset({"AuctionHouseBot.GUIDs"}) | SECRET_KEYS
READ_ONLY_REASON = "installer-managed"
SECRET_REASON = "secret: key file only"

SET = "(set, hidden)"
NOT_SET = "(not set)"


def read_only_reason(key: str) -> str:
    if key in SECRET_KEYS:
        return SECRET_REASON
    return READ_ONLY_REASON if key in BLOCKED_KEYS else ""


def is_secret(name: str) -> bool:
    """A secret config key (``OllamaChat.ApiKey``) or its env var name."""
    return name in SECRET_KEYS or name in SECRET_ENV_VARS


def redact(key: str, value: str) -> str:
    """The value to show for ``key`` (a config key or an env var name):
    for a secret only whether it is set, otherwise the value itself."""
    if not is_secret(key):
        return value
    return SET if value.strip().strip('"').strip("'").strip() else NOT_SET
