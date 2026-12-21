# EVE-MCP – Anforderungen (SPEC)

Stand: 21.12.2026 · Version 1.2 · Status: umgesetzt (Phase 1), fortgeschrieben

> Begründungen und verworfene Alternativen: [`DESIGN.md`](DESIGN.md).

**Änderungen in Version 1.2 (21.12.2026)**

| Abschnitt | Änderung | Grund |
|---|---|---|
| §1, §2, §5, §6, §11 | Neue Aktionen im Spiel: `save_fitting`, `delete_fitting` (nur selbst angelegte), `open_market_window`, `open_info_window`, `open_contract_window`; Rate-Limit, Audit-Log, Fehlercodes | Entscheidung Betreiber ([DESIGN §11](DESIGN.md#11-fittings-und-client-fenster-entscheidung-betreiber-2026-12-21)) |
| §4.2 | 63 Scopes: plus `esi-fittings.write_fittings.v1`, `esi-ui.open_window.v1` | dito |

**Änderungen in Version 1.1 gegenüber Version 1.0 (16.12.2026)**

| Abschnitt | Änderung | Grund |
|---|---|---|
| §1, §2, §5, §11 | Einzige schreibende Aktion: Autopilot-Wegpunkt (`set_waypoint`) | Entscheidung Betreiber ([DESIGN §10](DESIGN.md#10-erweiterte-scopes-und-wegpunkte-entscheidung-betreiber-2026-12-17)) |
| §4.1, §4.2 | 61 statt 19 Scopes; Liste muss exakt zur EVE-Anwendung passen | dito |
| §4.3, §5.1 | Statische Daten aus der SDE-API statt ESI `/universe`, `/dogma` | Routen mit Compatibility-Date `2026-11-19` entfernt ([DESIGN §8](DESIGN.md#8-statische-spieldaten-sde-api-statt-esi-universe-abweichung-von-spec)) |
| §5.1, §5.2 | `get_capabilities` neu; `esi_get` aus Phase 2 vorgezogen | DESIGN §10 |
| §2, §7, §9 | MCP SDK 2.x statt FastMCP; `HOST_PORT`; Server baut das Image selbst, kein GHCR | Umsetzung ([DESIGN §5](DESIGN.md#5-automatische-aktualisierung)) |

## 1. Ziel

Ein selbst gehosteter, **überwiegend lesender** MCP-Server (Ausnahmen auf ausdrücklichen Wunsch: Wegpunkt setzen, Fittings speichern/löschen, Fenster im Client öffnen), über den Claude (Web, Desktop, Mobile) jederzeit die Daten der eigenen EVE-Online-Charaktere und öffentliche Spieldaten abrufen kann – auch unterwegs, ohne laufenden EVE-Client und ohne Pyfa.

Hauptanwendungsfälle:
- Fits prüfen: „Kann ich diesen EFT-Fit fliegen? Welche Skills fehlen, wie lange dauert das Training?“
- Charakterstatus: Skills, Skill-Queue, Standort, aktuelles Schiff, Wallet, Assets, Orders, Standings, LP
- Markt und Karte: Preise an Handelsplätzen, Routen inkl. Sicherheitsstufen, Kills/Jumps je System

## 2. Feste Entscheidungen

| Thema | Entscheidung |
|---|---|
| Zugriff | Lesen. Schreibende ESI-Scopes nur `esi-ui.write_waypoint.v1` (`set_waypoint`), `esi-fittings.write_fittings.v1` (`save_fitting`, `delete_fitting`) und `esi-ui.open_window.v1` (`open_*_window`). Kein Kaufen, Verkaufen, Vertrag annehmen, Mail senden, Item bewegen. |
| Nutzer | Ein Betreiber, ein oder mehrere eigene Charaktere per Allowlist (`ALLOWED_CHARACTER_IDS`). |
| Claude ↔ Server | Remote MCP, Transport **Streamable HTTP**, Auth per **statischem Bearer-Token im Header** (`Authorization: Bearer <MCP_API_TOKEN>`), den der Betreiber beim Anlegen des Custom Connectors in Claude einmal einträgt. Kein OAuth zwischen Claude und Server (unnötig für einen Nutzer). |
| Server ↔ EVE | EVE-SSO (OAuth 2.0 Authorization Code + PKCE), einmaliger Login im Browser über eine Setup-Seite. Der Server speichert den Refresh-Token verschlüsselt und erneuert Access-Tokens selbst. |
| Stack | Python 3.12+ (Image: 3.13), offizielles MCP Python SDK 2.x (`mcp`, `MCPServer`), Starlette für Setup-Routen, `httpx` (async), Pydantic Settings, SQLite. |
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
- App-Registrierung auf developers.eveonline.com: Callback `${PUBLIC_BASE_URL}/auth/callback`, genau die Scopes aus 4.2. EVE-SSO lehnt den Login ab, wenn ein angeforderter Scope in der Anwendung fehlt.

### 4.2 Scopes
63 Scopes, zentral in der Konstante `SCOPES` (`src/eve_mcp/sso.py`); die vollständige Liste steht in der README (Schritt 1, ein Test hält beide synchron). Umfang:
- alle lesenden Charakter-Scopes, die die EVE-Anwendung des Betreibers freigibt (u. a. Skills, Standort, Assets, Wallet, Kontakte, Klone, Industrie, Verträge, Killmails, Kalender, Benachrichtigungen, Flotte, Fittings),
- lesende Corporation- und Allianz-Scopes (nur mit passender Corporation-Rolle im Spiel nutzbar; ohne Corp-Wallets),
- schreibend nur `esi-ui.write_waypoint.v1`, `esi-fittings.write_fittings.v1` und `esi-ui.open_window.v1`,
- nicht angefordert: `esi-characters.write_contacts.v1` und alle übrigen schreibenden Scopes.

Beim Start prüfen, ob der gespeicherte Token alle Scopes hat; fehlende in `/auth/status` anzeigen. Jedes Charakter-Tool prüft vor dem ESI-Aufruf seinen Scope und nennt einen fehlenden Scope in der Fehlermeldung.

### 4.3 ESI
- Basis `https://esi.evetech.net`, Routen ohne Versionspräfix, Header `X-Compatibility-Date: <fester Wert aus Config>`.
- Statische Spieldaten (Typen, Gruppen, Kategorien, Dogma, Systeme, Regionen, Stationen) kommen nicht aus ESI, sondern aus der SDE-API `https://sde.evetech.net/tranquility/latest/` als lokale Kopie in SQLite. Auf ESI bleiben u. a. `/universe/ids`, `/universe/names`, `/universe/structures`, `system_kills`, `system_jumps`, `/dogma/attributes`.
- Pflicht-Header `User-Agent: eve-mcp/<version> (${ESI_USER_AGENT_CONTACT}; ${ESI_USER_AGENT_URL})`.
- Caching: `Expires`/`ETag` respektieren (If-None-Match), Antworten in SQLite cachen, nie vor `Expires` erneut abfragen.
- Limits: Rate-Limit- und Error-Limit-Header auswerten; bei 420/429 Backoff gemäß Header, bei 5xx max. 2 Retries mit Jitter.
- Paginierung (`X-Pages`) vollständig abarbeiten (z. B. Assets, Marktorders).
- Hinweis: **ESI hat keinen Endpunkt für laufende Agent-Missionen.** Missionsinfos kommen weiter über Web-Recherche (Skill).

## 5. MCP-Tools

Alle Tools außer den Aktionen im Spiel (§5.4): `readOnlyHint: true`. Fehlermeldungen beginnen mit einem Code (`missing_scope:`, `unresolved_items:`, `too_many_modules:`, `fitting_limit_reached:`, `rate_limited:` …). Alle Tools: klare deutschsprachige Beschreibung, englische Spielbegriffe. Antworten kompaktes JSON mit **aufgelösten Namen** (Item-, System-, Stationsnamen statt nur IDs), Zeitstempel `as_of` und `cached_until`. Große Listen begrenzen (`limit`, Standard 50) und Summen mitliefern. Optionaler Parameter `character` (Name oder ID), Standard = erster Eintrag aus `ALLOWED_CHARACTER_IDS`.

### 5.1 MVP (Phase 1)

| Tool | Zweck | ESI |
|---|---|---|
| `character_overview` | Name, Corp/Allianz, Sec-Status, Standort (System + Sec + Station/Struktur), aktuelles Schiff, online, Wallet-Saldo, SP gesamt | characters, location, ship, online, wallet, skills |
| `get_skills` | Trainierte Skills mit Stufe; Filter `name_contains`, `group` | skills |
| `get_skill_queue` | Queue mit Endzeiten | skillqueue |
| `check_fit` | **EFT-Text** einlesen → alle Module/Ladungen/Drohnen/Schiff auflösen → je Item die direkt benötigten Skills und Stufen ermitteln → mit Charakter-Skills vergleichen → fehlende Skills inkl. Voraussetzungskette und geschätzter Trainingszeit | skills, attributes; SDE |
| `get_fittings` | In EVE gespeicherte Fits, Ausgabe auch als EFT | fittings |
| `get_assets` | Assets mit Filter `name_contains`, `location`; gruppiert nach Standort | assets (+ assets/names) |
| `get_wallet` | Saldo, Journal und Transaktionen der letzten `days` (Standard 7) | wallet |
| `get_market_orders` | Eigene offene Orders | orders |
| `get_standings` | Fraktions-, Corp- und Agent-Standings | standings |
| `get_loyalty_points` | LP je Corp | loyalty |
| `resolve_names` | Namen ↔ IDs (Items, Systeme, Stationen, Charaktere) | universe/ids, universe/names |
| `get_type_info` | Item/Schiff: Gruppe, Kategorie, Fitting-Werte (PG, CPU, Kalibrierung), Slots, wichtige Dogma-Attribute mit Klartextnamen, benötigte Skills | SDE |
| `get_market_prices` | Preise für 1–20 Items an Hub (`jita`, `dodixie`, `amarr`, `rens`, `hek`) oder Region: bester Buy/Sell, Volumen, Spread, Ø-Preis | markets/{region}/orders (Station gefiltert), markets/prices; SDE |
| `get_route` | Route A→B (`shortest`/`secure`/`insecure`), je System Sec-Status, Kills und Jumps der letzten Stunde | route, universe/system_kills, universe/system_jumps; SDE |
| `get_system_info` | System: Region, Sec, Stationen, Kills/Jumps letzte Stunde | system_kills, system_jumps, universe/names; SDE |
| `get_capabilities` | Je Charakter erteilte und fehlende Scopes, nutzbare Tools, Corporation-Rollen; für das Modell der Einstieg bei der Frage „was geht?“ | characters/{id}/roles; Token-Speicher |
| `esi_get` | Generischer **GET** auf jede lesende ESI-Route aus einer Routentabelle (erzeugt aus der OpenAPI-Spec zum Compatibility-Date). Prüft den Scope vorab, ersetzt `{character_id}`, `{corporation_id}`, `{alliance_id}`, lehnt fremde Charaktere sowie die Parameter `token`/`datasource` ab, löst IDs in Namen auf | beliebig (nur GET) |
| `set_waypoint` | Autopilot-Wegpunkt auf System oder NPC-Station setzen (`clear_other_waypoints`, `add_to_beginning`); Regeln siehe §5.4 | POST ui/autopilot/waypoint |

### 5.2 Phase 2
| Tool | Zweck |
|---|---|
| `fit_resources` | Näherung PG/CPU/Kalibrierung eines EFT-Fits gegen Schiffswerte inkl. Fitting-Skills (PGM, CPU Mgmt, Weapon Upgrades, Advanced Weapon Upgrades, Rigging-Drawbacks). Ausdrücklich als Näherung kennzeichnen. |
| `skill_plan` | Trainingsplan zu Zielskills inkl. Reihenfolge der Voraussetzungen und Zeit (Attribute + Implantate berücksichtigen) |
| `get_industry_jobs`, `get_mining_ledger`, `get_contracts`, `get_clones_implants`, `get_killmails` | aufbereitete Charakterdaten (Rohdaten schon jetzt über `esi_get`) |

POST-/DELETE-Aufrufe an ESI bleiben auf die Lookups (`universe/ids`, `universe/names`, `route`, `assets/names`) und die Aktionen aus §5.4 beschränkt.

### 5.4 Aktionen im Spiel

| Tool | Zweck | ESI |
|---|---|---|
| `save_fitting` | EFT-Fit als Personal Fitting speichern (`eft`, `name` ≤ 50, `description` ≤ 500) | POST characters/{id}/fittings |
| `delete_fitting` | Fitting löschen – nur über `save_fitting` angelegte (`fitting_id` in SQLite gemerkt) | DELETE characters/{id}/fittings/{fitting_id} |
| `open_market_window` | Marktansicht eines Items im Client öffnen | POST ui/openwindow/marketdetails |
| `open_info_window` | Info-Fenster zu Item, Charakter, Corp, Allianz, System, Station öffnen | POST ui/openwindow/information |
| `open_contract_window` | Vertrag im Client öffnen | POST ui/openwindow/contract |

Regeln für alle sechs Aktionen (inkl. `set_waypoint`): `readOnlyHint: false`, nur `delete_fitting` mit `destructiveHint: true`; Beschreibung beginnt mit „SCHREIBT ins Spiel“ bzw. „ÖFFNET ein Fenster im Client“ und enthält „Nur auf ausdrücklichen Wunsch des Nutzers aufrufen“; Scope-Prüfung vor jedem ESI-Aufruf; höchstens 10 Aktionen pro Minute je Charakter; jede Aktion im Log mit Zeit, Charakter, Tool und Ziel, ohne Tokens; keine automatische Wiederholung; Antworten von Fenstern und Wegpunkt mit dem Hinweis, dass der Charakter eingeloggt sein muss.

`save_fitting`: Slot je Modul aus Dogma-Effekten (11 Low, 13 Mid, 12 High, 2663 Rig, 3772 Subsystem), Flags `LoSlot0..7`, `MedSlot0..7`, `HiSlot0..7`, `RigSlot0..2`, `SubSystemSlot0..3`; Drohnen `DroneBay`, Fighter `FighterBay`, übrige Items und geladene Munition (1 je Modul) `Cargo`. Prüfung nur der Slotanzahl gegen das Schiff (T3 inkl. Subsystem-Modifikatoren). Unbekannte Namen → `unresolved_items`, zu viele Module → `too_many_modules`; in beiden Fällen kein POST. ESI 400 mit Limit-Meldung → `fitting_limit_reached`.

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
- Secrets: `.env` in `.gitignore`, `.env.example` mit Platzhaltern. GitHub: Secret Scanning und Dependabot aktiv (Secret Scanning schaltet der Repo-Inhaber in den Einstellungen ein).
- Schreibende Scopes nur die drei aus §2; die Aktions-Tools sind als nicht nur lesend gekennzeichnet, damit der Client nachfragen kann. Löschen nur selbst angelegter Fittings begrenzt den Schaden bei einem geleakten Bearer-Token.

## 7. Konfiguration (Env)
Alle instanzspezifischen und schützenswerten Werte (Domain, Kontakt, Character-IDs, Secrets, Schlüssel) ausschließlich in `.env`. Im Repo liegt nur `.env.example` ohne echte Werte. Auch Beispiel- und Testdaten enthalten keine echten Character-IDs, Namen oder Domains.
```
MCP_API_TOKEN=
EVE_CLIENT_ID=
EVE_CLIENT_SECRET=
PUBLIC_BASE_URL=                 # z. B. https://eve-mcp.example.com
EVE_CALLBACK_URL=                # leer = ${PUBLIC_BASE_URL}/auth/callback
ALLOWED_CHARACTER_IDS=
TOKEN_ENCRYPTION_KEY=            # Fernet-Key
ESI_COMPATIBILITY_DATE=2026-11-19 # fester Wert, bewusst aktualisieren (dann Routentabelle neu erzeugen)
ESI_USER_AGENT_CONTACT=          # Kontakt-E-Mail des Betreibers
ESI_USER_AGENT_URL=              # Repo- oder Projekt-URL
DATA_DIR=/data
LOG_LEVEL=INFO
DEFAULT_HUB=jita                 # jita | dodixie | amarr | rens | hek
HOST_PORT=8000                   # Port auf 127.0.0.1 für nginx
```

## 8. Betrieb
- `docker-compose.yml` mit Service `eve-mcp`, Volume `eve-mcp-data:/data`, Healthcheck auf `/healthz`, `restart: unless-stopped`.
- nginx-Beispielkonfig im Repo (`deploy/nginx/eve-mcp.conf.example`, Domain als Platzhalter `eve-mcp.example.com`): TLS (Let's Encrypt), `proxy_buffering off` und lange `proxy_read_timeout` für `/mcp`, Basic Auth für `/auth/login` und `/auth/status`.
- Alle Antworten < 10 s (Claude-Timeout). Kalte Abfragen, die länger dauern (z. B. viele Assets), mit Teilantwort und Hinweis zurückgeben.
- Hinweis in `/auth/status`, wenn der Refresh-Token ungültig ist (z. B. Passwortwechsel); dann erneut `/auth/login`.

## 9. Qualität
- `ruff` (Lint/Format), `mypy` (strict für Kernmodule), `pytest` mit `respx` (ESI/SSO gemockt).
- Pflicht-Tests: EFT-Parser (inkl. Sonderfälle), Skill-Vergleich und Trainingszeit, Token-Refresh inkl. Rotation, 401 ohne/mit falschem Bearer, Allowlist-Ablehnung, Cache-Verhalten bei `Expires`/304, Paginierung.
- GitHub Actions: Lint, Typecheck, Tests, Docker-Build mit Smoke-Test bei jedem Push. Kein Registry-Upload: der Server baut das Image selbst aus `main`, nur bei grüner CI.
- Doku: `README.md` und `README.en.md` (Einrichtung in 10 Schritten), `DOCS.md` (Architektur, Tools, Sicherheitsmodell), `CHANGELOG.md` (Keep a Changelog, SemVer).

## 10. Abnahmekriterien Phase 1
1. Nach Deploy und einmaligem `/auth/login` zeigt `/auth/status` den Charakter mit allen Scopes.
2. In Claude (auch mobil) als Custom Connector mit URL `${PUBLIC_BASE_URL}/mcp` und Header `Authorization: Bearer …` hinzugefügt; Tools erscheinen.
3. `character_overview` liefert Standort, Schiff und Saldo mit Namen statt IDs.
4. `check_fit` mit einem Beispiel-Fit aus `tests/fixtures/` (z. B. Thorax mit 5× Heavy Ion Blaster I) liefert korrekt „fliegbar“ oder die fehlenden Skills mit Trainingszeit.
5. `get_market_prices` für Tritanium am `DEFAULT_HUB` stimmt mit dem Ingame-Markt überein (±1 Order Abweichung durch Aktualität).
6. Request ohne oder mit falschem Bearer → 401; fremder Charakter beim Login → abgelehnt, Token revoked.
7. In Logs keine Tokens, keine vollständigen IPs.

## 11. Außerhalb des Umfangs
Schreibende Scopes außer Wegpunkten, Fittings und Client-Fenstern (Mails, Kontakte, Kaufen/Verkaufen, Verträge annehmen, Items bewegen), Prüfung von CPU/Powergrid/Hardpoints beim Speichern, Multi-User, öffentliches Listing im Connector-Verzeichnis, Missionsdaten (nicht in ESI), Integration in andere eigene Tools (später möglich: gemeinsamer Token-Speicher).
