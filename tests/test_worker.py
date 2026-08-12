from datetime import datetime, timezone
from unittest.mock import MagicMock, patch

from heim_agent import queue
from heim_agent.processor import ProcessResult
from heim_agent.worker import run_once


def _task(db, desc="Fahrzeit?"):
    return queue.add_task(db, source="test", agent_type="research", description=desc)


def _spend(db) -> float:
    row = db.execute("SELECT usd FROM monthly_spend").fetchone()
    return float(row[0]) if row else 0.0


def test_erfolg_setzt_done_und_bucht_kosten(db):
    tid = _task(db)
    notify = MagicMock()
    with patch(
        "heim_agent.worker.process_task",
        return_value=ProcessResult("25 Minuten", 0.002, None),
    ):
        assert run_once(db, MagicMock(), model="m", budget_usd=9.0, notify=notify) is True
    t = queue.get_task(db, tid)
    assert t["status"] == "done"
    assert t["result"] == "25 Minuten"
    assert _spend(db) > 0
    notify.assert_called_once()


def test_fehler_setzt_failed_und_benachrichtigt(db):
    tid = _task(db)
    notify = MagicMock()
    with patch("heim_agent.worker.process_task", side_effect=RuntimeError("API kaputt")):
        run_once(db, MagicMock(), model="m", budget_usd=9.0, notify=notify)
    t = queue.get_task(db, tid)
    assert t["status"] == "failed"
    assert "API kaputt" in t["error"]
    assert "fehlgeschlagen" in notify.call_args[0][0]


def test_budget_erreicht_stoppt_laut(db):
    db.execute(
        "INSERT INTO monthly_spend (month, usd) VALUES (to_char(now(),'YYYY-MM'), 9.5)"
    )
    db.commit()
    _task(db)
    notify = MagicMock()
    assert run_once(db, MagicMock(), model="m", budget_usd=9.0, notify=notify) is False
    assert "Budget" in notify.call_args[0][0]
    # Aufgabe bleibt liegen, statt verloren zu gehen
    assert len(queue.list_tasks(db, status="queued")) == 1


def test_budget_erreicht_ohne_wartende_aufgaben_schweigt(db):
    """Kein Alarm, wenn nichts ansteht — sonst spammt es jede Minute."""
    db.execute(
        "INSERT INTO monthly_spend (month, usd) VALUES (to_char(now(),'YYYY-MM'), 9.5)"
    )
    db.commit()
    notify = MagicMock()
    assert run_once(db, MagicMock(), model="m", budget_usd=9.0, notify=notify) is False
    notify.assert_not_called()


def test_wiederkehr_legt_folgeaufgabe_an(db):
    _task(db, desc="jeden Tag News")
    nxt = datetime(2026, 8, 13, 6, 0, tzinfo=timezone.utc)
    with patch(
        "heim_agent.worker.process_task",
        return_value=ProcessResult("News: ...", 0.01, nxt),
    ):
        run_once(db, MagicMock(), model="m", budget_usd=9.0, notify=MagicMock())
    queued = queue.list_tasks(db, status="queued")
    assert len(queued) == 1
    assert queued[0]["scheduled_for"] is not None
    assert queued[0]["source"] == "worker"


def test_leere_queue_tut_nichts(db):
    notify = MagicMock()
    assert run_once(db, MagicMock(), model="m", budget_usd=9.0, notify=notify) is False
    notify.assert_not_called()


def test_benachrichtigung_bei_erfolg_traegt_ergebnis(db):
    _task(db, desc="Wie weit nach Ulm?")
    notify = MagicMock()
    with patch(
        "heim_agent.worker.process_task",
        return_value=ProcessResult("93 km. Quelle: example.com", 0.001, None),
    ):
        run_once(db, MagicMock(), model="m", budget_usd=9.0, notify=notify)
    betreff, text = notify.call_args[0]
    assert "erledigt" in betreff
    assert "93 km" in text
    assert "Wie weit nach Ulm?" in text
