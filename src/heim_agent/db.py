"""Eine Verbindung zur Queue, die nicht stundenlang an einer toten Leitung haengt.

Am 10.10.2026 hing der Worker rund zwei Stunden auf einer abgerissenen
Verbindung zur Railway-Postgres (#88). `connect_timeout` greift nur beim
Aufbau; fuer eine schon offene Verbindung gab es weder TCP-Keepalives noch
einen `statement_timeout`. Der Worker wartete, bis der Server die Leitung
irgendwann selbst schloss — der Dienst stand die ganze Zeit auf `running`.

Mit den Werten hier endet eine tote oder haengende Verbindung nach ein bis
zwei Minuten mit `psycopg.Error`, und die Schleife des Aufrufers verbindet
im naechsten Durchlauf neu.
"""

import psycopg

# Nach 30 s Stille die erste Probe, dann alle 10 s, nach drei verlorenen
# Proben gilt die Leitung als tot: hoechstens etwa eine Minute.
KEEPALIVE = {
    "keepalives": 1,
    "keepalives_idle": 30,
    "keepalives_interval": 10,
    "keepalives_count": 3,
}

# Keine Abfrage hier braucht auch nur annaehernd eine Minute. Was laenger
# laeuft, haengt.
STATEMENT_TIMEOUT_MS = 60_000


def connect(
    url: str, *, connect_timeout: int, statement_timeout_ms: int = STATEMENT_TIMEOUT_MS
) -> psycopg.Connection:
    """psycopg.connect mit Keepalives und statement_timeout."""
    return psycopg.connect(
        url,
        connect_timeout=connect_timeout,
        options=f"-c statement_timeout={statement_timeout_ms}",
        **KEEPALIVE,
    )
