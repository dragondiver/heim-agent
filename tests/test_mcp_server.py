import os
from datetime import datetime, timedelta, timezone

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
    out = tools.add_task(description="Wetter morgen?", agent_type="research", deliver_via="email")
    assert "angelegt" in out
    assert "Wetter morgen?" in tools.list_tasks()
    # wirklich in der Datenbank gelandet, nicht nur im Rueckgabetext
    assert len(queue.list_tasks(db)) == 1


def test_list_filtert_nach_status(tools, db):
    tools.add_task(description="offen", deliver_via="email")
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


def test_complete_ohne_claim_prallt_ab(tools, db):
    """Eine ID aus list_tasks darf nicht reichen, um abzuhaken."""
    tid = queue.add_task(db, source="worker", agent_type="research",
                         description="Wochenrueckblick",
                         scheduled_for=datetime.now(timezone.utc) + timedelta(days=5))
    out = tools.complete_task(task_id=tid, result="schon mal erledigt")
    assert "nicht abgeschlossen" in out
    t = queue.get_task(db, tid)
    assert t["status"] == "queued" and t["result"] is None


def test_list_zeigt_faelligkeit(tools, db):
    queue.add_task(db, source="worker", agent_type="research", description="Montags",
                   scheduled_for=datetime(2026, 8, 17, 5, 0, tzinfo=timezone.utc))
    assert "faellig 2026-08-17 05:00" in tools.list_tasks()


def test_add_task_mit_termin(tools, db):
    tools.add_task(description="Wochenrueckblick", deliver_via="email",
                   scheduled_for="2026-08-17T05:00:00+00:00")
    assert queue.claim_task(db) is None  # noch nicht faellig
    assert "faellig 2026-08-17 05:00" in tools.list_tasks()


def test_add_task_mit_kaputtem_termin_legt_nichts_an(tools, db):
    out = tools.add_task(description="egal", deliver_via="email", scheduled_for="naechsten Montag")
    assert "kein gueltiger" in out
    assert queue.list_tasks(db) == []


def test_add_task_setzt_zustellweg(tools, db):
    tools.add_task(description="Wetter?", deliver_via="callback")
    assert queue.list_tasks(db)[0]["deliver_via"] == "callback"


def test_add_task_lehnt_unbekannten_zustellweg_ab(tools, db):
    """Lieber nichts anlegen als eine Aufgabe, deren Antwort nirgends hingeht."""
    out = tools.add_task(description="Wetter?", deliver_via="brieftaube")
    assert "kein Zustellweg" in out
    assert queue.list_tasks(db) == []


def test_claim_nennt_den_zustellweg(tools, db):
    """Sonst kann eine Wiederholung ihren Kanal nicht uebernehmen."""
    queue.add_task(db, source="telefon-ki", agent_type="research",
                   description="jeden Montag", deliver_via="callback")
    assert '"deliver_via": "callback"' in tools.claim_task()
