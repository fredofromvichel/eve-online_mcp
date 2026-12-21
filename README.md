# eve-mcp – EVE Online für Claude

🇬🇧 [English version](README.en.md)

Ein selbst gehosteter **MCP-Server** (Model Context Protocol), über den Claude die Daten deiner
EVE-Online-Charaktere lesen kann: Standort, Skills, Assets, Wallet, Marktorders, Fittings – dazu
Marktpreise, Routen und statische Spieldaten. Der Server läuft als Docker-Container auf einem
eigenen Debian-Server hinter nginx und wird in Claude (Web, Desktop, Mobil) als
**Custom Connector** eingebunden.

- **Überwiegend lesend.** Nur auf ausdrücklichen Wunsch wirkt der Server ins Spiel: Wegpunkt setzen,
  Fittings speichern und selbst angelegte wieder löschen, Markt-, Info- und Vertragsfenster im Client
  öffnen. Kaufen, verkaufen, Verträge annehmen, Mails senden oder Items bewegen kann er nicht.
- **Nur für dich.** Zugriff auf `/mcp` nur mit Bearer-Token; nur freigegebene Charaktere
  (Allowlist).
- **Ohne persönliche Daten im Repo.** Domain, Character-IDs, Schlüssel und Kontaktadresse stehen
  ausschließlich in der `.env` auf dem Server.

> Detaillierte Beschreibung von Architektur, Tools, Sicherheitsmodell und Betrieb: [DOCS.md](DOCS.md).
> Anforderungen: [docs/SPEC.md](docs/SPEC.md), Design-Entscheidungen: [docs/DESIGN.md](docs/DESIGN.md).

---

## Inhalt

1. [Was kann der Server?](#was-kann-der-server)
2. [Wie funktioniert er?](#wie-funktioniert-er)
3. [Sicherheit in Kürze](#sicherheit-in-kürze)
4. [Voraussetzungen](#voraussetzungen)
5. [Einrichtung in 10 Schritten](#einrichtung-in-10-schritten)
6. [Updates und Rollback](#updates-und-rollback)
7. [Fehlerbehebung](#fehlerbehebung)
8. [Grenzen](#grenzen)
9. [Andere KI-Clients](#andere-ki-clients)
10. [Entwicklung](#entwicklung)
11. [Lizenz](#lizenz)

---

## Was kann der Server?

Claude wählt die passenden Tools selbst aus; du fragst einfach in normaler Sprache. Spielbegriffe
(Item-, Schiffs- und Systemnamen) sind englisch wie im Spiel. Alle Charakter-Tools haben einen
optionalen Parameter `character` (Name oder Character-ID); ohne Angabe gilt der erste Charakter
aus `ALLOWED_CHARACTER_IDS`.

| Tool | Liefert | Beispiel-Frage an Claude |
|---|---|---|
| `character_overview` | Corp/Allianz, Sicherheitsstatus, Standort, Schiff, online, ISK, Skillpunkte | „Wo bin ich gerade und mit welchem Schiff?“ |
| `get_skills` | Trainierte Skills mit Stufe und SP, filterbar nach Name oder Gruppe | „Welche Gunnery-Skills habe ich schon auf V?“ |
| `get_skill_queue` | Skill-Queue mit Endzeiten und Restzeit | „Wann läuft meine Skill-Queue leer?“ |
| `get_assets` | Assets gruppiert nach Standort (mit Sicherheitsstatus) | „Wo liegen überall meine Thorax?“ |
| `get_wallet` | Saldo, Journal, Transaktionen, Einnahmen/Ausgaben (1–30 Tage) | „Wie viel ISK habe ich diese Woche verdient?“ |
| `get_market_orders` | Eigene offene Kauf- und Verkaufsorders | „Welche meiner Verkaufsorders laufen bald aus?“ |
| `get_standings` | Standings zu Fraktionen, NPC-Corps und Agenten | „Wie stehe ich bei der Caldari State?“ |
| `get_loyalty_points` | Loyalty Points je NPC-Corp | „Wie viele LP habe ich bei der Federation Navy?“ |
| `get_fittings` | Im Spiel gespeicherte Fittings inkl. EFT-Text | „Zeig mir meine gespeicherten Vexor-Fits.“ |
| `check_fit` | Kann der Charakter einen Fit fliegen? Fehlende Skills, Trainingszeit, Reihenfolge | „Kann ich diesen Fit fliegen? *(EFT einfügen)*“ |
| `get_type_info` | Item-/Schiffsdaten: Fitting-Werte, Slots, benötigte Skills, Attribute | „Wie viel CPU und Powergrid hat eine Vexor?“ |
| `resolve_names` | Namen ↔ IDs (Items, Systeme, Stationen, Charaktere, Corps …) | „Welche Type-ID hat Tritanium?“ |
| `get_market_prices` | Bester Kauf-/Verkaufspreis, Spread und Volumen an einem Hub oder in einer Region | „Was kosten Tritanium und Pyerite gerade in Jita?“ |
| `get_route` | Route mit Sicherheitsstatus und Kills/Sprüngen der letzten Stunde | „Wie komme ich möglichst sicher von Dodixie nach Jita?“ |
| `get_system_info` | Region, Sicherheitsstatus, NPC-Stationen, aktuelle Aktivität | „Ist in Tama gerade viel los?“ |
| `get_capabilities` | Erteilte und fehlende Scopes je Charakter, welche Tools nutzbar sind, Corp-Rollen | „Was darfst du bei meinem Charakter alles abfragen?“ |
| `esi_get` | Generischer Lesezugriff auf jede lesende ESI-Route (Klone, Implantate, Industrie, Verträge, Killmails, Kalender, Corp-Daten …), IDs mit Namen aufgelöst | „Welche Industriejobs laufen gerade?“ |
| `set_waypoint` | ✏️ setzt einen Autopilot-Wegpunkt (System, NPC-Station) im laufenden Spielclient | „Setz Jita als Ziel.“ |
| `save_fitting` | ✏️ speichert einen EFT-Fit unter *Personal Fittings* (Slots über Dogma-Effekte, Drohnen in die Drohnenbucht, Munition in den Frachtraum) | „Speicher mir diesen Fit im Spiel.“ |
| `delete_fitting` | ✏️ löscht ein Fitting – **nur solche, die über `save_fitting` angelegt wurden** | „Lösch den eben gespeicherten Fit wieder.“ |
| `open_market_window` | ✏️ öffnet die Marktansicht eines Items im Client | „Öffne den Markt für Ogre I.“ |
| `open_info_window` | ✏️ öffnet das Info-Fenster zu Item, Charakter, Corp, Allianz, System oder Station | „Zeig mir die Info zu Jita im Spiel.“ |
| `open_contract_window` | ✏️ öffnet einen Vertrag im Client | „Öffne den Vertrag 123456.“ |

✏️ = wirkt ins Spiel. Diese Tools sind für Claude als nicht nur lesend gekennzeichnet, ihre
Beschreibung verlangt einen ausdrücklichen Wunsch des Nutzers, und es gilt ein Limit von
10 Aktionen pro Minute je Charakter; jede Aktion wird protokolliert (ohne Tokens). Fenster und
Wegpunkte wirken nur, wenn der Charakter im Spiel eingeloggt ist – ESI meldet sonst trotzdem Erfolg.
Fittings werden auf dem Server von EVE gespeichert und brauchen keinen laufenden Client.

Vor dem Aufruf prüft jedes Charakter-Tool, ob der nötige Scope erteilt ist, und nennt sonst genau den
fehlenden Scope. Fehlermeldungen beginnen mit einem Code (z. B. `missing_scope:`, `unresolved_items:`,
`too_many_modules:`, `rate_limited:`). `get_capabilities` liefert Claude die vollständige Übersicht; Corp-Routen von
`esi_get` brauchen zusätzlich eine passende Corporation-Rolle im Spiel (in NPC-Corps gibt es keine).

Handelsknoten für `get_market_prices`: `jita`, `amarr`, `dodixie`, `rens`, `hek` (Standard aus
`DEFAULT_HUB`). Jede Antwort enthält `as_of` und `cached_until`; stammen Daten aus einem älteren
Cache oder ist eine Antwort unvollständig, steht das als `stale`/`partial` mit Hinweis dabei.

---

## Wie funktioniert er?

```text
Claude (Web / Desktop / Mobil)
        │  HTTPS · Authorization: Bearer <MCP_API_TOKEN>
        ▼
nginx auf dem Host ── TLS (certbot) · Basic Auth für /auth/login und /auth/status
        │             · Logs mit gekürzten IPs
        │  http://127.0.0.1:8000
        ▼
Docker-Container „eve-mcp“ (non-root, Read-only-Dateisystem)
  ├─ /mcp       MCP-Server (Streamable HTTP), 23 Tools
  ├─ /auth/*    Login über EVE SSO, Statusseite
  ├─ /healthz   Healthcheck
  └─ /data      Volume: SQLite mit ESI-Cache, Spieldaten, verschlüsselten Refresh-Tokens, eigenen Fitting-IDs
        │
        ├──▶ ESI          esi.evetech.net      (Charakter- und Live-Daten)
        ├──▶ SDE          sde.evetech.net      (Items, Skills, Systeme; lokal gespiegelt)
        └──▶ EVE SSO      login.eveonline.com  (Anmeldung, Token-Erneuerung)
```

- **Charakterdaten** kommen per ESI mit dem Access-Token des Charakters. Antworten werden gemäß
  `Expires`/`ETag` von ESI zwischengespeichert.
- **Statische Daten** (Items, Skills, Dogma-Attribute, Systeme, Regionen) lädt der Server beim
  ersten Start aus der offiziellen SDE (ca. 28 MB) in SQLite und prüft alle 6 Stunden auf neue
  Stände.
- **Anmeldung:** einmal pro Charakter über `/auth/login` im Browser. Danach erneuert der Server die
  Tokens selbstständig.

---

## Sicherheit in Kürze

| Bereich | Maßnahme |
|---|---|
| Zugang zu `/mcp` | Bearer-Token (min. 32 Zeichen), konstantzeitiger Vergleich, sonst 401 |
| Login-Seiten | `/auth/login` und `/auth/status` zusätzlich mit nginx Basic Auth |
| Charaktere | Allowlist; fremde Charaktere werden abgelehnt und ihr Token sofort widerrufen |
| Tokens | Refresh-Tokens Fernet-verschlüsselt in SQLite, Access-Tokens nur im Speicher, nie in URLs |
| Logs | keine Tokens, Secrets oder Authorization-Header; IPs gekürzt (IPv4 /24, IPv6 /48) |
| Container | UID 10001, Read-only-Root-FS, nur `/data` beschreibbar, `no-new-privileges`, alle Capabilities entfernt, Port nur auf `127.0.0.1` |
| ESI | lesende Scopes plus drei schreibende (Wegpunkte, Fittings, Client-Fenster); Löschen nur für selbst angelegte Fittings; 10 Schreibaktionen pro Minute je Charakter, jede protokolliert; `esi_get` erlaubt nur GET-Routen aus einer festen Liste und nur den eigenen Charakter |
| Repo | öffentlich, ohne echte Werte; `.env` steht in `.gitignore`; Secret Scanning, Push Protection und Dependabot-Warnungen in den Repo-Einstellungen einschalten (siehe [Voraussetzungen](#voraussetzungen)) |
| Updates | täglich automatisch, nur Commits mit grüner CI; Änderungen an `docker-compose.yml` oder `deploy/` nur nach manueller Freigabe; wöchentlicher Neubau mit aktuellem Basis-Image; Rollback bei fehlgeschlagenem Healthcheck |

Details und Bedrohungsmodell: [DOCS.md → Sicherheitsmodell](DOCS.md#3-sicherheitsmodell).

---

## Voraussetzungen

- Debian 12 oder 13 mit öffentlicher IP und Root-Zugang (`sudo`)
- **Docker Engine ab Version 25** mit Compose-Plugin, am besten aus dem offiziellen Docker-Repository
  ([Anleitung](https://docs.docker.com/engine/install/debian/)); prüfen mit `docker compose version`
- nginx, certbot mit nginx-Plugin, `git`, `curl`, `apache2-utils` (für `htpasswd`)
- eine Subdomain, deren DNS-Eintrag (A, ggf. AAAA) auf den Server zeigt, z. B. `eve-mcp.deine-domain.de`
- ein EVE-Online-Account und ein Claude-Plan, der Custom Connectors erlaubt

```bash
sudo apt install nginx certbot python3-certbot-nginx git curl apache2-utils
```

**Einmalig im GitHub-Repository** (nur der Inhaber; unter *Settings → Advanced Security* bzw.
*Code security*): *Dependabot alerts*, *Dependabot security updates*, *Secret Protection* bzw.
*Secret scanning* und *Push protection* einschalten. Den GitHub-Account mit Zwei-Faktor-Anmeldung
schützen – wer auf `main` schreiben kann, bestimmt, welcher Code auf dem Server läuft.

---

## Einrichtung in 10 Schritten

In den Befehlen steht `eve-mcp.example.com` als Platzhalter. Setze deine Subdomain einmal als
Variable, dann kannst du die Befehle unverändert kopieren (gilt für dieselbe Shell-Sitzung):

```bash
DOMAIN=eve-mcp.example.com
```

### 1. EVE-Anwendung anlegen

Auf [developers.eveonline.com](https://developers.eveonline.com/) unter *Applications* eine neue
Anwendung erstellen:

- **Connection Type:** Authentication & API Access
- **Callback URL:** `https://eve-mcp.example.com/auth/callback` (mit deiner Domain)
- **Permissions (Scopes):** genau diese 63 (alle lesend außer `esi-ui.write_waypoint.v1`,
  `esi-ui.open_window.v1` und `esi-fittings.write_fittings.v1`):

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

Client ID und Secret Key notieren (Schritt 3).

> **Wichtig:** Der Server fordert beim Login genau diese Liste an. Fehlt einer davon in der
> EVE-Anwendung, lehnt EVE den Login ab. Zusätzliche Scopes in der Anwendung schaden nicht, werden
> aber nicht angefordert. `esi-characters.write_contacts.v1` wird bewusst **nicht** angefordert
> (Schreibrecht ohne Tool) und sollte in der Anwendung abgewählt werden.
>
> **Update auf eine Version mit neuen Scopes** (z. B. Fittings und Client-Fenster): zuerst die
> neuen Scopes in der EVE-Anwendung freigeben, dann deployen, dann jeden Charakter über
> `/auth/login` neu anmelden. Bestehende Logins laufen bis dahin weiter, nur ohne die neuen Tools.

### 2. Repository nach `/opt/eve-mcp` klonen

```bash
sudo git clone https://github.com/<owner>/eve-online_mcp.git /opt/eve-mcp
cd /opt/eve-mcp
```

`<owner>` durch den GitHub-Account ersetzen, unter dem das Repository liegt. Als root klonen: Das
Update-Skript läuft später ebenfalls als root.

### 3. `.env` anlegen

```bash
sudo cp .env.example .env
sudo chmod 600 .env
```

Zwei Secrets erzeugen:

```bash
python3 -c "import secrets; print(secrets.token_urlsafe(48))"
```

```bash
python3 -c "import base64, os; print(base64.urlsafe_b64encode(os.urandom(32)).decode())"
```

Dann `sudo nano .env` und ausfüllen:

| Variable | Wert |
|---|---|
| `PUBLIC_BASE_URL` | `https://` + deine Subdomain, ohne Slash am Ende |
| `MCP_API_TOKEN` | Ausgabe des ersten Befehls; auch im Passwortmanager speichern (Schritt 9) |
| `EVE_CLIENT_ID`, `EVE_CLIENT_SECRET` | aus Schritt 1 |
| `EVE_CALLBACK_URL` | leer lassen (Standard: `PUBLIC_BASE_URL` + `/auth/callback`); muss exakt der Callback URL der EVE-Anwendung entsprechen |
| `ALLOWED_CHARACTER_IDS` | vorerst leer lassen, siehe Schritt 7 |
| `TOKEN_ENCRYPTION_KEY` | Ausgabe des zweiten Befehls; geht er verloren, ist nur ein neuer Login nötig |
| `ESI_USER_AGENT_CONTACT` | deine Kontakt-E-Mail (geht im User-Agent an Fenris Creations, den Betreiber von EVE Online) |
| `ESI_USER_AGENT_URL` | URL dieses Repositorys oder deiner Projektseite |

`DATA_DIR`, `LOG_LEVEL`, `DEFAULT_HUB` und `HOST_PORT` können auf den Vorgaben bleiben.

### 4. Container bauen und starten

```bash
sudo docker compose up -d --build
```

```bash
sudo docker compose ps
```

```bash
curl -s http://127.0.0.1:8000/healthz
```

`docker compose ps` sollte nach einigen Sekunden `healthy` zeigen, `/healthz` antwortet mit
`{"status":"ok"}`. Beim ersten Start lädt der Server die statischen Spieldaten; den Fortschritt
zeigt `sudo docker compose logs -f eve-mcp`. Fehlt eine Pflichtvariable, steht hier, welche.

### 5. TLS-Zertifikat holen

```bash
sudo certbot certonly --nginx -d "$DOMAIN" --deploy-hook "systemctl reload nginx"
```

Das Zertifikat kommt vor der nginx-Site, weil die Site-Konfiguration auf die Zertifikatsdateien
verweist. Der `--deploy-hook` sorgt dafür, dass nginx erneuerte Zertifikate übernimmt.

### 6. nginx-Site und Basic Auth einrichten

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

Benutzername (`admin`) frei wählbar. Die Site leitet nur `/mcp`, `/auth/*` und `/healthz` weiter,
alles andere beantwortet nginx mit 404. Optional lässt sich `/mcp` auf die IP-Bereiche von Claude
beschränken (auskommentierter Block in der Konfiguration); dann funktionieren aber z. B. Tests mit
`curl` von zu Hause nicht mehr. Wer `HOST_PORT` ändert, muss `proxy_pass` anpassen.

### 7. Charakter anmelden und freigeben

1. `https://eve-mcp.example.com/auth/login` im Browser öffnen, mit dem Basic-Auth-Benutzer anmelden,
   dann bei EVE einloggen und den Charakter wählen.
2. Beim ersten Mal ist die Allowlist leer: Die Seite „Charakter nicht freigegeben“ zeigt die
   Character-ID an (der Token wurde dabei sofort widerrufen).
3. Die ID in die `.env` eintragen, z. B. `ALLOWED_CHARACTER_IDS=2100000001`. Mehrere Charaktere
   kommagetrennt; der erste ist der Standard für alle Tools.
4. Container mit der neuen `.env` neu erstellen (`restart` reicht nicht, weil es die `.env` nicht
   neu liest):

   ```bash
   sudo docker compose up -d
   ```

5. `/auth/login` erneut aufrufen; jetzt erscheint „Anmeldung erfolgreich“ mit dem Hinweis, dass alle
   Scopes erteilt wurden.

Jeden weiteren Charakter genauso freigeben und anmelden.

### 8. Status prüfen

`https://eve-mcp.example.com/auth/status` öffnen. Jeder freigegebene Charakter sollte mit Status
**ok** und ohne fehlende Scopes erscheinen; unten steht der Stand der statischen Spieldaten (SDE).

### 9. In Claude als Connector einbinden

In Claude unter *Einstellungen → Connectors* einen **Custom Connector** hinzufügen:

- **URL:** `https://eve-mcp.example.com/mcp`
- **Anmeldung:** Art „API key“, Wert = `MCP_API_TOKEN`, gesendet als `Authorization: Bearer`

Danach den Connector im Chat aktivieren und z. B. fragen: „Wo ist mein Charakter gerade?“ Ein auf
claude.ai hinzugefügter Connector steht auch in der Desktop- und der Mobil-App zur Verfügung.

### 10. Automatische Updates einschalten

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

- `eve-mcp-update.timer` – täglich 04:30 (± 10 min): neuen Stand von `main` übernehmen, wenn die
  GitHub-CI für genau diesen Commit grün ist.
- `eve-mcp-rebuild.timer` – sonntags 05:15: Neubau ohne Cache mit aktuellem Basis-Image
  (Sicherheitsupdates von Debian und Python).

Die Units erwarten das Repository unter `/opt/eve-mcp`.

**Alternative mit Cron** statt systemd-Timern, als Datei `/etc/cron.d/eve-mcp`:

```cron
30 4 * * * root /opt/eve-mcp/deploy/update.sh >> /var/log/eve-mcp-update.log 2>&1
15 5 * * 0 root /opt/eve-mcp/deploy/update.sh --rebuild >> /var/log/eve-mcp-update.log 2>&1
```

---

## Updates und Rollback

**Automatisch** ([deploy/update.sh](deploy/update.sh)):

1. `git fetch`; gibt es einen neueren Commit auf `main` **und** ist dessen CI-Lauf erfolgreich,
   wird er übernommen. Bei roter oder noch laufender CI bleibt alles, wie es ist.
2. Das laufende Image wird als `eve-mcp:previous` gesichert, das neue gebaut und gestartet.
3. Wird der Container innerhalb von 120 s nicht `healthy`, stellt das Skript den vorherigen Commit
   und das vorherige Image wieder her. Schlägt schon der Build fehl, bleibt der alte Container
   unverändert.
4. Ändert ein neuer Stand `docker-compose.yml` oder etwas unter `deploy/`, übernimmt das Skript ihn
   **nicht** automatisch (es läuft als root, und diese Dateien bestimmen die Rechte des Containers).
   Der Lauf endet dann mit Fehler und nennt die Dateien; auch spätere Commits warten, bis du
   freigibst. Prüfen und freigeben:

   ```bash
   cd /opt/eve-mcp && sudo git fetch origin main && sudo git diff HEAD origin/main -- docker-compose.yml deploy/
   ```

   ```bash
   sudo ALLOW_DEPLOY_CHANGES=1 /opt/eve-mcp/deploy/update.sh
   ```

   Haben sich Dateien unter `deploy/systemd/` geändert, diese danach erneut nach
   `/etc/systemd/system/` kopieren und `sudo systemctl daemon-reload` ausführen.

Dependabot hält Abhängigkeiten, Basis-Image und GitHub Actions aktuell; Patch- und Minor-Updates
werden nach grüner CI automatisch gemergt (frühestens 7 Tage nach Veröffentlichung), Major-Updates
bleiben als Pull Request zur Prüfung liegen.

**Manuell anstoßen und Protokoll ansehen:**

```bash
sudo systemctl start eve-mcp-update.service
```

```bash
journalctl -u eve-mcp-update.service -n 50
```

Neubau sofort: `sudo systemctl start eve-mcp-rebuild.service`.

**Manueller Rollback** auf einen bestimmten Stand:

```bash
sudo systemctl disable --now eve-mcp-update.timer eve-mcp-rebuild.timer
```

```bash
cd /opt/eve-mcp && sudo git reset --hard <commit> && sudo docker compose up -d --build
```

Die Timer erst wieder aktivieren (`enable --now`), wenn `main` repariert ist – sonst übernimmt das
nächste Update wieder den neuesten grünen Stand.

---

## Fehlerbehebung

| Symptom | Ursache und Lösung |
|---|---|
| Claude meldet 401 / Connector verbindet nicht | Token im Connector ≠ `MCP_API_TOKEN` oder nicht als `Authorization: Bearer` gesendet. Test siehe unten. Nach Änderung der `.env`: `sudo docker compose up -d`. |
| Tool meldet „Charakter … ist nicht angemeldet“ oder „Login für … ist ungültig“ | Refresh-Token ungültig (z. B. nach Passwortwechsel oder neuem `TOKEN_ENCRYPTION_KEY`). `/auth/status` zeigt das; `/auth/login` erneut aufrufen. |
| `/auth/status` zeigt fehlende Scopes | Nach einem Update mit neuen Scopes oder bei geänderter EVE-Anwendung: Scopes in der Anwendung (Schritt 1) ergänzen, dann `/auth/login` erneut. |
| EVE-Login bricht mit einem Fehler zu Scopes ab | Ein vom Server angeforderter Scope ist in der EVE-Anwendung nicht freigeschaltet. Liste aus Schritt 1 vergleichen. |
| `missing_scope: … hat das Recht … nicht erteilt` | Der Charakter hat den Scope beim letzten Login nicht erteilt, oder er fehlt in der EVE-Anwendung. Scope dort freigeben, dann `/auth/login` erneut. |
| `not_own_fitting` | `delete_fitting` löscht nur Fittings, die über `save_fitting` angelegt wurden. Andere im Spiel löschen. |
| `rate_limited` | Mehr als 10 Aktionen ins Spiel pro Minute; kurz warten. |
| `fitting_limit_reached` | Höchstzahl gespeicherter Fittings erreicht; im Spiel alte löschen. |
| „Kein Zugriff: dem Charakter fehlt die nötige Corporation-Rolle“ | Corp-Daten brauchen eine Rolle im Spiel (z. B. Director, Accountant). In NPC-Corps nicht möglich. |
| `set_waypoint` oder `open_*_window` ohne Wirkung | Der Charakter muss im Spielclient eingeloggt sein. |
| „Charakter … ist nicht freigegeben“ | ID fehlt in `ALLOWED_CHARACTER_IDS`; eintragen und `sudo docker compose up -d`. |
| „Statische Daten werden noch geladen …“ | Erster Start: Die SDE wird noch importiert. Nach etwa einer Minute erneut fragen; Fortschritt in `sudo docker compose logs eve-mcp`. |
| Antworten mit `stale: true`, „ESI ist nicht erreichbar“ oder „Fehler 502/503/504“ | ESI-Downtime (täglich ca. 11:00 UTC, einige Minuten). Es werden zwischengespeicherte Daten geliefert, sonst eine klare Meldung. Später erneut versuchen. |
| „Unbekannte Struktur (…)“ | Spielerstruktur, auf die der Charakter keinen Docking-Zugriff (mehr) hat; ESI liefert dann keinen Namen. |
| Container startet immer wieder neu | Konfigurationsfehler; `sudo docker compose logs eve-mcp` nennt die Variable (z. B. Token zu kurz, ungültiger Fernet-Schlüssel). |
| Update wird nicht übernommen | `journalctl -u eve-mcp-update.service` lesen; meist ist die CI noch nicht grün, GitHub war nicht erreichbar, oder der neue Stand ändert `docker-compose.yml`/`deploy/` und wartet auf deine Freigabe (siehe [Updates](#updates-und-rollback)). |

**Bearer-Token testen**, ohne dass er in der Shell-History landet:

```bash
read -rs TOKEN
```

```bash
curl -s "https://$DOMAIN/mcp" -H "Authorization: Bearer $TOKEN" -H "Content-Type: application/json" -H "Accept: application/json, text/event-stream" -d '{"jsonrpc":"2.0","id":1,"method":"initialize","params":{"protocolVersion":"2025-06-18","capabilities":{},"clientInfo":{"name":"curl","version":"0"}}}'
```

Eine JSON-Antwort mit `"result"` bedeutet: Token und nginx passen. Ohne Token muss
`curl -s -o /dev/null -w '%{http_code}\n' -X POST "https://$DOMAIN/mcp"` die Zahl `401` ausgeben.

---

## Grenzen

- **Keine laufenden Agent-Missionen:** ESI stellt Missionsdaten nicht bereit; der Server kann sie
  daher nicht liefern.
- **Überwiegend lesend:** Ins Spiel wirken nur Wegpunkte, Fittings und Client-Fenster. Kaufen,
  verkaufen, Verträge annehmen, Mails senden, Kontakte ändern oder Items bewegen ist bewusst nicht
  möglich.
- **`save_fitting` prüft nur die Anzahl der Slots,** nicht CPU, Powergrid, Hardpoints oder
  Rig-Größen; ein überladener Fit wird gespeichert und zeigt sich erst im Spiel.
- **Corp-Daten** über `esi_get` nur mit passender Corporation-Rolle im Spiel.
- **Ein Nutzer:** gedacht für dich und deine eigenen Charaktere, nicht als öffentlicher Dienst.
- **Phase 2** (geplant): Fitting-Ressourcen, Skillpläne und eigene Tools für Industrie, Mining,
  Verträge, Klone und Killmails. Bis dahin deckt `esi_get` diese Daten generisch ab.

---

## Andere KI-Clients

Der Server spricht Standard-MCP (Streamable HTTP) und ist nicht an Claude gebunden; Code, Tool-
Beschreibungen und Server-Instructions nennen Claude nicht. Engpass ist die Anmeldung: Der Server
kennt nur einen festen Bearer-Token im Header `Authorization`, kein OAuth.

| Client | Stand (Dezember 2026, ungetestet) | Was ggf. zu ergänzen ist |
|---|---|---|
| GitHub Copilot in VS Code | nutzbar: in `mcp.json` Typ `http` mit `"headers": {"Authorization": "Bearer ${input:eve-token}"}` | – |
| OpenAI Codex CLI, OpenAI API (Responses API, Tool-Typ `mcp`) | nutzbar, beide können einen Bearer-Token senden | – |
| ChatGPT (Web/App, Entwicklermodus) | unsicher; Custom Connectors setzen in der Regel OAuth voraus | OAuth 2.1 nach der [MCP-Autorisierungsspezifikation](https://modelcontextprotocol.io/specification/latest/basic/authorization) (eigener Autorisierungsserver oder vorgeschalteter OAuth-Proxy) |
| GitHub Copilot in JetBrains | derzeit nicht: das Plugin ignoriert eigene Header | OAuth wie bei ChatGPT |
| Microsoft Copilot (App) | nein, keine eigenen MCP-Server möglich | – |

Beim Einsatz mit anderen Clients außerdem beachten:

- **Ein Token für alle Clients:** Jeder Client speichert `MCP_API_TOKEN`. Für getrennte, einzeln
  widerrufbare Tokens die Prüfung in `BearerAuthMiddleware` (`src/eve_mcp/web.py`) und die
  Konfiguration (`src/eve_mcp/config.py`) erweitern.
- **IP-Beschränkung in nginx:** Der optionale Block in `deploy/nginx/eve-mcp.conf.example` lässt nur
  Claude zu; für andere Anbieter deren IP-Bereiche eintragen oder den Block weglassen.
- **Origin-Prüfung:** `allowed_origins` in `src/eve_mcp/app.py` erlaubt nur die eigene Domain.
  Clients, die direkt aus dem Browser mit fremdem `Origin` zugreifen, werden abgelehnt; dort
  ergänzen. Serverseitige Clients (die übliche Variante) sind nicht betroffen.
- **Sprache:** Tool-Beschreibungen, Server-Instructions und Meldungen sind deutsch. Gängige Modelle
  kommen damit zurecht; für eine andere Sprache die Docstrings in `src/eve_mcp/tools/` und
  `INSTRUCTIONS` in `src/eve_mcp/app.py` übersetzen.
- **Ein Server pro Person:** Der Server ist für einen Betreiber und dessen Charaktere gedacht. Wer
  ihn nutzen möchte, klont das Repository und betreibt eine eigene Instanz mit eigener EVE-Anwendung.

---

## Entwicklung

Benötigt [uv](https://docs.astral.sh/uv/); Python 3.13 installiert uv bei Bedarf selbst.

```bash
uv sync
```

```bash
uv run ruff check . && uv run ruff format --check . && uv run mypy && uv run pytest
```

ESI, SSO und SDE sind in den Tests gemockt. Zusätzliche Tests gegen die echten öffentlichen
ESI-Endpunkte (ohne Login, benötigen Internet):

```bash
uv run pytest -m live
```

Lokal starten: `.env` aus `.env.example` mit Testwerten füllen, `DATA_DIR` auf ein lokales
Verzeichnis setzen, dann `uv run eve-mcp` (lauscht auf Port 8000).

```text
src/eve_mcp/        Servercode (app, web, esi, sde, sso, tokens, tools/ …)
tests/              Tests mit Fixtures (u. a. SDE-Auszug, EFT-Beispiel)
deploy/             nginx-Beispiel, update.sh, systemd-Units
docs/               SPEC, DESIGN, Implementierungsplan
```

Jede Änderung an `main` durchläuft die GitHub-CI (Lint, Typen, Tests, Docker-Build mit Smoke-Test).

---

## Lizenz

[MIT](LICENSE): Du darfst den Code beliebig nutzen, verändern und weitergeben – auch kommerziell –,
solange der Copyright-Hinweis mit dem Verweis auf dieses Repository erhalten bleibt. Keine Gewähr.

Ausgenommen sind Spieldaten von Fenris Creations: der SDE-Auszug in `tests/fixtures/sde/` und die
Routenbeschreibungen in `src/eve_mcp/data/esi_routes.json` (siehe [LICENSE](LICENSE)).

EVE Online, Fenris Creations und alle zugehörigen Logos sind Marken von Fenris Creations (bis Mai
2026 CCP Games). Dieses Projekt ist ein inoffizielles Fan-Projekt und steht in keiner Verbindung zu
Fenris Creations.
