#!/usr/bin/env bash
# SessionStart-Hook: macht Cloud-Sitzungen von Claude Code testfähig.
#
# Läuft nur, wenn CLAUDE_CODE_REMOTE=true gesetzt ist; lokal tut das Skript nichts (dort gilt
# v2/README.md, „Lokal starten“). Installiert die Abhängigkeiten von v2/ genau nach uv.lock und
# fehlende Systempakete für die Tests, startet bei Bedarf den Docker-Daemon und dann
# PostgreSQL 17 aus v2/compose.yaml. Das Skript wartet, bis die Datenbank Verbindungen annimmt,
# und lädt zuletzt die Git-Historie nach, wenn der Klon flach ist. Mehrfaches Ausführen ist
# unschädlich (startup und resume).
set -euo pipefail

if [[ "${CLAUDE_CODE_REMOTE:-}" != "true" ]]; then
  exit 0
fi

PROJECT_DIR="${CLAUDE_PROJECT_DIR:-$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)}"
LOG_DIR="${TMPDIR:-/tmp}/psagent-session-start"
STEP_LOG="$LOG_DIR/session-start.log"
DOCKERD_LOG="$LOG_DIR/dockerd.log"
mkdir -p "$LOG_DIR"
: >"$STEP_LOG"

fail() {
  {
    echo "SessionStart-Hook (PSAgent v2): $1"
    echo "Protokolle: $STEP_LOG und $DOCKERD_LOG"
    tail -n 20 "$STEP_LOG" || true
  } >&2
  exit 1
}

pg_ready() {
  pg_isready -q -h 127.0.0.1 -p 5432 -U psagent -d psagent
}

cd "$PROJECT_DIR/v2"

# 1. Python-Abhängigkeiten genau nach uv.lock, wie in der CI.
command -v uv >/dev/null || fail "uv ist nicht installiert."
uv sync --locked >>"$STEP_LOG" 2>&1 || fail "uv sync --locked ist fehlgeschlagen."

# 1b. Systempakete für einzelne Tests, wie in der CI: SoftHSM und OpenSC für das Signier-Tool
# (#38), rsync und PHP für Unraid (#23, #177); dazu ssh-keygen für Sicherung und Betrieb.
packages=()
for entry in softhsm2-util:softhsm2 pkcs11-tool:opensc ssh-keygen:openssh-client rsync:rsync \
  php:php-cli; do
  command -v "${entry%%:*}" >/dev/null || packages+=("${entry#*:}")
done
if ((${#packages[@]} > 0)); then
  { apt-get install -y -q "${packages[@]}" ||
    { apt-get update -q && apt-get install -y -q "${packages[@]}"; }; } >>"$STEP_LOG" 2>&1 ||
    fail "Pakete ließen sich nicht installieren: ${packages[*]}"
fi

# 2. Docker-Daemon: läuft in Cloud-Sitzungen nicht von selbst.
command -v docker >/dev/null || fail "docker ist nicht installiert."
if ! docker info >/dev/null 2>&1; then
  command -v dockerd >/dev/null || fail "dockerd ist nicht installiert."
  # setsid löst den Daemon vom Hook-Prozess, damit er nach dem Hook weiterläuft.
  setsid dockerd >>"$DOCKERD_LOG" 2>&1 </dev/null &
  for _ in $(seq 1 60); do
    docker info >/dev/null 2>&1 && break
    sleep 1
  done
  docker info >/dev/null 2>&1 || fail "Der Docker-Daemon antwortet nach 60 s nicht."
fi

# 3. PostgreSQL 17 starten; --wait wartet auf den Healthcheck aus compose.yaml.
docker compose up -d --wait --wait-timeout 180 db >>"$STEP_LOG" 2>&1 ||
  fail "Der PostgreSQL-Container ist nicht gesund geworden."

# 4. Von außen prüfen, ob die Datenbank auf 127.0.0.1:5432 antwortet (wie für pytest).
if command -v pg_isready >/dev/null; then
  for _ in $(seq 1 30); do
    pg_ready && break
    sleep 1
  done
  pg_ready || fail "PostgreSQL antwortet nicht auf 127.0.0.1:5432."
fi

# 5. Volle Git-Historie: tests/legacy liest Altsystem-Dateien aus alten Commits, der Klon ist
# flach. Erst nach der Datenbank, damit ein Netzfehler nur diese Tests trifft.
if [[ "$(git rev-parse --is-shallow-repository)" == "true" ]]; then
  git fetch -q --unshallow origin >>"$STEP_LOG" 2>&1 ||
    fail "Die volle Git-Historie ließ sich nicht laden (git fetch --unshallow origin)."
fi

version="$(docker compose exec -T db psql -U psagent -d psagent -tAc 'show server_version' 2>/dev/null || true)"
echo "PSAgent v2: Abhängigkeiten installiert, PostgreSQL ${version:-17} läuft auf 127.0.0.1:5432."
