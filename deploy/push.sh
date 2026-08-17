#!/bin/bash
# Code auf den Pi spiegeln UND die Dienste neu starten.
#
# Der rsync allein wirkt nicht: ein laufender Python-Prozess liest seine
# Dateien nicht neu. Genau das ist am 13.08. dreimal passiert — die Aenderung
# lag auf dem Pi, im Log stand weiter der alte Code, und die Fehlersuche ging
# an der falschen Stelle weiter. Deshalb hier beides zusammen.
#
# Aufruf vom Mac aus, im Repo-Wurzelverzeichnis:  deploy/push.sh
set -euo pipefail

ZIEL=${ZIEL:-raspi-agent.local}
PFAD=${PFAD:-heim-agent}
SPRACHKURS_PFAD=${SPRACHKURS_PFAD:-sprachkurs}
SPRACHKURS_QUELLE=${SPRACHKURS_QUELLE:-../sprachkurs}

cd "$(dirname "$0")/.."

echo "→ spiegeln nach $ZIEL:$PFAD"
rsync -a --delete src/ "$ZIEL:$PFAD/src/"
rsync -a --delete tests/ "$ZIEL:$PFAD/tests/"
rsync -a deploy/ "$ZIEL:$PFAD/deploy/"
rsync -a db/ "$ZIEL:$PFAD/db/"

# Zweites Repo, zweiter Dienst — dieselbe Routine wie oben. Kein eigenes
# Skript dafuer, um den Doppel-Blick (rsync + Neustart) nicht zu verlieren:
# derselbe Fehler wie am 13.08. waere sonst auch hier moeglich.
echo "→ sprachkurs spiegeln nach $ZIEL:$SPRACHKURS_PFAD"
rsync -a --delete "$SPRACHKURS_QUELLE/src/" "$ZIEL:$SPRACHKURS_PFAD/src/"
rsync -a --delete "$SPRACHKURS_QUELLE/db/" "$ZIEL:$SPRACHKURS_PFAD/db/"
rsync -a "$SPRACHKURS_QUELLE/pyproject.toml" "$ZIEL:$SPRACHKURS_PFAD/pyproject.toml"

echo "→ sprachkurs-Abhaengigkeiten synchronisieren"
ssh "$ZIEL" "cd $SPRACHKURS_PFAD && uv sync"

echo "→ sprachkurs-mcp-Dienst einrichten/aktualisieren (fragt nach dem sudo-Passwort)"
# Die Unit liegt hier im heim-agent-Repo (deploy/), nicht im sprachkurs-Checkout.
# enable --now wie in install.sh, damit der Dienst auch einen Reboot uebersteht.
ssh -t "$ZIEL" "sudo cp $PFAD/deploy/sprachkurs-mcp.service /etc/systemd/system/ && sudo systemctl daemon-reload && sudo systemctl enable --now sprachkurs-mcp"

echo "→ Dienste neu starten (fragt nach dem sudo-Passwort)"
ssh -t "$ZIEL" 'sudo systemctl restart home-mcp heim-worker sprachkurs-mcp'

echo "→ Zustand"
ssh "$ZIEL" 'systemctl is-active home-mcp heim-worker sprachkurs-mcp; journalctl -u heim-worker -n 2 --no-pager | tail -1'
