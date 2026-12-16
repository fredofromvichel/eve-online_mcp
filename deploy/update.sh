#!/usr/bin/env bash
# Aktualisiert eve-mcp auf dem Server (aufgerufen vom systemd-Timer, siehe deploy/systemd/).
#
#   update.sh            neuen Commit von origin/main übernehmen, falls die GitHub-CI dafür grün ist
#   update.sh --rebuild  zusätzlich ohne Cache und mit frischem Basis-Image neu bauen (wöchentlich)
#
# Nach dem Tausch wird auf den Docker-Healthcheck gewartet; schlägt er fehl, wird der vorherige
# Stand (Git-Commit und Image) wiederhergestellt. Es werden keine Secrets gelesen oder ausgegeben.
#
# Das Skript läuft als root. Commits, die docker-compose.yml oder deploy/ ändern, werden daher nie
# unbeaufsichtigt übernommen (Exit-Code 1 mit Hinweis); nach Prüfung einmalig mit
# ALLOW_DEPLOY_CHANGES=1 aufrufen.
#
# Umgebungsvariablen (optional): REPO_DIR, GITHUB_API, GITHUB_REPO (owner/repo), HEALTH_TIMEOUT,
# HEALTH_INTERVAL, LOCK_FILE, ALLOW_DEPLOY_CHANGES.
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
REPO_DIR="${REPO_DIR:-$(dirname "$SCRIPT_DIR")}"
GITHUB_API="${GITHUB_API:-https://api.github.com}"
HEALTH_TIMEOUT="${HEALTH_TIMEOUT:-120}"
HEALTH_INTERVAL="${HEALTH_INTERVAL:-5}"
LOCK_FILE="${LOCK_FILE:-/run/lock/eve-mcp-update.lock}"
SERVICE="eve-mcp"
IMAGE="eve-mcp:latest"
PREVIOUS="eve-mcp:previous"
GUARDED_PATHS=(docker-compose.yml deploy/)

log() {
    printf '%s %s\n' "$(date -u +%Y-%m-%dT%H:%M:%SZ)" "$*"
}

github_repo() {
    if [[ -n "${GITHUB_REPO:-}" ]]; then
        printf '%s\n' "$GITHUB_REPO"
        return
    fi
    local url
    url="$(git remote get-url origin)"
    url="${url%.git}"
    case "$url" in
        https://github.com/*) printf '%s\n' "${url#https://github.com/}" ;;
        git@github.com:*) printf '%s\n' "${url#git@github.com:}" ;;
        *)
            log "FEHLER: Remote ist kein GitHub-Repository; GITHUB_REPO=owner/repo setzen"
            return 1
            ;;
    esac
}

ci_green() {
    local sha="$1" repo response count
    repo="$(github_repo)"
    if ! response="$(curl -fsS --max-time 20 \
        -H "Accept: application/vnd.github+json" \
        -H "User-Agent: eve-mcp-update" \
        "${GITHUB_API}/repos/${repo}/actions/workflows/ci.yml/runs?head_sha=${sha}&status=success&per_page=1")"; then
        log "GitHub-API nicht erreichbar, Update wird übersprungen"
        return 1
    fi
    count="$(printf '%s' "$response" | grep -o '"total_count"[[:space:]]*:[[:space:]]*[0-9]*' | grep -o '[0-9]*$' || true)"
    [[ "${count:-0}" -gt 0 ]]
}

wait_healthy() {
    local container status waited=0
    container="$(docker compose ps -q "$SERVICE")"
    if [[ -z "$container" ]]; then
        log "Container ${SERVICE} läuft nicht"
        return 1
    fi
    while true; do
        status="$(docker inspect --format '{{.State.Health.Status}}' "$container" 2>/dev/null || echo unknown)"
        case "$status" in
            healthy) return 0 ;;
            unhealthy)
                log "Healthcheck meldet unhealthy"
                return 1
                ;;
        esac
        if ((waited >= HEALTH_TIMEOUT)); then
            log "Healthcheck nach ${HEALTH_TIMEOUT}s nicht grün (Status: ${status})"
            return 1
        fi
        sleep "$HEALTH_INTERVAL"
        waited=$((waited + (HEALTH_INTERVAL > 0 ? HEALTH_INTERVAL : 1)))
    done
}

main() {
    local rebuild=false
    case "${1:-}" in
        --rebuild) rebuild=true ;;
        "") ;;
        *)
            echo "Aufruf: $0 [--rebuild]" >&2
            return 2
            ;;
    esac

    exec 9>"$LOCK_FILE"
    if ! flock -n 9; then
        log "Update läuft bereits, Abbruch"
        return 0
    fi

    cd "$REPO_DIR"
    git fetch --quiet origin main
    local current target merge=false blocked=false
    current="$(git rev-parse HEAD)"
    target="$(git rev-parse origin/main)"

    if [[ "$current" != "$target" ]]; then
        if ! git merge-base --is-ancestor "$current" "$target"; then
            log "FEHLER: lokaler Stand ${current:0:7} ist kein Vorgänger von origin/main, bitte manuell prüfen"
            return 1
        fi
        if ci_green "$target"; then
            local guarded
            guarded="$(git diff --name-only "$current" "$target" -- "${GUARDED_PATHS[@]}" | tr '\n' ' ')"
            if [[ -n "$guarded" && "${ALLOW_DEPLOY_CHANGES:-0}" != "1" ]]; then
                log "Neuer Stand ${target:0:7} ändert ${guarded% }: bitte prüfen und manuell übernehmen" \
                    "(sudo ALLOW_DEPLOY_CHANGES=1 $0)"
                blocked=true
            else
                log "Neuer Stand ${target:0:7} mit grüner CI gefunden"
                merge=true
            fi
        else
            log "Neuer Stand ${target:0:7}: CI nicht (noch nicht) grün, bleibe auf ${current:0:7}"
        fi
    fi

    if [[ "$merge" == false && "$rebuild" == false ]]; then
        if [[ "$blocked" == true ]]; then
            return 1
        fi
        log "Keine Aktualisierung nötig (${current:0:7})"
        return 0
    fi

    local have_previous=false
    if docker image inspect "$IMAGE" >/dev/null 2>&1; then
        docker tag "$IMAGE" "$PREVIOUS"
        have_previous=true
    fi

    if [[ "$merge" == true ]]; then
        git merge --quiet --ff-only "$target"
    fi

    local build_args=()
    if [[ "$rebuild" == true ]]; then
        build_args=(--pull --no-cache)
        log "Neubau ohne Cache mit aktuellem Basis-Image"
    fi
    if ! docker compose build "${build_args[@]}"; then
        log "Build fehlgeschlagen, laufender Container bleibt unverändert"
        git reset --quiet --hard "$current"
        return 1
    fi

    docker compose up -d
    if wait_healthy; then
        log "Aktualisierung erfolgreich ($(git rev-parse --short HEAD))"
        docker image prune -f >/dev/null
        if [[ "$blocked" == true ]]; then
            return 1
        fi
        return 0
    fi

    log "Rollback auf ${current:0:7}"
    git reset --quiet --hard "$current"
    if [[ "$have_previous" == true ]]; then
        docker tag "$PREVIOUS" "$IMAGE"
        docker compose up -d --no-build
    else
        log "Kein vorheriges Image vorhanden, Rollback des Containers nicht möglich"
    fi
    return 1
}

# In einer Zeile, damit bash das Skript vollständig gelesen hat, bevor git merge es ersetzt.
main "$@"; exit $?
