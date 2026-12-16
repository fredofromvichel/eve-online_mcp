# EVE-MCP – Anforderungen (SPEC)

Stand: 16.12.2026 · Version 1.0 · Status: freigegeben zur Umsetzung

> Ergänzungen und Abweichungen (u. a. statische Daten über die SDE-API statt ESI-`/universe`): siehe [`DESIGN.md`](DESIGN.md).

## 1. Ziel

Ein selbst gehosteter, **read-only** MCP-Server, über den Claude (Web, Desktop, Mobile) jederzeit die Daten der eigenen EVE-Online-Charaktere und öffentliche Spieldaten abrufen kann – auch unterwegs, ohne laufenden EVE-Client und ohne Pyfa.

Hauptanwendungsfälle:
- Fits prüfen: „Kann ich diesen EFT-Fit fliegen? Welche Skills fehlen, wie lange dauert das Training?“
- Charakterstatus: Skills, Skill-Queue, Standort, aktuelles Schiff, Wallet, Assets, Orders, Standings, LP
- Markt und Karte: Preise an Handelsplätzen, Routen inkl. Sicherheitsstufen, Kills/Jumps je System

## 2. Feste Entscheidungen

| Thema | Entscheidung |
|---|---|
| Zugriff | Nur lesen. Keine schreibenden ESI-Scopes, keine Aktionen im Spiel. |
| Nutzer | Ein Betreiber, ein oder mehrere eigene Charaktere per Allowlist (`ALLOWED_CHARACTER_IDS`). |
| Claude ↔ Server | Remote MCP, Transport **Streamable HTTP**, Auth per **statischem Bearer-Token im Header** (`Authorization: Bearer <MCP_API_TOKEN>`), den der Betreiber beim Anlegen des Custom Connectors in Claude einmal einträgt. Kein OAuth zwischen Claude und Server (unnötig für einen Nutzer). |
| Server ↔ EVE | EVE-SSO (OAuth 2.0 Authorization Code + PKCE), einmaliger Login im Browser über eine Setup-Seite. Der Server speichert den Refresh-Token verschlüsselt und erneuert Access-Tokens selbst. |
| Stack | Python 3.12+, offizielles MCP Python SDK (`mcp`, FastMCP), Starlette/FastAPI für Setup-Routen, `httpx` (async), Pydantic Settings, SQLite. |
| Betrieb | Docker (Compose) auf einem Linux-Server hinter nginx (Reverse Proxy, TLS). Öffentliche Basis-URL aus `PUBLIC_BASE_URL`. |
| Repo | GitHub. Keine personenbezogenen oder schützenswerten Daten im Repo – alles Instanzspezifische kommt aus `.env`. Doku: `README.md`, `DOCS.md`, `CHANGELOG.md`, `.env.example`. |

## 3. Architektur

```
Claude ──HTTPS + Bearer──► nginx (TLS) ──► container eve-mcp :8000
                                             ├─ /mcp           MCP Streamable HTTP (Bearer-Pflicht)
                                             ├─ /auth/login    EVE-SSO starten (nginx Basic Auth davor)
                                             ├─ /auth/callback EVE-SSO Rückkehr
                                             ├─ /auth/status   verbundene Charaktere, Token-Ablauf (Basic Auth)
                                             └─ /healthz       ohne Auth, ohne Details
                                           Volume /data: SQLite (Tokens verschlüsselt, Cache)
```

## 4. Externe Schnittstellen

### 4.1 EVE-SSO
- Metadaten: `https://login.eveonline.com/.well-known/oauth-authorization-server`
- Authorize: `https://login.eveonline.com/v2/oauth/authorize`
- Token: `https://login.eveonline.com/v2/oauth/token` (Client-Auth `client_secret_basic`)
- Revoke: `https://login.eveonline.com/v2/oauth/revoke`
- JWKS: `https://login.eveonline.com/oauth/jwks`
- PKCE `S256` und `state` sind Pflicht.
- Access-Token ist ein JWT: Signatur gegen JWKS prüfen, `iss` (login.eveonline.com), `aud` (enthält Client-ID und „EVE Online“), `exp` prüfen. Character-ID aus `sub` (`CHARACTER:EVE:<id>`), Name aus `name`.
- Beim Refresh immer den **neu gelieferten Refresh-Token** speichern (falls rotiert).
- App-Registrierung auf developers.eveonline.com: Callback `${PUBLIC_BASE_URL}/auth/callback`, nur die Scopes aus 4.2.

### 4.2 Scopes (nur lesend)
```
publicData
esi-skills.read_skills.v1
esi-skills.read_skillqueue.v1
esi-location.read_location.v1
esi-location.read_ship_type.v1
esi-location.read_online.v1
esi-assets.read_assets.v1
esi-wallet.read_character_wallet.v1
esi-markets.read_character_orders.v1
esi-fittings.read_fittings.v1
esi-characters.read_standings.v1
esi-characters.read_loyalty.v1
esi-clones.read_clones.v1
esi-clones.read_implants.v1
esi-industry.read_character_jobs.v1
esi-industry.read_character_mining.v1
esi-contracts.read_character_contracts.v1
esi-killmails.read_killmails.v1
esi-universe.read_structures.v1
```
Scope-Liste zentral in einer Konstante. Beim Start prüfen, ob der gespeicherte Token alle Scopes hat; fehlende in `/auth/status` anzeigen.

### 4.3 ESI
- Basis `https://esi.evetech.net`, Routen ohne Versionspräfix, Header `X-Compatibility-Date: <fester Wert aus Config>`.
- Pflicht-Header `User-Agent: eve-mcp/<version> (${ESI_USER_AGENT_CONTACT}; ${ESI_USER_AGENT_URL})`.
- Caching: `Expires`/`ETag` respektieren (If-None-Match), Antworten in SQLite cachen, nie vor `Expires` erneut abfragen.
- Limits: Rate-Limit- und Error-Limit-Header auswerten; bei 420/429 Backoff gemäß Header, bei 5xx max. 2 Retries mit Jitter.
- Paginierung (`X-Pages`) vollständig abarbeiten (z. B. Assets, Marktorders).
- Hinweis: **ESI hat keinen Endpunkt für laufende Agent-Missionen.** Missionsinfos kommen weiter über Web-Recherche (Skill).

## 5. MCP-Tools

Alle Tools: `readOnlyHint: true`, klare deutschsprachige Beschreibung, englische Spielbegriffe. Antworten kompaktes JSON mit **aufgelösten Namen** (Item-, System-, Stationsnamen statt nur IDs), Zeitstempel `as_of` und `cached_until`. Große Listen begrenzen (`limit`, Standard 50) und Summen mitliefern. Optionaler Parameter `character` (Name oder ID), Standard = erster Eintrag aus `ALLOWED_CHARACTER_IDS`.

### 5.1 MVP (Phase 1)

| Tool | Zweck | ESI |
|---|---|---|
| `character_overview` | Name, Corp/Allianz, Sec-Status, Standort (System + Sec + Station/Struktur), aktuelles Schiff, online, Wallet-Saldo, SP gesamt | characters, location, ship, online, wallet, skills |
| `get_skills` | Trainierte Skills mit Stufe; Filter `name_contains`, `group` | skills |
| `get_skill_queue` | Queue mit Endzeiten | skillqueue |
| `check_fit` | **EFT-Text** einlesen → alle Module/Ladungen/Drohnen/Schiff auflösen → je Item die direkt benötigten Skills und Stufen ermitteln → mit Charakter-Skills vergleichen → fehlende Skills inkl. Voraussetzungskette und geschätzter Trainingszeit | skills, attributes, universe/types |
| `get_fittings` | In EVE gespeicherte Fits, Ausgabe auch als EFT | fittings |
| `get_assets` | Assets mit Filter `name_contains`, `location`; gruppiert nach Standort | assets (+ assets/names) |
| `get_wallet` | Saldo, Journal und Transaktionen der letzten `days` (Standard 7) | wallet |
| `get_market_orders` | Eigene offene Orders | orders |
| `get_standings` | Fraktions-, Corp- und Agent-Standings | standings |
| `get_loyalty_points` | LP je Corp | loyalty |
| `resolve_names` | Namen ↔ IDs (Items, Systeme, Stationen, Charaktere) | universe/ids, universe/names |
| `get_type_info` | Item/Schiff: Gruppe, Kategorie, Fitting-Werte (PG, CPU, Kalibrierung), Slots, wichtige Dogma-Attribute mit Klartextnamen, benötigte Skills | universe/types, dogma/attributes |
| `get_market_prices` | Preise für 1–20 Items an Hub (`jita`, `dodixie`, `amarr`, `rens`, `hek`) oder Region: bester Buy/Sell, Volumen, Spread, Ø-Preis | markets/{region}/orders (Station gefiltert), markets/prices |
| `get_route` | Route A→B (`shortest`/`secure`/`insecure`), je System Sec-Status, Kills und Jumps der letzten Stunde | route, universe/systems, universe/system_kills, universe/system_jumps |
| `get_system_info` | System: Region, Sec, Stationen, Kills/Jumps letzte Stunde | universe/systems, system_kills, system_jumps |

### 5.2 Phase 2
| Tool | Zweck |
|---|---|
| `fit_resources` | Näherung PG/CPU/Kalibrierung eines EFT-Fits gegen Schiffswerte inkl. Fitting-Skills (PGM, CPU Mgmt, Weapon Upgrades, Advanced Weapon Upgrades, Rigging-Drawbacks). Ausdrücklich als Näherung kennzeichnen. |
| `skill_plan` | Trainingsplan zu Zielskills inkl. Reihenfolge der Voraussetzungen und Zeit (Attribute + Implantate berücksichtigen) |
| `get_industry_jobs`, `get_mining_ledger`, `get_contracts`, `get_clones_implants`, `get_killmails` | weitere Charakterdaten |
| `esi_get` | Generischer **GET** auf eine Allowlist von ESI-Pfaden (Platzhalter `{character_id}` wird ersetzt). Keine anderen Methoden außer den POST-Lookups `universe/ids` und `universe/names`. |

### 5.3 Fachliche Regeln für `check_fit`
- EFT-Format: Kopfzeile `[Ship, Name]`; Abschnitte durch Leerzeilen getrennt (Low, Mid, High, Rigs, Subsystems, Drohnen/Cargo); `Modul, Ladung`; `Item xN`; `[Empty … slot]` ignorieren; Suffix `/offline` ignorieren.
- Benötigte Skills über Dogma-Attribute: requiredSkill1–6 = 182, 183, 184, 1285, 1289, 1290; Stufen = 277, 278, 279, 1286, 1287, 1288. Für Voraussetzungsketten rekursiv über die Skill-Typen auflösen.
- Trainingszeit: SP je Stufe = `250 × rank × √32^(stufe−1)` (rank = Attribut 275), SP/min = primäres Attribut + sekundäres/2 (Attribute 180/181 des Skills, Werte aus `/characters/{id}/attributes`).
- Unbekannte Itemnamen nicht still verwerfen, sondern als `unresolved` zurückgeben.

## 6. Sicherheit
- `/mcp` nur mit gültigem Bearer-Token (konstantzeitiger Vergleich), sonst 401. Token min. 32 Byte zufällig, aus Env/Secret, rotierbar per Neustart.
- `/auth/login` und `/auth/status` zusätzlich hinter nginx Basic Auth.
- Charakter-Allowlist (`ALLOWED_CHARACTER_IDS`); fremde Charaktere nach Callback ablehnen und deren Token sofort revoken.
- Refresh-Tokens in SQLite **verschlüsselt** (Fernet, Schlüssel aus Env, nie im Repo). Access-Tokens nur im Speicher.
- Niemals Tokens, Secrets oder Authorization-Header loggen. IPs in Logs anonymisieren (letztes Oktett/IPv6-Präfix), DSGVO-konform.
- Kein Token in URLs oder Query-Strings.
- Container: Non-root-User, Read-only-Root-FS, nur `/data` beschreibbar, `no-new-privileges`, keine Ports außer intern für nginx.
- Secrets: `.env` in `.gitignore`, `.env.example` mit Platzhaltern. GitHub: Secret Scanning und Dependabot aktiv.

## 7. Konfiguration (Env)
Alle instanzspezifischen und schützenswerten Werte (Domain, Kontakt, Character-IDs, Secrets, Schlüssel) ausschließlich in `.env` bzw. Docker-Secrets. Im Repo liegt nur `.env.example` ohne echte Werte. Auch Beispiel- und Testdaten enthalten keine echten Character-IDs, Namen oder Domains.
```
MCP_API_TOKEN=
EVE_CLIENT_ID=
EVE_CLIENT_SECRET=
PUBLIC_BASE_URL=                 # z. B. https://eve-mcp.example.com
EVE_CALLBACK_URL=                # ${PUBLIC_BASE_URL}/auth/callback
ALLOWED_CHARACTER_IDS=
TOKEN_ENCRYPTION_KEY=            # Fernet-Key
ESI_COMPATIBILITY_DATE=          # fester Wert, bewusst aktualisieren
ESI_USER_AGENT_CONTACT=          # Kontakt-E-Mail des Betreibers
ESI_USER_AGENT_URL=              # Repo- oder Projekt-URL
DATA_DIR=/data
LOG_LEVEL=INFO
DEFAULT_HUB=jita                 # jita | dodixie | amarr | rens | hek
```

## 8. Betrieb
- `docker-compose.yml` mit Service `eve-mcp`, Volume `eve-mcp-data:/data`, Healthcheck auf `/healthz`, `restart: unless-stopped`.
- nginx-Beispielkonfig im Repo (`deploy/nginx/eve-mcp.conf.example`, Domain als Platzhalter `eve-mcp.example.com`): TLS (Let's Encrypt), `proxy_buffering off` und lange `proxy_read_timeout` für `/mcp`, Basic Auth für `/auth/login` und `/auth/status`.
- Alle Antworten < 10 s (Claude-Timeout). Kalte Abfragen, die länger dauern (z. B. viele Assets), mit Teilantwort und Hinweis zurückgeben.
- Hinweis in `/auth/status`, wenn der Refresh-Token ungültig ist (z. B. Passwortwechsel); dann erneut `/auth/login`.

## 9. Qualität
- `ruff` (Lint/Format), `mypy` (strict für Kernmodule), `pytest` mit `respx` (ESI/SSO gemockt).
- Pflicht-Tests: EFT-Parser (inkl. Sonderfälle), Skill-Vergleich und Trainingszeit, Token-Refresh inkl. Rotation, 401 ohne/mit falschem Bearer, Allowlist-Ablehnung, Cache-Verhalten bei `Expires`/304, Paginierung.
- GitHub Actions: Lint, Typecheck, Tests, Docker-Build bei jedem Push; Image optional nach GHCR.
- Doku: `README.md` (Einrichtung in 10 Schritten), `DOCS.md` (Architektur, Tools, Sicherheitsmodell), `CHANGELOG.md` (Keep a Changelog, SemVer).

## 10. Abnahmekriterien Phase 1
1. Nach Deploy und einmaligem `/auth/login` zeigt `/auth/status` den Charakter mit allen Scopes.
2. In Claude (auch mobil) als Custom Connector mit URL `${PUBLIC_BASE_URL}/mcp` und Header `Authorization: Bearer …` hinzugefügt; Tools erscheinen.
3. `character_overview` liefert Standort, Schiff und Saldo mit Namen statt IDs.
4. `check_fit` mit einem Beispiel-Fit aus `tests/fixtures/` (z. B. Thorax mit 5× Heavy Ion Blaster I) liefert korrekt „fliegbar“ oder die fehlenden Skills mit Trainingszeit.
5. `get_market_prices` für Tritanium am `DEFAULT_HUB` stimmt mit dem Ingame-Markt überein (±1 Order Abweichung durch Aktualität).
6. Request ohne oder mit falschem Bearer → 401; fremder Charakter beim Login → abgelehnt, Token revoked.
7. In Logs keine Tokens, keine vollständigen IPs.

## 11. Außerhalb des Umfangs
Schreibende Scopes (Wegpunkte, Fits speichern, Mails), Multi-User, öffentliches Listing im Connector-Verzeichnis, Missionsdaten (nicht in ESI), Integration in andere eigene Tools (später möglich: gemeinsamer Token-Speicher).
