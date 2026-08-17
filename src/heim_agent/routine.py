"""Die Warteschlange ruft Claude — statt dass Claude alle fünf Minuten fragt.

Bisher war der Taktgeber ein Zeitplan in Cowork: 288 Läufe am Tag, fast alle
ohne Arbeit. Eine Claude-Routine hat eine eigene Fire-URL, und damit dreht
sich die Richtung um — der Worker sagt Bescheid, wenn etwas zu tun ist.

Zwei Eigenschaften sind wichtiger als sie aussehen:

Die Sperre hängt an der Aufgabe, nicht am Worker. Eine globale Bremse
("höchstens alle zehn Minuten") würde eine Aufgabe, die um 10:01 eintrifft,
bis 10:10 warten lassen, nur weil um 10:00 etwas anderes lief. Verhindert
werden soll aber nur, dass *dieselbe* Aufgabe im Minutentakt Sitzungen
erzeugt.

Und: Ein Fehlschlag muss laut sein. Wenn das Feuern scheitert, bleibt nichts
liegen — nach 30 Minuten springt der Worker selbst ein und erledigt die
Aufgabe über die API, gegen das Budget. Der Aufbau läuft also weiter,
liefert schlechtere Antworten und kostet Geld. Ein stiller Fehler, der
Rechnungen erzeugt, ist schlimmer als ein lauter, der es nicht tut.
"""
import json
import logging
import os
import urllib.error
import urllib.request
from dataclasses import dataclass
from typing import Any

import psycopg
from psycopg.rows import dict_row

from heim_agent import notify

log = logging.getLogger("routine")


@dataclass(frozen=True)
class RoutineProfil:
    """Eine Routine ist Fire-URL + Token + Konsument — je Profil eigene."""

    name: str          # fuer Logzeilen und FEHLER_MARKE-Suffix
    url_env: str
    key_env: str
    konsument: str


RECHERCHE = RoutineProfil("recherche", "CLAUDE_ROUTINE_FIRE_URL",
                          "CLAUDE_ROUTINE_API_KEY", "heim-agent")
SPRACHKURS = RoutineProfil("sprachkurs", "CLAUDE_SPRACHKURS_FIRE_URL",
                           "CLAUDE_SPRACHKURS_API_KEY", "sprachkurs")
PROFILE = (RECHERCHE, SPRACHKURS)

# Die Schnittstelle ist ausdruecklich experimentell und kann sich aendern.
# Tragfaehig ist sie nur, weil der Notnagel im Worker jeden Ausfall abfaengt.
BETA = "experimental-cc-routine-2026-04-01"
VERSION = "2023-06-01"

# So lange gilt ein Schuss fuer eine Aufgabe als frisch.
SPERRE_MINUTEN = 10

# Nach so vielen Anlaeufen ist klar, dass eine weitere Sitzung nichts aendert.
# Deckt sich mit dem 30-Minuten-Fenster des Notnagels: wenn der einspringt,
# hat die Routine ihre drei Chancen gehabt.
MAX_SCHUESSE = 3

# Ein abgelaufener Token wuerde sonst im Minutentakt Mails erzeugen.
# Je Profil eine eigene Marke — sonst wuerde die Fehlerstille der einen
# Routine die Alarme der anderen mit verschlucken.
FEHLER_MARKE = "routine_fire_error"
FEHLER_STILLE_MINUTEN = 60


def konfiguriert(profil: RoutineProfil) -> bool:
    return bool(os.environ.get(profil.url_env) and os.environ.get(profil.key_env))


def kandidaten(
    conn: psycopg.Connection, konsument: str = "heim-agent"
) -> list[dict[str, Any]]:
    """Faellige Aufgaben, fuer die gerade kein Schuss unterwegs ist.

    Aufgaben in Bearbeitung stehen auf 'running' und fallen damit von selbst
    heraus — eine zusaetzliche Pruefung darauf braucht es nicht.

    konsument filtert positiv auf den Bearbeiter — die Vorgabe 'heim-agent'
    haelt bestehende Aufrufer unveraendert; kuenftige Konsumenten (etwa der
    Sprachkurs) uebergeben ihren eigenen Wert.
    """
    with conn.cursor(row_factory=dict_row) as cur:
        return cur.execute(
            """
            SELECT id, description FROM tasks
            WHERE (
                    (
                      status = 'queued'
                      AND (scheduled_for IS NULL OR scheduled_for <= now())
                      AND (routine_fired_at IS NULL
                           OR routine_fired_at < now() - make_interval(mins => %s))
                    )
                 OR (
                      -- geclaimt, aber abgestuerzt: eine Sitzung, die 'running'
                      -- gesetzt und dann nie beendet hat, waere sonst unsichtbar
                      -- fuer die Routine — kein Notnagel fuer den Sprachkurs wie
                      -- im Worker (der laeuft nur fuer konsument='heim-agent').
                      -- Auch ein haengengebliebener Auftrag wird im Sperr-Takt
                      -- beschossen, nicht im Poll-Takt — sonst verbrennt er
                      -- seine drei Schuesse in Minuten, lange bevor die erste
                      -- Routine-Sitzung ihn ueberhaupt reklamieren konnte.
                      status = 'running'
                      AND started_at < now() - make_interval(mins => %s)
                      AND (routine_fired_at IS NULL
                           OR routine_fired_at < now() - make_interval(mins => %s))
                    )
                  )
              AND routine_fires < %s
              AND konsument = %s
            ORDER BY id
            """,
            (SPERRE_MINUTEN, SPERRE_MINUTEN, SPERRE_MINUTEN, MAX_SCHUESSE, konsument),
        ).fetchall()


def markieren(conn: psycopg.Connection, ids: list[int]) -> None:
    conn.execute(
        "UPDATE tasks SET routine_fired_at = now(), routine_fires = routine_fires + 1 "
        "WHERE id = ANY(%s)",
        (ids,),
    )
    conn.commit()


def fire(profil: RoutineProfil) -> str | None:
    """Die Routine ausloesen. Rueckgabe: die Session-URL, sonst None.

    Nie werfen — ein gescheiterter Schuss darf den Worker nicht anhalten,
    er hat noch zuzustellen.
    """
    url = os.environ[profil.url_env]
    req = urllib.request.Request(
        url,
        data=b"{}",
        headers={
            "Authorization": f"Bearer {os.environ[profil.key_env]}",
            "anthropic-version": VERSION,
            "anthropic-beta": BETA,
            "Content-Type": "application/json",
            "User-Agent": notify.USER_AGENT,
        },
        method="POST",
    )
    try:
        with urllib.request.urlopen(req, timeout=20) as antwort:
            if not 200 <= antwort.status < 300:
                log.error("Routine antwortete %s", antwort.status)
                return None
            daten = json.loads(antwort.read() or b"{}")
            return daten.get("claude_code_session_url", "")
    except urllib.error.HTTPError as e:
        # Der Fehlertext sagt, was los ist — abgelaufener Token, geloeschte
        # Routine, geaenderte Beta-Kennung. Ohne ihn sucht man blind.
        log.error("Routine abgelehnt (%s): %s", e.code,
                  e.read()[:200].decode("utf-8", "replace"))
        return None
    except (urllib.error.URLError, OSError, ValueError) as e:
        log.error("Routine nicht erreichbar: %s", e)
        return None


def _fehler_melden(
    conn: psycopg.Connection, profil: RoutineProfil, notifier, anzahl: int
) -> None:
    """Hoechstens eine Mail pro Stunde — sonst wird aus einem abgelaufenen
    Token ein volles Postfach, und die eine wichtige Mail geht darin unter.
    """
    marke = f"{FEHLER_MARKE}_{profil.name}"
    row = conn.execute(
        "SELECT extract(epoch FROM now() - seen_at) FROM heartbeat WHERE name = %s",
        (marke,),
    ).fetchone()
    if row is not None and row[0] < FEHLER_STILLE_MINUTEN * 60:
        return
    conn.execute(
        "INSERT INTO heartbeat (name, seen_at) VALUES (%s, now()) "
        "ON CONFLICT (name) DO UPDATE SET seen_at = now()",
        (marke,),
    )
    conn.commit()
    notifier(
        "Routine laesst sich nicht ausloesen",
        f"{anzahl} Aufgabe(n) warten, aber der Schuss auf die Cowork-Routine "
        f"'{profil.name}' schlaegt fehl.\n\n"
        f"Haeufigste Ursache: der OAuth-Token in {profil.key_env} ist "
        "abgelaufen.\n\n"
        "Achtung: Es bleibt nichts liegen — nach 30 Minuten erledigt der "
        "Worker die Aufgaben selbst ueber die API. Das kostet Geld und "
        "liefert schwaechere Antworten.\n\n"
        "Pruefen: journalctl -u heim-worker -n 50",
    )


def maybe_fire(
    conn: psycopg.Connection, profil: RoutineProfil, notifier=None
) -> str | None:
    """Feuern, falls Arbeit da ist. Rueckgabe: die Session-URL, sonst None."""
    if not konfiguriert(profil):
        return None
    offen = kandidaten(conn, konsument=profil.konsument)
    if not offen:
        return None

    session = fire(profil)
    if session is None:
        _fehler_melden(conn, profil, notifier or notify.send, len(offen))
        return None

    # Erst nach dem Erfolg markieren: ein Fehlschlag darf die Aufgaben nicht
    # zehn Minuten sperren, ohne dass je eine Sitzung lief.
    markieren(conn, [t["id"] for t in offen])
    log.info("Routine '%s' ausgeloest fuer %d Aufgabe(n): %s",
              profil.name, len(offen), session or "—")
    return session
