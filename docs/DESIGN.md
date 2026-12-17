# EVE-MCP – Ergänzende Design-Entscheidungen

Stand: 16.12.2026 · ergänzt [`SPEC.md`](SPEC.md) (die Spec bleibt maßgeblich, dieses Dokument hält fest, was darüber hinaus entschieden wurde).

## 1. Zweck

Ein privat genutzter, read-only MCP-Server für EVE Online, betrieben auf einem einzelnen Debian-Server. Nutzer ist ausschließlich der Betreiber. Wichtig sind Sicherheit (keine Secrets im öffentlichen Repo, gehärteter Container, zeitnahe Sicherheits-Patches) und wenig Pflegeaufwand. Kurze Ausfälle (Sekunden) sind akzeptabel.

## 2. Umfang und Reihenfolge

1. Phase 1 (MVP, SPEC §5.1) vollständig inkl. Tests, Doku und Betrieb.
2. Danach Phase 2 (SPEC §5.2), jeweils in eigenen Commits.

## 3. Repository und Git

- Öffentliches Repo, Entwicklung direkt auf `main`.
- Commit und Push nur, wenn Lint, Typecheck und Tests lokal grün sind.
- Keine personenbezogenen Daten, Domains, Character-IDs oder Secrets im Repo; Beispiele nutzen `example.com` und erfundene IDs.
- GitHub-Einstellungen: Secret Scanning mit Push Protection, Dependabot-Alerts und Security-Updates aktiviert.

## 4. Betrieb

- Docker Compose, **ein** Container `eve-mcp`, Volume für `/data`.
- nginx und certbot laufen auf dem Host. Der Container lauscht nur auf `127.0.0.1:${HOST_PORT:-8000}`.
- Repo wird auf dem Server geklont (Vorschlag `/opt/eve-mcp`); `.env` liegt dort und ist per `.gitignore` ausgeschlossen.

## 5. Automatische Aktualisierung

Ziel: Sicherheitslücken schließen sich ohne Handarbeit. Ausfälle von wenigen Sekunden beim Container-Tausch sind in Ordnung.

**Ablauf** (`deploy/update.sh`, gestartet von einem systemd-Timer auf dem Host; eine gleichwertige Cron-Zeile ist dokumentiert):

- **Täglich (04:30 Serverzeit):** `git fetch`. Ist `origin/main` neuer als der laufende Stand **und** ist der GitHub-Actions-Lauf für genau diesen Commit erfolgreich, wird gebaut und der Container ersetzt. Ist die CI rot oder noch nicht fertig, bleibt der alte Stand.
- **Wöchentlich:** Neubau mit `--pull --no-cache`, auch ohne neue Commits, damit Patches des Basis-Images (Debian, Python) ankommen.
- **Nach jedem Tausch:** Healthcheck auf `/healthz`. Schlägt er fehl, wird das vorherige Image wiederhergestellt.
- Die GitHub-API wird ohne Token gelesen (öffentliches Repo); Owner/Repo werden aus dem Git-Remote ermittelt, nicht fest eingetragen.

### Verworfene Ansätze

| Ansatz | Warum nicht |
|---|---|
| Container aktualisiert sich selbst / Watchtower / Updater-Sidecar | Braucht den Docker-Socket im Container = Root-Rechte auf dem Host; widerspricht der Härtung aus SPEC §6. |
| Fertiges Image aus GHCR ziehen | Zusätzliche Registry ohne Mehrwert bei einem einzigen Server; der Server baut selbst. |
| Zero-Downtime (zwei Container, nginx-Umschaltung) | Unnötig für einen einzelnen Nutzer; wenige Sekunden Ausfall sind akzeptiert. |

## 6. Abhängigkeiten

- Python-Abhängigkeiten über `uv` mit Lockfile (`uv.lock`) – reproduzierbare Builds.
- Dependabot wöchentlich für `uv`, `docker` und `github-actions`.
- **Automatisches Mergen** von Dependabot-PRs, wenn die CI grün ist (Entscheidung des Betreibers). Absicherungen:
  - nur Patch- und Minor-Updates; Major-Updates bleiben als PR zur manuellen Prüfung,
  - Dependabot-`cooldown` von 7 Tagen: neu veröffentlichte Versionen werden erst nach einer Woche vorgeschlagen (Schutz vor kurzlebigen, manipulierten Releases),
  - nach dem Merge stößt der Workflow die CI auf `main` erneut an, damit der Server den Stand als „grün“ erkennt.
- Restrisiko (bewusst akzeptiert): Eine manipulierte Abhängigkeit, die die Tests besteht, würde automatisch ausgerollt.

## 7. Kleinere Festlegungen

- Python 3.13 im Container (SPEC: 3.12+).
- Aktuelles MCP Python SDK (2.x).
- `ESI_COMPATIBILITY_DATE` in `.env.example` mit `2026-11-19` vorbelegt (neuester von ESI gelisteter Wert zum Stand dieses Dokuments).
- nginx-Beispiel schreibt Access-Logs mit gekürzten IPs; eine Beschränkung von `/mcp` auf Anthropics IP-Bereiche ist auskommentiert enthalten.
- Wird ein nicht erlaubter Charakter eingeloggt, zeigt die Ablehnungsseite dessen Character-ID (zum Befüllen von `ALLOWED_CHARACTER_IDS`); der Token wird trotzdem sofort widerrufen.
- Trainingszeiten gelten für Omega-Klone; ESI liefert den Klonstatus nicht, die Ausgabe weist darauf hin.
- Claude-Connector: Anmeldeart „API key“, Senden als „Authorization: Bearer“.

## 8. Statische Spieldaten: SDE-API statt ESI-`/universe` (Abweichung von SPEC)

Mit dem ESI-Compatibility-Date `2026-11-19` hat Fenris Creations (ehemals CCP Games) die statischen `/universe`-Routen entfernt (`/universe/types`, `/universe/systems`, `/universe/stations`, `/universe/groups`, `/universe/categories`, `/universe/regions`, `/universe/constellations` u. a.). Ersatz ist die offizielle SDE-API unter `https://sde.evetech.net/tranquility/latest/` (CDN, unabhängig von der Downtime). Erhalten bleiben auf ESI: `/universe/ids`, `/universe/names`, `/universe/structures`, `/universe/system_jumps`, `/universe/system_kills`, ebenso `/dogma/attributes`.

**Entscheidung:** Der Server synchronisiert die benötigten SDE-Tabellen als JSON Lines in die SQLite-Datenbank (beim Start im Hintergrund, danach alle 6 h; eine Tabelle wird nur neu geladen, wenn sich ihr `version`-Feld geändert hat). Alle Item-, Skill-, Dogma-, System- und Regionsdaten kommen damit lokal aus SQLite – schnell genug für die 10-s-Grenze und auch für Namenssuche nutzbar.

Tabellen: `types`, `typeDogma`, `groups`, `categories`, `dogmaAttributes`, `dogmaUnits`, `mapSolarSystems`, `mapConstellations`, `mapRegions`, `npcStations` (ca. 28 MB komprimierter Download beim ersten Start).

Stationsnamen stehen nicht in der SDE; sie kommen weiter über ESI `/universe/names`.

| Verworfen | Warum |
|---|---|
| Älteres Compatibility-Date (`2026-08-18`) festhalten | Funktioniert nur, bis Fenris alte Daten abschaltet; gegen die Richtung des Herstellers. |
| SDE-API pro Datensatz abfragen | Erste Abfragen mit vielen Items (z. B. 300 Skills) würden die 10-s-Grenze reißen; keine lokale Namenssuche. |

## 9. Nicht-Ziele

Wie SPEC §11 (außer Wegpunkten, siehe §10), zusätzlich: kein Zero-Downtime-Deployment, kein
eigenes Container-Registry-Setup.

## 10. Erweiterte Scopes und Wegpunkte (Entscheidung Betreiber, 2026-12-17)

Ersetzt SPEC v1.0 §4.2 (19 Scopes) und die Wegpunkte aus SPEC v1.0 §11; in SPEC v1.1 übernommen.

- **Scopes:** alle lesenden Scopes, die der Betreiber in der EVE-Anwendung freigegeben hat, plus
  `esi-ui.write_waypoint.v1` – zusammen 61, fest in `sso.SCOPES`. `esi-characters.write_contacts.v1`
  wird bewusst nicht angefordert (Schreibrecht ohne Anwendungsfall). Die Corp-Wallet-Scopes
  (`esi-wallet.read_corporation_wallet.v1`, veraltet, und `…_wallets.v1`) hat der Betreiber
  abgewählt; `esi-characters.read_contacts.v1` ist ergänzt. Die Liste muss exakt zur Anwendung
  passen (Betreiberentscheidung: keine Toleranz, keine Konfiguration über `.env`).
- **Rechte sichtbar machen:** `get_capabilities` meldet je Charakter erteilte und fehlende Scopes,
  nutzbare Tools und Corporation-Rollen. Jedes Charakter-Tool prüft seinen Scope vorab
  (`capabilities.TOOL_SCOPES`); die Server-Instructions verweisen darauf.
- **Generischer Zugriff:** `esi_get` statt eigener Tools für Kalender, Blueprints, Industrie,
  Klone, Verträge, Killmails und Corp-Daten. Die erlaubten Routen stammen aus der OpenAPI-Spec zum
  Compatibility-Date (`scripts/make_esi_routes.py` → `src/eve_mcp/data/esi_routes.json`); bei einem
  neuen Compatibility-Date wird die Tabelle neu erzeugt.
- **Corp-Daten:** Die Corp-Scopes werden angefordert, eigene Corp-Tools gibt es nicht. Ohne
  Corporation-Rolle im Spiel (NPC-Corp) liefert ESI 403; die Fehlermeldung nennt die Rolle als
  Ursache.
- **Wegpunkte:** `set_waypoint` (System oder NPC-Station) ist die einzige ändernde Aktion, als
  nicht nur lesend gekennzeichnet; die Tool-Beschreibung verlangt einen ausdrücklichen Wunsch des
  Nutzers.
- **Folge für Betreiber:** Nach dem Update muss jeder Charakter sich einmal neu anmelden, damit die
  neuen Scopes erteilt werden. Fehlt ein angeforderter Scope in der EVE-Anwendung, scheitert der
  Login.
