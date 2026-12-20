"""Edit policy for config keys exposed by the settings UI, and the redaction of
secrets from any command output the admin shows."""

import re

# Credentials: never editable, never stored in docker-compose.admin.yml, never
# shown. The AI chat key lives only in the AC stack's secrets/ollama-chat.env
# (written by the owner, read by Compose for ac-worldserver); the admin app only
# line-shape scans it for the AI chat card (ai_chat_status.key_file_state).
SECRET_KEYS = frozenset({"OllamaChat.ApiKey", "OllamaChat.ApiKeyHeader"})
SECRET_ENV_VARS = frozenset({"AC_OLLAMA_CHAT_API_KEY", "AC_OLLAMA_CHAT_API_KEY_HEADER"})
# The key file, relative to the AC stack dir (/ac in the admin container).
AI_CHAT_KEY_FILE = "secrets/ollama-chat.env"

# Where the AI chat key is sent: the endpoint, the provider (which picks the auth
# header) and certificate verification. An Apply could otherwise send the key to
# any host; they stay with the installer's override, edited by hand.
DESTINATION_KEYS = frozenset({"OllamaChat.Url", "OllamaChat.Provider", "OllamaChat.VerifyCertificates"})

BLOCKED_KEYS = frozenset({"AuctionHouseBot.GUIDs"}) | SECRET_KEYS | DESTINATION_KEYS
READ_ONLY_REASON = "installer-managed"
SECRET_REASON = "secret: key file only"
DESTINATION_REASON = "changes where the API key is sent; edit docker-compose.override.yml by hand"

SET = "(set, hidden)"
NOT_SET = "(not set)"


def read_only_reason(key: str) -> str:
    if key in SECRET_KEYS:
        return SECRET_REASON
    if key in DESTINATION_KEYS:
        return DESTINATION_REASON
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


# What redact_secrets replaces (scripts/lib/ai-chat.sh's redact_secrets does the
# same for the shell scripts). The key prefix is assembled so that the literal never
# appears in the repository outside test fixtures.
_KEY_RE = re.compile("sk-" + "ant-" + r"[A-Za-z0-9_-]+")
_UNTERMINATED_RE = re.compile(r"(unterminated quoted value).*")
_KEY_FILE_LINE_RE = re.compile(r"(ollama-chat\.env: line [0-9]+: ).*")
_KEY_ASSIGNMENT_RE = re.compile(r"""(AC_OLLAMA_CHAT_API_KEY(?:_HEADER)?["']?[ \t]*[=:][ \t]*)[^<\s].*""")
REDACTED = "[redacted]"


def redact_secrets(text: str) -> str:
    """``text`` with the AI chat key, and whatever Docker Compose quotes from an
    env_file it cannot parse, replaced by ``[redacted]``.

    Compose parses ac-worldserver's optional env_file (the AC stack's
    secrets/ollama-chat.env) for every command and, on a line it cannot parse (an
    unterminated quote), fails that command and prints the value in its error. Every
    stderr/stdout the admin shows (activity log, error messages) goes through here.
    """
    if not text:
        return text
    lines = []
    for line in text.split("\n"):
        line = _KEY_RE.sub(REDACTED, line)
        if _UNTERMINATED_RE.search(line):
            line = _UNTERMINATED_RE.sub(r"\1 " + REDACTED, line, count=1)
        else:
            line = _KEY_FILE_LINE_RE.sub(r"\1" + REDACTED, line, count=1)
        line = _KEY_ASSIGNMENT_RE.sub(r"\1" + REDACTED, line, count=1)
        lines.append(line)
    return "\n".join(lines)
