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


def test_off_is_sent_as_disabled_and_on_as_adaptive():
    added = "\n".join(line.decode() for line in _added_lines())
    assert 'request["thinking"] = { { "type", "disabled" } };' in added
    assert 'request["thinking"] = { { "type", "adaptive" } };' in added
    # adaptive is the default for "on"; the fixed budget only after a model rejected it.
    guard = added.index("if (AnthropicModelIn(g_adaptiveRejectedModels, cfg.model))")
    assert guard < added.index('{ "budget_tokens", budget }') < added.index('{ { "type", "adaptive" } }')


def test_rejections_are_learned_per_model_and_reset_on_config_reload():
    added = "\n".join(line.decode() for line in _added_lines())
    for name in ("g_disableRejectedModels", "g_adaptiveRejectedModels"):
        assert f"AnthropicNoteModel({name}, cfg.model)" in added
        assert f"{name}.clear();" in added
    # Both retries are gated on Anthropic and HTTP 400, and on what was sent.
    assert "if (!r.ok && anthropic && r.status == 400)" in added
    # Each attempt retries the shape it sent, even when a concurrent request learned the rejection first.
    assert "const bool sentAdaptive = anthropic && req.wanted &&" in added
    assert "const bool sentDisabled = anthropic && !req.wanted && AnthropicThinkingOff() &&" in added
    assert 'if (sentAdaptive && lower.find("adaptive")' in added
    # The Ollama-only effort-level retry no longer fires on Anthropic errors.
    assert "cfg.provider == OllamaProvider::Ollama &&" in added
    assert 'lower.find("disabled")' in added


def test_disabled_follows_off_or_the_latency_guard_and_other_requests_get_headroom():
    added = "\n".join(line.decode() for line in _added_lines())
    assert "OllamaThinkPolicy::Off ||\r\n" in added or "OllamaThinkPolicy::Off ||" in added
    assert "OllamaCapability_ThinkDisabledByLatency()" in added
    assert "else if (!sendDisabled)\r" in added or "else if (!sendDisabled)" in added
    assert "budget = kMinThinkingBudget + reasoningReserve;" in added
    assert "!AnthropicModelIn(g_disableRejectedModels, cfg.model);" in added
    # Older models fall back to a fixed budget once they reject adaptive.
    assert 'request["thinking"] = { { "type", "enabled" }, { "budget_tokens", budget } };' in added


def test_the_anthropic_retry_runs_before_the_ollama_effort_level_self_heal():
    text = PATCH.read_text()
    assert text.index("Anthropic thinking rejections") < text.index("Ollama would not take a string reasoning level")


def test_the_smoke_test_sends_the_patched_shapes():
    smoke = (Path(__file__).resolve().parents[1] / "ai-chat-smoke-test.sh").read_text()
    assert 'request["thinking"] = {"type": "disabled"}' in smoke
    assert 'request["thinking"] = {"type": "adaptive"}' in smoke
    assert 'request["max_tokens"] = 1024 + max(1024, 512)' in smoke
    assert 'request["max_tokens"] = 1024 + 1024 + 0' in smoke
    auto = smoke[smoke.index('elif think_mode == "auto":'):]
    assert 'request["temperature"] = 1.0' in auto[:auto.index('else:')]
    assert 'THINK_MODE=off' in smoke
    assert '.replace(key, "[key]")' in smoke
