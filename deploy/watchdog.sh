#!/bin/bash
# Meldet, wenn der Worker seit ueber 10 Minuten keinen Heartbeat geschrieben
# hat. Der Worker selbst kann das nicht melden — wenn er haengt, schweigt er.
set -euo pipefail

# Solange Cowork die Warteschlange abarbeitet, ist der Worker bewusst aus.
# Ohne diese Pruefung meldet der Watchdog alle zehn Minuten einen Ausfall,
# den es nicht gibt — und ein Alarm, der immer schrillt, wird ignoriert,
# wenn er einmal recht hat.
if ! systemctl is-enabled --quiet heim-worker; then
    exit 0
fi

cd /home/florian/heim-agent
# Achtung: bash liest die .env strenger als python-dotenv. Ein Wert mit
# Sonderzeichen — etwa NOTIFY_FROM="Heim-Agent <adresse>" — bricht hier mit
# "syntax error near unexpected token" ab, waehrend der Worker ihn klaglos
# frisst. Am 14.08. lag der Watchdog deshalb eine Stunde still, ohne dass es
# jemandem auffiel. Werte in der .env gehoeren in Anfuehrungszeichen.
set -a; source .env; set +a

STALE=$(.venv/bin/python - <<'PY'
import os
import psycopg
try:
    with psycopg.connect(os.environ["TASKS_DATABASE_URL"], connect_timeout=10) as conn:
        row = conn.execute(
            "SELECT extract(epoch FROM now() - seen_at) FROM heartbeat WHERE name='worker'"
        ).fetchone()
    print(int(row[0]) if row else 999999)
except Exception:
    # Datenbank nicht erreichbar: kein Alarm ueber den Worker ausloesen,
    # sonst meldet der Watchdog jede Netzstoerung als Worker-Ausfall.
    print(0)
PY
)

if [ "$STALE" -gt 600 ]; then
    .venv/bin/python - <<PY
from dotenv import load_dotenv
load_dotenv()
from heim_agent import notify
notify.send(
    "Worker-Heartbeat fehlt",
    "Letztes Lebenszeichen vor ${STALE} Sekunden.\n"
    "Pruefen: systemctl status heim-worker; journalctl -u heim-worker -n 50",
)
PY
fi
