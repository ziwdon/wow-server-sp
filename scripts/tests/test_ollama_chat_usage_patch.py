"""The mod-ollama-chat token-usage patch (scripts/patches/mod-ollama-chat/0002-*).

The admin's AI chat card estimates the month's cost from the line this patch logs for
every billed Anthropic response (wow-server-sp-admin/app/services/ai_chat_usage.py parses
it). The module's real build is exercised by redeploy-azerothcore.sh and the upgrade's
stage; these checks pin the line format (the admin's contract), where it is logged, and
that the patch stays a clean CRLF diff of the one file so `git apply` keeps working.
"""
import importlib.util
import sys
from pathlib import Path

PATCH = (Path(__file__).resolve().parents[1] / "patches" / "mod-ollama-chat"
         / "0002-log-anthropic-token-usage.patch")
ADMIN_PARSER = (Path(__file__).resolve().parents[2] / "wow-server-sp-admin" / "app" / "services"
                / "ai_chat_usage.py")

USAGE_FORMAT = '"[Ollama Chat] Usage (model {}): input {}, output {}, cache write {}, cache read {}."'


def _added_lines():
    return [line for line in PATCH.read_bytes().split(b"\n") if line.startswith(b"+") and not line.startswith(b"+++")]


def _added_text():
    return "\n".join(line.decode() for line in _added_lines())


def test_patch_touches_only_the_api_source():
    files = [line for line in PATCH.read_text().splitlines() if line.startswith("diff --git")]
    assert files == ["diff --git a/src/mod-ollama-chat_api.cpp b/src/mod-ollama-chat_api.cpp"]


def test_patch_lines_keep_upstreams_crlf_endings():
    added = _added_lines()
    assert added, "patch adds nothing"
    assert all(line.endswith(b"\r") for line in added)


def test_patch_sorts_after_the_thinking_patch():
    names = sorted(p.name for p in PATCH.parent.glob("*.patch"))
    assert names.index(PATCH.name) > names.index("0001-anthropic-thinking-follows-think-mode.patch")


def test_usage_line_format_is_the_admins_contract():
    added = _added_text()
    assert USAGE_FORMAT in added
    for field in ("input_tokens", "output_tokens", "cache_creation_input_tokens", "cache_read_input_tokens"):
        assert f'"{field}"' in added


def test_admin_parser_matches_the_patch():
    """The admin parses exactly what the patch's format string prints (stdlib-only module)."""
    spec = importlib.util.spec_from_file_location("ai_chat_usage_under_test", ADMIN_PARSER)
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module  # dataclasses look their module up there
    spec.loader.exec_module(module)
    line = USAGE_FORMAT.strip('"').format("claude-haiku-5-5", 512, 40, 3, 18446744073709551615)
    usage = module.parse_usage_line("2026-12-20_10:00:00 INFO " + line)
    assert (usage.model, usage.input, usage.output, usage.cache_write, usage.cache_read) == (
        "claude-haiku-5-5", 512, 40, 3, 18446744073709551615)


def test_usage_is_logged_for_anthropic_2xx_before_content_parsing():
    text = PATCH.read_text().replace("\r", "")
    hunk = text[text.rindex("@@", 0, text.index("FormatAnthropicUsageLine(cfg.model, http.body)")):]
    # Right after the non-2xx early return (its context lines) and before the provider switch
    # that parses the content: a 200 whose content fails to parse is billed too.
    assert hunk.index("             return result;\n         }\n") < hunk.index("+        if (cfg.provider == OllamaProvider::Anthropic)")
    assert hunk.index("FormatAnthropicUsageLine(cfg.model, http.body)") < hunk.index("         std::string parseError;\n         switch (cfg.provider)")


def test_usage_is_logged_at_info_outside_debug():
    added = _added_text()
    assert 'LOG_INFO("module.ollamachat", "{}", usage);' in added
    assert "g_DebugEnabled" not in added


def test_the_helper_reads_only_non_negative_integers_and_never_throws():
    added = _added_text()
    assert "nlohmann::json::parse(body, nullptr, false)" in added
    assert "is_discarded()" in added
    assert "is_number_unsigned()" in added
