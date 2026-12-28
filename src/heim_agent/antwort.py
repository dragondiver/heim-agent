"""Auf eine Ergebnis-Mail antworten und damit weiterarbeiten.

Cowork schreibt regelmäßig zurück, dass etwas fehlt — "der Abfahrtsort
fehlt", "Berlin und England passen nicht zusammen". Die natürliche Reaktion
darauf ist, auf Antworten zu drücken. Dieses Modul macht daraus eine
Folgeaufgabe zur selben Sache.

Der Aufbau ist von einer Sorge geformt: Ein Postfach ist öffentlich
erreichbar, und ein Filter, der eingehende Mail inhaltlich bewertet ("ist
das eine Aufgabe?"), wäre die schlechteste denkbare Stelle — dort läse ein
Sprachmodell fremden Text und leitete Handlungen daraus ab. Deshalb wird
nichts bewertet. Es gibt einen Token, und der stand nur in einer Mail, die
wir selbst verschickt haben.

Die Reihenfolge IST die Sicherheit: Betreff prüfen, Token nachschlagen, und
erst danach den Text holen. Eine fremde Mail wird nie gelesen, nicht
markiert, nicht verschoben — sie kostet uns einen Zeichenkettenvergleich.
"""

import email
import email.header
import email.message
import html
import imaplib
import logging
import os
import re
import secrets
import sys
import traceback
from datetime import UTC, datetime, timedelta
from typing import Any

import psycopg
from psycopg.rows import dict_row

from heim_agent import notify, queue

log = logging.getLogger("antwort")

# Nur ASCII: ein Trennzeichen wie '·' ueberlebt die Umkodierung mancher
# Mailprogramme nicht zuverlaessig, und der Token waere dann unlesbar.
MARKE = re.compile(r"\[#(\d+)-([A-Za-z0-9_-]{8,})\]")

TOKEN_TAGE = 14
SUCHTAGE = 14
MAX_TEXT = 2000
# Das Ergebnis der Vorgaengeraufgabe, das die Folgeaufgabe im Payload mitbekommt.
MAX_ERGEBNIS = 6000

# Zeilen, ab denen das Zitat der urspruenglichen Mail beginnt. Ohne diesen
# Schnitt landet das alte Ergebnis in der neuen Aufgabe.
ZITAT = re.compile(
    r"^\s*(>"
    r"|-{2,}\s*Urspr(ü|ue)ngliche Nachricht"
    r"|-{2,}\s*Original Message)",
    re.IGNORECASE,
)

# "Am … schrieb" und "On … wrote" stehen auch in normalen Saetzen. Ein
# Zitatkopf ist es erst, wenn Datum oder Uhrzeit direkt folgen (davor hoechstens
# der Wochentag, so schreiben es die Mailprogramme) und ein Beleg da ist:
# Doppelpunkt am Ende oder danach eine Zeile mit ">".
_WOCHENTAG = (
    r"(?:Montag|Dienstag|Mittwoch|Donnerstag|Freitag|Samstag|Sonnabend|Sonntag"
    r"|Monday|Tuesday|Wednesday|Thursday|Friday|Saturday|Sunday"
    r"|Mon|Tue|Wed|Thu|Fri|Sat|Sun|Mo|Di|Mi|Do|Fr|Sa|So)\b\.?,?\s+"
)
_MONAT = r"(?:Jan|Jän|Feb|Mär|Mar|Apr|Mai|May|Jun|Jul|Aug|Sep|Okt|Oct|Nov|Dez|Dec)[a-zä]*\.?"
ZITATKOPF_ANFANG = re.compile(
    rf"^\s*(?:Am|On)\s+(?:{_WOCHENTAG})?"
    r"(?:\d{4}|\d{1,2}[./]\d{1,2}[./]|\d{1,2}:\d{2}"
    rf"|\d{{1,2}}\.?\s+{_MONAT}|{_MONAT}\s+\d{{1,2}})",
    re.IGNORECASE,
)
ZITATKOPF_VERB = re.compile(r"\b(schrieb|wrote)\b", re.IGNORECASE)
# Yahoo und web.de: "hat X <a@b> Folgendes geschrieben:". Gilt nur mit Adresse,
# sonst ginge "Am 3.8. hatte ich Folgendes geschrieben:" verloren.
ZITATKOPF_FOLGENDES = re.compile(r"\bFolgendes\s+geschrieben\b", re.IGNORECASE)
# Umbrochen wird ein Kopf wegen "Name <adresse>". Ohne das sind mehrere Zeilen
# eigener Text.
ZITATKOPF_ADRESSE = re.compile(r"<\s*[^<>\s]*@")
# So viele Zeilen darf ein umbrochener Zitatkopf haben.
ZITATKOPF_ZEILEN = 3

# "Von:"/"From:" allein ist kein Zitatkopf: "Von: Stuttgart Hbf / Nach: Berlin"
# steht auch in einer echten Antwort. Ein Zitatkopf hat in den naechsten
# Zeilen "Gesendet:"/"Sent:" oder "Betreff:"/"Subject:". "Datum:", "Date:",
# "An:" und "To:" reichen nicht, die kommen auch in normalem Inhalt vor.
KOPF_ANFANG = re.compile(r"^\s*(Von|From):\s", re.IGNORECASE)
KOPF_BEWEIS = re.compile(r"^\s*(Gesendet|Sent|Betreff|Subject):", re.IGNORECASE)
KOPF_REICHWEITE = 5

FEHLER_MARKE = "imap_error"
FEHLER_STILLE_MINUTEN = 60
# Seit wann das Postfach am Stueck nicht erreichbar ist. Erst nach dieser
# Geduld wird gemeldet — einzelne DNS-Aussetzer beim Minutenabruf sind kein
# Ausfall, der naechste Abruf holt die Antwort ohnehin.
FEHLER_SEIT_MARKE = "imap_error_since"
FEHLER_GEDULD_MINUTEN = 15


# Diese Fehler betreffen die Verbindung, nicht die einzelne Mail. Sie gehen
# nach oben, wie vor der Absicherung je Mail.
_DURCHREICHEN = (psycopg.Error, imaplib.IMAP4.error, OSError)


def _stelle() -> str:
    """Typ und Stelle der gerade behandelten Ausnahme, ohne Ausnahmetext.

    Der Text einer Ausnahme (etwa bei Dekodierfehlern) kann Teile der Mail
    enthalten. Deshalb kein log.exception: das schreibt Text und Traceback.
    """
    art, _, tb = sys.exc_info()
    rahmen = traceback.extract_tb(tb)[-1] if tb else None
    ort = (
        f"{rahmen.filename.rsplit('/', 1)[-1]}:{rahmen.lineno} in {rahmen.name}" if rahmen else "?"
    )
    return f"{art.__name__ if art else '?'} bei {ort}"


def konfiguriert() -> bool:
    return all(os.environ.get(k) for k in ("IMAP_HOST", "IMAP_USER", "IMAP_PASSWORD"))


def token_erzeugen(conn: psycopg.Connection, task_id: int) -> str:
    """Wird beim Versand der Ergebnis-Mail gerufen, einmal je Mail."""
    token = secrets.token_urlsafe(9)
    conn.execute(
        "UPDATE tasks SET reply_token = %s, reply_token_used_at = NULL WHERE id = %s",
        (token, task_id),
    )
    conn.commit()
    return token


def betreff_zerlegen(betreff: str) -> tuple[int, str] | None:
    treffer = MARKE.search(betreff or "")
    if treffer is None:
        return None
    return int(treffer.group(1)), treffer.group(2)


def pruefe_token(conn: psycopg.Connection, task_id: int, token: str) -> dict[str, Any] | None:
    """Gueltig heisst: richtige Aufgabe, unverbraucht, keine 14 Tage alt.

    Die Aufgabennummer allein reicht nie — sie steht sichtbar im Betreff.
    """
    with conn.cursor(row_factory=dict_row) as cur:
        return cur.execute(
            """
            SELECT * FROM tasks
            WHERE id = %s
              AND reply_token = %s
              AND reply_token_used_at IS NULL
              AND coalesce(delivered_at, created_at)
                  > now() - make_interval(days => %s)
            """,
            (task_id, token, TOKEN_TAGE),
        ).fetchone()


_NAME = r"[A-Z\u00c4\u00d6\u00dc][\w-]*"
# Nach dem Grusswort darf nichts, nur Satzzeichen oder ein Name aus
# hoechstens zwei grossgeschriebenen Woertern kommen. Alles andere
# ("an Karin", "von Tom", "wäre toll") ist normaler Inhalt.
GRUSS = re.compile(
    r"^\s*(?i:viele gr\u00fc\u00dfe|freundliche gr\u00fc\u00dfe|mit freundlichen gr\u00fc\u00dfen"
    r"|beste gr\u00fc\u00dfe|liebe gr\u00fc\u00dfe|lg|gru\u00df)"
    rf"(?![\w])[,.!]*(\s+{_NAME}(\s+{_NAME})?)?\s*$",
)
# Nach einer Grusszeile oder "--" gilt der Rest als Signatur, wenn er kurz bleibt.
SIGNATUR_MAX_ZEILEN = 8
SIGNATUR_MAX_BREITE = 80


def _ist_kurzer_rest(zeilen: list[str]) -> bool:
    rest = [z for z in zeilen if z.strip()]
    return len(rest) <= SIGNATUR_MAX_ZEILEN and all(
        len(z.strip()) <= SIGNATUR_MAX_BREITE for z in rest
    )


def _signatur_abschneiden(zeilen: list[str]) -> list[str]:
    for i, zeile in enumerate(zeilen):
        if zeile.rstrip() == "--" and _ist_kurzer_rest(zeilen[i + 1 :]):
            return zeilen[:i]
    # Eine Grusszeile ganz am Anfang ist eine Anrede, keine Signatur.
    erste = next((i for i, z in enumerate(zeilen) if z.strip()), len(zeilen))
    for i, zeile in enumerate(zeilen):
        if i <= erste or not GRUSS.match(zeile):
            continue
        if _ist_kurzer_rest(zeilen[i + 1 :]):
            return zeilen[:i]
    return zeilen


def _ist_zitatkopf(folgezeilen: list[str]) -> bool:
    """Steht in den naechsten nicht leeren Zeilen ein Beweis fuer einen Mailkopf?"""
    naechste = [z for z in folgezeilen if z.strip()][:KOPF_REICHWEITE]
    return any(KOPF_BEWEIS.match(z) for z in naechste)


def _ist_am_schrieb_kopf(zeilen: list[str], ab: int) -> bool:
    """Beginnt in Zeile ``ab`` ein "Am … schrieb"-Kopf, auch umbrochen?"""
    if not ZITATKOPF_ANFANG.match(zeilen[ab]):
        return False
    kopf: list[str] = []
    for i in range(ab, min(ab + ZITATKOPF_ZEILEN, len(zeilen))):
        zeile = zeilen[i]
        if not zeile.strip() or zeile.lstrip().startswith(">"):
            break
        if i > ab and ZITATKOPF_ANFANG.match(zeile):
            break  # hier beginnt der naechste Kopf, die Zeilen davor sind eigene
        # Manche Programme haengen eine unsichtbare Schreibrichtungsmarke an.
        kopf.append(zeile.strip().strip("\u200e\u200f"))
        text = " ".join(kopf)
        if i > ab and not ZITATKOPF_ADRESSE.search(text):
            continue
        if not (ZITATKOPF_VERB.search(text) or ("@" in text and ZITATKOPF_FOLGENDES.search(text))):
            continue
        if text.endswith(":"):
            return True
        j = i + 1
        while j < len(zeilen) and not zeilen[j].strip():
            j += 1
        if j < len(zeilen) and zeilen[j].lstrip().startswith(">"):
            return True
    return False


def text_herausschaelen(roh: str) -> str:
    """Die Antwort ohne mitzitiertes Original und ohne Signatur, gekappt auf MAX_TEXT."""
    alle = (roh or "").splitlines()
    zeilen: list[str] = []
    for i, zeile in enumerate(alle):
        if ZITAT.match(zeile) or _ist_am_schrieb_kopf(alle, i):
            break
        if KOPF_ANFANG.match(zeile) and _ist_zitatkopf(alle[i + 1 :]):
            break
        zeilen.append(zeile)
    zeilen = _signatur_abschneiden(zeilen)
    return "\n".join(zeilen).strip()[:MAX_TEXT]


def ergebnis_kuerzen(text: str, vorgaenger_id: int, grenze: int = MAX_ERGEBNIS) -> str:
    """Das Ergebnis auf ``grenze`` Zeichen kuerzen, wenn moeglich am Absatzende.

    Ein gekuerzter Text bekommt einen Vermerk, ueber welche ID das volle
    Ergebnis kommt.
    """
    text = (text or "").strip()
    if len(text) <= grenze:
        return text
    kopf = text[:grenze]
    schnitt = kopf.rfind("\n\n")
    # Ein Schnitt ganz am Anfang wuerde fast alles wegwerfen.
    if schnitt > grenze // 2:
        kopf = kopf[:schnitt]
    return f"{kopf.rstrip()}\n\n[gekuerzt, volles Ergebnis: get_task_result {vorgaenger_id}]"


def folgeaufgabe(conn: psycopg.Connection, original: dict[str, Any], text: str) -> int:
    """Dieselbe Sache, ergaenzt — kein neues Thema.

    Eine Antwort kann bewusst nichts anderes: kein fremder Auftrag, kein
    Anruf, kein geaenderter Zustellweg. Wenn das eine Weile gut geht, kann
    man lockern.
    """
    heute = datetime.now(UTC).strftime("%d.%m.")
    # Das Ergebnis gehoert nicht in description: die landet in jeder
    # Ergebnis-Mail und im Anruf. Ohne Ergebnis bleibt der Payload leer.
    ergebnis = ergebnis_kuerzen(original.get("result") or "", original["id"])
    payload = (
        {"vorgaenger_id": original["id"], "bisheriges_ergebnis": ergebnis} if ergebnis else None
    )
    neu = queue.add_task(
        conn,
        source="mail",
        agent_type=original["agent_type"],
        description=f"{original['description']}\n\nErgaenzung vom {heute}: {text}",
        deliver_via=original["deliver_via"],
        deliver_to=original["deliver_to"],
        payload=payload,
        konsument=original["konsument"],
    )
    _verketten(conn, original["id"], neu)
    return neu


def sprachkurs_folgeaufgabe(conn: psycopg.Connection, original: dict[str, Any], text: str) -> int:
    """Karins Antwort auf Camilles Brief: dieselbe Sitzung noch einmal ansehen.

    Das Format ist die Schnittstelle zum sprachkurs-Worker (#52,
    dragondiver/sprachkurs#34): der Worker erkennt den Fall am gesetzten
    payload-Feld ``karin_antwort``, ``session_id`` kommt unveraendert aus der
    urspruenglichen Auswertungsaufgabe. Alles andere (konsument, agent_type,
    Zustellweg) bleibt wie im Original — auch hier kein neues Thema.
    """
    heute = datetime.now(UTC).strftime("%d.%m.")
    session_id = (original.get("payload_json") or {}).get("session_id")
    neu = queue.add_task(
        conn,
        source="mail",
        agent_type=original["agent_type"],
        description=f"{original['description']}\n\nAntwort von Karin vom {heute}: {text}",
        deliver_via=original["deliver_via"],
        deliver_to=original["deliver_to"],
        payload={"session_id": session_id, "karin_antwort": text},
        konsument=original["konsument"],
    )
    _verketten(conn, original["id"], neu)
    return neu


def _verketten(conn: psycopg.Connection, original_id: int, neu: int) -> None:
    """Folgeaufgabe ans Original haengen und den Token verbrauchen."""
    conn.execute("UPDATE tasks SET parent_task_id = %s WHERE id = %s", (original_id, neu))
    conn.execute("UPDATE tasks SET reply_token_used_at = now() WHERE id = %s", (original_id,))
    conn.commit()


class Postfach:
    """IMAP, nur so viel wie noetig.

    Gelesen wird mit BODY.PEEK — eine fremde Mail bleibt vollstaendig
    unberuehrt, nicht einmal das Gelesen-Kennzeichen wird gesetzt. Das
    Postfach gehoert Florian, nicht uns.
    """

    def __init__(self) -> None:
        self._m = imaplib.IMAP4_SSL(os.environ["IMAP_HOST"], 993, timeout=30)
        self._m.login(os.environ["IMAP_USER"], os.environ["IMAP_PASSWORD"])
        self._m.select("INBOX", readonly=False)

    def __enter__(self) -> "Postfach":
        return self

    def __exit__(self, *_: Any) -> None:
        try:
            self._m.logout()
        except Exception:  # noqa: BLE001 — beim Aufraeumen ist alles egal
            pass

    def kandidaten(self) -> list[tuple[str, str, str, str]]:
        """(laufende Nummer, Betreff, Absender, Message-ID) der letzten Tage — nur Kopfzeilen.

        Die "uid" ist die Sequenznummer aus search/fetch, keine IMAP-UID: Sie
        verschiebt sich, sobald im Postfach etwas geloescht wird. Wer sich eine
        Mail merken will, nimmt die Message-ID (leer, wenn die Kopfzeile fehlt).

        Gesucht wird ueber das Datum, nicht ueber UNSEEN: Wer die Mail vorher
        auf dem Telefon liest, soll die Verarbeitung nicht verhindern. Und
        nicht serverseitig ueber den Betreff, weil der als RFC-2047-Block
        kodiert sein kann und dann kein Teilstring mehr passt.
        """
        seit = (datetime.now(UTC) - timedelta(days=SUCHTAGE)).strftime("%d-%b-%Y")
        ok, daten = self._m.search(None, "SINCE", seit)
        if ok != "OK" or not daten or not daten[0]:
            return []
        raus = []
        kaputt: set[str] = set()
        for uid in daten[0].split():
            nr = uid.decode()
            try:
                ok, teil = self._m.fetch(
                    uid, "(BODY.PEEK[HEADER.FIELDS (SUBJECT FROM MESSAGE-ID)])"
                )
                if ok != "OK" or not teil or not isinstance(teil[0], tuple):
                    continue
                kopf = email.message_from_bytes(teil[0][1])
                eintrag = (
                    nr,
                    _entziffern(kopf.get("Subject", "")),
                    _entziffern(kopf.get("From", "")),
                    str(kopf.get("Message-ID") or "").strip(),
                )
            except _DURCHREICHEN:
                raise
            except Exception:  # noqa: BLE001 — eine Mail darf den Abruf nicht beenden
                # Kein Inhalt der Mail ins Log, nur die laufende Nummer.
                kaputt.add(nr)
                if nr not in _KOPF_GEMELDET:
                    log.error(
                        "Kopfzeilen der Mail %s nicht lesbar — uebersprungen (%s)", nr, _stelle()
                    )
                    _KOPF_GEMELDET.add(nr)
                continue
            raus.append(eintrag)
        _KOPF_GEMELDET.intersection_update(kaputt)
        return raus

    def text(self, uid: str) -> str:
        ok, daten = self._m.fetch(uid, "(BODY.PEEK[])")
        if ok != "OK" or not daten or not isinstance(daten[0], tuple):
            return ""
        return _nur_text(email.message_from_bytes(daten[0][1]))

    def als_gelesen(self, uid: str) -> None:
        self._m.store(uid, "+FLAGS", "\\Seen")


def _entziffern(wert: str) -> str:
    """RFC-2047-kodierte Kopfzeilen lesbar machen."""
    teile = email.header.decode_header(wert or "")
    return "".join(_dekodieren(t, k) if isinstance(t, bytes) else t for t, k in teile)


def _dekodieren(roh: bytes, zeichensatz: str | None) -> str:
    """Bytes lesen; ein unbekannter oder unbrauchbarer Zeichensatz faellt auf UTF-8 zurueck.

    Ohne den Rueckfall wirft ``decode`` ein ``LookupError``, das bis in die
    Hauptschleife des Workers laeuft und ihn bei jedem Start an derselben
    fremden Mail beendet.
    """
    try:
        return roh.decode(zeichensatz or "utf-8", "replace")
    except (LookupError, ValueError):
        # ValueError: etwa "utf\\x00"; UnicodeError (darunter): "idna".
        return roh.decode("utf-8", "replace")


# Im HTML stehen Zeilenwechsel als Marken. Ohne sie stuende das Zitat in
# derselben Zeile wie sein Kopf, und der Kopf endete nicht mehr auf ":".
HTML_UMBRUCH = re.compile(r"<br\b[^>]*>|</(?:div|p|li|tr)\s*>|<blockquote\b[^>]*>", re.IGNORECASE)


def _nur_text(nachricht: email.message.Message) -> str:
    """text/plain bevorzugen; gibt es nur HTML, die Marken grob entfernen."""
    hypertext = ""
    for teil in nachricht.walk() if nachricht.is_multipart() else [nachricht]:
        if teil.get_content_maintype() == "multipart":
            continue
        if teil.get_filename():  # Anhaenge werden nie geladen
            continue
        roh = teil.get_payload(decode=True) or b""
        text = _dekodieren(roh, teil.get_content_charset())
        if teil.get_content_type() == "text/plain":
            return text
        if teil.get_content_type() == "text/html" and not hypertext:
            hypertext = text
    ohne_marken = re.sub(r"<[^>]+>", " ", HTML_UMBRUCH.sub("\n", hypertext))
    # Erst jetzt, sonst hielte der Schritt davor "&lt;a@b&gt;" fuer eine Marke.
    return html.unescape(ohne_marken)


def _fehler_melden(conn: psycopg.Connection, notifier, fehler: Exception) -> None:
    conn.execute(
        "INSERT INTO heartbeat (name, seen_at) VALUES (%s, now()) ON CONFLICT (name) DO NOTHING",
        (FEHLER_SEIT_MARKE,),
    )
    conn.commit()
    seit = conn.execute(
        "SELECT extract(epoch FROM now() - seen_at) FROM heartbeat WHERE name = %s",
        (FEHLER_SEIT_MARKE,),
    ).fetchone()[0]
    if seit < FEHLER_GEDULD_MINUTEN * 60:
        return

    row = conn.execute(
        "SELECT extract(epoch FROM now() - seen_at) FROM heartbeat WHERE name = %s",
        (FEHLER_MARKE,),
    ).fetchone()
    if row is not None and row[0] < FEHLER_STILLE_MINUTEN * 60:
        return
    conn.execute(
        "INSERT INTO heartbeat (name, seen_at) VALUES (%s, now()) "
        "ON CONFLICT (name) DO UPDATE SET seen_at = now()",
        (FEHLER_MARKE,),
    )
    conn.commit()
    notifier(
        "Postfach nicht erreichbar",
        f"Antworten per Mail koennen gerade nicht abgeholt werden.\n\n"
        f"Fehler: {type(fehler).__name__}: {fehler}\n\n"
        "Aufgaben ueber Telefon und Chat laufen weiter — nur Antworten auf "
        "Ergebnis-Mails bleiben liegen.",
    )


def hole_antworten(conn: psycopg.Connection, postfach: Any = None, notifier=None) -> int:
    """Ein Durchlauf. Rueckgabe: wie viele Folgeaufgaben entstanden sind."""
    if postfach is None and not konfiguriert():
        return 0
    melde = notifier or notify.send
    try:
        if postfach is not None:
            angelegt = _durchlauf(conn, postfach, melde)
        else:
            with Postfach() as p:
                angelegt = _durchlauf(conn, p, melde)
    except (imaplib.IMAP4.error, OSError) as e:
        log.error("Postfach nicht erreichbar: %s", e)
        _fehler_melden(conn, melde, e)
        return 0
    conn.execute("DELETE FROM heartbeat WHERE name = %s", (FEHLER_SEIT_MARKE,))
    conn.commit()
    return angelegt


# Mails, zu denen schon eine Zeile im Log steht ("Marke ohne gueltigen Token")
# oder die schon verarbeitet bzw. als leer gemeldet sind. Steuert nur, ob eine
# Log-Zeile geschrieben wird, nie, ob eine Mail verarbeitet wird. Nur im
# Prozessspeicher: Nach einem Neustart darf jede Mail einmal noch einmal
# gemeldet werden. Wegen der Suche nach Datum (SUCHTAGE) bleibt eine Mail bis
# zu 14 Tage Kandidat, ohne diese Merkliste stuende die Zeile bei jedem
# Minutenabruf im Log.
_GEMELDET: set[str] = set()

# Leere Antworten, deren Benachrichtigung raus ist. Getrennt von _GEMELDET, weil
# sie auch steuert, ob der Text nochmal geholt wird. Ohne Message-ID ist die
# Kennung nicht eindeutig (Betreff plus Absender gilt auch fuer eine spaetere,
# richtige Antwort): dann wird der Text jedes Mal geholt, und die Menge
# unterdrueckt nur die wiederholte Benachrichtigung.
_LEER_GEMELDET: set[str] = set()

# Laufende Nummern, deren Kopfzeilen nicht lesbar waren. Eigene Menge, weil
# _durchlauf _GEMELDET auf die Kennungen der lesbaren Kandidaten kuerzt.
_KOPF_GEMELDET: set[str] = set()


def _kennung(betreff: str, absender: str, message_id: str) -> str:
    """Schluessel fuer _GEMELDET: die Message-ID, sonst Betreff plus Absender."""
    return message_id or f"{betreff}\n{absender}"


def _durchlauf(conn: psycopg.Connection, postfach: Any, melde) -> int:
    kandidaten = postfach.kandidaten()
    # Nur Kennungen behalten, die jetzt noch Kandidat sind: Faellt eine Mail
    # aus dem Zeitfenster, faellt sie auch aus dem Speicher.
    aktuell = {_kennung(b, a, m) for _, b, a, m in kandidaten}
    _GEMELDET.intersection_update(aktuell)
    _LEER_GEMELDET.intersection_update(aktuell)
    angelegt = 0
    for uid, betreff, absender, message_id in kandidaten:
        kennung = _kennung(betreff, absender, message_id)
        try:
            angelegt += _mail(conn, postfach, melde, uid, betreff, absender, kennung, message_id)
        except _DURCHREICHEN:
            raise
        except Exception:  # noqa: BLE001 — eine Mail darf die uebrigen nicht aufhalten
            # Eine abgebrochene Transaktion darf nicht an der Verbindung haengen
            # bleiben, sonst scheitert schon die naechste Mail daran.
            conn.rollback()
            # Kein Betreff, kein Absender, kein Text, kein Ausnahmetext ins Log.
            if kennung not in _GEMELDET:
                log.error("Mail %s nicht verarbeitbar — uebersprungen (%s)", uid, _stelle())
                _GEMELDET.add(kennung)
    return angelegt


def _mail(
    conn: psycopg.Connection,
    postfach: Any,
    melde,
    uid: str,
    betreff: str,
    absender: str,
    kennung: str,
    message_id: str,
) -> int:
    """Eine Mail. Rueckgabe: 1, wenn eine Folgeaufgabe entstanden ist, sonst 0."""
    zerlegt = betreff_zerlegen(betreff)
    if zerlegt is None:
        return 0  # fremde Post: nicht lesen, nicht anfassen
    task_id, token = zerlegt
    original = pruefe_token(conn, task_id, token)
    if original is None:
        if kennung not in _GEMELDET:
            log.info("Marke ohne gueltigen Token bei #%s — ignoriert", task_id)
            _GEMELDET.add(kennung)
        return 0

    # Keine Sperre, nur eine Beobachtung: Absender lassen sich faelschen.
    erwartet = notify.empfaenger(original["deliver_to"] or "")
    if erwartet and erwartet.lower() not in absender.lower():
        # Ohne den Absender: fremde Kopfzeile, koennte Logzeilen faelschen.
        log.warning("Antwort auf #%s kommt nicht von '%s'", task_id, erwartet)

    if message_id and kennung in _LEER_GEMELDET:
        return 0  # leere Antwort, schon gemeldet: nicht noch einmal holen

    text = text_herausschaelen(postfach.text(uid))
    postfach.als_gelesen(uid)
    if not text:
        # Empty means the reply holds nothing but the quote. A bare 'Danke'
        # is not empty and creates a follow-up task. Dropping an empty reply
        # silently would be worse than one mail. The token stays valid, so a
        # second, proper reply still arrives. Recorded only once the mail has
        # actually gone out.
        if kennung not in _LEER_GEMELDET and melde(
            f"Antwort auf Aufgabe #{task_id} war leer",
            "Die Antwort enthielt ausser dem Zitat keinen Text, deshalb "
            "ist keine Folgeaufgabe entstanden.",
        ):
            _LEER_GEMELDET.add(kennung)
            # Wird die Marke spaeter verbraucht, bleibt die Mail auch im Log still.
            _GEMELDET.add(kennung)
        return 0

    # Eine Antwort von Karin auf Camilles Brief wird seit #52 zu einer
    # Folgeaufgabe fuer den sprachkurs-Worker (§4.9 galt bis dahin: der
    # Reply-Flow war fuer sie geschlossen). Nie zu einer Recherche —
    # Karins Text darf keinen heim-agent-Auftrag ausloesen. Florian
    # erfaehrt weiterhin davon, abschaltbar ueber ANTWORT_MELDUNG_SPRACHKURS.
    #
    # Entscheidend ist die konsument-Spalte, nicht agent_type — die
    # Trennung der beiden Queues (heim-agent/sprachkurs) laeuft ueberall
    # sonst darueber, siehe CLAUDE.md. agent_type ist nur ein Textfeld
    # ohne Garantie und koennte im sprachkurs-Repo jederzeit driften.
    if original["konsument"] != "heim-agent":
        neu = sprachkurs_folgeaufgabe(conn, original, text)
        if os.environ.get("ANTWORT_MELDUNG_SPRACHKURS", "1") != "0":
            melde(
                f"Antwort von Karin auf Camilles Brief (#{task_id})",
                f"Karin hat auf die Sprachkurs-Auswertung #{task_id} geantwortet, "
                f"Folgeaufgabe #{neu} ist angelegt:\n\n{text}",
            )
        log.info("Antwort auf Sprachkurs-Aufgabe #%s -> Folgeaufgabe #%s", task_id, neu)
        _GEMELDET.add(kennung)  # verarbeitet: im naechsten Durchlauf keine Zeile
        return 1

    neu = folgeaufgabe(conn, original, text)
    log.info("Antwort auf #%s -> Folgeaufgabe #%s", task_id, neu)
    _GEMELDET.add(kennung)  # verarbeitet: im naechsten Durchlauf keine Zeile
    return 1
