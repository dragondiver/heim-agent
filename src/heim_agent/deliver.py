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
from datetime import UTC, datetime, timedelta
from typing import Any

import psycopg
from psycopg.rows import dict_row

from heim_agent import antwort, mailformat, notify

log = logging.getLogger("deliver")

# Nach so vielen vergeblichen Versuchen hört der Worker auf. Ein Zusteller,
# der ewig weiterprobiert, füllt nur das Log.
MAX_ATTEMPTS = 3

# Ein Rückruf bekommt Abstand zwischen den Versuchen, und zwar aus einem
# Grund: "besetzt" heißt hier, dass Florian gerade telefoniert. Das dauert
# Minuten, nicht Sekunden. Drei Versuche über rund sieben Minuten reichen
# (Festlegung 13.09.2026, #42) — danach kommt das Ergebnis per Mail. Früher
# waren es fünf über eine Viertelstunde; das klingelte öfter, als es nützte.
CALLBACK_ATTEMPTS = 3

# Ab so vielen Zeichen ist ein Ergebnis fuers Vorlesen zu lang: Elektra fragt
# dann "ganz oder kurz", und der volle Text geht zusaetzlich per Mail
# (Florian, 13.09.2026: 3700 Zeichen am Stueck waren zu viel). Gleicher Wert
# wie LANG_ZEICHEN in rundfunk.
LANG_ZEICHEN = 600
# Betreff einer per_mail_schicken-Mail, wie MAIL_BETREFF_MAX in ki-telefon.
MAIL_BETREFF_MAX = 200
CALLBACK_WAIT_MINUTES = [0, 2, 5]


def _grenze(weg: str) -> int:
    return CALLBACK_ATTEMPTS if weg == "callback" else MAX_ATTEMPTS


def _faellig(task: dict[str, Any], jetzt: datetime) -> bool:
    """Ist dieser Zustellversuch jetzt dran?

    Die Wartezeit steht in Python statt in SQL, weil sie vom Kanal und von
    der Anzahl bisheriger Versuche abhängt — als CASE-Ausdruck wäre das
    dreimal so lang und halb so lesbar.
    """
    versuche = task["delivery_attempts"]
    if versuche >= _grenze(task["deliver_via"]):
        return False
    if versuche == 0 or task["last_attempt_at"] is None:
        return True
    if task["deliver_via"] != "callback":
        return True
    warte = CALLBACK_WAIT_MINUTES[min(versuche, len(CALLBACK_WAIT_MINUTES) - 1)]
    return task["last_attempt_at"] <= jetzt - timedelta(minutes=warte)


def pending(conn: psycopg.Connection, limit: int = 20) -> list[dict[str, Any]]:
    """Fertige Aufgaben mit Zustellwunsch, die jetzt an der Reihe sind."""
    with conn.cursor(row_factory=dict_row) as cur:
        rows = cur.execute(
            """
            SELECT * FROM tasks
            WHERE status = 'done'
              AND deliver_via IS NOT NULL
              AND delivered_at IS NULL
              AND delivery_attempts < %s
            ORDER BY id
            LIMIT %s
            """,
            (max(MAX_ATTEMPTS, CALLBACK_ATTEMPTS), limit),
        ).fetchall()
    jetzt = datetime.now(UTC)
    return [r for r in rows if _faellig(r, jetzt)]


def _mark_delivered(conn: psycopg.Connection, task_id: int) -> None:
    conn.execute("UPDATE tasks SET delivered_at = now() WHERE id = %s", (task_id,))
    conn.commit()


def _count_attempt(conn: psycopg.Connection, task_id: int) -> int:
    row = conn.execute(
        "UPDATE tasks SET delivery_attempts = delivery_attempts + 1, "
        "last_attempt_at = now() WHERE id = %s RETURNING delivery_attempts",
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
            # Stimmen lesen keine Auszeichnung: ohne das hiesse es "Raute Raute".
            "result": mailformat.klartext(task["result"] or ""),
            # Wer vorliest. Leer heisst: die neutrale KI-Stimme.
            "role_name": task["role_name"] or "",
        },
        ensure_ascii=False,
    ).encode()
    kopf = {"Content-Type": "application/json", "User-Agent": notify.USER_AGENT}
    token = os.environ.get("CALLBACK_TOKEN")
    if token:
        kopf["X-Agent-Token"] = token
    else:
        # Grundsatz oben: nichts endet still — auch nicht ein unauthentifizierter
        # Versand, weil CALLBACK_TOKEN vergessen wurde.
        log.warning("CALLBACK_TOKEN ist nicht gesetzt — Rückruf-POST geht ohne X-Agent-Token raus")

    req = urllib.request.Request(url, data=daten, headers=kopf, method="POST")
    try:
        with urllib.request.urlopen(req, timeout=15) as antwort:
            return 200 <= antwort.status < 300
    except (urllib.error.URLError, OSError, ValueError) as e:
        log.warning("Rückruf für #%s fehlgeschlagen: %s", task["id"], e)
        return False


def _kuvert(task: dict[str, Any]) -> bool:
    """Elektra (rundfunk, das Sprachgeraet im Wohnzimmer): die Bridge nimmt
    das Ergebnis an, zeigt ein Kuvert auf dem Display, ein Tipp liest vor.
    Angenommen (2xx) heisst zugestellt — anders als beim Telefon klingelt
    hier nichts ins Leere (13.09.2026, rundfunk#9)."""
    url = os.environ["ELEKTRA_URL"]
    daten = json.dumps(
        {
            "task_id": task["id"],
            "agent_type": task["agent_type"],
            "description": task["description"],
            "result": mailformat.klartext(task["result"] or ""),
            "role_name": task["role_name"] or "",
            "art": "rueckruf",
        },
        ensure_ascii=False,
    ).encode()
    kopf = {"Content-Type": "application/json", "User-Agent": notify.USER_AGENT}
    token = os.environ.get("ELEKTRA_TOKEN")
    if token:
        kopf["X-Agent-Token"] = token
    else:
        log.warning("ELEKTRA_TOKEN ist nicht gesetzt — Kuvert-POST geht ohne X-Agent-Token raus")
    req = urllib.request.Request(url, data=daten, headers=kopf, method="POST")
    try:
        with urllib.request.urlopen(req, timeout=15) as antwort:
            return 200 <= antwort.status < 300
    except (urllib.error.URLError, OSError, ValueError) as e:
        log.warning("Kuvert an Elektra für #%s fehlgeschlagen: %s", task["id"], e)
        return False


def _mail(conn: psycopg.Connection, task: dict[str, Any], hinweis: str = "") -> bool:
    """Die Ergebnis-Mail — mit Token im Betreff, damit man antworten kann.

    Der Token steht nur hier drin und nirgends sonst. Wer auf diese Mail
    antwortet, loest eine Folgeaufgabe zur selben Sache aus; wer sie nie
    bekommen hat, kann es nicht.
    """
    ziel = task["deliver_to"] or ""
    if "@" in ziel and not notify.ziel_erlaubt(ziel):
        # Alte Zeile oder ein anderer Schreiber (ki-telefon schreibt direkt in
        # die Tabelle): Die fremde Adresse kommt nie bis Resend. Das Ergebnis
        # geht an die Standardadresse, der Hinweis sagt warum.
        log.warning(
            "#%s: Empfaenger (Domain %s) nicht erlaubt — Mail geht an NOTIFY_EMAIL",
            task["id"],
            ziel.rpartition("@")[2].strip() or "?",
        )
        hinweis = (
            "Hinweis: Gewuenscht war ein anderer Empfaenger. Er steht nicht in "
            "NOTIFY_ERLAUBTE_ADRESSEN, deshalb kommt das Ergebnis an die Standardadresse."
            + (f"\n\n{hinweis}" if hinweis else "")
        )
        ziel = ""
    kopfzeile = f"{hinweis}\n\n" if hinweis else ""
    ruecklauf = os.environ.get("NOTIFY_REPLY_TO") or os.environ.get("IMAP_USER", "")
    hinweis_antwort = (
        "\n\nDu kannst auf diese Mail antworten — daraus wird eine Folgeaufgabe zur selben Sache."
        if ruecklauf
        else ""
    )

    # R-F5: Karins Ergebnis ist Camilles Brief, kein Report. Formatierung
    # nach agent_type ist hier legitim — deliver.py bleibt trotzdem
    # ungefiltert und zustaendig fuer alle Konsumenten (Spec §13); nur das
    # Aussehen der Mail unterscheidet sich, nicht wer sie bekommt.
    #
    # Seit #52 wird Karins Antwort auf Camilles Brief zur Folgeaufgabe fuer
    # den sprachkurs-Worker (antwort.py). Dafuer muss die Marke in den
    # Betreff, sonst kann antwort.py die Antwort keiner Aufgabe zuordnen
    # (§4.9 galt bis dahin: Reply-Flow fuer Karin geschlossen). Der Rest
    # bleibt blank: kein Antwort-Hinweis im Text, kein "[Heim-Agent] "-Praefix.
    #
    # Mail aus ki-telefon `per_mail_schicken` (#74): eine Zusammenfassung aus dem
    # Telefonat. Betreff des Modells, nur Kopfzeile und Text, kein Antwort-Hinweis
    # und kein "[Heim-Agent] "-Praefix. Die Marke haengt HINTEN am Betreff, damit
    # eine Antwort darauf zur Folgeaufgabe wird (antwort.py), gesichert durch den
    # Token wie bei Ergebnis-Mails. Der Modellbetreff wird so gekuerzt, dass der
    # ganze Betreff samt Marke hoechstens MAIL_BETREFF_MAX Zeichen hat; die Marke
    # wird nie abgeschnitten.
    if (task.get("payload_json") or {}).get("quelle") == "per_mail_schicken":
        token = antwort.token_erzeugen(conn, task["id"])
        marke = f"[#{task['id']}-{token}]"
        modell = " ".join((task["description"] or "").split())
        modell = modell[: MAIL_BETREFF_MAX - len(marke) - 1].rstrip()
        betreff = f"{modell} {marke}" if modell else marke
        text = f"{kopfzeile}{task['result']}"
        praefix = False
        auszeichnung = text
    elif task["agent_type"] == "sprachkurs_auswertung":
        token = antwort.token_erzeugen(conn, task["id"])
        betreff = f"Französisch mit Camille [#{task['id']}-{token}]"
        text = f"{kopfzeile}{task['result']}"
        praefix = False
        auszeichnung = text
    else:
        token = antwort.token_erzeugen(conn, task["id"])
        betreff = f"Aufgabe erledigt [#{task['id']}-{token}]"
        text = f"{kopfzeile}{task['description']}\n\nErgebnis:\n{task['result']}{hinweis_antwort}"
        praefix = True
        # Fuer den HTML-Teil: Auftrag abgesetzt, Ergebnis als eigener
        # Abschnitt. Der Text-Teil bleibt wie gehabt.
        auszeichnung = (
            f"{kopfzeile}**Auftrag:** {task['description']}\n\n---\n\n"
            f"{task['result']}"
            + (f"\n\n---\n\n*{hinweis_antwort.strip()}*" if hinweis_antwort else "")
        )

    return notify.send(
        betreff,
        text,
        an=ziel,
        antwort_an=ruecklauf,
        praefix=praefix,
        html=mailformat.html(auszeichnung),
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
            conn,
            task,
            "Hinweis: Gewuenscht war ein Rueckruf aufs Telefon. "
            "CALLBACK_URL ist nicht gesetzt, deshalb kommt das Ergebnis per Mail.",
        )
    elif weg == "callback":
        if _ring(task):
            # 202 heisst: das Telefon klingelt — NICHT, dass jemand das
            # Ergebnis gehoert hat. Am 14.08. hob jemand ab, die Figur
            # fragte "Hast du 'nen Moment?", und danach kam 57 Sekunden
            # nichts. Der Zusteller hakte trotzdem ab; damit gab es keinen
            # zweiten Versuch und keinen Rueckfall auf Mail, und 2435
            # Zeichen Recherche waren unerreichbar.
            # telefon-ki setzt delivered_at selbst, sobald wirklich
            # vorgelesen wurde — nur dort ist das ueberhaupt sichtbar.
            versuche = _count_attempt(conn, task["id"])
            if versuche >= _grenze(weg):
                # Dreimal geklingelt, nie vorgelesen. Der Weg ueber das
                # Telefon fuehrt offenbar nicht zum Ziel — dann lieber eine
                # Mail als ein Ergebnis, das niemand je sieht.
                if _mail(
                    conn,
                    task,
                    f"Hinweis: Das Telefon wurde {versuche}-mal "
                    "angerufen, das Ergebnis aber nie vorgelesen. "
                    "Deshalb kommt es per Mail.",
                ):
                    _mark_delivered(conn, task["id"])
                    log.info(
                        "#%s nach %d stummen Rueckrufen per Mail zugestellt", task["id"], versuche
                    )
                    return True
                return False
            log.info(
                "#%s: Telefon klingelt (Versuch %d) — zugestellt gilt es "
                "erst, wenn telefon-ki das Vorlesen meldet",
                task["id"],
                versuche,
            )
            return False
        geschafft = False
    elif weg == "elektra" and not os.environ.get("ELEKTRA_URL"):
        geschafft = _mail(
            conn,
            task,
            "Hinweis: Gewuenscht war die Zustellung an Elektra. "
            "ELEKTRA_URL ist nicht gesetzt, deshalb kommt das Ergebnis per Mail.",
        )
    elif weg == "elektra":
        geschafft = _kuvert(task)
        if geschafft and len(task["result"] or "") >= LANG_ZEICHEN:
            # Zu lang zum Vorlesen: der volle Text kommt per Mail hinterher.
            # Scheitert die Mail, bleibt das Kuvert trotzdem zugestellt.
            if _mail(
                conn,
                task,
                "Hinweis: Das Ergebnis ist zu lang zum Vorlesen; Elektra fasst zusammen. "
                "Hier der vollstaendige Text.",
            ):
                log.info("#%s: langes Ergebnis zusaetzlich per Mail", task["id"])
    elif weg == "email":
        geschafft = _mail(conn, task)
    else:
        # Ein unbekannter Weg darf das Ergebnis nicht verschlucken. Mail ist
        # der Weg, der immer geht.
        log.warning("Unbekannter Zustellweg '%s' bei #%s — schicke Mail", weg, task["id"])
        geschafft = _mail(conn, task)

    if geschafft:
        _mark_delivered(conn, task["id"])
        log.info("#%s zugestellt (%s)", task["id"], weg)
        return True

    versuche = _count_attempt(conn, task["id"])
    if versuche >= _grenze(weg) and weg != "email":
        # Letzte Rettung: Wenn der Rückruf nicht klappt, ist eine Mail besser
        # als ein Ergebnis, das niemand je sieht.
        ziel = "Elektra" if weg == "elektra" else "das Telefon"
        if _mail(
            conn,
            task,
            f"Hinweis: Die Zustellung an {ziel} ist {versuche}-mal "
            "gescheitert, deshalb kommt das Ergebnis per Mail.",
        ):
            _mark_delivered(conn, task["id"])
            log.info("#%s nach %d Fehlversuchen per Mail zugestellt", task["id"], versuche)
            return True
    if versuche >= _grenze(weg):
        log.error("#%s nach %d Versuchen nicht zustellbar", task["id"], versuche)
    return False


def deliver_pending(conn: psycopg.Connection) -> int:
    """Alles Fällige zustellen. Rückgabe: wie viele rausgegangen sind."""
    return sum(deliver_one(conn, t) for t in pending(conn))
