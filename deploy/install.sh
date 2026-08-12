#!/bin/bash
# Auf raspi-agent ausfuehren. Braucht sudo (Passwort) — also in einem
# echten Terminal starten, nicht ueber eine SSH-Sitzung ohne TTY.
set -euo pipefail
cd /home/florian/heim-agent

test -f .env || { echo "FEHLER: .env fehlt"; exit 1; }
grep -q "^TASKS_DATABASE_URL=." .env || { echo "FEHLER: TASKS_DATABASE_URL leer"; exit 1; }
grep -q "^MCP_SECRET=." .env       || { echo "FEHLER: MCP_SECRET leer"; exit 1; }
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
