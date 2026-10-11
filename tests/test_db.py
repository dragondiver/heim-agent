"""Eine haengende Verbindung endet, statt den Worker stundenlang festzuhalten (#88).

Am 10.10.2026 wartete der Worker rund zwei Stunden auf eine abgerissene
Verbindung. connect_timeout greift nur beim Aufbau.
"""

import os
import time

import psycopg
import pytest

from heim_agent import db


@pytest.fixture
def url():
    return os.environ["TASKS_TEST_DATABASE_URL"]


def test_haengende_abfrage_endet_mit_psycopg_error(url):
    with db.connect(url, connect_timeout=5, statement_timeout_ms=500) as conn:
        start = time.monotonic()
        with pytest.raises(psycopg.Error):
            conn.execute("SELECT pg_sleep(10)")
        dauer = time.monotonic() - start
    # Innerhalb des Timeouts (plus Rundlauf), nicht nach den zehn Sekunden.
    assert dauer < 3


def test_vorgabe_ist_eine_minute(url):
    with db.connect(url, connect_timeout=5) as conn:
        assert conn.execute("SHOW statement_timeout").fetchone()[0] == "1min"


def test_keepalives_sind_gesetzt(url):
    with db.connect(url, connect_timeout=5) as conn:
        parameter = conn.info.get_parameters()
    assert parameter["keepalives"] == "1"
    assert parameter["keepalives_idle"] == "30"
    assert parameter["keepalives_interval"] == "10"
    assert parameter["keepalives_count"] == "3"


@pytest.mark.parametrize(
    ("modul", "aufruf"),
    [
        ("worker", "db.connect(url, connect_timeout=10)"),
        ("mcp_server", 'db.connect(os.environ["TASKS_DATABASE_URL"], connect_timeout=5)'),
        ("watchdog", 'db.connect(os.environ["TASKS_DATABASE_URL"], connect_timeout=15)'),
    ],
)
def test_alle_dienste_verbinden_ueber_db_connect(modul, aufruf):
    """Ein nacktes psycopg.connect in einem Dienst waere wieder die alte Luecke."""
    from pathlib import Path

    quelle = Path(f"src/heim_agent/{modul}.py").read_text()
    assert aufruf in quelle
    assert "psycopg.connect(" not in quelle
