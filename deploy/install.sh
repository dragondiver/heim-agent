#!/bin/bash
# Auf raspi-agent ausfuehren. Braucht sudo (Passwort) — also in einem
# echten Terminal starten, nicht ueber eine SSH-Sitzung ohne TTY.
set -euo pipefail
cd /home/florian/heim-agent

test -f .env || { echo "FEHLER: .env fehlt"; exit 1; }
grep -q "^TASKS_DATABASE_URL=." .env || { echo "FEHLER: TASKS_DATABASE_URL leer"; exit 1; }
# home-mcp braucht einen Zugang: OAuth (OIDC_ISSUER, mit Audience und Benutzer-ID
# und dem oeffentlichen Host) oder den geheimen Pfad (MCP_SECRET). Siehe docs/zitadel.md.
if grep -q "^OIDC_ISSUER=." .env; then
  for v in OIDC_AUDIENCE OIDC_SUBJECTS MCP_PUBLIC_HOST; do
    grep -q "^$v=." .env || { echo "FEHLER: OIDC_ISSUER ist gesetzt, aber $v leer"; exit 1; }
  done
else
  grep -q "^MCP_SECRET=." .env || { echo "FEHLER: weder OIDC_ISSUER noch MCP_SECRET gesetzt"; exit 1; }
fi
grep -q "^ANTHROPIC_API_KEY=." .env || { echo "FEHLER: ANTHROPIC_API_KEY leer"; exit 1; }

sudo cp deploy/home-mcp.service deploy/heim-worker.service \
        deploy/heim-watchdog.service deploy/heim-watchdog.timer \
        /etc/systemd/system/
sudo systemctl daemon-reload
sudo systemctl enable --now home-mcp heim-worker heim-watchdog.timer

sleep 5
echo
echo "=== Status ==="
systemctl is-active home-mcp heim-worker heim-watchdog.timer
