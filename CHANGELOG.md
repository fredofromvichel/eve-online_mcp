# Changelog

Alle nennenswerten Änderungen an diesem Projekt. Format nach
[Keep a Changelog](https://keepachangelog.com/de/1.1.0/), Versionierung nach
[Semantic Versioning](https://semver.org/lang/de/).

## [Unreleased]

### Hinzugefügt

- Tool `save_fitting`: speichert einen EFT-Fit als Personal Fitting im Spiel (Slots über
  Dogma-Effekte, Drohnen in die Drohnenbucht, Munition in den Frachtraum; kein Speichern bei
  unbekannten Namen oder zu vielen Modulen).
- Tool `delete_fitting`: löscht nur Fittings, die über `save_fitting` angelegt wurden.
- Tools `open_market_window`, `open_info_window`, `open_contract_window`: öffnen Fenster im
  Spielclient.
- Schutz für alle Aktionen im Spiel: 10 pro Minute je Charakter, Audit-Log ohne Tokens, keine
  automatische Wiederholung.
- Fehlermeldungen beginnen mit einem Code (`missing_scope:`, `unresolved_items:` …).
- Lizenz: MIT (`LICENSE`), Spieldaten von Fenris Creations ausgenommen.
- Tool `get_capabilities`: erteilte und fehlende Scopes je Charakter, nutzbare Tools,
  Corporation-Rollen.
- Tool `esi_get`: generischer Lesezugriff auf alle 173 GET-Routen der ESI-Spec mit Scope-Prüfung
  und Namensauflösung.
- Tool `set_waypoint`: setzt einen Autopilot-Wegpunkt (einzige ändernde Aktion).
- Englische README (`README.en.md`); ein Test hält die Scope-Listen beider READMEs mit dem Code
  synchron.
- README-Abschnitt „Andere KI-Clients“ (ChatGPT, Copilot, Codex) mit nötigen Ergänzungen.
- Jedes Charakter-Tool prüft vorab, ob der nötige Scope erteilt ist, und nennt ihn sonst.

### Geändert

- Angeforderte Scopes auf 63 erweitert: plus `esi-fittings.write_fittings.v1` und
  `esi-ui.open_window.v1`. **Beide zuerst in der EVE-Anwendung freigeben, dann deployen, dann
  jeden Charakter neu anmelden.**
- SDE speichert die Dogma-Effekte je Typ; beim ersten Start nach dem Update wird `typeDogma`
  einmal neu importiert.
- `docs/SPEC.md` auf Version 1.2 fortgeschrieben.
- Angeforderte Scopes von 19 auf 61 erweitert (alle in der EVE-Anwendung freigegebenen lesenden
  Scopes inkl. Kontakte, ohne Corp-Wallets, plus `esi-ui.write_waypoint.v1`). **Nach dem Update jeden Charakter neu anmelden**
  (`/auth/login`); fehlt einer der Scopes in der EVE-Anwendung, scheitert der Login.
- Verständliche Fehlermeldung bei ESI 403 wegen fehlender Corporation-Rolle.
- `docs/SPEC.md` auf Version 1.1 fortgeschrieben (Scopes, Wegpunkte, SDE, `esi_get`,
  `get_capabilities`, Betrieb).
- Hersteller in der Doku: Fenris Creations (bis Mai 2026 CCP Games), Markenhinweis aktualisiert.

### Behoben

- `.gitignore` schloss mit `data/` auch Paketdaten unter `src/` aus; jetzt nur `/data/`.

## [0.1.0] - 2026-12-16

Erste Version (Phase 1 / MVP aus `docs/SPEC.md` §5.1).

### Hinzugefügt

- Remote-MCP-Server über Streamable HTTP unter `/mcp`, geschützt per Bearer-Token.
- Login über EVE SSO (`/auth/login`, `/auth/callback`) mit PKCE, JWT-Prüfung über JWKS,
  Charakter-Allowlist und sofortigem Widerruf fremder Tokens; Statusseite `/auth/status`;
  Healthcheck `/healthz`.
- Fernet-verschlüsselte Refresh-Tokens in SQLite, automatische Erneuerung mit Rotation,
  Erkennung ungültiger Logins.
- ESI-Client mit Cache (`Expires`/`ETag`), Retries, Beachtung des Fehlerlimits, Paginierung mit
  Zeitbudget und Rückfall auf zwischengespeicherte Daten bei ESI-Ausfall.
- Lokale Kopie der statischen Spieldaten (SDE) mit automatischer Aktualisierung.
- 15 nur lesende Tools: `character_overview`, `get_skills`, `get_skill_queue`, `get_assets`,
  `get_wallet`, `get_market_orders`, `get_standings`, `get_loyalty_points`, `get_fittings`,
  `check_fit`, `get_type_info`, `resolve_names`, `get_market_prices`, `get_route`,
  `get_system_info`.
- Docker-Image (non-root, Read-only-Root-FS) und `docker-compose.yml`.
- nginx-Beispielkonfiguration mit TLS, Basic Auth und anonymisierten Logs.
- Automatische Aktualisierung über `deploy/update.sh` und systemd-Timer: täglich nur bei grüner CI,
  wöchentlicher Neubau, Rollback bei fehlgeschlagenem Healthcheck; Änderungen an
  `docker-compose.yml` und `deploy/` nur nach manueller Freigabe.
- GitHub Actions (Lint, Typprüfung, Tests, Docker-Smoke-Test) und Dependabot mit automatischem
  Merge von Patch- und Minor-Updates.
- Dokumentation: `README.md`, `DOCS.md`, `docs/SPEC.md`, `docs/DESIGN.md`.

