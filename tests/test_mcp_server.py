import logging
import os
from datetime import UTC, datetime, timedelta
from typing import get_args

import psycopg
import pytest

import heim_agent.mcp_server as srv
from heim_agent import queue
from heim_agent.mcp_server import Figur, SecretPfadFilter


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
    out = tools.add_task(
        description="Wetter morgen?",
        agent_type="research",
        deliver_via="email",
        deliver_to="florian",
    )
    assert "angelegt" in out
    assert "Wetter morgen?" in tools.list_tasks()
    # wirklich in der Datenbank gelandet, nicht nur im Rueckgabetext
    assert len(queue.list_tasks(db)) == 1


def test_list_filtert_nach_status(tools, db):
    tools.add_task(description="offen", deliver_via="email", deliver_to="florian")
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
    tid = queue.add_task(
        db, source="telefon-ki", agent_type="research", description="Wie weit nach Ulm?"
    )
    out = tools.claim_task()
    assert str(tid) in out and "Wie weit nach Ulm?" in out
    assert queue.get_task(db, tid)["status"] == "running"


def test_claim_bei_leerer_queue(tools):
    assert "nichts" in tools.claim_task().lower()


def test_complete_schreibt_ergebnis(tools, db):
    tid = queue.add_task(db, source="claude", agent_type="research", description="x")
    tools.claim_task()
    out = tools.complete_task(task_id=tid, result="93 km. Quelle: example.com")
    assert f"#{tid}" in out
    t = queue.get_task(db, tid)
    assert t["status"] == "done"
    assert t["result"] == "93 km. Quelle: example.com"


def test_complete_bei_unbekannter_id(tools):
    assert "gibt es nicht" in tools.complete_task(task_id=999999, result="egal")


def test_complete_ohne_claim_prallt_ab(tools, db):
    """Eine ID aus list_tasks darf nicht reichen, um abzuhaken."""
    tid = queue.add_task(
        db,
        source="worker",
        agent_type="research",
        description="Wochenrueckblick",
        scheduled_for=datetime.now(UTC) + timedelta(days=5),
    )
    out = tools.complete_task(task_id=tid, result="schon mal erledigt")
    assert "nicht abgeschlossen" in out
    t = queue.get_task(db, tid)
    assert t["status"] == "queued" and t["result"] is None


def test_list_zeigt_faelligkeit(tools, db):
    queue.add_task(
        db,
        source="worker",
        agent_type="research",
        description="Montags",
        scheduled_for=datetime(2026, 8, 17, 5, 0, tzinfo=UTC),
    )
    assert "faellig 2026-08-17 05:00" in tools.list_tasks()


def test_add_task_mit_termin(tools, db):
    # Termin dynamisch in der Zukunft: der alte Festwert 2026-08-17T05:00
    # wurde am 17.08. um 5 Uhr zur Zeitbombe — ab da war er faellig und
    # der Test kippte von allein.
    morgen = (datetime.now(UTC) + timedelta(days=1)).replace(
        hour=5, minute=0, second=0, microsecond=0
    )
    tools.add_task(
        description="Wochenrueckblick",
        deliver_via="email",
        deliver_to="florian",
        scheduled_for=morgen.isoformat(),
    )
    assert queue.claim_task(db) is None  # noch nicht faellig
    assert f"faellig {morgen:%Y-%m-%d %H:%M}" in tools.list_tasks()


def test_add_task_mit_kaputtem_termin_legt_nichts_an(tools, db):
    out = tools.add_task(
        description="egal",
        deliver_via="email",
        deliver_to="florian",
        scheduled_for="naechsten Montag",
    )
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
    queue.add_task(
        db,
        source="telefon-ki",
        agent_type="research",
        description="jeden Montag",
        deliver_via="callback",
    )
    assert '"deliver_via": "callback"' in tools.claim_task()


def test_mail_ohne_empfaenger_wird_abgelehnt(tools, db):
    """Eine Mail ohne Adressaten ist eine Aufgabe, deren Antwort verfaellt."""
    out = tools.add_task(description="Wetter?", deliver_via="email")
    assert "fehlt der Empfaenger" in out
    assert queue.list_tasks(db) == []


def test_unbekannte_person_wird_abgelehnt(tools, db):
    out = tools.add_task(description="Wetter?", deliver_via="email", deliver_to="onkel otto")
    assert "kenne ich nicht" in out
    assert queue.list_tasks(db) == []


def test_fremde_mailadresse_wird_abgelehnt(tools, db, monkeypatch):
    monkeypatch.delenv("NOTIFY_ERLAUBTE_ADRESSEN", raising=False)
    out = tools.add_task(description="Wetter?", deliver_via="email", deliver_to="anna@example.com")
    assert "nicht freigegeben" in out
    assert "nichts angelegt" in out
    assert "anna@example.com" not in out
    assert queue.list_tasks(db) == []


def test_fremde_adresse_neben_erlaubter_liste_wird_abgelehnt(tools, db, monkeypatch):
    monkeypatch.setenv("NOTIFY_ERLAUBTE_ADRESSEN", "ok@example.com")
    out = tools.add_task(description="x", deliver_via="email", deliver_to="boese@example.com")
    assert "nicht freigegeben" in out
    assert "ok@example.com" not in out
    assert queue.list_tasks(db) == []


def test_gelistete_mailadresse_ist_erlaubt(tools, db, monkeypatch):
    monkeypatch.setenv("NOTIFY_ERLAUBTE_ADRESSEN", " Anna@Example.com , b@example.com")
    tools.add_task(description="Wetter?", deliver_via="email", deliver_to="anna@example.com")
    assert queue.list_tasks(db)[0]["deliver_to"] == "anna@example.com"


def test_person_wird_kleingeschrieben_abgelegt(tools, db):
    tools.add_task(description="Wetter?", deliver_via="email", deliver_to="Karin")
    assert queue.list_tasks(db)[0]["deliver_to"] == "karin"


def test_callback_braucht_keinen_empfaenger(tools, db):
    tools.add_task(description="Wetter?", deliver_via="callback")
    assert queue.list_tasks(db)[0]["deliver_to"] is None


def test_rolle_wird_gespeichert(tools, db):
    tid = queue.add_task(
        db,
        source="claude",
        agent_type="research",
        description="Lavendel schneiden?",
        deliver_via="callback",
    )
    tools.claim_task()
    tools.complete_task(task_id=tid, result="Nach der Bluete.", role_name="Gärtnerin")
    assert queue.get_task(db, tid)["role_name"] == "Gärtnerin"


def test_unbekannte_rolle_aendert_nichts(tools, db):
    """Ein Tippfehler soll auffallen, nicht still auf die Standardstimme fallen."""
    tid = queue.add_task(
        db, source="claude", agent_type="research", description="x", deliver_via="callback"
    )
    tools.claim_task()
    out = tools.complete_task(task_id=tid, result="y", role_name="Gaertnerin")
    assert "keine bekannte Figur" in out
    assert queue.get_task(db, tid)["status"] == "running"


def test_berlinerin_ist_keine_bekannte_figur_mehr(tools, db):
    """Ziffer 3 ist seit 2026-08-17 der Sprachkurs — Berlinerin ist raus,
    und Camille (die neue Figur des Sprachkurses) traegt keine
    Botenauftraege aus (Plan-2-Ruling)."""
    tid = queue.add_task(
        db, source="claude", agent_type="research", description="x", deliver_via="callback"
    )
    tools.claim_task()
    out = tools.complete_task(task_id=tid, result="y", role_name="Berlinerin")
    assert "keine bekannte Figur" in out
    assert queue.get_task(db, tid)["status"] == "running"
    assert "Camille" not in get_args(Figur)


def test_secret_pfad_filter_maskiert_uvicorn_access_log():
    """#44: uvicorn schreibt bei jedem Request die volle URL — der Filter
    muss die Wirkung zeigen (die formatierte Log-Zeile), nicht nur existieren."""
    secret = "sehrGeheimerPfad123"  # gitleaks:allow — Test-Fixture, kein echtes Secret
    logger = logging.getLogger("test.uvicorn.access")
    logger.addFilter(SecretPfadFilter(secret))
    handler = logging.Handler()
    ausgaben: list[str] = []
    handler.emit = lambda record: ausgaben.append(record.getMessage())  # type: ignore[method-assign]
    logger.addHandler(handler)
    logger.setLevel(logging.INFO)

    # Exakt das Format, das uvicorn fuer das Access-Log verwendet
    # (uvicorn/protocols/http/h11_impl.py).
    logger.info(
        '%s - "%s %s HTTP/%s" %d',
        "10.0.0.5:0",
        "POST",
        f"/{secret}/mcp",
        "1.1",
        200,
    )

    assert len(ausgaben) == 1
    assert secret not in ausgaben[0]
    assert "<secret>" in ausgaben[0]
    assert "10.0.0.5:0" in ausgaben[0]  # IP und Status bleiben erhalten
    assert "200" in ausgaben[0]


def test_main_startet_uvicorn_mit_kurzem_graceful_shutdown(monkeypatch):
    """#55: mcp.run() reicht keine uvicorn-Optionen durch, deshalb startet
    main() uvicorn selbst — mit timeout_graceful_shutdown, sonst wartet der
    Stopp bis zu 90 s auf eine offene claude.ai-Sitzung (502 am Funnel)."""
    from heim_agent import mcp_server

    monkeypatch.delenv("OIDC_ISSUER", raising=False)
    monkeypatch.setenv("MCP_SECRET", "s3cret")
    monkeypatch.setenv("MCP_PORT", "8999")
    aufrufe: list[dict] = []
    monkeypatch.setattr(
        mcp_server.uvicorn, "run", lambda app, **kw: aufrufe.append({"app": app, **kw})
    )

    mcp_server.main()

    assert len(aufrufe) == 1
    assert aufrufe[0]["port"] == 8999
    assert aufrufe[0]["timeout_graceful_shutdown"] == mcp_server.GRACEFUL_SHUTDOWN_S
    assert 0 < mcp_server.GRACEFUL_SHUTDOWN_S <= 10
    assert aufrufe[0]["app"] is not None
