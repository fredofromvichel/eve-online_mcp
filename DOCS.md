# eve-mcp – Technische Dokumentation

Ergänzt die [README](README.md) um Architektur, Tool-Referenz, Sicherheitsmodell und Betrieb.
Verbindliche Anforderungen: [docs/SPEC.md](docs/SPEC.md); Entscheidungen und Abweichungen:
[docs/DESIGN.md](docs/DESIGN.md).

## Inhalt

1. [Architektur](#1-architektur)
2. [Tool-Referenz](#2-tool-referenz)
3. [Sicherheitsmodell](#3-sicherheitsmodell)
4. [Betrieb](#4-betrieb)
5. [Abweichungen von der Spec](#5-abweichungen-von-der-spec)

---

## 1. Architektur

Ein Python-Prozess (uvicorn) mit einer Starlette-Anwendung. Sie bündelt drei Bereiche:

| Pfad | Zweck | Schutz |
|---|---|---|
| `/mcp` | MCP-Server (MCP Python SDK 2.x, Streamable HTTP, zustandslos, JSON-Antworten) | Bearer-Token (App) |
| `/auth/login`, `/auth/status` | Login über EVE SSO, Statusseite | Basic Auth (nginx) |
| `/auth/callback`, `/healthz` | SSO-Rücksprung, Healthcheck | `state`/PKCE bzw. keiner (liefert nur `{"status":"ok"}`) |

### 1.1 Module

| Modul | Aufgabe |
|---|---|
| `config.py` | Einstellungen aus Umgebung/`.env` (pydantic-settings) mit Prüfung: Token-Länge, Fernet-Schlüssel, Datumsformat, URLs |
| `logsetup.py` | Logging mit `RedactingFilter` (entfernt Secrets und Tokens) und `anonymize_ip` |
| `db.py` | SQLite (WAL) im Datenverzeichnis, threadsicher |
| `httpcache.py` | ESI-Cache: Antworten mit `Expires` und `ETag` |
| `esi.py` | ESI-Client: Header, Retries, Fehlerlimit, Paginierung, Stale-Fallback |
| `sde.py` | Synchronisation und Abfrage der statischen Spieldaten (SDE) |
| `crypto.py` | Fernet-Verschlüsselung der Refresh-Tokens |
| `capabilities.py` | Scope-Bedarf je Tool (`TOOL_SCOPES`) und Routentabelle für `esi_get` (`data/esi_routes.json`, erzeugt von `scripts/make_esi_routes.py` aus der ESI-OpenAPI-Spec) |
| `sso.py` | EVE SSO: Scopes, PKCE, Token-Tausch, JWT-Prüfung über JWKS, Widerruf |
| `tokens.py` | Token-Speicher: verschlüsselte Refresh-Tokens, Access-Tokens im Speicher, Erneuerung |
| `names.py` | Namensauflösung (ESI `/universe/names`, Strukturen, SDE) |
| `eft.py`, `skills.py`, `security.py`, `hubs.py` | Fachlogik: EFT-Parser, SP-/Trainingszeit, Sicherheitsstatus, Handelsknoten |
| `fitting.py` | EFT → ESI-Fitting: Slot je Modul über Dogma-Effekte, Flags, Slotprüfung (inkl. T3-Subsysteme) |
| `writes.py` | Schutz für Schreibaktionen: Rate-Limit je Charakter, Liste der selbst angelegten Fittings (SQLite) |
| `tools/` | Die 23 MCP-Tools und gemeinsame Hilfen (`common.py`: Antwort-Hülle, Charakterauswahl, Zeitbudget, Fehlerübersetzung) |
| `web.py` | Bearer- und Access-Log-Middleware, Auth- und Health-Routen |
| `services.py`, `app.py` | Zusammenbau, Start/Stopp, Einstiegspunkt `eve-mcp` |

### 1.2 Ablauf eines Tool-Aufrufs

```text
Claude ──HTTPS──▶ nginx ──▶ AccessLogMiddleware ──▶ BearerAuthMiddleware ──▶ MCP-Server
                                                                     │
                                                              tool_guard (9 s Budget)
                                                                     │
                                       resolve_character (Allowlist, Login-Status)
                                                                     │
                                ┌────────────────────────────┬───────┴──────────────┐
                                ▼                            ▼                      ▼
                         EsiClient (Cache)              Sde (SQLite)          NameResolver
                                │                                                   │
                         esi.evetech.net                                  ESI /universe/names
```

Jede Tool-Antwort ist ein JSON-Objekt mit den Fachdaten und dieser Hülle:

| Feld | Bedeutung |
|---|---|
| `as_of` | Zeitpunkt der Antwort (ISO-8601, UTC) |
| `cached_until` | frühestes Ablaufdatum der verwendeten ESI-Daten; so lange liefert ESI nichts Neues |
| `stale` | nur bei `true`: ESI war nicht erreichbar, Daten aus älterem Cache |
| `partial` | nur bei `true`: Zeitlimit erreicht, nicht alle Seiten geladen |
| `hinweise` | deutsche Hinweise zu den Punkten oben oder zu fehlenden Teildaten |

Listen sind auf `limit` Einträge begrenzt (Standard 50, maximal 500); Summen und Gesamtzahlen
beziehen sich immer auf alle Einträge, `truncated` zeigt eine Kürzung an.

Fehler gibt der Server als Tool-Fehler mit deutscher Meldung zurück, z. B. fehlender Login,
fehlende Berechtigung (ESI 403), unbekannter Name, ESI-Ausfall oder „Statische Daten werden noch
geladen“. Das Zeitbudget je Tool beträgt 9 Sekunden, bei paginierten Abrufen 8 Sekunden; danach
folgt eine Teilantwort statt eines Timeouts in Claude.

### 1.3 Caching

**ESI** (`httpcache.py`, `esi.py`):

- Jede GET-Antwort landet mit ihrem `Expires` und `ETag` in SQLite, getrennt nach Charakter.
  Vor Ablauf wird ESI nicht gefragt; danach mit `If-None-Match`, ein `304` verlängert den Eintrag.
- Netzwerkfehler und `502/503/504` werden bis zu zweimal mit kurzer Pause wiederholt. Danach
  liefert der Client einen vorhandenen, auch abgelaufenen Eintrag mit `stale: true`, sonst eine
  klare Fehlermeldung (typisch während der täglichen Downtime um 11:00 UTC).
- Das ESI-Fehlerlimit (`X-ESI-Error-Limit-*`, Status 420/429) wird beachtet: Bei knappem Limit
  wartet der Client, statt weitere Fehler zu erzeugen.
- Paginierte Endpunkte (`X-Pages`) werden Seite für Seite geladen, solange das Budget von
  8 Sekunden reicht; sonst folgt eine Teilantwort mit `partial: true`.
- Die Namensabfragen per POST (`/universe/names`, `/universe/ids`) werden 24 Stunden
  zwischengespeichert; Routen (`/route`) werden immer frisch abgefragt.
  Einträge, die seit mehr als 7 Tagen abgelaufen sind, werden beim Start entfernt.

**SDE** (`sde.py`):

- Beim Start lädt ein Hintergrundtask die benötigten Tabellen von `sde.evetech.net` als JSON Lines
  in SQLite (ca. 28 MB beim ersten Mal) und prüft danach alle 6 Stunden
  (`SDE_REFRESH_HOURS`) auf neue Stände. Eine Tabelle wird nur neu importiert, wenn sich ihre
  Version geändert hat; der Import ersetzt die Daten atomar.
- Bis der erste Import fertig ist, melden Tools mit statischen Daten „Statische Daten werden noch
  geladen, bitte in ca. 1 Minute erneut versuchen.“ Charakter-Tools ohne SDE-Bedarf laufen schon.

### 1.4 Token-Lebenszyklus

1. **Login:** `/auth/login` erzeugt `state` und PKCE-Verifier (S256), merkt sie sich 10 Minuten
   (höchstens 50 offene Anmeldungen) und leitet zu `login.eveonline.com` mit allen 63 Scopes aus `sso.SCOPES` weiter.
2. **Callback:** `state` wird einmalig eingelöst, der Code mit Client-ID/Secret (HTTP Basic) gegen
   Tokens getauscht. Das Access-Token (JWT) wird mit den JWKS von EVE SSO geprüft: Signatur, Ablauf,
   `iss`, `aud` (Client-ID und `EVE Online`) und `sub = CHARACTER:EVE:<id>`.
3. **Allowlist:** Steht der Charakter nicht in `ALLOWED_CHARACTER_IDS`, wird der Refresh-Token
   sofort bei EVE SSO widerrufen und nichts gespeichert (Antwort 403 mit der ID).
4. **Speichern:** Refresh-Token Fernet-verschlüsselt in SQLite, Access-Token nur im Speicher,
   dazu Name und erteilte Scopes.
5. **Verwenden:** Ein Access-Token wird genutzt, solange es noch mindestens 60 Sekunden gilt,
   sonst wird es mit dem Refresh-Token erneuert. Gibt EVE SSO einen neuen Refresh-Token zurück
   (Rotation), ersetzt er den alten.
6. **Ungültig:** Antwortet EVE SSO mit `invalid_grant` (z. B. nach Passwortwechsel) oder lässt sich der
   gespeicherte Token nicht entschlüsseln (neuer `TOKEN_ENCRYPTION_KEY`), wird der Charakter als
   ungültig markiert. Tools melden dann, dass `/auth/login` nötig ist; `/auth/status` zeigt den
   Grund.

---

## 2. Tool-Referenz

Alle Tools außer den Aktionen im Spiel (siehe unten) sind als nur lesend gekennzeichnet (`readOnlyHint`).
Fehlermeldungen beginnen mit einem Code (`missing_scope:`, `unresolved_items:` …). Jedes
Charakter-Tool prüft vor dem ESI-Aufruf, ob der Charakter die nötigen Scopes erteilt hat
(`capabilities.TOOL_SCOPES`), und nennt sonst den fehlenden Scope. `character` ist bei allen
Charakter-Tools optional: Name (ohne Groß-/Kleinschreibung) oder Character-ID; leer = erster
Eintrag aus `ALLOWED_CHARACTER_IDS`. Item-, Schiffs- und Systemnamen sind englisch wie im Spiel.

### Charakter

| Tool | Parameter | Ausgabe (Auszug) | Quellen |
|---|---|---|---|
| `character_overview` | `character` | `name`, `corporation`, `alliance`, `security_status`, `location` (System, Sicherheit, Region, Station/Struktur, angedockt), `ship` (Typ, Name), `online`, `last_login`, `wallet_isk`, `total_sp`, `unallocated_sp`. Optionale Teile fehlen mit Hinweis, wenn ein Scope fehlt. | ESI: Charakter, Corp, Allianz, Location, Ship, Online, Wallet, Skills; SDE: Systeme, Typen |
| `get_skills` | `character`, `name_contains`, `group`, `limit` | `skills` (Name, Gruppe, Stufe, SP, ggf. aktive Stufe), `total_count`, `total_sp`, `character_total_sp`, `unallocated_sp` | ESI `/skills`; SDE: Typen, Gruppen |
| `get_skill_queue` | `character`, `limit` | `queue` (Position, Skill, Zielstufe, Start, Ende, Restzeit), `queue_end`, `paused` | ESI `/skillqueue`; SDE |
| `get_assets` | `character`, `name_contains`, `location`, `limit` | `locations` (Standort, Art, System, Sicherheit, `items` mit Typ, Menge, ggf. Name/Container), `total_locations`, `total_items`, `total_quantity` | ESI `/assets`, `/assets/names`, Strukturen; SDE |
| `get_wallet` | `character`, `days` (1–30, Standard 7), `limit` | `balance_isk`, `income`, `expenses`, `net`, `transactions_bought_isk`, `transactions_sold_isk`, `journal`, `transactions` | ESI `/wallet`, `/wallet/journal`, `/wallet/transactions` |
| `get_market_orders` | `character`, `limit` | `orders` (Typ, Kauf/Verkauf, Preis, Restmenge, Standort, Region, Ablauf), `count_sell`, `count_buy`, `sell_value`, `buy_escrow` | ESI `/orders`; SDE |
| `get_standings` | `character`, `limit` | `factions`, `npc_corps`, `agents` (Name, Standing; absteigend) | ESI `/standings`, `/universe/names` |
| `get_loyalty_points` | `character` | `corporations` (Name, LP), `total_loyalty_points` | ESI `/loyalty/points` |
| `get_fittings` | `character`, `name_contains`, `limit` | `fittings` (Name, Schiff, Beschreibung, Module, fertiger EFT-Text) | ESI `/fittings`; SDE |

### Fittings und Items

| Tool | Parameter | Ausgabe (Auszug) | Quellen |
|---|---|---|---|
| `check_fit` | `eft` (Pflicht), `character` | `flyable`, `missing_skills` (Skill, aktuelle/benötigte Stufe, benötigt von, SP, Trainingszeit), `total_training_time`, `training_order`, `unresolved` (unbekannte Namen), `cargo_ignored` | SDE (Typen, Dogma), ESI `/skills`, `/attributes` |
| `get_type_info` | `name_or_id` (Pflicht) | `name`, `group`, `category`, `volume`, `fitting` (Powergrid, CPU, Kalibrierung), `slots` (bei Schiffen), `required_skills`, `attributes`, `sde_release`. Bei unbekanntem Namen: Fehler mit Vorschlägen. | SDE |

**Regeln von `check_fit`:** Geprüft werden Schiff, Module, Ladungen sowie Drohnen und Fighter mit
allen Voraussetzungen (rekursiv). Sonstige Fracht wird ignoriert und unter `cargo_ignored`
aufgeführt. Trainingszeiten gelten für Omega-Klone mit den aktuellen Charakterattributen aus ESI (ohne
Booster; Alpha-Klone trainieren halb so schnell) – ESI liefert den Klonstatus nicht, deshalb
steht das als Hinweis in der Antwort. `flyable` ist `false`, solange ein Name nicht aufgelöst
werden konnte.

### Universum und Markt

| Tool | Parameter | Ausgabe (Auszug) | Quellen |
|---|---|---|---|
| `resolve_names` | `names`, `ids` (zusammen höchstens 100) | `by_name` (Name → ID und Kategorie), `by_id` (ID → Name nach Kategorie), `unresolved_names`, `unresolved_ids` | ESI `/universe/ids`, `/universe/names` |
| `get_market_prices` | `items` (1–20, Pflicht), `hub` oder `region` | je Item `best_sell`, `best_buy`, `spread_pct`, `sell_volume`, `buy_volume`, `order_count`, `average_price`, `adjusted_price`; `market`, `station`, `unresolved` | ESI `/markets/{region}/orders`, `/markets/prices`; SDE |
| `get_route` | `origin`, `destination` (Pflicht), `mode` (`shortest`, `secure`, `insecure`) | `systems` (Name, Sicherheit, Region, Kills und Sprünge der letzten Stunde), `jumps`, `lowsec_systems`, `nullsec_systems`, `ship_kills_total`, `pod_kills_total`, `min_security` | ESI `/route`, `/universe/system_kills`, `/universe/system_jumps`; SDE |
| `get_system_info` | `name` (Pflicht) | `system`, `constellation`, `region`, `security` (gerundet wie im Spiel), `security_raw`, `security_class`, `stations`, Kills und Sprünge | SDE; ESI `/universe/names`, Kills, Sprünge |

### Rechte und generischer Zugriff

| Tool | Parameter | Ausgabe (Auszug) | Quellen |
|---|---|---|---|
| `get_capabilities` | `character` (leer = alle freigegebenen) | `requested_scopes`, `write_access`; je Charakter `granted_scopes`, `missing_scopes`, `tools` (`available`, ggf. `missing_scopes`/`missing_optional_scopes`), `esi_get_routes` (Zahl nutzbarer Routen), `corporation_roles`, Hinweise | Token-Speicher; ESI `/characters/{id}/roles` |
| `esi_get` | `path` (Pflicht), `character`, `params`, `limit` | `path`, `scope`, `data` (Rohdaten; Listen auf `limit` gekürzt mit `total_count`/`truncated`), `names` (ID → Name) | jede GET-Route aus `data/esi_routes.json`; SDE, `/universe/names` |
| `set_waypoint` | `destination` (Pflicht), `character`, `clear_other_waypoints`, `add_to_beginning` | `destination`, `destination_id`, gesetzte Optionen | ESI `POST /ui/autopilot/waypoint`; SDE, `/universe/ids` |

**Regeln von `esi_get`:** Nur Pfade aus der Routentabelle (173 GET-Routen der ESI-Spec zum
Compatibility-Date). `{character_id}`, `{corporation_id}` und `{alliance_id}` werden für den
gewählten Charakter ausgefüllt; eine fremde `character_id` wird abgelehnt. Die Parameter `token`
und `datasource` sind verboten. Paginierte Routen ohne `page` werden komplett geholt (Zeitbudget
5 s). Corp-Routen liefern ohne passende Corporation-Rolle ESI 403; die Meldung sagt das.

### Aktionen im Spiel

| Tool | Parameter | Ausgabe (Auszug) | ESI | Scope |
|---|---|---|---|---|
| `set_waypoint` | `destination` (Pflicht), `character`, `clear_other_waypoints`, `add_to_beginning` | `destination`, `destination_id`, gesetzte Optionen | `POST /ui/autopilot/waypoint` | `esi-ui.write_waypoint.v1` |
| `save_fitting` | `eft` (Pflicht), `name` (≤ 50), `description` (≤ 500), `character` | `fitting_id`, `name`, `ship`, `item_count`, `slots` (belegt/verfügbar) | `POST /characters/{id}/fittings` | `esi-fittings.write_fittings.v1` |
| `delete_fitting` | `fitting_id` (Pflicht), `character` | `fitting_id`, `name`, `deleted` | `DELETE /characters/{id}/fittings/{fitting_id}` | `esi-fittings.write_fittings.v1` |
| `open_market_window` | `item` (Name oder Type-ID, Pflicht), `character` | `item`, `type_id`, `opened` | `POST /ui/openwindow/marketdetails` | `esi-ui.open_window.v1` |
| `open_info_window` | `target` (Name oder ID, Pflicht), `character` | `target`, `target_id`, `opened` | `POST /ui/openwindow/information` | `esi-ui.open_window.v1` |
| `open_contract_window` | `contract_id` (Pflicht), `character` | `contract_id`, `opened` | `POST /ui/openwindow/contract` | `esi-ui.open_window.v1` |

Gemeinsame Regeln: `readOnlyHint: false` (nur `delete_fitting` mit `destructiveHint: true`);
Beschreibung beginnt mit „SCHREIBT ins Spiel“ bzw. „ÖFFNET ein Fenster im Client“ und verlangt einen
ausdrücklichen Wunsch des Nutzers; höchstens 10 Aktionen pro Minute je Charakter (`rate_limited`,
gezählt vor dem ESI-Aufruf); jede Aktion steht mit Tool, Charakter und Ziel im Log, Tokens nie.
Schreibende ESI-Aufrufe werden nie automatisch wiederholt (kein doppeltes Fitting nach Timeout).
Wegpunkte und Fenster wirken nur bei eingeloggtem Charakter, ESI antwortet trotzdem mit 204.

**Regeln von `save_fitting`:** Der EFT-Text wird mit dem Parser von `check_fit` gelesen. Der Slot
eines Moduls ergibt sich aus seinen Dogma-Effekten (11 Low, 13 Mid, 12 High, 2663 Rig, 3772
Subsystem); die Flags werden der Reihe nach vergeben (`LoSlot0` …). Drohnen kommen in die
`DroneBay`, Fighter in die `FighterBay`, alles andere aus dem Frachtraum-Teil sowie die in Module
geladene Munition (ein Stück je Modul) in den `Cargo`. Geprüft wird nur die Anzahl je Slotart gegen
die Slots des Schiffs (bei T3 zusätzlich die Slot-Modifikatoren der Subsysteme) – nicht CPU,
Powergrid, Hardpoints oder Rig-Größe. Ein unbekannter Name (`unresolved_items`) oder zu viele Module
(`too_many_modules`) verhindern das Speichern ganz. Die angelegte `fitting_id` speichert der Server
in SQLite (`mcp_fittings`); `delete_fitting` löscht nur diese (`not_own_fitting` sonst).

Bei `get_market_prices` gilt im Hub-Modus nur die Hub-Station (z. B. Jita IV – Moon 4 – Caldari
Navy Assembly Plant); mit `region` zählen alle Orders der Region. `region` hat Vorrang vor `hub`.

---

## 3. Sicherheitsmodell

### 3.1 Schutzgüter und Bedrohungen

| Bedrohung | Maßnahme |
|---|---|
| Unbefugte rufen `/mcp` auf und lesen Charakterdaten | Bearer-Token mit mindestens 32 Zeichen, Vergleich in konstanter Zeit (`hmac.compare_digest`), sonst 401 |
| Fremde melden eigene Charaktere an | Allowlist; abgelehnte Tokens werden sofort widerrufen und nie gespeichert; `/auth/login` zusätzlich hinter Basic Auth |
| CSRF/Code-Injection beim SSO-Rücksprung | `state` einmalig mit 10 Minuten Gültigkeit, PKCE S256, JWT-Prüfung über JWKS (Signatur, `iss`, `aud`, `sub`) |
| Diebstahl der Datenbank (Backup, Volume) | Refresh-Tokens Fernet-verschlüsselt; Schlüssel nur in `.env`. Access-Tokens nie auf der Platte |
| Tokens oder Secrets in Logs | Kein Logging von Tokens, Secrets oder Authorization-Headern; `RedactingFilter` als zweite Linie; uvicorn-Access-Log aus, eigenes Log ohne Query-Strings |
| Personenbezug durch IP-Adressen | IPs in App- und nginx-Logs gekürzt (IPv4 /24, IPv6 /48) |
| Ausbruch aus dem Container | Non-root (UID 10001), Read-only-Root-FS, nur `/data` und tmpfs `/tmp` beschreibbar, `no-new-privileges`, alle Capabilities entfernt |
| Direkter Zugriff am Proxy vorbei | Port nur auf `127.0.0.1`; Host-Prüfung des MCP-SDK (DNS-Rebinding-Schutz) |
| Ungewollte Änderungen im Spiel | Lesende Scopes plus drei schreibende (Wegpunkt, Fittings, Fenster). Die sechs Aktions-Tools sind als nicht nur lesend gekennzeichnet (Claude fragt je nach Einstellung nach), auf 10 pro Minute je Charakter begrenzt und protokolliert. `delete_fitting` löscht nur Fittings, die der Server selbst angelegt hat – ein geleakter Token kann keine eigenen Fits zerstören. Kein Kauf, Verkauf, Vertrag, Mail oder Item-Bewegung. Übrige POSTs an ESI sind Abfragen (`/universe/ids`, `/universe/names`, `/route`, `/assets/names`). `write_contacts` wird nicht angefordert. `esi_get` kennt nur GET-Routen |
| Verwundbare Abhängigkeiten oder Basis-Image | Dependabot (Python, Docker, Actions), täglicher Update-Lauf, wöchentlicher Neubau mit aktuellem Basis-Image, CI vor jedem Deploy |
| Kompromittierter Update-Mechanismus | Kein Docker-Socket im Container; der Server baut selbst aus `main`, nur Fast-Forward, nur bei grüner CI; Rollback bei fehlgeschlagenem Healthcheck |
| Schadcode über `main` (gekaperter GitHub-Account, manipulierte GitHub Action im Auto-Merge) | `update.sh` läuft als root: Änderungen an `docker-compose.yml` und `deploy/` werden nie automatisch übernommen, sondern brauchen `ALLOW_DEPLOY_CHANGES=1`. Übriger Code läuft nur im gehärteten Container (Zugriff auf die eigenen EVE-Tokens bleibt möglich: lesend plus Wegpunkte). GitHub-Account mit 2FA schützen. Offen: GitHub Actions sind per Versions-Tag statt Commit-SHA gepinnt |
| Secrets im öffentlichen Repo | `.env` in `.gitignore`, nur Platzhalter in `.env.example`, GitHub Secret Scanning mit Push Protection (in den Repo-Einstellungen einzuschalten, siehe README) |

### 3.2 SPEC §6 Punkt für Punkt

| Anforderung | Umsetzung |
|---|---|
| `/mcp` nur mit gültigem Bearer-Token, konstantzeitig, sonst 401; Token min. 32 Byte, rotierbar per Neustart | `BearerAuthMiddleware` in `web.py`; Mindestlänge in `config.py`; Rotation siehe 4.5 |
| `/auth/login`, `/auth/status` hinter nginx Basic Auth | `deploy/nginx/eve-mcp.conf.example` |
| Charakter-Allowlist, Ablehnung und sofortiger Widerruf | `/auth/callback` in `web.py`, `SsoClient.revoke` |
| Refresh-Tokens verschlüsselt (Fernet), Access-Tokens nur im Speicher | `crypto.py`, `tokens.py` |
| Keine Tokens/Secrets/Authorization-Header in Logs; IPs anonymisiert | `logsetup.py`, `AccessLogMiddleware`, nginx-`log_format eve_mcp_anon` |
| Kein Token in URLs oder Query-Strings | Bearer nur im Header; SSO-Code wird sofort eingelöst und nicht geloggt; nginx loggt `$uri` ohne Query |
| Container: Non-root, Read-only, nur `/data`, `no-new-privileges`, nur interner Port | `Dockerfile`, `docker-compose.yml` |
| `.env` in `.gitignore`, `.env.example` mit Platzhaltern; Secret Scanning und Dependabot | `.gitignore`, `.env.example`, `.github/dependabot.yml`; Secret Scanning, Push Protection und Dependabot-Warnungen schaltet der Repo-Inhaber in den GitHub-Einstellungen ein (README, Voraussetzungen) |

---

## 4. Betrieb

### 4.1 Konfiguration

Alle Werte stehen in `/opt/eve-mcp/.env` (siehe `.env.example`).

| Variable | Pflicht | Bedeutung |
|---|---|---|
| `PUBLIC_BASE_URL` | ja | Öffentliche Basis-URL, z. B. `https://eve-mcp.example.com` |
| `MCP_API_TOKEN` | ja | Bearer-Token für Claude, mindestens 32 Zeichen |
| `EVE_CLIENT_ID`, `EVE_CLIENT_SECRET` | ja | EVE-Anwendung |
| `EVE_CALLBACK_URL` | nein | Standard `PUBLIC_BASE_URL` + `/auth/callback` |
| `ALLOWED_CHARACTER_IDS` | für Tools | Kommagetrennte Character-IDs; die erste ist der Standard |
| `TOKEN_ENCRYPTION_KEY` | ja | Fernet-Schlüssel |
| `ESI_COMPATIBILITY_DATE` | nein | Standard `2026-11-19`; nur bewusst ändern (siehe 4.6) |
| `ESI_USER_AGENT_CONTACT`, `ESI_USER_AGENT_URL` | ja | Kontakt und Projekt-URL für den User-Agent an Fenris Creations (Betreiber von EVE Online, ehemals CCP Games) |
| `DATA_DIR` | nein | Standard `/data` |
| `LOG_LEVEL` | nein | `DEBUG`, `INFO` (Standard), `WARNING`, `ERROR` |
| `DEFAULT_HUB` | nein | `jita` (Standard), `amarr`, `dodixie`, `rens`, `hek` |
| `SDE_REFRESH_HOURS` | nein | Prüfintervall für neue SDE-Stände, Standard 6 |
| `HOST_PORT` | nein | Nur Compose: Port auf `127.0.0.1`, Standard 8000 |

Nach jeder Änderung: `sudo docker compose up -d` (erstellt den Container mit der neuen `.env`).

### 4.2 Update-Ablauf

`deploy/update.sh` wird von `eve-mcp-update.timer` (täglich 04:30) und
`eve-mcp-rebuild.timer` (sonntags 05:15, mit `--rebuild`) gestartet:

1. Sperre über `flock` (`/run/lock/eve-mcp-update.lock`), damit nie zwei Läufe gleichzeitig laufen.
2. `git fetch origin main`. Nur ein Fast-Forward wird übernommen; weicht der lokale Stand ab,
   bricht das Skript mit Meldung ab.
3. GitHub-API (ohne Token, öffentliches Repo): Gibt es für genau diesen Commit einen erfolgreichen
   Lauf von `ci.yml`? Wenn nicht, bleibt alles unverändert. Owner/Repo kommen aus dem Git-Remote.
   Ändert der neue Stand `docker-compose.yml` oder `deploy/`, wird er nicht übernommen (Exit-Code 1
   mit Hinweis), bis das Skript mit `ALLOW_DEPLOY_CHANGES=1` gestartet wird; ein `--rebuild` des
   aktuellen Stands läuft trotzdem.
4. Laufendes Image als `eve-mcp:previous` sichern, `git merge --ff-only`, `docker compose build`
   (bei `--rebuild` mit `--pull --no-cache`). Scheitert der Build, wird der Git-Stand zurückgesetzt.
5. `docker compose up -d`, dann bis zu 120 s auf `healthy` warten.
6. Erfolg: verwaiste Images aufräumen. Misserfolg: Commit und `eve-mcp:previous` wiederherstellen,
   Container ohne Build neu starten, Exit-Code 1.

Optionale Umgebungsvariablen des Skripts: `REPO_DIR`, `GITHUB_API`, `GITHUB_REPO`,
`HEALTH_TIMEOUT`, `HEALTH_INTERVAL`, `LOCK_FILE`, `ALLOW_DEPLOY_CHANGES`.

In GitHub mergt die CI Dependabot-Pull-Requests für Patch- und Minor-Updates automatisch, sobald
Lint, Tests und Docker-Build grün sind; Major-Updates bleiben zur manuellen Prüfung liegen.
Dependabot wartet 7 Tage nach einer Veröffentlichung, bevor es ein Update vorschlägt.

### 4.3 Logs

| Quelle | Befehl | Inhalt |
|---|---|---|
| Anwendung | `sudo docker compose logs -f eve-mcp` | Start, SDE-Sync, Login-Ereignisse, eine Zeile je Anfrage (Methode, Pfad, Status, Dauer, gekürzte IP) |
| nginx | `/var/log/nginx/eve-mcp.access.log` | gekürzte IP, ohne Query-String |
| Updates | `journalctl -u eve-mcp-update.service -u eve-mcp-rebuild.service` | Zeitgestempelte Schritte von `update.sh` |

Die Container-Logs sind auf 3 × 10 MB begrenzt.

### 4.4 Backups

Wichtig ist vor allem die **`.env`** (Secrets, Schlüssel, Allowlist): getrennt und verschlüsselt
sichern, z. B. im Passwortmanager.

Das Volume `/data` enthält Cache, SDE-Kopie, verschlüsselte Refresh-Tokens und die Liste der über
`save_fitting` angelegten Fittings. Geht es verloren, lädt der Server die SDE neu, jeder Charakter
muss sich einmal neu anmelden, und früher angelegte Fittings lassen sich nur noch im Spiel löschen.
Wer es trotzdem sichern möchte (bei gestopptem Container, damit SQLite konsistent ist):

```bash
cd /opt/eve-mcp && sudo docker compose stop
```

```bash
sudo mkdir -p /root/eve-mcp-backup && sudo docker run --rm --volumes-from "$(sudo docker compose ps -aq eve-mcp)" -v /root/eve-mcp-backup:/backup debian:stable-slim tar czf "/backup/eve-mcp-data-$(date +%F).tar.gz" -C /data .
```

```bash
sudo docker compose start
```

Das Backup enthält verschlüsselte Refresh-Tokens; es ist nur zusammen mit dem
`TOKEN_ENCRYPTION_KEY` nutzbar. Beides nicht am selben Ort aufbewahren.

### 4.5 Schlüssel und Secrets rotieren

| Secret | Vorgehen | Folge |
|---|---|---|
| `MCP_API_TOKEN` | Neuen Wert erzeugen, in `.env` eintragen, `sudo docker compose up -d`, Token im Claude-Connector ersetzen | Alter Token sofort ungültig |
| `TOKEN_ENCRYPTION_KEY` | Neuen Fernet-Schlüssel erzeugen, eintragen, `sudo docker compose up -d` | Gespeicherte Refresh-Tokens sind nicht mehr lesbar; jeder Charakter muss sich über `/auth/login` neu anmelden |
| `EVE_CLIENT_SECRET` | Auf developers.eveonline.com neu erzeugen, eintragen, `sudo docker compose up -d` | Zeigt `/auth/status` danach ungültige Logins, die Charaktere neu anmelden |
| Basic Auth | `sudo htpasswd /etc/nginx/eve-mcp.htpasswd <benutzer>` | Sofort wirksam |

Befehle zum Erzeugen stehen in `.env.example`.

### 4.6 ESI-Compatibility-Date

ESI versioniert über den Header `X-Compatibility-Date`. Der Server sendet den festen Wert aus
`ESI_COMPATIBILITY_DATE`. Ein neueres Datum kann geänderte Antworten bedeuten; deshalb nur bewusst
anheben, nachdem die Änderungen unter
[esi.evetech.net/meta/compatibility-dates](https://esi.evetech.net/meta/compatibility-dates)
geprüft und die Tests (auch `-m live`) mit dem neuen Wert gelaufen sind.

---

## 5. Abweichungen von der Spec

Gegenüber SPEC v1.0 (16.12.2026). Alle Punkte sind in [SPEC v1.2](docs/SPEC.md) übernommen; die
Tabelle bleibt als Nachweis, was sich warum geändert hat.

| Thema | SPEC v1.0 | Umsetzung | Begründung |
|---|---|---|---|
| Statische Spieldaten | ESI `/universe/*`, `/dogma/*` | Lokale Kopie der SDE von `sde.evetech.net` in SQLite | Fenris Creations hat die statischen `/universe`-Routen mit dem Compatibility-Date `2026-11-19` entfernt; Details in [DESIGN.md §8](docs/DESIGN.md#8-statische-spieldaten-sde-api-statt-esi-universe-abweichung-von-spec) |
| Stationsnamen | – | weiter über ESI `/universe/names` | stehen nicht in der SDE |
| Container-Image | optional über GHCR | Server baut selbst | Ein Server, keine zusätzliche Registry nötig ([DESIGN.md §5](docs/DESIGN.md#5-automatische-aktualisierung)) |
| Scopes | 19 lesende (§4.2) | 61 inkl. `esi-ui.write_waypoint.v1` (v1.1), 63 mit Fittings und Fenstern (v1.2) | Entscheidung Betreiber ([DESIGN.md §10](docs/DESIGN.md#10-erweiterte-scopes-und-wegpunkte-entscheidung-betreiber-2026-12-17)) |
| Wegpunkte | Nicht-Ziel (§11) | Tool `set_waypoint` | dito |
| Generischer ESI-Zugriff | Phase 2 | `esi_get` schon jetzt | dito |
| Fittings speichern, Client-Fenster | Nicht-Ziel (§11) | `save_fitting`, `delete_fitting`, `open_*_window`; 63 Scopes | Entscheidung Betreiber ([DESIGN.md §11](docs/DESIGN.md#11-fittings-und-client-fenster-entscheidung-betreiber-2026-12-21)) |
