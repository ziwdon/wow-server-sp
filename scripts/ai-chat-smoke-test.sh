#!/bin/bash
set -euo pipefail

# ============================================================================
# ai-chat-smoke-test.sh
# ----------------------------------------------------------------------------
# Owner-run, BILLED check of the AI chat key and model before AI chat is
# switched on. Sends N requests (default 10, well under $0.01 in total) to the
# Anthropic Messages API with the exact body shape mod-ollama-chat (with this
# repo's patch scripts/patches/mod-ollama-chat/0001-*) sends for provider
# "anthropic" under the chosen OllamaChat.ThinkMode (model, one user message,
# stream false), using two prompts built from the module's default
# ChatPromptTemplate and RandomChatterPromptTemplate:
#   off  (this server's setting): max_tokens 1024, temperature 1.0,
#        thinking {type: "disabled"}
#   auto: max_tokens 1024 + 1024 = 2048, temperature 1.0, no thinking field
#        (the model's own default; Claude Haiku 5.5 then thinks)
#   on:  max_tokens 1024 + max(1024, ReasoningTokenReserve 512) = 2048,
#        thinking {type: "adaptive"}, no temperature
#
# It prints, per request, only: HTTP status, input/output tokens, visible reply
# length, whether the response carried a thinking block and whether the reply
# was empty (on an HTTP error: Anthropic's error
# type and up to 160 characters of its message, with the key and control
# characters removed). Then a summary: how many replies were empty and how
# many responses carried a thinking block; only when some did, a rough share
# of output tokens spent on thinking (output tokens not accounted for by the
# visible text at ~4 characters per token, which undercounts short chat lines).
# With ThinkMode off the second run (2026-12-20, after the patch) had 329
# output tokens for 10 replies against 2565 before.
# The first run (2026-12-20, auto shape, before the patch) measured a 94 %
# thinking share, which is why ThinkMode = off is now sent explicitly.
#
# The key is read from the key file by Python (never `source`d, never on a
# command line, never printed). Nothing touches the AzerothCore stack.
#
# Usage:
#   ai-chat-smoke-test.sh [--key-file FILE] [--model ID] [--count N]
#                         [--think-mode off|auto|on] [--yes]
#   Default think mode: off.
#   Default key file: /opt/stacks/azerothcore/secrets/ollama-chat.env
#   (line: AC_OLLAMA_CHAT_API_KEY=<key>). --yes skips the cost prompt.
# Exit: 0 all requests answered with text, 1 any failure/empty reply, 2 usage.
# ============================================================================

KEY_FILE="/opt/stacks/azerothcore/secrets/ollama-chat.env"
MODEL="claude-haiku-5-5"
COUNT=10
THINK_MODE=off
YES=false

while [ $# -gt 0 ]; do
    case "$1" in
        --key-file) KEY_FILE="${2:?}"; shift 2 ;;
        --model) MODEL="${2:?}"; shift 2 ;;
        --count) COUNT="${2:?}"; shift 2 ;;
        --think-mode) THINK_MODE="${2:?}"; shift 2 ;;
        --yes) YES=true; shift ;;
        -h|--help) sed -n '/^# Usage:/,/^# Exit:/p' "${BASH_SOURCE[0]}" | sed 's/^# \{0,1\}//'; exit 0 ;;
        *) echo "Unknown argument: $1" >&2; exit 2 ;;
    esac
done
case "$COUNT" in ''|*[!0-9]*) echo "ERROR: --count must be a number" >&2; exit 2 ;; esac
if [ "$COUNT" -lt 1 ] || [ "$COUNT" -gt 50 ]; then echo "ERROR: --count must be 1-50" >&2; exit 2; fi
case "$THINK_MODE" in off|auto|on) ;; *) echo "ERROR: --think-mode must be off, auto or on" >&2; exit 2 ;; esac
[ -r "$KEY_FILE" ] || { echo "ERROR: key file not readable: $KEY_FILE" >&2; exit 2; }

if [ "$YES" != true ]; then
    echo "This sends $COUNT billed requests to the Anthropic API (model $MODEL, think mode $THINK_MODE, under \$0.10)."
    read -r -p "Type yes to continue: " answer
    [ "$answer" = yes ] || { echo "Cancelled."; exit 2; }
fi

python3 -I - "$KEY_FILE" "$MODEL" "$COUNT" "$THINK_MODE" <<'PY'
import json
import sys
import urllib.error
import urllib.request

key_file, model, count, think_mode = sys.argv[1], sys.argv[2], int(sys.argv[3]), sys.argv[4]
key = ""
for line in open(key_file, encoding="utf-8"):
    line = line.strip()
    if line.startswith("AC_OLLAMA_CHAT_API_KEY="):
        key = line.split("=", 1)[1].strip().strip("'\"")
if not key:
    print("ERROR: no AC_OLLAMA_CHAT_API_KEY= line in the key file", file=sys.stderr)
    raise SystemExit(2)

PROMPTS = [
    ("party reply",
     "You're a WoW player familiar with 3.3.5 version of the game and before. Name: Uynya, Level: 42 Hunter, "
     "MAKE SURE YOU RESPOND USING YOUR PERSONALITY, WHICH IS: Cheerful: upbeat and friendly. "
     "A level 40 Priest named Ziwdon said: 'anyone know where the Scarlet Monastery entrance is?'. "
     "Reply naturally in under 15 words, as a player typing in party chat."),
    ("random chatter",
     "You are a World of Warcraft player. Name: Brakk, Level: 23 Warrior, Orc male, Spec: tank, Faction: Horde. "
     "Location: The Crossroads, Zone: The Barrens, Map: Kalimdor. MAKE SURE YOU RESPOND USING YOUR PERSONALITY, "
     "WHICH IS: Grumpy: short-tempered veteran. Reply casually in under 15 words, as something you'd say in /say."),
]

failures = empty = thought = 0
out_total = visible_tokens = 0
for i in range(count):
    label, prompt = PROMPTS[i % len(PROMPTS)]
    request = {"model": model, "max_tokens": 1024, "stream": False,
               "messages": [{"role": "user", "content": prompt}]}
    if think_mode == "on":
        request["max_tokens"] = 1024 + max(1024, 512)
        request["thinking"] = {"type": "adaptive"}
    elif think_mode == "auto":
        request["max_tokens"] = 1024 + 1024 + 0  # no field: budget 1024 + ReasoningTokenReserve (0, not probed)
        request["temperature"] = 1.0
    else:
        if think_mode == "off":
            request["thinking"] = {"type": "disabled"}
        request["temperature"] = 1.0
    body = json.dumps(request).encode()
    req = urllib.request.Request("https://api.anthropic.com/v1/messages", data=body, method="POST", headers={
        "content-type": "application/json", "anthropic-version": "2023-06-01", "x-api-key": key})
    try:
        with urllib.request.urlopen(req, timeout=60) as resp:
            status, data = resp.status, json.loads(resp.read())
    except urllib.error.HTTPError as e:
        failures += 1
        try:
            err = json.loads(e.read()).get("error", {})
            text = str(err.get("message", "")).replace(key, "[key]")
            text = "".join(c if c.isprintable() else " " for c in text)[:160]
            msg = f"{err.get('type', '')}: {text}"
        except Exception:
            msg = ""
        print(f"{i + 1:2d} {label:15s} HTTP {e.code} {msg}")
        continue
    except Exception as e:  # network
        failures += 1
        print(f"{i + 1:2d} {label:15s} network error: {type(e).__name__}")
        continue
    blocks = data.get("content", [])
    text = "".join(b.get("text", "") for b in blocks if b.get("type") == "text").strip()
    thinking_block = any(b.get("type") in ("thinking", "redacted_thinking") for b in blocks)
    thought += 1 if thinking_block else 0
    usage = data.get("usage", {})
    out = int(usage.get("output_tokens", 0))
    out_total += out
    visible_tokens += max(1, len(text) // 4) if text else 0
    if not text:
        empty += 1
    print(f"{i + 1:2d} {label:15s} HTTP {status} in={usage.get('input_tokens')} out={out} "
          f"visible_chars={len(text)} thinking={'yes' if thinking_block else 'no'} "
          f"empty={'YES' if not text else 'no'} stop={data.get('stop_reason')}")

answered = count - failures
print()
print(f"answered {answered}/{count}, empty replies {empty}, replies with thinking {thought}, "
      f"output tokens {out_total}")
if out_total and thought:
    # Rough: visible text at ~4 characters per token undercounts short chat
    # lines (about 2 characters per token), so it is shown only when the
    # responses really carried thinking blocks.
    thinking = max(0, out_total - visible_tokens)
    print(f"estimated thinking share of output tokens: {100 * thinking // out_total}% (rough)")
raise SystemExit(0 if failures == 0 and empty == 0 else 1)
PY
