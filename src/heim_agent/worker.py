"""Zusteller und Notnagel.

Seit Cowork die Warteschlange abarbeitet, hat der Worker zwei Aufgaben:

1. Fertige Ergebnisse zustellen — per Mail oder als Rueckruf ueber telefon-ki.
   Das ist der Normalfall und kostet nichts.
2. Einspringen, wenn eine Aufgabe laenger als FALLBACK_AFTER_MINUTES
   liegenbleibt. Dann ist Cowork offenbar ausgefallen, und die API-Kosten
   sind der Preis dafuer, dass trotzdem etwas passiert.

Konstruktionsprinzip: Kein Fehlerpfad endet still. Jeder Fehlschlag steht in
der Datenbank UND wird benachrichtigt. Das Budget ist ein harter Deckel, kein
Richtwert.
"""

import logging
import os
import time
from collections.abc import Callable
from typing import Any

import psycopg
from dotenv import load_dotenv

from heim_agent import antwort, db, deliver, ha_sensor, notify, queue, routine
from heim_agent.processor import process_task

log = logging.getLogger("worker")

POLL_SECONDS = 60
# Cowork laeuft alle fuenf Minuten. Was nach einer halben Stunde immer noch
# wartet, hat dort niemand angefasst — erst dann lohnt der teure Weg.
FALLBACK_AFTER_MINUTES = 30
# Returns whether the message actually went out (see notify.send).
Notifier = Callable[[str, str], bool]

# (month, budget) pairs whose "budget reached" mail went out. In memory only:
# after a restart it may be sent once more.
_BUDGET_REPORTED: set[tuple[str, float]] = set()


class LazyClient:
    """Baut den Anthropic-Client erst beim ersten echten Zugriff.

    Im Normalbetrieb stellt der Worker nur zu und ruft nie ein Modell auf.
    Ihn trotzdem beim Start zu bauen hiess: ein API-Schluessel muss da sein
    fuer etwas, das vielleicht nie passiert — und im Log stand Haiku, als
    waere es der Bearbeiter. Ist es nicht, das ist Cowork.
    """

    def __init__(self) -> None:
        self._client: Any = None

    def __getattr__(self, name: str) -> Any:
        if self._client is None:
            import anthropic  # erst hier, damit der Start ihn nicht braucht

            log.info("Baue Anthropic-Client — der Notnagel wird gebraucht")
            self._client = anthropic.Anthropic()
        return getattr(self._client, name)


def _month_spend(conn: psycopg.Connection) -> float:
    row = conn.execute(
        "SELECT usd FROM monthly_spend WHERE month = to_char(now(), 'YYYY-MM')"
    ).fetchone()
    return float(row[0]) if row else 0.0


def _current_month(conn: psycopg.Connection) -> str:
    """The month monthly_spend is keyed by, as the database sees it."""
    return conn.execute("SELECT to_char(now(), 'YYYY-MM')").fetchone()[0]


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


def melde_queue(conn: psycopg.Connection) -> None:
    """Report the number of waiting tasks to Home Assistant (#58).

    "Waiting" means status 'queued' for the consumer heim-agent, including
    scheduled tasks that are not due yet. Running tasks do not count, someone
    is working on them.
    """
    ha_sensor.melde_queue(queue.count_tasks(conn, status="queued"))


def run_once(
    conn: psycopg.Connection,
    client: Any,
    *,
    model: str,
    budget_usd: float,
    notify: Notifier,
) -> bool:
    """Eine liegengebliebene Aufgabe selbst verarbeiten — der Notnagel.

    Rueckgabe False heisst: nichts getan (nichts liegengeblieben oder Budget
    erschoepft).
    """
    # Before the budget check: this calls no model, and past the budget
    # claim_task, which also does it, is never reached.
    queue.fail_exhausted_tasks(conn)

    if _month_spend(conn) >= budget_usd:
        # Only speak up if there is a task the worker would take over right
        # now, and only once per month and budget: it runs every minute.
        key = (_current_month(conn), budget_usd)
        if key not in _BUDGET_REPORTED and queue.has_claimable_task(
            conn, min_age_minutes=FALLBACK_AFTER_MINUTES
        ):
            if notify(
                "Budget erreicht — Worker pausiert",
                f"Das Monatsbudget von {budget_usd:.2f} $ ist aufgebraucht.\n"
                "Aufgaben bleiben in der Queue liegen, bis "
                "WORKER_MONTHLY_BUDGET_USD erhoeht wird oder der Monat wechselt.",
            ):
                _BUDGET_REPORTED.add(key)
        return False

    task = queue.claim_task(conn, min_age_minutes=FALLBACK_AFTER_MINUTES)
    if task is None:
        return False

    log.warning(
        "Springe ein: #%s lag laenger als %d Minuten — %s",
        task["id"],
        FALLBACK_AFTER_MINUTES,
        task["description"][:80],
    )
    notify(
        f"Cowork hat Aufgabe #{task['id']} liegen lassen",
        f"{task['description']}\n\n"
        f"Nach {FALLBACK_AFTER_MINUTES} Minuten unbearbeitet — der Worker "
        "erledigt sie jetzt ueber die API. Pruefen, ob der geplante "
        "Cowork-Lauf noch laeuft.",
    )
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

    if not task.get("deliver_via"):
        # Mit Zustellwunsch uebernimmt deliver.py den Versand. Ohne einen
        # solchen Wunsch laege das Ergebnis nur in der Datenbank — und
        # gelesen wird die gerade nicht, sonst waere Cowork drangewesen.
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
    model = os.environ.get("WORKER_MODEL", "claude-haiku-5-5")
    budget = float(os.environ.get("WORKER_MONTHLY_BUDGET_USD", "9.0"))
    url = os.environ["TASKS_DATABASE_URL"]
    client = LazyClient()
    log.info(
        "Worker startet: zustellen alle %ds. Bearbeitet wird in Cowork — "
        "einspringen nur, wenn etwas laenger als %d min liegt (dann %s, Budget %.2f$)",
        POLL_SECONDS,
        FALLBACK_AFTER_MINUTES,
        model,
        budget,
    )
    # Einmal beim Start, nicht bei jedem Durchlauf: ohne Routine laeuft der
    # Aufbau wie frueher weiter, nur eben auf einen Zeitplan in Cowork
    # angewiesen. Das soll man sehen, ohne danach suchen zu muessen.
    aktive_profile = [p for p in routine.PROFILE if routine.konfiguriert(p)]
    if aktive_profile:
        log.info(
            "Routine-Ausloesung aktiv fuer: %s — hoechstens ein Schuss je "
            "Aufgabe alle %d min, danach %d Anlaeufe",
            ", ".join(p.name for p in aktive_profile),
            routine.SPERRE_MINUTEN,
            routine.MAX_SCHUESSE,
        )
    else:
        log.warning(
            "Keine Routine konfiguriert (CLAUDE_ROUTINE_FIRE_URL / "
            "CLAUDE_ROUTINE_API_KEY, CLAUDE_SPRACHKURS_FIRE_URL / "
            "CLAUDE_SPRACHKURS_API_KEY) — Cowork muss selbst nachschauen"
        )
    if antwort.konfiguriert():
        log.info("Mail-Antworten werden abgeholt (Token %d Tage gueltig)", antwort.TOKEN_TAGE)
    else:
        log.info("Kein Postfach konfiguriert — auf Ergebnis-Mails kann nicht geantwortet werden")
    if ha_sensor.konfiguriert():
        log.info(
            "Queue-Laenge geht nach jedem Durchlauf als %s an Home Assistant", ha_sensor.ENTITY
        )
    else:
        log.info("HA_URL/HA_TOKEN fehlen — Queue-Laenge wird nicht an Home Assistant gemeldet")

    while True:
        try:
            with db.connect(url, connect_timeout=10) as conn:
                _heartbeat(conn)
                # Zuerst zustellen — das ist der Normalfall und kostet nichts.
                raus = deliver.deliver_pending(conn)
                if raus:
                    log.info("%d Ergebnis(se) zugestellt", raus)
                # Dann Antworten aus dem Postfach holen — vor dem
                # Ausloesen, damit eine Folgeaufgabe im selben Durchlauf
                # noch die Routine anstoesst statt eine Minute zu warten.
                nach = antwort.hole_antworten(conn)
                if nach:
                    log.info("%d Folgeaufgabe(n) aus Mail-Antworten", nach)
                # Dann Cowork holen, falls Arbeit da ist. Das ist der Weg,
                # auf dem Aufgaben normalerweise bearbeitet werden — je
                # konfiguriertem Profil ein eigener Schuss.
                for profil in routine.PROFILE:
                    routine.maybe_fire(conn, profil)
                # Und erst zuletzt einspringen, falls etwas liegengeblieben
                # ist — der teure Weg kommt nach allen guenstigen.
                while run_once(conn, client, model=model, budget_usd=budget, notify=notify.send):
                    _heartbeat(conn)
                # Zum Schluss den Stand nach Home Assistant — nach der Arbeit,
                # damit die Kachel zeigt, was wirklich noch liegt.
                melde_queue(conn)
        except psycopg.Error as e:
            # Kein Alarm: Die Datenbank ist gleich wieder da, und der
            # Watchdog schlaegt an, wenn der Heartbeat wirklich ausbleibt.
            log.error("Datenbank nicht erreichbar: %s", e)
        time.sleep(POLL_SECONDS)


if __name__ == "__main__":
    main()
