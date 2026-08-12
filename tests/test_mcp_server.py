import os

import psycopg
import pytest

import heim_agent.mcp_server as srv
from heim_agent import queue


@pytest.fixture
def tools(db, monkeypatch):
    """Werkzeuge gegen die Test-DB.

    Jeder Aufruf bekommt eine EIGENE Verbindung — genau wie in Produktion,
    wo die Werkzeuge ihre Verbindung selbst oeffnen und wieder schliessen.
    Die Fixture-Verbindung `db` bleibt fuer Aufbau und Pruefung reserviert.
    """
    url = os.environ["TASKS_TEST_DATABASE_URL"]
    monkeypatch.setattr(srv, "_connect", lambda: psycopg.connect(url))
    return srv


def test_add_und_list(tools, db):
    out = tools.add_task(description="Wetter morgen?", agent_type="research")
    assert "angelegt" in out
    assert "Wetter morgen?" in tools.list_tasks()
    # wirklich in der Datenbank gelandet, nicht nur im Rueckgabetext
    assert len(queue.list_tasks(db)) == 1


def test_list_filtert_nach_status(tools, db):
    tools.add_task(description="offen")
    erledigt = queue.add_task(db, source="claude", agent_type="research", description="fertig")
    queue.claim_task(db)
    queue.claim_task(db)
    queue.complete_task(db, erledigt, "ok")
    assert "fertig" in tools.list_tasks(status="done")
    assert "offen" not in tools.list_tasks(status="done")


def test_result_liefert_ergebnis(tools, db):
    tid = queue.add_task(db, source="claude", agent_type="research", description="x")
    queue.claim_task(db)
    queue.complete_task(db, tid, "42")
    assert "42" in tools.get_task_result(task_id=tid)


def test_result_bei_unbekannter_id(tools):
    assert "gibt es nicht" in tools.get_task_result(task_id=999999)


def test_cancel_nur_wenn_noch_wartend(tools, db):
    tid = queue.add_task(db, source="claude", agent_type="research", description="y")
    assert "abgebrochen" in tools.cancel_task(task_id=tid)
    # zweiter Versuch prallt ab
    assert "nicht abgebrochen" in tools.cancel_task(task_id=tid)


def test_leere_queue(tools):
    assert "Keine Aufgaben" in tools.list_tasks()


def test_claim_liefert_aufgabe_und_setzt_running(tools, db):
    tid = queue.add_task(db, source="telefon-ki", agent_type="research",
                         description="Wie weit nach Ulm?")
    out = tools.claim_task()
    assert str(tid) in out and "Wie weit nach Ulm?" in out
    assert queue.get_task(db, tid)["status"] == "running"


def test_claim_bei_leerer_queue(tools):
    assert "nichts" in tools.claim_task().lower()


def test_complete_schreibt_ergebnis(tools, db):
    tid = queue.add_task(db, source="claude", agent_type="research", description="x")
    tools.claim_task()
    out = tools.complete_task(task_id=tid, result="93 km. Quelle: example.com")
    assert "#%d" % tid in out
    t = queue.get_task(db, tid)
    assert t["status"] == "done"
    assert t["result"] == "93 km. Quelle: example.com"


def test_complete_bei_unbekannter_id(tools):
    assert "gibt es nicht" in tools.complete_task(task_id=999999, result="egal")
