from datetime import UTC, datetime, timedelta
from unittest.mock import MagicMock

from heim_agent import queue


def _add(db, **kw):
    defaults = dict(source="test", agent_type="research", description="Fahrzeit?")
    defaults.update(kw)
    return queue.add_task(db, **defaults)


def test_add_and_claim(db):
    task_id = _add(db)
    task = queue.claim_task(db)
    assert task["id"] == task_id
    assert task["status"] == "running"
    assert queue.claim_task(db) is None  # nichts mehr fällig


def test_scheduled_for_future_is_not_claimed(db):
    _add(db, scheduled_for=datetime.now(UTC) + timedelta(hours=1))
    assert queue.claim_task(db) is None


def test_complete_and_fail(db):
    t1, t2 = _add(db), _add(db)
    queue.claim_task(db), queue.claim_task(db)
    queue.complete_task(db, t1, "300 km")
    queue.fail_task(db, t2, "API kaputt")
    assert queue.get_task(db, t1)["status"] == "done"
    failed = queue.get_task(db, t2)
    assert failed["status"] == "failed" and failed["error"] == "API kaputt"


def test_cancel_only_queued(db):
    t = _add(db)
    assert queue.cancel_task(db, t) is True
    assert queue.cancel_task(db, t) is False  # schon cancelled


def test_list_filters_by_status(db):
    _add(db)
    done = _add(db)
    queue.claim_task(db)
    # zweite claimen und abschließen
    queue.claim_task(db)
    queue.complete_task(db, done, "ok")
    assert len(queue.list_tasks(db, status="done")) == 1


def test_haengengebliebene_aufgabe_wird_zurueckgeholt(db):
    """Wer eine Aufgabe holt und nicht abschliesst, blockiert sie sonst fuer immer.

    Passiert real, wenn ein Chat-Fenster mitten in der Arbeit geschlossen wird.
    Nach STALE_RUNNING_MINUTES darf sie wieder vergeben werden.
    """
    task_id = _add(db)
    queue.claim_task(db)
    # kuenstlich altern lassen
    db.execute(
        "UPDATE tasks SET started_at = now() - interval '%s minutes' WHERE id = %%s"
        % (queue.STALE_RUNNING_MINUTES + 5),
        (task_id,),
    )
    db.commit()
    wieder = queue.claim_task(db)
    assert wieder is not None and wieder["id"] == task_id


def test_frisch_laufende_aufgabe_bleibt_unangetastet(db):
    _add(db)
    queue.claim_task(db)
    assert queue.claim_task(db) is None  # laeuft gerade, nicht neu vergeben


def test_konsument_hat_heim_agent_als_vorgabe(db):
    db.execute(
        "INSERT INTO tasks (source, agent_type, description) VALUES ('test', 'research', 'x')"
    )
    db.commit()
    assert db.execute("SELECT konsument FROM tasks").fetchone()[0] == "heim-agent"


def _sprachkurs_task(db):
    row = db.execute(
        "INSERT INTO tasks (source, agent_type, description, konsument) "
        "VALUES ('telefon-ki', 'sprachkurs_auswertung', 'Sitzung auswerten', "
        "'sprachkurs') RETURNING id"
    ).fetchone()
    db.commit()
    return row[0]


def test_claim_task_laesst_sprachkurs_aufgaben_liegen(db):
    _sprachkurs_task(db)
    assert queue.claim_task(db) is None
    # und der Status ist unangetastet:
    assert db.execute("SELECT status FROM tasks").fetchone()[0] == "queued"


def test_claim_task_laesst_abgestuerzte_sprachkurs_aufgabe_liegen(db):
    """Spiegelbild zu routine.kandidaten: der Worker holt sich hier nichts —
    der Notnagel im Worker gilt nur fuer konsument='heim-agent'. Die
    Sprachkurs-Routine muss abgestuerzte Sitzungen selbst nachfeuern."""
    _sprachkurs_task(db)
    db.execute(
        "UPDATE tasks SET status = 'running', "
        "started_at = now() - interval '%s minutes'" % (queue.STALE_RUNNING_MINUTES + 5)
    )
    db.commit()
    assert queue.claim_task(db) is None
    assert db.execute("SELECT status FROM tasks").fetchone()[0] == "running"


def test_get_task_sieht_keine_sprachkurs_aufgabe(db):
    """Ohne den konsument-Filter koennte eine heim-agent-Sitzung
    Sprachkurs-Auswertungsinhalte lesen — Karins Fehlerprotokolle sind
    nicht fuer die Recherche-Routine bestimmt."""
    sprachkurs_id = _sprachkurs_task(db)
    assert queue.get_task(db, sprachkurs_id) is None


def test_complete_task_schliesst_keine_sprachkurs_aufgabe_ab(db):
    """Sonst koennte eine heim-agent-Sitzung eine laufende
    Sprachkurs-Auswertung mit eigenem Ergebnis ueberschreiben."""
    sprachkurs_id = _sprachkurs_task(db)
    db.execute("UPDATE tasks SET status = 'running' WHERE id = %s", (sprachkurs_id,))
    db.commit()
    assert queue.complete_task(db, sprachkurs_id, "ueberschrieben") is False
    assert (
        db.execute("SELECT status FROM tasks WHERE id = %s", (sprachkurs_id,)).fetchone()[0]
        == "running"
    )


def test_cancel_task_storniert_keine_sprachkurs_aufgabe(db):
    sprachkurs_id = _sprachkurs_task(db)
    assert queue.cancel_task(db, sprachkurs_id) is False
    assert (
        db.execute("SELECT status FROM tasks WHERE id = %s", (sprachkurs_id,)).fetchone()[0]
        == "queued"
    )


def test_fail_task_markiert_keine_sprachkurs_aufgabe_fehlgeschlagen(db):
    """Wie complete_task/cancel_task: ohne konsument-Filter koennte eine
    heim-agent-Sitzung eine laufende Sprachkurs-Auswertung fehlschlagen lassen."""
    sprachkurs_id = _sprachkurs_task(db)
    db.execute("UPDATE tasks SET status = 'running' WHERE id = %s", (sprachkurs_id,))
    db.commit()
    queue.fail_task(db, sprachkurs_id, "ueberschrieben")
    assert (
        db.execute("SELECT status FROM tasks WHERE id = %s", (sprachkurs_id,)).fetchone()[0]
        == "running"
    )


def _altern(db, task_id):
    """Die Aufgabe so aussehen lassen, als laege sie seit Ewigkeiten auf 'running'."""
    db.execute(
        "UPDATE tasks SET started_at = now() - interval '%s minutes' WHERE id = %%s"
        % (queue.STALE_RUNNING_MINUTES + 5),
        (task_id,),
    )
    db.commit()


def _versuche(db, task_id):
    return db.execute("SELECT claim_attempts FROM tasks WHERE id = %s", (task_id,)).fetchone()[0]


def test_rueckholung_zaehlt_versuche_hoch(db):
    task_id = _add(db)
    assert queue.claim_task(db)["id"] == task_id
    assert _versuche(db, task_id) == 0  # Erstvergabe ist keine Rueckholung
    _altern(db, task_id)
    wieder = queue.claim_task(db)
    assert wieder["id"] == task_id and wieder["claim_attempts"] == 1
    _altern(db, task_id)
    assert queue.claim_task(db)["claim_attempts"] == 2


def test_nach_obergrenze_wird_aufgabe_failed_und_gemeldet(db, monkeypatch):
    senden = MagicMock(return_value=True)
    monkeypatch.setattr("heim_agent.notify.send", senden)
    task_id = _add(db)
    queue.claim_task(db)
    for _ in range(queue.MAX_CLAIM_ATTEMPTS):
        _altern(db, task_id)
        assert queue.claim_task(db)["id"] == task_id
    senden.assert_not_called()

    _altern(db, task_id)
    assert queue.claim_task(db) is None  # nicht noch einmal vergeben
    task = queue.get_task(db, task_id)
    assert task["status"] == "failed"
    assert task["finished_at"] is not None
    assert "liegengeblieben" in task["error"]
    senden.assert_called_once()
    assert f"#{task_id}" in senden.call_args[0][0]


def test_erschoepfte_aufgabe_blockiert_die_naechste_nicht(db, monkeypatch):
    monkeypatch.setattr("heim_agent.notify.send", MagicMock(return_value=True))
    kaputt = _add(db)
    queue.claim_task(db)
    db.execute("UPDATE tasks SET claim_attempts = %s", (queue.MAX_CLAIM_ATTEMPTS,))
    _altern(db, kaputt)
    gesund = _add(db, description="Zweite")
    assert queue.claim_task(db)["id"] == gesund
    assert queue.get_task(db, kaputt)["status"] == "failed"


def test_used_up_task_is_not_claimable(db):
    task_id = _add(db)
    queue.claim_task(db)
    db.execute("UPDATE tasks SET claim_attempts = %s", (queue.MAX_CLAIM_ATTEMPTS,))
    _altern(db, task_id)
    before = queue.get_task(db, task_id)
    assert queue.has_claimable_task(db) is False
    assert queue.get_task(db, task_id) == before


def test_normale_aufgaben_bleiben_unberuehrt(db, monkeypatch):
    senden = MagicMock(return_value=True)
    monkeypatch.setattr("heim_agent.notify.send", senden)
    laufend, wartend = _add(db), _add(db, description="Zweite")
    assert queue.claim_task(db)["id"] == laufend  # frisch, nie liegengeblieben
    assert queue.claim_task(db)["id"] == wartend
    assert queue.claim_task(db) is None
    assert _versuche(db, laufend) == 0 and _versuche(db, wartend) == 0
    assert queue.get_task(db, laufend)["status"] == "running"
    senden.assert_not_called()
