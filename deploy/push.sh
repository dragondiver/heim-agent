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
# pyproject und Lock muessen mit: ohne sie beschreibt der Pi die
# Abhaengigkeiten von damals. Am 06.09. lag dort noch anthropic 0.121,
# obwohl das Repo seit zwei Wochen >=1.0 verlangt — gespiegelt wurde nur
# der Quellcode, und niemandem fiel es auf, weil nichts crashte.
rsync -a pyproject.toml uv.lock "$ZIEL:$PFAD/"

# Zweites Repo, zweiter Dienst — dieselbe Routine wie oben. Kein eigenes
# Skript dafuer, um den Doppel-Blick (rsync + Neustart) nicht zu verlieren:
# derselbe Fehler wie am 13.08. waere sonst auch hier moeglich.
echo "→ sprachkurs spiegeln nach $ZIEL:$SPRACHKURS_PFAD"
rsync -a --delete "$SPRACHKURS_QUELLE/src/" "$ZIEL:$SPRACHKURS_PFAD/src/"
rsync -a --delete "$SPRACHKURS_QUELLE/db/" "$ZIEL:$SPRACHKURS_PFAD/db/"
rsync -a "$SPRACHKURS_QUELLE/pyproject.toml" "$SPRACHKURS_QUELLE/uv.lock" "$ZIEL:$SPRACHKURS_PFAD/"

# Abhaengigkeiten eines gespiegelten Repos auf dem Pi nachziehen.
#
# bash -lc: eine ssh-Sitzung ohne Pseudo-Terminal ist keine Login-Shell und
# sourct kein .profile/.bashrc — genau dort liegt bei der offiziellen
# uv-Installation der PATH-Eintrag (~/.local/bin). Ohne bash -lc scheitert
# "uv sync" mit "command not found". Derselbe PATH-Fallstrick wie in
# telefon-ai/README.md dokumentiert ("systemd hat nicht den PATH der
# Login-Shell, ExecStart=uv … scheitert mit 'No such file or directory'").
#
# Und wenn es uv gar nicht gibt: nicht abbrechen. Auf raspi-agent ist uv
# nie installiert worden (anders als auf telefon-ki) — am 18.08. UND am
# 06.09. brach der Deploy deshalb genau hier ab, mit frisch gespiegeltem
# Code auf der Platte und altem im Speicher. Das ist der Zustand, den
# dieses Skript laut Kopfkommentar gerade verhindern soll. Das vorhandene
# .venv kann dieselbe Arbeit mit pip erledigen.
abhaengigkeiten() {
  local pfad="$1" name="$2"
  echo "→ $name-Abhaengigkeiten synchronisieren"
  if ssh "$ZIEL" "bash -lc 'command -v uv >/dev/null'"; then
    ssh "$ZIEL" "bash -lc 'cd $pfad && uv sync'"
  else
    echo "  uv nicht auf $ZIEL — weiche auf pip im vorhandenen .venv aus"
    ssh "$ZIEL" "test -x $pfad/.venv/bin/pip || { echo 'Weder uv noch $pfad/.venv/bin/pip auf dem Pi. Einmalig anlegen: python3 -m venv $pfad/.venv' >&2; exit 1; }"
    ssh "$ZIEL" "$pfad/.venv/bin/pip install -q -e $pfad"
  fi
}

abhaengigkeiten "$SPRACHKURS_PFAD" "sprachkurs"
abhaengigkeiten "$PFAD" "heim-agent"

echo "→ sprachkurs-.env pruefen"
# Ohne die .env auf dem Pi liefe der Dienst mit enable --now sofort gegen
# eine fehlende Konfiguration und crashloopt — ein erster Deploy soll mit
# einer klaren Fehlermeldung scheitern, nicht mit einer kaputten Unit.
ssh "$ZIEL" "test -f $SPRACHKURS_PFAD/.env || { echo 'Fehlt: $SPRACHKURS_PFAD/.env auf dem Pi. Erst anlegen (siehe sprachkurs/.env.example), dann deploy/push.sh erneut ausfuehren.' >&2; exit 1; }"

echo "→ sprachkurs-mcp-Dienst einrichten/aktualisieren (fragt nach dem sudo-Passwort)"
# Die Unit liegt hier im heim-agent-Repo (deploy/), nicht im sprachkurs-Checkout.
# enable --now wie in install.sh, damit der Dienst auch einen Reboot uebersteht.
ssh -t "$ZIEL" "sudo cp $PFAD/deploy/sprachkurs-mcp.service /etc/systemd/system/ && sudo systemctl daemon-reload && sudo systemctl enable --now sprachkurs-mcp"

echo "→ Dienste neu starten (fragt nach dem sudo-Passwort)"
ssh -t "$ZIEL" 'sudo systemctl restart home-mcp heim-worker sprachkurs-mcp'

echo "→ Zustand"
ssh "$ZIEL" 'systemctl is-active home-mcp heim-worker sprachkurs-mcp; journalctl -u heim-worker -n 2 --no-pager | tail -1'
