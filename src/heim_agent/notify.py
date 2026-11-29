"""Benachrichtigungen per E-Mail über Resend.

Vorher lief das über SMTP mit einem Gmail-App-Passwort. Resend ist der
kürzere Weg: mise-en-place verschickt seine Anmelde-Codes schon darüber, die
Absenderdomain ist verifiziert, und ein POST vom Raspberry aus scheitert
nicht an blockierten Mail-Ports. Der Schlüssel ist bewusst ein eigener und
nicht der von mise-en-place — sperren soll man ihn können, ohne dort die
Anmeldung mitzureißen.
"""

import json
import logging
import os
import urllib.error
import urllib.request

log = logging.getLogger("notify")

API = "https://api.resend.com/emails"

# Hier stand als Rueckfallwert die Absenderadresse von mise-en-place — beim
# Umstellen auf Resend von dort abgeschrieben. Sie griff nie, weil NOTIFY_FROM
# gesetzt ist, aber die Domain ist bei Resend fuer den Versand eingerichtet:
# Fiele die Variable aus, ginge Post klaglos unter fremdem Absender raus.
# Ein stiller Fehler mit fremdem Briefkopf ist schlimmer als ein lauter.

# Resend steht hinter Cloudflare, und Cloudflare sperrt die Standardkennung
# von urllib pauschal aus: HTTP 403 mit "error code: 1010". Der Fehler sieht
# nach einem ungueltigen Schluessel aus, ist aber keiner — eine eigene
# Kennung genuegt.
USER_AGENT = "heim-agent/0.1"


# Wer im Haus Post bekommen kann. Die Adressen stehen in der .env
# (NOTIFY_EMAIL_FLORIAN, NOTIFY_EMAIL_KARIN) — hier stehen nur die Namen,
# damit keine Mailadresse in einer Werkzeugbeschreibung landet und von dort
# irgendwann in einer Antwort auftaucht.
PERSONEN = {"florian", "karin"}


def _domain(adresse: str) -> str:
    """Nur die Domain fuers Log, nie die volle Adresse."""
    return adresse.rpartition("@")[2].strip() or "?"


def erlaubte_adressen() -> set[str]:
    """NOTIFY_ERLAUBTE_ADRESSEN: kommagetrennt, klein geschrieben.

    Leer oder nicht gesetzt heisst: keine freie Adresse erlaubt. Die Liste
    steht nur in der .env, nie im Code oder in einer Werkzeugbeschreibung.
    """
    roh = os.environ.get("NOTIFY_ERLAUBTE_ADRESSEN", "")
    return {a.strip().lower() for a in roh.split(",") if a.strip()}


def ziel_erlaubt(ziel: str) -> bool:
    """Darf eine Mail an dieses Ziel gehen? Die einzige Stelle, die das entscheidet.

    Erlaubt ist ein Name aus PERSONEN oder eine Adresse aus der Erlaubnisliste.
    Verglichen wird das ganze Ziel, nicht ein Teil: 'a@x.de, b@y.de' steht nie
    auf der Liste und kommt deshalb nicht durch.
    """
    ziel = (ziel or "").strip().lower()
    if not ziel:
        return False
    if "@" in ziel:
        return ziel in erlaubte_adressen()
    return ziel in PERSONEN


def empfaenger(wunsch: str) -> str:
    """Aus 'florian', 'karin' oder einer Adresse eine Mailadresse machen.

    Namen stehen in der .env, nicht im Code — und schon gar nicht in einem
    Prompt, aus dem sie irgendwann in einer Antwort auftauchen wuerden.
    Unbekannter Name ohne @: leer, der Aufrufer meldet das.
    """
    if "@" in wunsch:
        # Letzte Sperre vor Resend: Auch wer deliver.py umgeht, kommt mit
        # einer fremden Adresse nicht bis zum Versand.
        if not ziel_erlaubt(wunsch):
            log.warning(
                "Adresse nicht in NOTIFY_ERLAUBTE_ADRESSEN (Domain %s) — kein Versand",
                _domain(wunsch),
            )
            return ""
        return wunsch.strip()
    if wunsch:
        aus_env = os.environ.get(f"NOTIFY_EMAIL_{wunsch.strip().upper()}", "")
        if aus_env:
            return aus_env
        log.error(
            "Unbekannter Empfaenger '%s' — NOTIFY_EMAIL_%s fehlt", wunsch, wunsch.strip().upper()
        )
        return ""
    return os.environ.get("NOTIFY_EMAIL", "")


def send(
    subject: str,
    body: str,
    an: str = "",
    antwort_an: str = "",
    praefix: bool = True,
    html: str = "",
) -> bool:
    """Nie werfen — eine gescheiterte Benachrichtigung darf den Worker nicht
    anhalten. Sie landet dann wenigstens im Log.

    Rueckgabe: ob die Mail wirklich raus ist. Der Zusteller muss das wissen,
    sonst hakt er eine Aufgabe als zugestellt ab, die nie ankam.

    praefix=False laesst "[Heim-Agent] " im Betreff weg — fuer Mails an Karin
    (Camilles Brief), wo der Systemname nichts zu suchen hat. Alle anderen
    Aufrufer bekommen weiterhin die Vorgabe True.

    html: optionaler HTML-Teil. body bleibt immer dabei — als Rueckfall fuer
    Mailprogramme ohne HTML und fuer die Vorschauzeile.
    """
    key = os.environ.get("RESEND_API_KEY")
    ziel = empfaenger(an)
    absender = os.environ.get("NOTIFY_FROM", "")
    if not key or not ziel or not absender:
        log.warning("Resend nicht konfiguriert — nur im Log: %s | %s", subject, body[:200])
        return False

    daten = json.dumps(
        {
            "from": absender,
            "to": [ziel],
            "subject": f"[Heim-Agent] {subject}" if praefix else subject,
            "text": body,
            **({"html": html} if html else {}),
            # Antworten sollen im ueberwachten Postfach landen, nicht beim
            # Absender: darauf antwortet man, und daraus wird eine Folgeaufgabe.
            **({"reply_to": antwort_an} if antwort_an else {}),
        },
        ensure_ascii=False,
    ).encode()
    req = urllib.request.Request(
        API,
        data=daten,
        headers={
            "Authorization": f"Bearer {key}",
            "Content-Type": "application/json",
            "User-Agent": USER_AGENT,
        },
        method="POST",
    )
    try:
        with urllib.request.urlopen(req, timeout=20) as antwort:
            if 200 <= antwort.status < 300:
                # Die ID mitschreiben: Am 14.08. war eine Mail spurlos weg —
                # Resend meldete Erfolg, der Worker meldete Erfolg, gelesen
                # hat sie niemand. Ohne die ID laesst sich hinterher nicht
                # nachschlagen, was Resend mit ihr gemacht hat, und der
                # Schluessel auf dem Pi darf es nicht (nur Senden, richtig so).
                try:
                    kennung = json.loads(antwort.read() or b"{}").get("id", "?")
                except (ValueError, OSError):
                    # Eine unlesbare Antwort macht eine verschickte Mail nicht
                    # ungeschickt — die Kennung ist Beiwerk, nicht Bedingung.
                    kennung = "?"
                log.info("benachrichtigt: %s [resend %s]", subject, kennung)
                return True
            log.error("Resend antwortete %s: %s", antwort.status, subject)
            return False
    except urllib.error.HTTPError as e:
        # Der Fehlertext von Resend sagt, was falsch ist — abgelaufener
        # Schluessel, nicht verifizierte Domain. Ohne ihn sucht man blind.
        log.error(
            "Benachrichtigung abgelehnt (%s %s): %s | %s",
            e.code,
            e.read()[:200].decode("utf-8", "replace"),
            subject,
            body[:200],
        )
        return False
    except (urllib.error.URLError, OSError, ValueError) as e:
        log.error("Benachrichtigung fehlgeschlagen (%s): %s | %s", e, subject, body[:200])
        return False
