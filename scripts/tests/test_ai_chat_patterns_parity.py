"""The admin's AI chat card and verify-azerothcore.sh Check 28 must classify failures alike."""

import importlib.util
import re
import subprocess
import sys
from datetime import datetime, timezone
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
VERIFY = ROOT / "scripts" / "verify-azerothcore.sh"
AI_CHAT_PY = ROOT / "wow-server-sp-admin" / "app" / "services" / "ai_chat_status.py"
SAMPLES_FILE = ROOT / "wow-server-sp-admin" / "tests" / "data" / "ai_chat_samples.tsv"


def _module():
    # ai_chat_status imports app.services.ai_chat_usage (stdlib only; app/ has empty __init__s)
    if str(ROOT / "wow-server-sp-admin") not in sys.path:
        sys.path.insert(0, str(ROOT / "wow-server-sp-admin"))
    spec = importlib.util.spec_from_file_location("ai_chat_status_under_test", AI_CHAT_PY)
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module  # dataclasses resolve annotations through sys.modules
    spec.loader.exec_module(module)
    return module


ACS = _module()


def _samples():
    rows = []
    for raw in SAMPLES_FILE.read_text().splitlines():
        if raw and not raw.startswith("#"):
            rows.append(raw.split("\t", 2)[2])
    return rows


SAMPLES = _samples()


def _bash_block() -> str:
    text = VERIFY.read_text()
    block = re.search(r"^# >>> ai-chat-classifier\n(.*?)^# <<< ai-chat-classifier$", text, re.M | re.S)
    assert block, "ai-chat-classifier block not found in verify-azerothcore.sh"
    return block.group(1)


def _bash_entries():
    block = re.search(r"^AI_CHAT_FAILURE_PATTERNS=\(\n(.*?)^\)$", _bash_block(), re.M | re.S)
    assert block, "AI_CHAT_FAILURE_PATTERNS array not found in verify-azerothcore.sh"
    entries = []
    for raw in block.group(1).splitlines():
        raw = raw.strip()
        if not raw or raw.startswith("#"):
            continue
        assert raw.startswith("'") and raw.endswith("'") and raw.count("'") == 2, raw
        key, _, pattern = raw[1:-1].partition("|")
        entries.append((key, pattern))
    return entries


def _bash_reasons():
    block = re.search(r"^AI_CHAT_REASONS=\(\n(.*?)^\)$", _bash_block(), re.M | re.S)
    assert block
    return [line.strip().strip("'") for line in block.group(1).splitlines() if line.strip()]


def _run_bash(driver: str, stdin: str) -> str:
    result = subprocess.run(
        ["bash", "-c", _bash_block() + "\n" + driver],
        input=stdin,
        capture_output=True,
        text=True,
        check=True,
    )
    return result.stdout


def _python_last_event(lines, tmp_path):
    log_file = tmp_path / "Server.log"
    log_file.write_text("".join(line + "\n" for line in lines))
    scanner = ACS.AiChatScanner(log_file, now=lambda: datetime(2026, 12, 20, tzinfo=timezone.utc))
    scanner.tick("boot")
    status = scanner.snapshot(enabled=True, installed=True, running=True, key_present=True)
    if status.count == 0:
        return 0, None
    return status.count, f"{status.last_reason}|{'' if status.last_status is None else status.last_status}"


def test_dashboard_and_verifier_share_the_same_patterns_and_reasons():
    assert _bash_entries() == ACS.AI_CHAT_FAILURE_PATTERNS
    assert _bash_reasons() == list(ACS.REASONS)


def test_each_pattern_matches_the_same_lines_in_grep_and_python():
    for key, pattern in ACS.AI_CHAT_FAILURE_PATTERNS:
        result = subprocess.run(
            ["grep", "-a", "-E", "-e", pattern],
            input="\n".join(SAMPLES) + "\n",
            capture_output=True,
            text=True,
        )
        assert result.returncode in (0, 1), result.stderr
        grep_hits = result.stdout.splitlines()
        python_hits = [line for line in SAMPLES if re.search(pattern, line)]
        assert grep_hits == python_hits, key
        assert python_hits, f"{key} matches none of the samples"


def test_event_grep_count_equals_the_python_event_count():
    event_args = []
    for key, pattern in ACS.AI_CHAT_FAILURE_PATTERNS:
        if key in ACS.EVENT_KINDS:
            event_args += ["-e", pattern]
    result = subprocess.run(
        ["grep", "-a", "-c", "-E", *event_args],
        input="\n".join(SAMPLES) + "\n",
        capture_output=True,
        text=True,
    )
    python_count = sum(1 for line in SAMPLES if ACS.line_kind(line) in ACS.EVENT_KINDS)
    assert int(result.stdout.strip()) == python_count


def test_bash_and_python_classify_every_sample_line_alike():
    driver = (
        'while IFS= read -r line; do '
        'if kind="$(ai_chat_kind "$line")"; then '
        'printf "%s\\t%s\\n" "$kind" "$(ai_chat_classify "$kind" "$line")"; '
        'else printf -- "-\\t-\\n"; fi; done'
    )
    out = _run_bash(driver, "\n".join(SAMPLES) + "\n").splitlines()
    assert len(out) == len(SAMPLES)
    for line, bash_row in zip(SAMPLES, out):
        kind = ACS.line_kind(line)
        cls = ACS.classify(line)
        expected = "-\t-" if cls is None else f"{kind}\t{cls[0]}|{'' if cls[1] is None else cls[1]}"
        assert bash_row == expected, line


GEN_401 = "[Ollama Chat] Generation failed (model 'claude-haiku-5-5', 812ms): HTTP 401: invalid x-api-key"
CRED = "[Ollama Chat] The provider rejected the credentials (HTTP 401). Check that OllamaChat.ApiKey is valid."
GEN_429 = "[Ollama Chat] Generation failed (model 'claude-haiku-5-5', 140ms): HTTP 429: slow down"
POST = "[Ollama Chat] HTTP POST to api.anthropic.com:443/v1/messages failed: Could not establish connection"
GEN_CONN = "[Ollama Chat] Generation failed (model 'claude-haiku-5-5', 10004ms): Could not establish connection"
EXC = "[Ollama Chat] HTTP client exception: std::bad_alloc"
GEN_ALLOC = "[Ollama Chat] Generation failed (model 'claude-haiku-5-5', 3ms): std::bad_alloc"
NOSSL = "[Ollama Chat] HTTPS requested but the module was built without OpenSSL support."
GEN_NOSSL = (
    "[Ollama Chat] Generation failed (model 'claude-haiku-5-5', 0ms): "
    "HTTPS requested but the module was built without OpenSSL support."
)
REASONING = "[Ollama Chat] Model 'claude-haiku-5-5' returned 9 characters of reasoning and no answer. NumPredict=0"


@pytest.mark.parametrize(
    "lines",
    [
        [GEN_401, CRED],
        [GEN_429, POST, CRED],
        [POST, GEN_CONN],
        [EXC, GEN_ALLOC],
        [NOSSL, GEN_NOSSL],
        [GEN_401, CRED, GEN_429, GEN_429, REASONING],
        [REASONING, POST],
        [CRED, GEN_429],
        [GEN_ALLOC],
    ],
)
def test_bash_and_python_agree_on_the_last_event(tmp_path, lines):
    count, last = _python_last_event(lines, tmp_path)
    assert count >= 1
    bash_last = _run_bash("ai_chat_last_event", "\n".join(lines) + "\n").strip()
    assert bash_last == last
