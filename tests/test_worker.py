from datetime import UTC, datetime, timedelta
from unittest.mock import MagicMock, patch

import pytest

from heim_agent import queue, worker
from heim_agent.processor import ProcessResult
from heim_agent.worker import FALLBACK_AFTER_MINUTES, LazyClient, run_once


@pytest.fixture(autouse=True)
def _clear_budget_reported():
    """Module state must not leak between tests."""
    getattr(worker, "_BUDGET_REPORTED", set()).clear()


def _task(db, desc="Fahrzeit?", **kw):
    """Eine Aufgabe, die lange genug liegt, dass der Worker einspringt.

    Der Worker ist nur noch der Notnagel: frische Aufgaben gehoeren Cowork,
    er ruehrt sie erst nach FALLBACK_AFTER_MINUTES an.
    """
    task_id = queue.add_task(db, source="test", agent_type="research", description=desc, **kw)
    db.execute(
        "UPDATE tasks SET created_at = now() - make_interval(mins => %s) WHERE id = %s",
        (FALLBACK_AFTER_MINUTES + 5, task_id),
    )
    db.commit()
    return task_id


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


def test_fehler_setzt_failed_und_benachrichtigt(db):
    tid = _task(db)
    notify = MagicMock()
    with patch("heim_agent.worker.process_task", side_effect=RuntimeError("API kaputt")):
        run_once(db, MagicMock(), model="m", budget_usd=9.0, notify=notify)
    t = queue.get_task(db, tid)
    assert t["status"] == "failed"
    assert "API kaputt" in t["error"]
    assert any("fehlgeschlagen" in c[0][0] for c in notify.call_args_list)


def test_budget_erreicht_stoppt_laut(db):
    db.execute("INSERT INTO monthly_spend (month, usd) VALUES (to_char(now(),'YYYY-MM'), 9.5)")
    db.commit()
    _task(db)
    notify = MagicMock()
    assert run_once(db, MagicMock(), model="m", budget_usd=9.0, notify=notify) is False
    assert "Budget" in notify.call_args[0][0]
    # Aufgabe bleibt liegen, statt verloren zu gehen
    assert len(queue.list_tasks(db, status="queued")) == 1


def test_budget_erreicht_ohne_wartende_aufgaben_schweigt(db):
    """Kein Alarm, wenn nichts ansteht — sonst spammt es jede Minute."""
    db.execute("INSERT INTO monthly_spend (month, usd) VALUES (to_char(now(),'YYYY-MM'), 9.5)")
    db.commit()
    notify = MagicMock()
    assert run_once(db, MagicMock(), model="m", budget_usd=9.0, notify=notify) is False
    notify.assert_not_called()


def _exhaust_budget(db):
    db.execute("INSERT INTO monthly_spend (month, usd) VALUES (to_char(now(),'YYYY-MM'), 9.5)")
    db.commit()


def _run(db, notify, budget=9.0) -> bool:
    return run_once(db, MagicMock(), model="m", budget_usd=budget, notify=notify)


def test_budget_mail_is_sent_once_and_leaves_the_task_alone(db):
    _exhaust_budget(db)
    tid = _task(db)
    before = queue.get_task(db, tid)
    notify = MagicMock(return_value=True)
    assert _run(db, notify) is False
    assert _run(db, notify) is False
    notify.assert_called_once()
    assert queue.get_task(db, tid) == before


def test_budget_mail_is_retried_until_it_goes_out(db):
    _exhaust_budget(db)
    _task(db)
    notify = MagicMock(side_effect=[False, True, True])
    for _ in range(3):
        _run(db, notify)
    assert notify.call_count == 2


def test_budget_mail_is_sent_again_for_new_month_or_other_budget(db, monkeypatch):
    _exhaust_budget(db)
    _task(db)
    notify = MagicMock(return_value=True)
    _run(db, notify)
    _run(db, notify)
    assert notify.call_count == 1
    _run(db, notify, budget=9.5)
    _run(db, notify, budget=9.5)
    assert notify.call_count == 2
    monkeypatch.setattr(worker, "_current_month", lambda conn: "2099-01")
    _run(db, notify, budget=9.5)
    _run(db, notify, budget=9.5)
    assert notify.call_count == 3


@pytest.mark.parametrize("due_in_days", [None, 7], ids=["fresh", "due_later"])
def test_no_budget_mail_for_a_task_the_worker_would_not_take(db, due_in_days):
    _exhaust_budget(db)
    due = datetime.now(UTC) + timedelta(days=due_in_days) if due_in_days else None
    queue.add_task(db, source="test", agent_type="research", description="x", scheduled_for=due)
    notify = MagicMock(return_value=True)
    assert _run(db, notify) is False
    notify.assert_not_called()


def _abandon(db, task_id, attempts):
    """Leave the task 'running' long enough to count as abandoned."""
    db.execute(
        "UPDATE tasks SET status = 'running', claim_attempts = %s, "
        "started_at = now() - make_interval(mins => %s) WHERE id = %s",
        (attempts, queue.STALE_RUNNING_MINUTES + 5, task_id),
    )
    db.commit()


def test_budget_mail_for_abandoned_running_task(db):
    """claim_task would take over a stale task, so it counts as waiting."""
    _exhaust_budget(db)
    tid = _task(db)
    _abandon(db, tid, attempts=0)
    before = queue.get_task(db, tid)
    notify = MagicMock(return_value=True)
    _run(db, notify)
    notify.assert_called_once()
    assert queue.get_task(db, tid) == before


def test_used_up_task_fails_even_past_the_budget(db, monkeypatch):
    _exhaust_budget(db)
    tid = _task(db)
    _abandon(db, tid, attempts=queue.MAX_CLAIM_ATTEMPTS)
    send = MagicMock(return_value=True)
    monkeypatch.setattr(queue.notify, "send", send)
    notify = MagicMock(return_value=True)

    assert _run(db, notify) is False
    assert queue.get_task(db, tid)["status"] == "failed"
    send.assert_called_once()
    assert "gescheitert" in send.call_args[0][0]
    notify.assert_not_called()

    assert _run(db, notify) is False
    send.assert_called_once()
    notify.assert_not_called()


def test_wiederkehr_legt_folgeaufgabe_an(db):
    _task(db, desc="jeden Tag News")
    nxt = datetime(2026, 8, 13, 6, 0, tzinfo=UTC)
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


def test_frische_aufgabe_bleibt_bei_cowork(db):
    """Der teure Weg darf Cowork nicht die Arbeit wegschnappen."""
    queue.add_task(db, source="test", agent_type="research", description="ganz neu")
    notify = MagicMock()
    assert run_once(db, MagicMock(), model="m", budget_usd=9.0, notify=notify) is False
    notify.assert_not_called()


def test_einspringen_wird_gemeldet(db):
    """Wenn der Worker ran muss, stimmt etwas mit Cowork nicht."""
    _task(db)
    notify = MagicMock()
    with patch(
        "heim_agent.worker.process_task",
        return_value=ProcessResult("ok", 0.001, None),
    ):
        run_once(db, MagicMock(), model="m", budget_usd=9.0, notify=notify)
    assert "liegen lassen" in notify.call_args_list[0][0][0]


def test_mit_zustellwunsch_keine_doppelte_mail(db):
    """deliver.py verschickt das Ergebnis — der Worker darf nicht auch noch."""
    _task(db, deliver_via="email")
    notify = MagicMock()
    with patch(
        "heim_agent.worker.process_task",
        return_value=ProcessResult("ok", 0.001, None),
    ):
        run_once(db, MagicMock(), model="m", budget_usd=9.0, notify=notify)
    assert not any("erledigt" in c[0][0] for c in notify.call_args_list)


def test_client_wird_erst_bei_bedarf_gebaut(monkeypatch):
    """Im Normalbetrieb ruft der Worker nie ein Modell auf — dann soll er
    auch keinen Schluessel brauchen."""
    gebaut = []
    fake = type("FakeModul", (), {"Anthropic": lambda: gebaut.append(1) or "client"})
    monkeypatch.setitem(__import__("sys").modules, "anthropic", fake)

    lazy = LazyClient()
    assert gebaut == []  # Anlegen allein baut nichts

    with pytest.raises(AttributeError):
        lazy.gibtsnicht  # noqa: B018 — der Zugriff selbst ist der Test
    assert gebaut == [1]  # erst der Zugriff baut ihn, und nur einmal
    with pytest.raises(AttributeError):
        lazy.gibtsauchnicht  # noqa: B018
    assert gebaut == [1]
