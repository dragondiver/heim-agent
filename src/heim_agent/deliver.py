"""Zustellung fertiger Ergebnisse — die neue Hauptaufgabe des Workers.

Bearbeitet werden die Aufgaben inzwischen von Cowork über den MCP-Connector.
Was dort entsteht, liegt aber nur in der Datenbank. Dieses Modul bringt es
dorthin, wo Florian es sieht: per E-Mail oder als Rückruf über telefon-ki.

Grundsatz wie überall hier: kein Zustellversuch endet still. Was nicht
ankommt, bleibt als unzugestellt sichtbar, statt als erledigt zu gelten.
"""
import json
import logging
import os
import urllib.error
import urllib.request
from typing import Any

import psycopg
from psycopg.rows import dict_row

from heim_agent import notify

log = logging.getLogger("deliver")

# Nach so vielen vergeblichen Versuchen hört der Worker auf. Ein Telefon, das
# dreimal nicht erreichbar war, ist keine Netzstörung mehr, sondern aus — und
# ein Zusteller, der ewig weiterprobiert, füllt nur das Log.
MAX_ATTEMPTS = 3


def pending(conn: psycopg.Connection, limit: int = 20) -> list[dict[str, Any]]:
    """Fertige Aufgaben mit Zustellwunsch, die noch nicht raus sind."""
    with conn.cursor(row_factory=dict_row) as cur:
        return cur.execute(
            """
            SELECT * FROM tasks
            WHERE status = 'done'
              AND deliver_via IS NOT NULL
              AND delivered_at IS NULL
              AND delivery_attempts < %s
            ORDER BY id
            LIMIT %s
            """,
            (MAX_ATTEMPTS, limit),
        ).fetchall()


def _mark_delivered(conn: psycopg.Connection, task_id: int) -> None:
    conn.execute("UPDATE tasks SET delivered_at = now() WHERE id = %s", (task_id,))
    conn.commit()


def _count_attempt(conn: psycopg.Connection, task_id: int) -> int:
    row = conn.execute(
        "UPDATE tasks SET delivery_attempts = delivery_attempts + 1 "
        "WHERE id = %s RETURNING delivery_attempts",
        (task_id,),
    ).fetchone()
    conn.commit()
    return row[0]


def _ring(task: dict[str, Any]) -> bool:
    """Telefon klingeln lassen: telefon-ki liest das Ergebnis vor.

    Bewusst ohne zusätzliche Abhängigkeit — ein POST braucht kein httpx.
    """
    url = os.environ["CALLBACK_URL"]
    daten = json.dumps(
        {
            "task_id": task["id"],
            "agent_type": task["agent_type"],
            "description": task["description"],
            "result": task["result"],
        },
        ensure_ascii=False,
    ).encode()
    kopf = {"Content-Type": "application/json", "User-Agent": notify.USER_AGENT}
    token = os.environ.get("CALLBACK_TOKEN")
    if token:
        kopf["X-Agent-Token"] = token

    req = urllib.request.Request(url, data=daten, headers=kopf, method="POST")
    try:
        with urllib.request.urlopen(req, timeout=15) as antwort:
            return 200 <= antwort.status < 300
    except (urllib.error.URLError, OSError, ValueError) as e:
        log.warning("Rückruf für #%s fehlgeschlagen: %s", task["id"], e)
        return False


def _mail(task: dict[str, Any], hinweis: str = "") -> bool:
    kopfzeile = f"{hinweis}\n\n" if hinweis else ""
    return notify.send(
        f"Aufgabe #{task['id']} erledigt",
        f"{kopfzeile}{task['description']}\n\nErgebnis:\n{task['result']}",
    )


def deliver_one(conn: psycopg.Connection, task: dict[str, Any]) -> bool:
    """Einen Weg versuchen. Rückgabe: ist es raus?"""
    weg = task["deliver_via"]
    if weg == "callback" and not os.environ.get("CALLBACK_URL"):
        # Ein fehlendes Ziel ist kein Fehlversuch, sondern ein Dauerzustand.
        # Dreimal dagegenzulaufen verzoegert die Zustellung nur um Minuten
        # und endet ohnehin bei der Mail. Also gleich die Mail — und der
        # Hinweis darin sagt, dass es eigentlich ein Rueckruf sein sollte.
        geschafft = _mail(
            task,
            "Hinweis: Gewuenscht war ein Rueckruf aufs Telefon. "
            "CALLBACK_URL ist nicht gesetzt, deshalb kommt das Ergebnis per Mail.",
        )
    elif weg == "callback":
        geschafft = _ring(task)
    elif weg == "email":
        geschafft = _mail(task)
    else:
        # Ein unbekannter Weg darf das Ergebnis nicht verschlucken. Mail ist
        # der Weg, der immer geht.
        log.warning("Unbekannter Zustellweg '%s' bei #%s — schicke Mail", weg, task["id"])
        geschafft = _mail(task)

    if geschafft:
        _mark_delivered(conn, task["id"])
        log.info("#%s zugestellt (%s)", task["id"], weg)
        return True

    versuche = _count_attempt(conn, task["id"])
    if versuche >= MAX_ATTEMPTS and weg != "email":
        # Letzte Rettung: Wenn der Rückruf nicht klappt, ist eine Mail besser
        # als ein Ergebnis, das niemand je sieht.
        if _mail(
            task,
            f"Hinweis: Der Rueckruf aufs Telefon ist {versuche}-mal "
            "gescheitert, deshalb kommt das Ergebnis per Mail.",
        ):
            _mark_delivered(conn, task["id"])
            log.info("#%s nach %d Fehlversuchen per Mail zugestellt", task["id"], versuche)
            return True
    if versuche >= MAX_ATTEMPTS:
        log.error("#%s nach %d Versuchen nicht zustellbar", task["id"], versuche)
    return False


def deliver_pending(conn: psycopg.Connection) -> int:
    """Alles Fällige zustellen. Rückgabe: wie viele rausgegangen sind."""
    return sum(deliver_one(conn, t) for t in pending(conn))
