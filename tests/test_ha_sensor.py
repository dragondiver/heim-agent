"""Queue-Laenge an Home Assistant melden (#58).

Gefaktes HTTP: urlopen wird ersetzt, damit kein echter Aufruf rausgeht.
"""

import json
import logging
import urllib.error

import pytest

from heim_agent import ha_sensor, queue
from heim_agent.worker import melde_queue


@pytest.fixture
def ha_env(monkeypatch):
    monkeypatch.setenv("HA_URL", "http://ha.example:8123/")
    monkeypatch.setenv("HA_TOKEN", "token123")


@pytest.fixture
def kein_ha(monkeypatch):
    monkeypatch.delenv("HA_URL", raising=False)
    monkeypatch.delenv("HA_TOKEN", raising=False)


class _Antwort:
    status = 200

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False

    def read(self):
        return b""


def test_nach_durchlauf_wird_zaehler_gemeldet(db, monkeypatch, ha_env):
    for i in range(2):
        queue.add_task(db, source="test", agent_type="research", description=f"offen {i}")
    erledigt = queue.add_task(db, source="test", agent_type="research", description="fertig")
    db.execute("UPDATE tasks SET status='done' WHERE id=%s", (erledigt,))
    # Fremder Konsument zaehlt nicht — dieselbe Trennung wie in list_tasks.
    queue.add_task(
        db, source="test", agent_type="x", description="sprachkurs", konsument="sprachkurs"
    )
    db.commit()

    aufrufe = []

    def fake(req, timeout=None):
        aufrufe.append((req, timeout))
        return _Antwort()

    monkeypatch.setattr(ha_sensor.urllib.request, "urlopen", fake)

    melde_queue(db)

    assert len(aufrufe) == 1
    req, timeout = aufrufe[0]
    assert req.full_url == "http://ha.example:8123/api/states/sensor.heim_worker_queue"
    assert req.get_method() == "POST"
    assert req.get_header("Authorization") == "Bearer token123"
    assert timeout is not None and timeout <= 3
    body = json.loads(req.data)
    assert body["state"] == 2
    assert body["attributes"]["friendly_name"] == "heim-worker Queue"
    assert body["attributes"]["state_class"] == "measurement"


def test_ha_nicht_erreichbar_stoert_durchlauf_nicht(db, monkeypatch, ha_env, caplog):
    queue.add_task(db, source="test", agent_type="research", description="offen")

    def fake(req, timeout=None):
        raise urllib.error.URLError("connection refused")

    monkeypatch.setattr(ha_sensor.urllib.request, "urlopen", fake)

    with caplog.at_level(logging.WARNING):
        melde_queue(db)  # darf nicht werfen

    assert any(
        r.levelno == logging.WARNING and "Home Assistant" in r.getMessage() for r in caplog.records
    )


def test_ohne_konfiguration_kein_aufruf(db, monkeypatch, kein_ha):
    def fake(req, timeout=None):
        raise AssertionError("urlopen darf ohne HA_URL/HA_TOKEN nicht aufgerufen werden")

    monkeypatch.setattr(ha_sensor.urllib.request, "urlopen", fake)

    melde_queue(db)
    assert not ha_sensor.konfiguriert()


def test_ha_url_ohne_schema_stoppt_den_worker_nicht(monkeypatch, caplog):
    """Ein HA_URL mit Tippfehler wie http//host (Doppelpunkt vergessen) wirft schon beim Bauen des Requests ValueError —
    das muss geloggt werden, nicht den Worker in eine Neustart-Schleife treiben."""
    monkeypatch.setenv("HA_URL", "http//raspi-agent.local:8123")
    monkeypatch.setenv("HA_TOKEN", "t")
    with caplog.at_level(logging.WARNING, logger="heim_agent.ha_sensor"):
        assert ha_sensor.melde_queue(1) is False
    assert any("nicht gemeldet" in r.message for r in caplog.records)
