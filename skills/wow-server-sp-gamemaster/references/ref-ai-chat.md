# AI Bot Chat Reference (mod-ollama-chat)

## Overview

[mod-ollama-chat](https://github.com/DustinHendrickson/mod-ollama-chat) (DustinHendrickson, branch `main`) is the fifth pinned upstream repo (`MOD_OLLAMA_CHAT_*` in `scripts/upstream-versions.env`, checkout `modules/mod-ollama-chat`). It runs inside the world server (no extra container) and lets playerbots answer and chat in character through **Claude Haiku 5.5** (`claude-haiku-5-5`) over the Anthropic Messages API (`OllamaChat.Provider = anthropic`; the module's name is historical, Ollama itself is not used).

- **Off by default.** A fresh install ships `AC_OLLAMA_CHAT_ENABLE: "0"` in `docker-compose.override.yml`: the module is built, its tables are created in `acore_characters` and its conf is seeded (`configs/modules/mod_ollama_chat.conf`), but it sends nothing. Note the module's own default (`mod_ollama_chat.conf.dist`) is `OllamaChat.Enable = 1`; the env var is what keeps it off.
- **Billed per request** to the owner's Anthropic account. The key lives only in a file the owner writes (see "Turning it on").
- **Privacy:** when it is on, the chat text of human players near a bot (what you say in `/say`, `/yell`, party, and to a named bot), plus the bot's and speaker's name, class, level, zone and surroundings, is sent to Anthropic to build each reply. Anyone playing on the server should know that.

## When Bots Talk

Only module defaults that matter here are listed; everything not in "Settings this server ships" below is the module default. Distances are game units (yards).

| Situation | Who answers | Settings |
|---|---|---|
| A human `/say`s (or `/yell`s) something without naming a bot | Each bot within 30 yd (`/yell`: 100 yd) rolls 90 %; **at most 2** answer | `PlayerReplyChance.Say = 90`, `MaxBotsToPick = 2`, `SayDistance = 30.0`, `YellDistance = 100.0`; paced by `Cooldown.PerBotSeconds = 45` / `Cooldown.PerScopeSeconds = 15` (module defaults, kept) |
| A human names a bot, or keeps talking to a bot that just answered | That bot at 95 %, without the pacing cooldowns | `DirectAddressReplyChance = 95`, `Cooldown.ConversationWindowSeconds = 180` |
| Party / raid chat | 90 %; a party of 5 or fewer counts as direct address (no pacing) | `PlayerReplyChance.Party = 90`, `Cooldown.DirectAddressGroupSize = 5` |
| Whispers | **Not answered** — a whisper to your own bot is a playerbot command | `EnableWhisperReplies = 0` (default, kept) |
| General / Trade / other custom channels, guild chat | General/Trade: 10 %, guild: 90 % per bot guildmate online (at most 2 answer); 95 % when a bot is named or already in conversation with you | `PlayerReplyChance.Channel = 10`, `PlayerReplyChance.Guild = 90` (installer; module defaults 60 / 70) |
| Unprompted chatter | Bots near a human start lines on their own | `EnableRandomChatter = 1` (human within 200 yd, `RandomChatterRealPlayerDistance`) |
| Reactions to kills, loot, level-ups, deaths, … | Bots near the event | `EnableEventChatter = 1` (human within 40 yd, `EventChatterRealPlayerDistance`) |
| Guild ambience and guild-event comments | Bots in a guild with a human online | `EnableGuildRandomAmbientChatter = 1`, `EnableGuildEventChatter = 1` |
| Bot-to-bot banter | Only while a human spoke in that channel within the last 120 s | `BotReplyChance.Say/Channel/Party/Guild = 10/3/25/5`, `BotConversation.RequireRecentHuman = 1`, `BotConversation.HumanWindowSeconds = 120` (defaults, kept) |

Also: lines that start with a playerbot command (`OllamaChat.BlacklistCommands`, e.g. `follow`, `stay`, `attack`) are never answered; bots do not reply or chatter in combat (`DisableRepliesInCombat = 1`); bots do not buff passers-by (`OllamaChat.Buff.Enable = 0` — mod-playerbots already buffs party members). With no human online every path above is idle, so it costs nothing.

mod-playerbots' canned chatter is silenced so it does not talk over the LLM: `Playerbots.EnableBroadcasts = 0`, `Playerbots.RandomBotTalk = 0`, `Playerbots.RandomBotSuggestDungeons = 0` (see `ref-conf-playerbots.md`).

## Settings This Server Ships

In the installer's `docker-compose.override.yml` heredoc (and, for a live server, added by the upgrade cutover with `ensure-override-blocks.sh`, missing lines only). Mirrored in `scripts/lib/ai-chat.sh` (`AI_CHAT_OVERRIDE_ENV`).

| Env var | Value | Module default | Why |
|---|---|---|---|
| `AC_OLLAMA_CHAT_ENABLE` | `0` | `1` | Ships off; turned on in `docker-compose.admin.yml` |
| `AC_OLLAMA_CHAT_PROVIDER` | `anthropic` | `ollama` | Native Claude request format |
| `AC_OLLAMA_CHAT_URL` | `https://api.anthropic.com/v1/messages` | local Ollama | Endpoint |
| `AC_OLLAMA_CHAT_MODEL` | `claude-haiku-5-5` | `llama3.2:1b` | Model |
| `AC_OLLAMA_CHAT_TEMPERATURE` | `1.0` | `0.8` | Haiku 5.5 rejects any other value: **every request would fail with HTTP 400** |
| `AC_OLLAMA_CHAT_THINK_MODE` | `off` | `auto` | With this repo's patch (`scripts/patches/mod-ollama-chat/0001-anthropic-thinking-follows-think-mode.patch`) `off` sends `thinking: {type: "disabled"}`: no hidden reasoning, so the whole 1024-token reply budget is the answer. `auto` sends no thinking field, so Claude Haiku 5.5 thinks by its own default (94 % of output tokens in the 2026-12-20 smoke test); the patch widens its reply budget to 2048 for that. `on` asks for adaptive thinking (a fixed thinking budget on Claude older than 4.6, learned from the first 400) with the same 2048 budget. Editable in Settings; Apply recreates the world server |
| `AC_OLLAMA_CHAT_PLAYER_REPLY_CHANCE_CHANNEL` | `10` | `60` | Occasional replies in General/Trade without naming a bot (named = always considered) |
| `AC_OLLAMA_CHAT_PLAYER_REPLY_CHANCE_GUILD` | `90` | `70` | Bot guildmates answer guild chat (1–2 per message, `MaxBotsToPick = 2`) |
| `AC_OLLAMA_CHAT_MAX_CONCURRENT_QUERIES` | `2` | `0` (unlimited) | Ignored while `WorkerThreads` > 0 (it is); kept for a WorkerThreads=0 setup |
| `AC_OLLAMA_CHAT_RATE_LIMIT_GLOBAL_PER_MINUTE` | `20` | `40` | Hard ceiling on bot messages (and spend) per minute |
| `AC_OLLAMA_CHAT_BUFF_ENABLE` | `0` | `1` | No buffing passers-by |
| `AC_OLLAMA_CHAT_ENABLE_WHISPER_REPLIES` | `1` | `0` | Bots answer whispers |
| `AC_OLLAMA_CHAT_DISABLE_REPLIES_IN_COMBAT` | `0` | `1` | A message to a fighting bot is dropped, not queued; answer anyway |
| `AC_OLLAMA_CHAT_BLACKLIST_COMMANDS` | 90 entries | ~250 entries | Case-sensitive **prefix** match: a message starting with an entry gets no AI reply (the bot still obeys the command). The dist list also holds everyday words (`who`, `do`, `go`, `help`, `talk`, …) that swallowed normal chat; the trimmed list keeps bot commands and addon prefixes |
| `AC_OLLAMA_CHAT_ENABLE_RPPERSONALITIES` | `1` | `0` | Each bot gets a stable random personality (stored in `mod_ollama_chat_personality`; kept across restarts) |
| `AC_OLLAMA_CHAT_WORKER_THREADS` | `2` | `4` | The real concurrency limit (2 requests at a time) |
| `AC_OLLAMA_CHAT_RANDOM_CHATTER_REAL_PLAYER_DISTANCE` | `80` | `200.0` | Ambient chatter only near a human (80 yd instead of 200) |
| `AC_OLLAMA_CHAT_NUM_PREDICT` | `256` | `0` | Caps billed output; replies are cut to `MaxReplyLength` (240 chars) anyway, never split |
| `AC_OLLAMA_CHAT_HTTP_TIMEOUT_SECONDS` | `30` | `120` | A stuck request frees its worker after 30 s |
| `AC_OLLAMA_CHAT_ENABLE_CHAT_BOT_SNAPSHOT_TEMPLATE` | `1` | `0` | Prompt carries the bot's situation (zone, group, target, …) |
| `AC_OLLAMA_CHAT_MAX_CONVERSATION_HISTORY` | `12` | `5` | Verbatim exchanges kept per bot and player |
| `AC_OLLAMA_CHAT_MEMORY_HISTORY_TOKEN_LIMIT` | `250` | `1500` | Condense history into long-term memories at ~250 tokens (≈ 5–10 exchanges). The default never triggers: 5 exchanges never reach 1500. Condensing clears the verbatim history; too low a value makes it happen every couple of lines |
| `AC_OLLAMA_CHAT_EVENT_TYPE_GOT_ITEM__CHANCE` | `25` | `65` | Fewer "nice loot" comments (fires on green items too). Double underscore is AC's real derivation of `EventTypeGotItem_Chance` |
| `AC_PLAYERBOTS_ENABLE_BROADCASTS` | `0` | `1` | Silence loot/quest/level-up announcements |
| `AC_PLAYERBOTS_RANDOM_BOT_TALK` | `0` | `1` | Silence canned say/yell/General/LFG lines |
| `AC_PLAYERBOTS_RANDOM_BOT_SUGGEST_DUNGEONS` | `0` | `1` | Silence dungeon suggestions |
| `AC_PLAYERBOTS_GUILD_REPLIES_RATE` | `0` | `100` | No canned guild replies (dead code in the pinned revision; belt and braces) |

Every `OllamaChat.*` key (about 330) is editable on the admin Settings page (source file `mod_ollama_chat`), except the two secret keys (`OllamaChat.ApiKey`, `OllamaChat.ApiKeyHeader`) and the three keys that decide where the key is sent (`OllamaChat.Url`, `OllamaChat.Provider`, `OllamaChat.VerifyCertificates`: shown read-only with "changes where the API key is sent; edit docker-compose.override.yml by hand", and Apply refuses them server-side). Change those three only by hand in `docker-compose.override.yml`, then recreate the world server.

## Cost

- Haiku 5.5: $0.10 per million input tokens, $0.50 per million output tokens (prompts up to 100K tokens). A reply is roughly 2,000 input + 150 visible output tokens ≈ **$0.28 per 1,000 replies**, plus the model's thinking tokens (billed as output; measure them with the smoke test below). Ambient chatter while playing adds an estimated $1–3 per month. Expected total: a few dollars a month for two players.
- **Spend cap: set a $10/month limit in the Anthropic Console** (console.anthropic.com → limits). Nothing in this repo enforces a dollar limit. When the cap is reached the API answers with an HTTP 400 naming the usage limit or the credit balance (sometimes 402 or 429), and the AI chat card and Check 28 show `spend limit or rate limit`.
- Levers in the admin Settings page, cheapest first to give up: `OllamaChat.EnableRandomChatter = 0`; then `EnableGuildRandomAmbientChatter = 0` and `EnableGuildEventChatter = 0`; then `EnableEventChatter = 0`; then a lower `OllamaChat.RateLimit.GlobalPerMinute`. If `/say` feels crowded: lower `PlayerReplyChance.Say` or set `MaxBotsToPick = 1`. Each change is an Apply (world-server restart).
- Watch usage in the Console for the first week. The dashboard's AI Chat card shows a running estimate of this month's cost (see below).

## Turning It On

1. **Anthropic Console:** create an API key for this server and set the monthly spend limit ($10).
2. **Key file** — as the install user (the one that owns the stack and runs `docker compose`), **not with `sudo`**:
   ```bash
   mkdir -p -m 700 /opt/stacks/azerothcore/secrets     # the installer/cutover already created it
   (umask 077 && nano /opt/stacks/azerothcore/secrets/ollama-chat.env)
   chmod 600 /opt/stacks/azerothcore/secrets/ollama-chat.env
   ```
   Content, **one line, no quotes, no spaces**: `AC_OLLAMA_CHAT_API_KEY=<key>` (blank and `#` lines are allowed, nothing else). Compose parses this file for every stack command, also while the chat is off: a quote, a space or a second variable makes **every** `docker compose` command of the stack fail (Start, Restart, Apply, the boot unit), and on an unterminated quote Compose prints the value in its error. The repo's scripts and the admin redact that, and upgrade preflight, Check 28, the admin card and the installer's last screen flag such a file (they match line shapes only, never print a line). Requirements: file mode 600, owned by you, dir `secrets/` mode 700. Compose reads this file as you for **every** stack command (also the boot unit's): a root-owned or unreadable file makes all of them fail. A missing file is fine (`required: false`). Keep your own copy of the key: it is never in a backup.
3. *(Optional, billed)* run the smoke test below.
4. **Switch it on** — one of:
   - **Admin Settings:** search `OllamaChat.Enable`, set `1`, **Apply**. That writes `AC_OLLAMA_CHAT_ENABLE=1` to `docker-compose.admin.yml` and restarts the world server; the restart recreates the container, which then reads the key file.
   - **During the upgrade cutover that adds the module:** `./scripts/upgrade-azerothcore.sh cutover --previous-repo-rev REV --pin AC_OLLAMA_CHAT_ENABLE=1 …` (rehearse with the same `--pin` set). With that pin the preflight FAILs unless the key file exists, is readable, is owned by you, has mode 600 and sits in a mode-700 `secrets/`. The rehearsal never gets the key.
5. **Check:** talk to a bot in party chat; the dashboard's AI Chat card should show `ON` and, within a minute, a non-zero cost estimate (needs the usage patch, see the AI Chat card section). In-game (GM account) or on the console: `.ollama status` (`ollama status` on the console) shows the provider, model, whether a key is set (never the key), HTTPS support, queue and the last error.

**Changing the key** (rotation): edit the file, then press **Restart** on the dashboard (or `cd /opt/stacks/azerothcore && docker compose up -d ac-worldserver`). Compose sees the changed environment and recreates the world server with the new key.

## Turning It Off

- **Admin Settings:** `OllamaChat.Enable = 0` → **Apply**. With `Enable = 0` the module makes no API call at all (not even its startup probe). Clearing the admin value instead falls back to the installer's `0`.
- To stop all use of the key: also delete the key file and revoke the key in the Anthropic Console.
- To keep it on but quieter or cheaper: use the levers in "Cost".

## Smoke Test (owner-run, billed)

```bash
./scripts/ai-chat-smoke-test.sh [--key-file FILE] [--model ID] [--count N] [--think-mode off|auto|on] [--yes]
# default key file /opt/stacks/azerothcore/secrets/ollama-chat.env, model claude-haiku-5-5, 10 requests (1–50)
```

- Sends N real, **billed** requests (default 10, well under $0.01; it asks `Type yes` first unless `--yes`) with the patched module's exact request shape for the chosen ThinkMode (default `off`: `max_tokens` 1024, one user message, `temperature` 1.0, `thinking: {type: "disabled"}`; `auto`: no thinking field and `max_tokens` 2048; `on`: adaptive thinking, `max_tokens` 2048, no temperature) and two prompts built from the module's own templates. It never touches the AzerothCore stack. Only the owner runs it — an assistant never does, because it is billed and needs the key.
- The key is read from the key file by Python; it is never on a command line and never printed.
- Output per request: HTTP status, input/output tokens, visible reply length, `thinking=yes|no` (the response carried a thinking block), `empty=YES|no`, stop reason. Summary: answered N/N, empty replies, replies with thinking, total output tokens and, only when some response carried thinking, a rough `estimated thinking share of output tokens` (visible text at ~4 characters per token, which undercounts short chat lines: the 2026-12-20 run with `off` showed 52 % with no thinking at all). With `off` expect `thinking=no` on every line and about 25–40 output tokens per reply.
- Exit code: 0 = every request answered with text; 1 = any failure or empty reply; 2 = usage error or cancelled.
- **Thinking:** the first run (2026-12-20, before the patch, `auto` shape) measured 94 % of output tokens on hidden thinking, so this repo ships a local patch that sends `thinking: {type: "disabled"}` under `ThinkMode = off`. A run with the default `--think-mode off` should show a share near 0 %. Before switching `OllamaChat.Model`, run `--model <id> --think-mode off --count 1`: a 400 that names thinking means that model cannot turn thinking off (the module then learns it and sends no thinking field for that model). A 401 means the key is wrong; a 400 usually means a wrong model id.

## Dashboard: AI Chat Card

Read-only card next to the others on the dashboard (refreshes every 60 s): a status badge, this month's **estimated** cost and the time of the last update. It reads the current boot's `Server.log`: the module logs every failure to `module.ollamachat`, which on this server goes to the console and `Server.log` only, **never `Errors.log`** — so the Errors banner and Check 16 stay green while every bot is silent. This card (and Check 28) is where a chat failure shows.

| Badge | Bottom line | Meaning |
|---|---|---|
| `ON` (green) | `Updated <HH:MM UTC>` | Enabled, no failure lines this boot. The module logs no success line, so this does not prove a reply was sent |
| `ON` (green) | `<N> failures earlier · updated …` (amber) | The last failure is over 15 minutes old; it may have recovered. Hover the line for the time and reason |
| `ERROR` (red) | `<reason> · updated …` | Last failure under 15 minutes old, or the reason is `key rejected` / `no HTTPS support in this build` (those never recover by themselves). Hover for the time |
| `ERROR` (red) | `Key file unusable — fix it (one line, no quotes, no spaces)` | `secrets/ollama-chat.env` exists but is unreadable or not exactly one `AC_OLLAMA_CHAT_API_KEY=<key>` line: every Start, Restart and Apply fails until it is fixed (shown even when chat is off; only line shapes are checked, nothing is kept or shown) |
| `ERROR` (red) | `Key file missing · updated …` | Enabled, but `secrets/ollama-chat.env` does not exist |
| `OFF` (grey) | `Updated …` | `OllamaChat.Enable = 0` |
| `OFF` (grey) | `World server not running · updated …` | Press Start |
| `OFF` (grey) | `Not installed` | No `modules/mod-ollama-chat` |
| `UNKNOWN` (grey) | the reason | Docker could not be asked, or `Server.log` is missing/unreadable |

The reason may carry an HTTP status, e.g. `key rejected, HTTP 401`. Failure counts reset at every world-server start (the card ignores `Server.log` until the new boot has written it). Times are when the admin saw the line (`Server.log` has no timestamps here); after an admin restart the failure tooltip says the time is approximate. The update time gets a date when it is not from today (the card stops updating while the world server is down). Raw log lines are never shown (a provider message is untrusted text): only the reason, count and status.

**Cost estimate (`≈ $3.42 this month · est.`).** A local module patch (`scripts/patches/mod-ollama-chat/0002-log-anthropic-token-usage.patch`) logs one line per billed Anthropic response — `[Ollama Chat] Usage (model <id>): input N, output N, cache write N, cache read N.` — and the admin adds those token counts up per UTC month in `azerothcore-admin/data/ai-chat-usage.json`, then prices them at list prices (`PRICES` in `app/services/ai_chat_usage.py`; Haiku 5.5: $0.10 / $0.50 per million input / output tokens). It counts only this server's chat traffic, makes no call to Anthropic and needs no extra key. Hover the amount for the basis, the date counting started and the number of requests. It is an estimate, not the bill: discounts and credits are unknown here, the usage logged in the last minute before a Stop or Restart is not read (the next boot clears `Server.log`), and a model missing from the price table is not priced (the amount gets a `+`). The Anthropic Console has the exact figure. `< $0.01` means a tiny non-zero amount; `—` means the estimate could not be read. If the admin cannot save the usage file the card adds a muted note.

A reply that comes back empty (all thinking, no `[Ollama Chat]` line) cannot be counted: the bot just stays silent. With `ThinkMode = off` (shipped) Claude does not think, so this should not happen; under `auto`/`on` the smoke test (`--think-mode auto|on`) is how it is caught.

### Failure reasons and what to do

| Reason | Cause | What to do |
|---|---|---|
| `key rejected` | HTTP 401/403, or the module's `The provider rejected the credentials` line | The key is wrong, revoked or disabled. Create a new key in the Console, write it to the key file (check there is no stray quote or space), Restart |
| `spend limit or rate limit` | HTTP 402, HTTP 429, or a 400 whose message names a usage limit or the credit balance: the Console monthly spend limit is reached, credits ran out, or Anthropic's rate limit (the module retries a 429 twice, up to 15 s) | Check Usage/Limits in the Console. Raise the limit or wait for the next month; if it is the rate limit, lower `RateLimit.GlobalPerMinute` / turn ambient chatter off |
| `Anthropic unavailable` | HTTP 5xx (529 = overloaded) | Nothing to fix locally; wait (status.anthropic.com). Turns amber after 15 min without new failures |
| `request rejected` | Any other 4xx: usually a setting (Temperature not `1.0`, wrong model id or URL; a model that cannot think under `ThinkMode = on` is retried without thinking) | Compare the `OllamaChat.*` values in Settings with "Settings this server ships"; check billing/credits in the Console; the smoke test shows the status for the shipped shape |
| `no HTTPS support in this build` | The world server was compiled without OpenSSL, so no `https://` request can be made | Not fixable in Settings. The upgrade's `stage` refuses such a build; rebuild the world server with OpenSSL (`libssl-dev` in the build) and report it |
| `network error` | Connection, DNS, TLS or timeout errors, and the module's worker/delivery exceptions | Check the server's internet access (`curl -sI https://api.anthropic.com` from the host), DNS and firewall. Short blips recover by themselves |
| `no answer (all thinking)` | The model spent the whole reply on thinking and returned no text | Occasional: harmless. Frequent: check that `OllamaChat.ThinkMode` is `off` in Settings (the shipped value); `auto`/`on` let Claude think |
| `other` | A failure line the classifier does not know | Read the `[Ollama Chat]` lines in `Server.log` (below) |

## Verifier Check 28 (INFO only)

`verify-azerothcore.sh` prints one status line and, when the module is installed, one key-file line. They are `[INFO]`, **never FAIL** (an Anthropic outage must not fail a verify, because the admin redeploy rolls back when its verifier fails):

```
[INFO] AI chat: not installed
[INFO] AI chat: status unknown (world server not running)
[INFO] AI chat: off
[INFO] AI chat: on, key file missing
[INFO] AI chat: status unknown (Server.log unreadable)
[INFO] AI chat: on, no failures this boot
[INFO] AI chat: on, 3 failures this boot, last: key rejected (HTTP 401)
[INFO] AI chat key file: ok (mode 600, owner <user>, secrets/ 700, one key line)
[INFO] AI chat key file: needs attention: mode 644 (want 600)
[INFO] AI chat key file: needs attention: line 1 is malformed (want one line AC_OLLAMA_CHAT_API_KEY=<key>: no quotes, no spaces); …
[INFO] AI chat key file: absent; secrets/ mode 755 (want 700)
```

The key-file line uses `test`/`stat` and a line-shape match (counts and line numbers, never a line's text). Run the verifier as the install user: the owner check compares the file's owner with the user running it. "not readable by <user>" or a malformed line means every `docker compose` command of the stack fails — fix that first. `upgrade-azerothcore.sh preflight` FAILs on such a file even without an Enable pin.

## Troubleshooting

**Bots silent with `OllamaChat.Enable = 1`:**
1. Look at the AI Chat card (or the Check 28 line). A reason → use the table above.
2. Read the module's lines in the current boot's log (they may contain a provider message; read them, don't paste them anywhere public):
   ```bash
   grep -a '\[Ollama Chat\]' /opt/stacks/azerothcore/logs/Server.log | tail -20
   ```
3. Key file: `ls -l /opt/stacks/azerothcore/secrets/` — `-rw-------` owned by you, dir `drwx------`. Is the key in the container? Check by name only, never print the value:
   ```bash
   docker exec ac-worldserver env | grep -c '^AC_OLLAMA_CHAT_API_KEY='   # 1 = set
   ```
   0 → the container was started before the file existed: Restart from the dashboard.
4. Is it really on? `docker exec ac-worldserver env | grep '^AC_OLLAMA_CHAT_ENABLE='` (admin Settings value wins over `override.yml`).
5. Card green but nobody answers: check where you talk (whispers and General/guild are not answered unless a bot is named), distance (30 yd for `/say`), combat, and `.ollama status` (`why replies were suppressed`, queue, last error). Empty replies (all thinking) leave no line: run the smoke test.

**Key rejected** → rotate the key in the Console (see "Changing the key").

**Rate limited / out of credit** → Console usage, limits and billing; the levers in "Cost".

**No HTTPS build** → see the table; not a Settings problem.

**Every `docker compose` command fails with a permission error on `secrets/ollama-chat.env`** → the file exists but is not readable by you (often created with `sudo`): `sudo chown $USER: /opt/stacks/azerothcore/secrets/ollama-chat.env && chmod 600 …`.

**Every `docker compose` command fails with `failed to read …/ollama-chat.env: line N: …`** → the file is malformed (a quote, a space, `export`, a second variable, Windows line endings). Rewrite it as one line `AC_OLLAMA_CHAT_API_KEY=<key>`, no quotes, no spaces. If the error was printed somewhere unredacted (e.g. a `docker compose` you typed yourself), treat the key as exposed and rotate it.

**After a restore onto a new machine:** archives never contain the key, but `docker-compose.admin.yml` may still say `Enable = 1`. `restore-azerothcore.sh` notes `AI chat key file missing: create secrets/ollama-chat.env (mode 600) before enabling chat`, and the card shows `Key file missing` until you write the file and Restart.

**Other providers:** the module also speaks the OpenAI format (e.g. Mistral). A switch would be `OllamaChat.Provider = openai`, that provider's URL and model, and its own key in the same key file; it is **not verified** on this server.

## What Is Never Done

- The key is never in a backup archive (and therefore never in Proton Drive): `backup.sh` stages named items only, and drops any staged `secrets`/`ollama-chat.env` path unread.
- The key is never in `docker-compose.admin.yml`: Settings shows `OllamaChat.ApiKey`/`OllamaChat.ApiKeyHeader` only as `(set, hidden)` / `(not set)` and refuses to edit them, and Apply refuses while `admin.yml` holds `AC_OLLAMA_CHAT_API_KEY*` ("remove it by hand"). A restored overlay holding them is rejected.
- The key is never printed: no repo script, verifier line or admin page reads or shows it (scripts check the file with `test`/`stat` and a line-shape match that yields counts and line numbers only; the admin card does the same shape scan in Python and keeps nothing; the smoke test reads it inside Python). The module itself never logs it. Every `docker compose` error the scripts or the admin show passes a redactor first (`redact_secrets`), because Compose quotes a value it cannot parse.
- The rehearsal never gets the key. It does check the module set itself up: its `mod_ollama_chat_*` tables exist in the restored `acore_characters`, and the candidate logged `[Ollama Chat] Config loaded: Enabled = …` (`true` when the rehearsal's settings turn chat on). With Enable on and no key it also logs a warning that `OllamaChat.ApiKey is empty` — expected there, and no request is sent (a rehearsal has no player chat).
- Don't run `docker compose config` and share its output, or `docker exec ac-worldserver env` without a filter: both include the key once it is set.
