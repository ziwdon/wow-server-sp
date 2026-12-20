# AzerothCore Single Player Server + Web Admin

A Docker-based AzerothCore installer for solo or small-group play, with AI bots to fill the world, an active auction house, and per-character expansion progression. Includes a web admin UI for managing and tuning the server.

Clients connect over [Tailscale](https://tailscale.com) — a personal VPN that lets you reach the server without exposing any port to the internet. Optionally, clients on the server's own LAN can also connect directly (the installer's *LAN IP* prompt).

## What's in the box

**Installer** (`scripts/`)
- Single bash script — handles everything from Docker setup to first server boot
- Phase-based checkpointing: auto-resumes after failures, reboots, or SSH disconnects

**Mods**
- [`mod-playerbots`](https://github.com/liyunfan1223/mod-playerbots) — fill the world with AI players that level, quest, trade, and group
- [`mod-ah-bot-plus`](https://github.com/ZhengPeiRu21/mod-ah-bot-plus) — keep the auction house stocked and buying
- [`mod-individual-progression`](https://github.com/ZhengPeiRu21/mod-individual-progression) — per-character expansion gating (Vanilla → TBC → WotLK)
- [`mod-ollama-chat`](https://github.com/DustinHendrickson/mod-ollama-chat) — bots answer and chat in character through Claude Haiku (Anthropic API, billed to your own account). Installed but **off by default**; see *AI bot chat* below

**Web admin** (`wow-server-sp-admin/`)
- Dashboard — live server status, player/bot counts, uptime, log viewer, and Start / Stop / Restart with a live SSE progress log; an AI Chat card shows whether bot chat is working or failing (and why)
- Players — who is online, with per-character stats
- Stats — top characters by level, kills, and playtime
- Settings — browse, edit, and apply any of the ~2 350 server config keys; live apply + rollback
- Backups — trigger manual backups, browse archives, and restore from any snapshot
- Cloud backup (optional) — copy new backup archives to a folder in your own Proton Drive; the session is encrypted and sealed to the server's TPM
- Progression — unlock expansion content per character — manually advance characters through Classic, TBC, and WotLK

**AI assistant skill** (`skills/wow-server-sp-gamemaster/`)
- Installable skill that gives an AI assistant deep knowledge of this stack
- Covers GM commands, playerbot control, raid strategies, AH bot, individual progression, AI bot chat, admin app, and troubleshooting

## Prerequisites

- Ubuntu 22.04 LTS, ~50 GB free under `/opt`, `sudo` rights
- Internet access (apt, GitHub, Docker Hub, Tailscale)
- A [Tailscale](https://tailscale.com) account

Missing packages, Docker, and Tailscale are installed automatically by the script.

## Install

```bash
git clone https://github.com/ziwdon/wow-server-sp ~/wow-server-sp
cd ~/wow-server-sp
chmod +x scripts/*.sh
./scripts/install-azerothcore.sh
```

Run as your normal user — **do not use `sudo`**. The script calls `sudo` internally where needed.

> **Heads up:** the install includes 3 manual pauses — Tailscale authentication, account creation via the worldserver console, and AH bot character setup. The script guides you through each one.

The phase `0.0` preflight refuses to continue with less than 25 GiB free on `/opt`, and asks for confirmation from 25 GiB through less than 50 GiB. It also asks for confirmation if the selected MySQL InnoDB buffer pool is more than half of physical RAM. In noninteractive runs, either warning fails safely; use `--allow-capacity-warnings` only when you have reviewed the host capacity and intentionally accept the risk.

## Admin

Install the web admin after the server is running:

```bash
./wow-server-sp-admin/scripts/install-azerothcore-admin.sh
```

Then open `http://<tailscale-ip>:8765` in a browser.

To also reach it from your LAN without Tailscale, install with `LAN_IP=<server-lan-ip>` (or add `LAN_IP=<ip>` to `/opt/stacks/azerothcore-admin/.env` and run the admin redeploy script). The admin has no login, so anyone on that network gets full control. The game server is LAN-reachable only if its own *LAN IP* prompt was answered. Also set `net.ipv4.ip_nonlocal_bind=1` (e.g. in `/etc/sysctl.d/99-nonlocal-bind.conf`) so a missing LAN IP can't stop the admin container from starting on Tailscale.

Verify it's working:

```bash
./wow-server-sp-admin/scripts/verify-azerothcore-admin.sh
```

## AI bot chat (optional)

Off after install. To turn it on (each reply is a billed Anthropic API request; expect a few dollars a month for two players):

1. Create an API key in the Anthropic Console and set a monthly spend limit there (e.g. $10).
2. As your normal user (not `sudo`), write it to `/opt/stacks/azerothcore/secrets/ollama-chat.env` as one line `AC_OLLAMA_CHAT_API_KEY=<key>` (one line, no quotes, no spaces: anything else makes every `docker compose` command of the stack fail), mode 600: `(umask 077 && nano /opt/stacks/azerothcore/secrets/ollama-chat.env)`. The file is never put into a backup archive, so keep your own copy.
3. Optional: `./scripts/ai-chat-smoke-test.sh` sends about 10 billed test requests (well under $0.10) to check the key and model.
4. In the admin's **Settings**, set `OllamaChat.Enable` to `1` and Apply.

Bots then answer `/say`, party chat and players who name them (not whispers, General/Trade or guild chat unless named), and chat on their own near a human player. The chat text of players near a bot is sent to Anthropic. Turn it off again with `OllamaChat.Enable = 0`. Details and troubleshooting: `skills/wow-server-sp-gamemaster/references/ref-ai-chat.md`.

## Operations

| Command | What it does |
|---|---|
| `./scripts/install-azerothcore.sh` | Auto-resume from last checkpoint |
| `./scripts/install-azerothcore.sh --resume-from=<phase>` | Re-run from a specific phase |
| `./scripts/install-azerothcore.sh --adopt` | Adopt an existing install with no state file |
| `./scripts/install-azerothcore.sh --force-fresh` | Wipe state and start over (asks for confirmation) |
| `./scripts/install-azerothcore.sh --allow-capacity-warnings` | Explicitly continue past capacity warnings in automation |
| `./scripts/install-azerothcore.sh --help` | List all phases |
| `./scripts/verify-azerothcore.sh` | Post-install health check (exits 0 = pass) |
| `./scripts/uninstall-azerothcore.sh --dry-run` | Preview what uninstall would remove |
| `./scripts/uninstall-azerothcore.sh` | Full teardown |

## Configuration

AzerothCore reads settings from its `.conf` files, but the installer uses `AC_*` environment variables in `docker-compose.override.yml` to override them — no editing config files directly. This covers everything from XP rates and bot counts to game type, respawn rates, and mail delay.

The easiest way to change settings after install is the admin's **Settings** page: search for any config key, edit its value, and Apply — the admin writes the override and restarts the server automatically.

For manual edits, add or change `AC_*` lines under `ac-worldserver.environment:` in `/opt/stacks/azerothcore/docker-compose.override.yml`, then recreate only the worldserver so it receives the new environment:

```bash
cd /opt/stacks/azerothcore
docker compose up -d --force-recreate ac-worldserver
docker logs --tail 50 ac-worldserver
```

Confirm the logs include `WORLD: World Initialized`. See `CLAUDE.md` for the full reference, the key-to-env-var conversion rule, and the MySQL tuning options.
