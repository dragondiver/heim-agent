"""Der einzige API-Kostenpunkt: pollt die Queue, arbeitet mit Haiku ab.

Konstruktionsprinzip: Kein Fehlerpfad endet still. Jeder Fehlschlag steht in
der Datenbank UND wird benachrichtigt. Das Budget ist ein harter Deckel, kein
Richtwert.
"""
import logging
import os
import time
from typing import Any, Callable

import anthropic
import psycopg
from dotenv import load_dotenv

from heim_agent import notify, queue
from heim_agent.processor import process_task

log = logging.getLogger("worker")

POLL_SECONDS = 60
Notifier = Callable[[str, str], None]


def _month_spend(conn: psycopg.Connection) -> float:
    row = conn.execute(
        "SELECT usd FROM monthly_spend WHERE month = to_char(now(), 'YYYY-MM')"
    ).fetchone()
    return float(row[0]) if row else 0.0


def _add_spend(conn: psycopg.Connection, usd: float) -> None:
    conn.execute(
        """
        INSERT INTO monthly_spend (month, usd)
        VALUES (to_char(now(), 'YYYY-MM'), %s)
        ON CONFLICT (month) DO UPDATE SET usd = monthly_spend.usd + EXCLUDED.usd
        """,
        (usd,),
    )
    conn.commit()


def _heartbeat(conn: psycopg.Connection) -> None:
    conn.execute(
        "INSERT INTO heartbeat (name, seen_at) VALUES ('worker', now()) "
        "ON CONFLICT (name) DO UPDATE SET seen_at = now()"
    )
    conn.commit()


def run_once(
    conn: psycopg.Connection,
    client: Any,
    *,
    model: str,
    budget_usd: float,
    notify: Notifier,
) -> bool:
    """Eine faellige Aufgabe verarbeiten.

    Rueckgabe False heisst: nichts getan (Queue leer oder Budget erschoepft).
    """
    if _month_spend(conn) >= budget_usd:
        # Nur meckern, wenn tatsaechlich Arbeit liegenbleibt — sonst kaeme
        # die Mail im Minutentakt.
        if queue.list_tasks(conn, status="queued"):
            notify(
                "Budget erreicht — Worker pausiert",
                f"Das Monatsbudget von {budget_usd:.2f} $ ist aufgebraucht.\n"
                "Aufgaben bleiben in der Queue liegen, bis "
                "WORKER_MONTHLY_BUDGET_USD erhoeht wird oder der Monat wechselt.",
            )
        return False

    task = queue.claim_task(conn)
    if task is None:
        return False

    log.info("Aufgabe #%s: %s", task["id"], task["description"][:80])
    try:
        out = process_task(client, task, model=model)
    except Exception as e:  # noqa: BLE001 — jeder Fehler wird laut, keiner still
        log.error("Aufgabe #%s fehlgeschlagen: %s", task["id"], e)
        queue.fail_task(conn, task["id"], f"{type(e).__name__}: {e}")
        notify(
            f"Aufgabe #{task['id']} fehlgeschlagen",
            f"{task['description']}\n\nFehler: {type(e).__name__}: {e}",
        )
        return True

    queue.complete_task(conn, task["id"], out.result)
    _add_spend(conn, out.cost_usd)

    if out.next_run is not None:
        folge = queue.add_task(
            conn,
            source="worker",
            agent_type=task["agent_type"],
            description=task["description"],
            deliver_via=task.get("deliver_via"),
            deliver_to=task.get("deliver_to"),
            scheduled_for=out.next_run,
        )
        log.info("Wiederkehrend: Folgeaufgabe #%s fuer %s", folge, out.next_run)

    notify(
        f"Aufgabe #{task['id']} erledigt",
        f"{task['description']}\n\nErgebnis:\n{out.result}",
    )
    return True


def main() -> None:
    load_dotenv()
    logging.basicConfig(
        level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s"
    )
    model = os.environ.get("WORKER_MODEL", "claude-haiku-4-5")
    budget = float(os.environ.get("WORKER_MONTHLY_BUDGET_USD", "9.0"))
    url = os.environ["TASKS_DATABASE_URL"]
    client = anthropic.Anthropic()
    log.info("Worker startet: model=%s budget=%.2f$ poll=%ds", model, budget, POLL_SECONDS)

    while True:
        try:
            with psycopg.connect(url, connect_timeout=10) as conn:
                _heartbeat(conn)
                # Solange etwas zu tun ist, ohne Pause weiterarbeiten.
                while run_once(
                    conn, client, model=model, budget_usd=budget, notify=notify.send
                ):
                    _heartbeat(conn)
        except psycopg.Error as e:
            # Kein Alarm: Die Datenbank ist gleich wieder da, und der
            # Watchdog schlaegt an, wenn der Heartbeat wirklich ausbleibt.
            log.error("Datenbank nicht erreichbar: %s", e)
        time.sleep(POLL_SECONDS)


if __name__ == "__main__":
    main()
