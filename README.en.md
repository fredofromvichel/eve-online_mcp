# eve-mcp – EVE Online for Claude

🇩🇪 [Deutsche Version](README.md)

A self-hosted **MCP server** (Model Context Protocol) that lets Claude read the data of your EVE
Online characters: location, skills, assets, wallet, market orders, fittings – plus market prices,
routes and static game data. The server runs as a Docker container on your own Debian server behind
nginx and is added to Claude (web, desktop, mobile) as a **custom connector**.

- **Mostly read-only.** Only on explicit request does the server act in the game: set a waypoint,
  save fittings and delete the ones it created, open market, info and contract windows in the client.
  It cannot buy, sell, accept contracts, send mails or move items.
- **For you only.** Access to `/mcp` requires a bearer token; only allow-listed characters are
  accepted.
- **No personal data in the repo.** Domain, character IDs, keys and contact address live only in
  the `.env` file on the server.

> Detailed description of architecture, tools, security model and operations (German):
> [DOCS.md](DOCS.md). Requirements: [docs/SPEC.md](docs/SPEC.md), design decisions:
> [docs/DESIGN.md](docs/DESIGN.md).

---

## Contents

1. [What does the server do?](#what-does-the-server-do)
2. [How does it work?](#how-does-it-work)
3. [Security at a glance](#security-at-a-glance)
4. [Prerequisites](#prerequisites)
5. [Setup in 10 steps](#setup-in-10-steps)
6. [Updates and rollback](#updates-and-rollback)
7. [Troubleshooting](#troubleshooting)
8. [Limitations](#limitations)
9. [Other AI clients](#other-ai-clients)
10. [Development](#development)
11. [License](#license)

---

## What does the server do?

Claude picks the right tools by itself; just ask in plain language. Game terms (item, ship and
system names) are English as in the game. Messages from the server itself are in German. All
character tools take an optional `character` parameter (name or character ID); without it, the
first character in `ALLOWED_CHARACTER_IDS` is used.

| Tool | Returns | Example question to Claude |
|---|---|---|
| `character_overview` | Corp/alliance, security status, location, ship, online, ISK, skill points | "Where am I right now and in which ship?" |
| `get_skills` | Trained skills with level and SP, filterable by name or group | "Which gunnery skills do I have at V?" |
| `get_skill_queue` | Skill queue with end times and remaining time | "When does my skill queue run out?" |
| `get_assets` | Assets grouped by location (with security status) | "Where are all my Thoraxes?" |
| `get_wallet` | Balance, journal, transactions, income/expenses (1–30 days) | "How much ISK did I make this week?" |
| `get_market_orders` | Your open buy and sell orders | "Which of my sell orders expire soon?" |
| `get_standings` | Standings towards factions, NPC corps and agents | "What is my standing with the Caldari State?" |
| `get_loyalty_points` | Loyalty points per NPC corp | "How many LP do I have with the Federation Navy?" |
| `get_fittings` | Fittings saved in game, including EFT text | "Show me my saved Vexor fits." |
| `check_fit` | Can the character fly a fit? Missing skills, training time, order | "Can I fly this fit? *(paste EFT)*" |
| `get_type_info` | Item/ship data: fitting values, slots, required skills, attributes | "How much CPU and powergrid does a Vexor have?" |
| `resolve_names` | Names ↔ IDs (items, systems, stations, characters, corps …) | "What is the type ID of Tritanium?" |
| `get_market_prices` | Best buy/sell price, spread and volume at a hub or in a region | "What do Tritanium and Pyerite cost in Jita right now?" |
| `get_route` | Route with security status and kills/jumps of the last hour | "What is the safest route from Dodixie to Jita?" |
| `get_system_info` | Region, security status, NPC stations, current activity | "Is Tama busy right now?" |
| `get_capabilities` | Granted and missing scopes per character, which tools are usable, corp roles | "What are you allowed to look up for my character?" |
| `esi_get` | Generic read access to every read-only ESI route (clones, implants, industry, contracts, killmails, calendar, contacts, corp data …), IDs resolved to names | "Which industry jobs are running?" |
| `set_waypoint` | ✏️ sets an autopilot waypoint (system, NPC station) in the running game client | "Set Jita as my destination." |
| `save_fitting` | ✏️ saves an EFT fit under *Personal Fittings* (slots via dogma effects, drones to the drone bay, ammo to cargo) | "Save this fit in the game." |
| `delete_fitting` | ✏️ deletes a fitting – **only those created via `save_fitting`** | "Delete the fit you just saved." |
| `open_market_window` | ✏️ opens the market details of an item in the client | "Open the market for Ogre I." |
| `open_info_window` | ✏️ opens the info window for an item, character, corp, alliance, system or station | "Show me the info on Jita in game." |
| `open_contract_window` | ✏️ opens a contract in the client | "Open contract 123456." |

✏️ = acts in the game. These tools are marked as not read-only for Claude, their description
requires an explicit user request, and a limit of 10 actions per minute per character applies;
every action is logged (without tokens). Windows and waypoints only work while the character is
logged in to the game – otherwise ESI still reports success. Fittings are stored on EVE's servers
and do not need a running client.

Before calling ESI, each character tool checks that the required scope was granted and otherwise
names exactly the missing scope. Error messages start with a code (e.g. `missing_scope:`,
`unresolved_items:`, `too_many_modules:`, `rate_limited:`). `get_capabilities` gives Claude the complete overview; corp routes
via `esi_get` additionally need a matching corporation role in game (NPC corps have none).

Trade hubs for `get_market_prices`: `jita`, `amarr`, `dodixie`, `rens`, `hek` (default from
`DEFAULT_HUB`). Every answer includes `as_of` and `cached_until`; if data comes from an older cache
or an answer is incomplete, it is marked `stale`/`partial` with a hint.

---

## How does it work?

```text
Claude (web / desktop / mobile)
        │  HTTPS · Authorization: Bearer <MCP_API_TOKEN>
        ▼
nginx on the host ── TLS (certbot) · Basic Auth for /auth/login and /auth/status
        │             · logs with truncated IPs
        │  http://127.0.0.1:8000
        ▼
Docker container "eve-mcp" (non-root, read-only file system)
  ├─ /mcp       MCP server (Streamable HTTP), 23 tools
  ├─ /auth/*    login via EVE SSO, status page
  ├─ /healthz   health check
  └─ /data      volume: SQLite with ESI cache, game data, encrypted refresh tokens, own fitting IDs
        │
        ├──▶ ESI          esi.evetech.net      (character and live data)
        ├──▶ SDE          sde.evetech.net      (items, skills, systems; mirrored locally)
        └──▶ EVE SSO      login.eveonline.com  (login, token refresh)
```

- **Character data** comes from ESI using the character's access token. Responses are cached
  according to ESI's `Expires`/`ETag`.
- **Static data** (items, skills, dogma attributes, systems, regions) is loaded from the official
  SDE (about 28 MB) into SQLite on first start; the server checks for new versions every 6 hours.
- **Login:** once per character via `/auth/login` in the browser. After that the server refreshes
  tokens on its own.

---

## Security at a glance

| Area | Measure |
|---|---|
| Access to `/mcp` | Bearer token (at least 32 characters), constant-time comparison, otherwise 401 |
| Login pages | `/auth/login` and `/auth/status` additionally behind nginx Basic Auth |
| Characters | Allow-list; other characters are rejected and their token revoked immediately |
| Tokens | Refresh tokens Fernet-encrypted in SQLite, access tokens in memory only, never in URLs |
| Logs | No tokens, secrets or Authorization headers; IPs truncated (IPv4 /24, IPv6 /48) |
| Container | UID 10001, read-only root FS, only `/data` writable, `no-new-privileges`, all capabilities dropped, port bound to `127.0.0.1` only |
| ESI | Read-only scopes plus three write scopes (waypoints, fittings, client windows); deleting only for fittings the server created; 10 write actions per minute per character, each logged; `esi_get` allows only GET routes from a fixed list and only your own character |
| Repo | Public, without real values; `.env` is in `.gitignore`; enable secret scanning, push protection and Dependabot alerts in the repo settings (see [Prerequisites](#prerequisites)) |
| Updates | Daily and automatic, only commits with green CI; changes to `docker-compose.yml` or `deploy/` only after manual approval; weekly rebuild with a current base image; rollback if the health check fails |

Details and threat model (German): [DOCS.md → Sicherheitsmodell](DOCS.md#3-sicherheitsmodell).

---

## Prerequisites

- Debian 12 or 13 with a public IP and root access (`sudo`)
- **Docker Engine 25 or later** with the Compose plugin, ideally from the official Docker repository
  ([instructions](https://docs.docker.com/engine/install/debian/)); check with `docker compose version`
- nginx, certbot with the nginx plugin, `git`, `curl`, `apache2-utils` (for `htpasswd`)
- a subdomain whose DNS record (A, optionally AAAA) points to the server, e.g. `eve-mcp.your-domain.com`
- an EVE Online account and a Claude plan that allows custom connectors

```bash
sudo apt install nginx certbot python3-certbot-nginx git curl apache2-utils
```

**Once in the GitHub repository** (owner only; under *Settings → Advanced Security* or
*Code security*): enable *Dependabot alerts*, *Dependabot security updates*, *Secret Protection* or
*Secret scanning*, and *Push protection*. Protect the GitHub account with two-factor
authentication – whoever can write to `main` decides which code runs on the server.

---

## Setup in 10 steps

The commands use `eve-mcp.example.com` as a placeholder. Set your subdomain once as a variable,
then you can copy the commands unchanged (valid for the same shell session):

```bash
DOMAIN=eve-mcp.example.com
```

### 1. Create the EVE application

On [developers.eveonline.com](https://developers.eveonline.com/), create a new application under
*Applications*:

- **Connection Type:** Authentication & API Access
- **Callback URL:** `https://eve-mcp.example.com/auth/callback` (with your domain)
- **Permissions (Scopes):** exactly these 63 (all read-only except `esi-ui.write_waypoint.v1`,
  `esi-ui.open_window.v1` and `esi-fittings.write_fittings.v1`):

  ```text
  publicData
  esi-calendar.read_calendar_events.v1
  esi-location.read_location.v1
  esi-location.read_ship_type.v1
  esi-skills.read_skills.v1
  esi-skills.read_skillqueue.v1
  esi-wallet.read_character_wallet.v1
  esi-clones.read_clones.v1
  esi-universe.read_structures.v1
  esi-killmails.read_killmails.v1
  esi-corporations.read_corporation_membership.v1
  esi-assets.read_assets.v1
  esi-fleets.read_fleet.v1
  esi-ui.write_waypoint.v1
  esi-ui.open_window.v1
  esi-fittings.read_fittings.v1
  esi-fittings.write_fittings.v1
  esi-corporations.read_structures.v1
  esi-characters.read_loyalty.v1
  esi-characters.read_medals.v1
  esi-characters.read_standings.v1
  esi-characters.read_contacts.v1
  esi-characters.read_agents_research.v1
  esi-industry.read_character_jobs.v1
  esi-markets.read_character_orders.v1
  esi-characters.read_blueprints.v1
  esi-characters.read_corporation_roles.v1
  esi-location.read_online.v1
  esi-contracts.read_character_contracts.v1
  esi-clones.read_implants.v1
  esi-characters.read_fatigue.v1
  esi-killmails.read_corporation_killmails.v1
  esi-corporations.track_members.v1
  esi-characters.read_notifications.v1
  esi-corporations.read_divisions.v1
  esi-corporations.read_contacts.v1
  esi-assets.read_corporation_assets.v1
  esi-corporations.read_titles.v1
  esi-corporations.read_blueprints.v1
  esi-contracts.read_corporation_contracts.v1
  esi-corporations.read_standings.v1
  esi-corporations.read_starbases.v1
  esi-industry.read_corporation_jobs.v1
  esi-markets.read_corporation_orders.v1
  esi-corporations.read_container_logs.v1
  esi-industry.read_character_mining.v1
  esi-industry.read_corporation_mining.v1
  esi-planets.read_customs_offices.v1
  esi-corporations.read_facilities.v1
  esi-corporations.read_medals.v1
  esi-characters.read_titles.v1
  esi-alliances.read_contacts.v1
  esi-characters.read_fw_stats.v1
  esi-corporations.read_fw_stats.v1
  esi-corporations.read_projects.v1
  esi-corporations.read_freelance_jobs.v1
  esi-characters.read_freelance_jobs.v1
  esi-structures.read_corporation.v1
  esi-structures.read_character.v1
  esi-activities.read_character.v1
  esi-access.read_lists.v1
  esi.activity.char:read
  esi.cosmetic.char:read
  ```

Note the Client ID and Secret Key (step 3).

> **Important:** At login the server requests exactly this list. If one of them is missing in the
> EVE application, EVE rejects the login. Additional scopes in the application do no harm but are
> not requested. `esi-characters.write_contacts.v1` is deliberately **not** requested (a write
> permission without a tool) and should be deselected in the application.
>
> **Updating to a version with new scopes** (e.g. fittings and client windows): first enable the
> new scopes in the EVE application, then deploy, then log in every character again via
> `/auth/login`. Existing logins keep working until then, just without the new tools.

### 2. Clone the repository to `/opt/eve-mcp`

```bash
sudo git clone https://github.com/<owner>/eve-online_mcp.git /opt/eve-mcp
cd /opt/eve-mcp
```

Replace `<owner>` with the GitHub account that hosts the repository. Clone as root: the update
script runs as root later as well.

### 3. Create `.env`

```bash
sudo cp .env.example .env
sudo chmod 600 .env
```

Generate two secrets:

```bash
python3 -c "import secrets; print(secrets.token_urlsafe(48))"
```

```bash
python3 -c "import base64, os; print(base64.urlsafe_b64encode(os.urandom(32)).decode())"
```

Then run `sudo nano .env` and fill in:

| Variable | Value |
|---|---|
| `PUBLIC_BASE_URL` | `https://` + your subdomain, without a trailing slash |
| `MCP_API_TOKEN` | Output of the first command; also store it in your password manager (step 9) |
| `EVE_CLIENT_ID`, `EVE_CLIENT_SECRET` | from step 1 |
| `EVE_CALLBACK_URL` | leave empty (default: `PUBLIC_BASE_URL` + `/auth/callback`); must match the callback URL of the EVE application exactly |
| `ALLOWED_CHARACTER_IDS` | leave empty for now, see step 7 |
| `TOKEN_ENCRYPTION_KEY` | Output of the second command; if it is lost, only a new login is needed |
| `ESI_USER_AGENT_CONTACT` | your contact e-mail (sent in the User-Agent to Fenris Creations, the operator of EVE Online) |
| `ESI_USER_AGENT_URL` | URL of this repository or your project page |

`DATA_DIR`, `LOG_LEVEL`, `DEFAULT_HUB` and `HOST_PORT` can stay at their defaults.

### 4. Build and start the container

```bash
sudo docker compose up -d --build
```

```bash
sudo docker compose ps
```

```bash
curl -s http://127.0.0.1:8000/healthz
```

After a few seconds `docker compose ps` should show `healthy`, and `/healthz` answers
`{"status":"ok"}`. On first start the server loads the static game data; follow the progress with
`sudo docker compose logs -f eve-mcp`. If a required variable is missing, the log says which one.

### 5. Get a TLS certificate

```bash
sudo certbot certonly --nginx -d "$DOMAIN" --deploy-hook "systemctl reload nginx"
```

The certificate comes before the nginx site because the site configuration refers to the
certificate files. The `--deploy-hook` makes nginx pick up renewed certificates.

### 6. Set up the nginx site and Basic Auth

```bash
sudo cp deploy/nginx/eve-mcp.conf.example /etc/nginx/sites-available/eve-mcp.conf
```

```bash
sudo sed -i "s/eve-mcp\.example\.com/$DOMAIN/g" /etc/nginx/sites-available/eve-mcp.conf
```

```bash
sudo ln -s /etc/nginx/sites-available/eve-mcp.conf /etc/nginx/sites-enabled/eve-mcp.conf
```

```bash
sudo htpasswd -c /etc/nginx/eve-mcp.htpasswd admin
```

```bash
sudo nginx -t && sudo systemctl reload nginx
```

The user name (`admin`) is up to you. The site only forwards `/mcp`, `/auth/*` and `/healthz`;
nginx answers everything else with 404. Optionally `/mcp` can be restricted to Claude's IP ranges
(commented-out block in the configuration); then, for example, tests with `curl` from home no
longer work. If you change `HOST_PORT`, adjust `proxy_pass`.

### 7. Log in and allow the character

1. Open `https://eve-mcp.example.com/auth/login` in the browser, sign in with the Basic Auth user,
   then log in to EVE and choose the character.
2. The first time, the allow-list is empty: the page "Charakter nicht freigegeben" (character not
   allowed) shows the character ID (the token was revoked immediately).
3. Add the ID to `.env`, e.g. `ALLOWED_CHARACTER_IDS=2100000001`. Separate several characters with
   commas; the first one is the default for all tools.
4. Recreate the container with the new `.env` (`restart` is not enough because it does not re-read
   `.env`):

   ```bash
   sudo docker compose up -d
   ```

5. Open `/auth/login` again; now "Anmeldung erfolgreich" (login successful) appears, noting that
   all scopes were granted.

Allow and log in every further character the same way.

### 8. Check the status

Open `https://eve-mcp.example.com/auth/status`. Every allowed character should show status **ok**
and no missing scopes; the version of the static game data (SDE) is shown at the bottom.

### 9. Add it to Claude as a connector

In Claude, under *Settings → Connectors*, add a **custom connector**:

- **URL:** `https://eve-mcp.example.com/mcp`
- **Authentication:** type "API key", value = `MCP_API_TOKEN`, sent as `Authorization: Bearer`

Then enable the connector in the chat and ask, for example: "Where is my character right now?" A
connector added on claude.ai is also available in the desktop and mobile apps.

### 10. Enable automatic updates

```bash
sudo cp deploy/systemd/eve-mcp-*.service deploy/systemd/eve-mcp-*.timer /etc/systemd/system/
```

```bash
sudo systemctl daemon-reload
```

```bash
sudo systemctl enable --now eve-mcp-update.timer eve-mcp-rebuild.timer
```

```bash
systemctl list-timers 'eve-mcp-*'
```

- `eve-mcp-update.timer` – daily at 04:30 (± 10 min): take over the new state of `main` if the
  GitHub CI is green for exactly that commit.
- `eve-mcp-rebuild.timer` – Sundays at 05:15: rebuild without cache using the current base image
  (security updates for Debian and Python).

The units expect the repository at `/opt/eve-mcp`.

**Alternative with cron** instead of systemd timers, as the file `/etc/cron.d/eve-mcp`:

```cron
30 4 * * * root /opt/eve-mcp/deploy/update.sh >> /var/log/eve-mcp-update.log 2>&1
15 5 * * 0 root /opt/eve-mcp/deploy/update.sh --rebuild >> /var/log/eve-mcp-update.log 2>&1
```

---

## Updates and rollback

**Automatic** ([deploy/update.sh](deploy/update.sh)):

1. `git fetch`; if there is a newer commit on `main` **and** its CI run succeeded, it is taken
   over. If the CI is red or still running, everything stays as it is.
2. The running image is saved as `eve-mcp:previous`; the new one is built and started.
3. If the container does not become `healthy` within 120 s, the script restores the previous commit
   and image. If the build itself fails, the old container stays untouched.
4. If a new state changes `docker-compose.yml` or anything under `deploy/`, the script does **not**
   take it over automatically (it runs as root, and these files define the container's
   privileges). The run then ends with an error and names the files; later commits wait as well
   until you approve. Review and approve:

   ```bash
   cd /opt/eve-mcp && sudo git fetch origin main && sudo git diff HEAD origin/main -- docker-compose.yml deploy/
   ```

   ```bash
   sudo ALLOW_DEPLOY_CHANGES=1 /opt/eve-mcp/deploy/update.sh
   ```

   If files under `deploy/systemd/` changed, copy them to `/etc/systemd/system/` again afterwards
   and run `sudo systemctl daemon-reload`.

Dependabot keeps dependencies, the base image and GitHub Actions up to date; patch and minor updates
are merged automatically after green CI (no earlier than 7 days after release), major updates stay
open as pull requests for review.

**Trigger manually and view the log:**

```bash
sudo systemctl start eve-mcp-update.service
```

```bash
journalctl -u eve-mcp-update.service -n 50
```

Rebuild right away: `sudo systemctl start eve-mcp-rebuild.service`.

**Manual rollback** to a specific state:

```bash
sudo systemctl disable --now eve-mcp-update.timer eve-mcp-rebuild.timer
```

```bash
cd /opt/eve-mcp && sudo git reset --hard <commit> && sudo docker compose up -d --build
```

Only re-enable the timers (`enable --now`) once `main` is fixed – otherwise the next update takes
over the latest green state again.

---

## Troubleshooting

Server messages are in German; the English meaning is given in parentheses.

| Symptom | Cause and fix |
|---|---|
| Claude reports 401 / connector does not connect | Token in the connector ≠ `MCP_API_TOKEN`, or not sent as `Authorization: Bearer`. See the test below. After changing `.env`: `sudo docker compose up -d`. |
| Tool says "Charakter … ist nicht angemeldet" (not logged in) or "Login für … ist ungültig" (login invalid) | Refresh token invalid (e.g. after a password change or a new `TOKEN_ENCRYPTION_KEY`). `/auth/status` shows this; open `/auth/login` again. |
| `/auth/status` shows missing scopes | After an update with new scopes or a changed EVE application: add the scopes to the application (step 1), then `/auth/login` again. |
| EVE login aborts with a scope error | A scope requested by the server is not enabled in the EVE application. Compare with the list in step 1. |
| `missing_scope: … hat das Recht … nicht erteilt` (has not granted the permission) | The character did not grant the scope at the last login, or it is missing in the EVE application. Enable it there, then `/auth/login` again. |
| `not_own_fitting` | `delete_fitting` only deletes fittings created via `save_fitting`. Delete others in game. |
| `rate_limited` | More than 10 in-game actions per minute; wait a moment. |
| `fitting_limit_reached` | Maximum number of saved fittings reached; delete old ones in game. |
| "Kein Zugriff: dem Charakter fehlt die nötige Corporation-Rolle" (missing corporation role) | Corp data needs an in-game role (e.g. Director, Accountant). Not possible in NPC corps. |
| `set_waypoint` or `open_*_window` has no effect | The character must be logged in to the game client. |
| "Charakter … ist nicht freigegeben" (not allowed) | ID missing from `ALLOWED_CHARACTER_IDS`; add it and run `sudo docker compose up -d`. |
| "Statische Daten werden noch geladen …" (static data still loading) | First start: the SDE is still being imported. Ask again after about a minute; progress in `sudo docker compose logs eve-mcp`. |
| Answers with `stale: true`, "ESI ist nicht erreichbar" (unreachable) or "Fehler 502/503/504" | ESI downtime (daily around 11:00 UTC, a few minutes). Cached data is returned, otherwise a clear message. Try again later. |
| "Unbekannte Struktur (…)" (unknown structure) | Player structure the character has no (longer) docking access to; ESI then returns no name. |
| Container keeps restarting | Configuration error; `sudo docker compose logs eve-mcp` names the variable (e.g. token too short, invalid Fernet key). |
| Update is not applied | Read `journalctl -u eve-mcp-update.service`; usually the CI is not green yet, GitHub was unreachable, or the new state changes `docker-compose.yml`/`deploy/` and is waiting for your approval (see [Updates](#updates-and-rollback)). |

**Test the bearer token** without it ending up in the shell history:

```bash
read -rs TOKEN
```

```bash
curl -s "https://$DOMAIN/mcp" -H "Authorization: Bearer $TOKEN" -H "Content-Type: application/json" -H "Accept: application/json, text/event-stream" -d '{"jsonrpc":"2.0","id":1,"method":"initialize","params":{"protocolVersion":"2025-06-18","capabilities":{},"clientInfo":{"name":"curl","version":"0"}}}'
```

A JSON answer containing `"result"` means token and nginx are fine. Without a token,
`curl -s -o /dev/null -w '%{http_code}\n' -X POST "https://$DOMAIN/mcp"` must print `401`.

---

## Limitations

- **No running agent missions:** ESI does not provide mission data, so the server cannot return
  it.
- **Mostly read-only:** only waypoints, fittings and client windows act in the game. Buying,
  selling, accepting contracts, sending mails, changing contacts or moving items is deliberately not
  possible.
- **`save_fitting` only checks the number of slots,** not CPU, powergrid, hardpoints or rig sizes;
  an overloaded fit is saved and only shows up in game.
- **Corp data** via `esi_get` only with a matching corporation role in game.
- **Single user:** meant for you and your own characters, not as a public service.
- **Phase 2** (planned): fitting resources, skill plans and dedicated tools for industry, mining,
  contracts, clones and killmails. Until then `esi_get` covers this data generically.

---

## Other AI clients

The server speaks standard MCP (Streamable HTTP) and is not tied to Claude; code, tool descriptions
and server instructions do not mention Claude. The bottleneck is authentication: the server only
knows a fixed bearer token in the `Authorization` header, no OAuth.

| Client | Status (December 2026, untested) | What may need to be added |
|---|---|---|
| GitHub Copilot in VS Code | usable: in `mcp.json`, type `http` with `"headers": {"Authorization": "Bearer ${input:eve-token}"}` | – |
| OpenAI Codex CLI, OpenAI API (Responses API, tool type `mcp`) | usable, both can send a bearer token | – |
| ChatGPT (web/app, developer mode) | uncertain; custom connectors usually require OAuth | OAuth 2.1 according to the [MCP authorization specification](https://modelcontextprotocol.io/specification/latest/basic/authorization) (own authorization server or an OAuth proxy in front) |
| GitHub Copilot in JetBrains | not at the moment: the plugin ignores custom headers | OAuth as for ChatGPT |
| Microsoft Copilot (app) | no, custom MCP servers are not possible | – |

When using other clients, also keep in mind:

- **One token for all clients:** every client stores `MCP_API_TOKEN`. For separate tokens that can
  be revoked individually, extend the check in `BearerAuthMiddleware` (`src/eve_mcp/web.py`) and
  the configuration (`src/eve_mcp/config.py`).
- **IP restriction in nginx:** the optional block in `deploy/nginx/eve-mcp.conf.example` only
  admits Claude; for other providers add their IP ranges or leave the block out.
- **Origin check:** `allowed_origins` in `src/eve_mcp/app.py` only allows your own domain. Clients
  that connect directly from a browser with a different `Origin` are rejected; add them there.
  Server-side clients (the usual case) are not affected.
- **Language:** tool descriptions, server instructions and messages are German. Common models
  handle this fine; for another language, translate the docstrings in `src/eve_mcp/tools/` and
  `INSTRUCTIONS` in `src/eve_mcp/app.py`.
- **One server per person:** the server is meant for one operator and their characters. Anyone who
  wants to use it clones the repository and runs their own instance with their own EVE
  application.

---

## Development

Requires [uv](https://docs.astral.sh/uv/); uv installs Python 3.13 itself if needed.

```bash
uv sync
```

```bash
uv run ruff check . && uv run ruff format --check . && uv run mypy && uv run pytest
```

ESI, SSO and SDE are mocked in the tests. Additional tests against the real public ESI endpoints
(no login, need internet):

```bash
uv run pytest -m live
```

Run locally: fill `.env` from `.env.example` with test values, point `DATA_DIR` to a local
directory, then `uv run eve-mcp` (listens on port 8000).

```text
src/eve_mcp/        server code (app, web, esi, sde, sso, tokens, tools/ …)
tests/              tests with fixtures (including an SDE excerpt and an EFT example)
deploy/             nginx example, update.sh, systemd units
docs/               SPEC, DESIGN, implementation plan (German)
```

Every change to `main` goes through GitHub CI (lint, types, tests, Docker build with smoke test).

---

## License

[MIT](LICENSE): you may use, modify and distribute the code freely – including commercially – as
long as the copyright notice with the reference to this repository is kept. No warranty.

Excluded is game data of Fenris Creations: the SDE excerpt in `tests/fixtures/sde/` and the route
summaries in `src/eve_mcp/data/esi_routes.json` (see [LICENSE](LICENSE)).

EVE Online, Fenris Creations and all related logos are trademarks of Fenris Creations (CCP Games
until May 2026). This project is an unofficial fan project and is not affiliated with Fenris
Creations.
