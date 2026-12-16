# Changelog

Alle nennenswerten Änderungen an diesem Projekt. Format nach
[Keep a Changelog](https://keepachangelog.com/de/1.1.0/), Versionierung nach
[Semantic Versioning](https://semver.org/lang/de/).

## [Unreleased]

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
  wöchentlicher Neubau, Rollback bei fehlgeschlagenem Healthcheck.
- GitHub Actions (Lint, Typprüfung, Tests, Docker-Smoke-Test) und Dependabot mit automatischem
  Merge von Patch- und Minor-Updates.
- Dokumentation: `README.md`, `DOCS.md`, `docs/SPEC.md`, `docs/DESIGN.md`.

[Unreleased]: https://github.com/fredofromvichel/eve-online_mcp/compare/v0.1.0...HEAD
[0.1.0]: https://github.com/fredofromvichel/eve-online_mcp/releases/tag/v0.1.0
