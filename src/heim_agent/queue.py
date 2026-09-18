"""Task-Queue auf agent_tasks — der Vertrag zwischen Telefon, MCP und Worker."""

import json
from datetime import datetime
from typing import Any

import psycopg
from psycopg.rows import dict_row

# Eine Aufgabe, die so lange auf 'running' steht, gilt als liegengeblieben und
# wird neu vergeben. Ohne das blockiert jeder abgebrochene Bearbeiter — etwa
# ein geschlossenes Chat-Fenster — seine Aufgabe dauerhaft, und niemand merkt
# es, weil 'running' nach Arbeit aussieht.
#
# Der Wert richtet sich nach dem Takt des Bearbeiters: Cowork laeuft alle fuenf
# Minuten, also darf eine abgerissene Sitzung nicht laenger blockieren, als ein
# paar Laeufe brauchen. Zu kurz waere aber schlimmer — dann holt sich ein
# zweiter Lauf eine Aufgabe, an der noch jemand arbeitet.
STALE_RUNNING_MINUTES = 10


def add_task(
    conn: psycopg.Connection,
    *,
    source: str,
    agent_type: str,
    description: str,
    deliver_via: str | None = None,
    deliver_to: str | None = None,
    payload: dict[str, Any] | None = None,
    scheduled_for: datetime | None = None,
    konsument: str = "heim-agent",
) -> int:
    row = conn.execute(
        """
        INSERT INTO tasks (source, agent_type, description, deliver_via,
                           deliver_to, payload_json, scheduled_for, konsument)
        VALUES (%s, %s, %s, %s, %s, %s, %s, %s) RETURNING id
        """,
        (
            source,
            agent_type,
            description,
            deliver_via,
            deliver_to,
            json.dumps(payload) if payload is not None else None,
            scheduled_for,
            konsument,
        ),
    ).fetchone()
    conn.commit()
    return row[0]


def claim_task(conn: psycopg.Connection, *, min_age_minutes: int = 0) -> dict[str, Any] | None:
    """Die naechste faellige Aufgabe uebernehmen.

    min_age_minutes ist die Karenz fuer den Worker: er springt nur ein, wenn
    eine Aufgabe so lange liegengeblieben ist, dass Cowork sie offenbar nicht
    geholt hat. Ohne die Karenz wuerden beide um dieselbe Arbeit rennen — und
    der Worker kostet Geld, Cowork nicht.
    """
    with conn.cursor(row_factory=dict_row) as cur:
        row = cur.execute(
            """
            UPDATE tasks SET status = 'running', started_at = now()
            WHERE id = (
                SELECT id FROM tasks
                WHERE (
                        status = 'queued'
                        AND (scheduled_for IS NULL OR scheduled_for <= now())
                        AND coalesce(scheduled_for, created_at)
                            <= now() - make_interval(mins => %s)
                        AND konsument = 'heim-agent'
                      )
                   OR (
                        -- liegengeblieben: hat jemand geholt und nie beendet
                        status = 'running'
                        AND started_at < now() - make_interval(mins => %s)
                        AND konsument = 'heim-agent'
                      )
                ORDER BY id
                FOR UPDATE SKIP LOCKED
                LIMIT 1
            )
            RETURNING *
            """,
            (min_age_minutes, STALE_RUNNING_MINUTES),
        ).fetchone()
    conn.commit()
    return row


def complete_task(
    conn: psycopg.Connection,
    task_id: int,
    result: str,
    role_name: str | None = None,
    *,
    konsument: str = "heim-agent",
) -> bool:
    """Nur eine uebernommene Aufgabe darf abgeschlossen werden.

    Ohne die Status-Bedingung liesse sich jede Aufgabe abhaken — auch eine,
    die noch gar nicht faellig ist. Eine terminierte Wiederholung waere damit
    still verloren: als 'done' markiert, ohne je gelaufen zu sein.

    Der konsument-Filter verhindert, dass ein heim-agent-Aufrufer eine
    Sprachkurs-Aufgabe abschliessen kann (oder umgekehrt) — dieselbe Trennung
    wie bei claim_task/list_tasks, siehe CLAUDE.md.
    """
    cur = conn.execute(
        "UPDATE tasks SET status='done', result=%s, role_name=%s, finished_at=now() "
        "WHERE id=%s AND status='running' AND konsument=%s",
        (result, role_name or None, task_id, konsument),
    )
    conn.commit()
    return cur.rowcount == 1


def fail_task(
    conn: psycopg.Connection, task_id: int, error: str, *, konsument: str = "heim-agent"
) -> None:
    """konsument-gefiltert wie get_task/complete_task/cancel_task — sonst koennte
    ein heim-agent-Aufrufer eine Sprachkurs-Aufgabe als fehlgeschlagen markieren."""
    conn.execute(
        "UPDATE tasks SET status='failed', error=%s, finished_at=now() "
        "WHERE id=%s AND konsument=%s",
        (error, task_id, konsument),
    )
    conn.commit()


def list_tasks(
    conn: psycopg.Connection, status: str | None = None, limit: int = 20
) -> list[dict[str, Any]]:
    """Nur heim-agent-Aufgaben — sonst zeigt list_tasks der Recherche-Routine
    fremde (Sprachkurs-)Aufgaben an, und das verwirrt sie."""
    with conn.cursor(row_factory=dict_row) as cur:
        if status:
            rows = cur.execute(
                "SELECT * FROM tasks WHERE status=%s AND konsument = 'heim-agent' "
                "ORDER BY id DESC LIMIT %s",
                (status, limit),
            ).fetchall()
        else:
            rows = cur.execute(
                "SELECT * FROM tasks WHERE konsument = 'heim-agent' ORDER BY id DESC LIMIT %s",
                (limit,),
            ).fetchall()
    return rows


def count_tasks(conn: psycopg.Connection, status: str) -> int:
    """Dieselbe Auswahl wie list_tasks(status=...), nur gezaehlt statt
    aufgelistet — ohne LIMIT, damit der Zaehler bei mehr als 20 nicht luegt."""
    row = conn.execute(
        "SELECT count(*) FROM tasks WHERE status=%s AND konsument = 'heim-agent'",
        (status,),
    ).fetchone()
    return int(row[0])


def get_task(
    conn: psycopg.Connection, task_id: int, *, konsument: str = "heim-agent"
) -> dict[str, Any] | None:
    """konsument-gefiltert wie claim_task/list_tasks — sonst kann eine
    heim-agent-Sitzung Sprachkurs-Auswertungsinhalte lesen (oder umgekehrt)."""
    with conn.cursor(row_factory=dict_row) as cur:
        return cur.execute(
            "SELECT * FROM tasks WHERE id=%s AND konsument=%s", (task_id, konsument)
        ).fetchone()


def cancel_task(conn: psycopg.Connection, task_id: int, *, konsument: str = "heim-agent") -> bool:
    cur = conn.execute(
        "UPDATE tasks SET status='cancelled', finished_at=now() "
        "WHERE id=%s AND status='queued' AND konsument=%s",
        (task_id, konsument),
    )
    conn.commit()
    return cur.rowcount == 1
