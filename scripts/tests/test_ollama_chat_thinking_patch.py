"""The mod-ollama-chat thinking patch (scripts/patches/mod-ollama-chat/0001-*).

The module's real build is exercised by the upgrade's stage and rehearsal;
these checks pin what the patch must keep saying, and that it stays a clean
CRLF diff of the one file (upstream's line endings), so `git apply` keeps
working after a refresh.
"""
from pathlib import Path

PATCH = (Path(__file__).resolve().parents[1] / "patches" / "mod-ollama-chat"
         / "0001-anthropic-thinking-follows-think-mode.patch")


def _added_lines():
    return [line for line in PATCH.read_bytes().split(b"\n") if line.startswith(b"+") and not line.startswith(b"+++")]


def test_patch_touches_only_the_api_source():
    files = [line for line in PATCH.read_text().splitlines() if line.startswith("diff --git")]
    assert files == ["diff --git a/src/mod-ollama-chat_api.cpp b/src/mod-ollama-chat_api.cpp"]


def test_patch_lines_keep_upstreams_crlf_endings():
    added = _added_lines()
    assert added, "patch adds nothing"
    assert all(line.endswith(b"\r") for line in added)


def test_off_is_sent_as_disabled_on_as_adaptive_and_budget_tokens_is_gone():
    text = PATCH.read_text()
    added = "\n".join(line.decode() for line in _added_lines())
    assert 'request["thinking"] = { { "type", "disabled" } };' in added
    assert 'request["thinking"] = { { "type", "adaptive" } };' in added
    removed = [line for line in text.splitlines() if line.startswith("-") and not line.startswith("---")]
    assert any("budget_tokens" in line for line in removed)
    assert "\"budget_tokens\"" not in added  # a comment may still name it


def test_a_rejected_disable_is_learned_once_and_reset_on_config_reload():
    added = "\n".join(line.decode() for line in _added_lines())
    assert "g_thinkingDisableRejected.store(true);" in added
    assert "g_thinkingDisableRejected.store(false);" in added
    assert 'find("thinking")' in added
