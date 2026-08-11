from datetime import datetime, timedelta, timezone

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
    _add(db, scheduled_for=datetime.now(timezone.utc) + timedelta(hours=1))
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
