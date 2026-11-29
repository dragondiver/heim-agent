"""Der Wächter — und die Lehre aus dem 14. August.

An diesem Tag gab es fünf Fehler, und vier davon waren **stumm**: der
Connector antwortete eine Stunde lang mit 404, der Wächter selbst war tot,
ein Empfänger wurde verworfen, ein Rückruf galt als zugestellt, ohne dass
ein Wort gesprochen wurde. Kein einziger davon hat sich gemeldet.

Das Muster ist immer dasselbe: Das System meldet zuverlässig, wenn etwas
**fehlschlägt**, und schweigt, wenn etwas **ausgelassen** wird. Ein
Fehlschlag hat einen Fehlerpfad; eine Auslassung hat keinen.

Deshalb prüft dieser Wächter nicht, ob etwas kaputtgeht, sondern ob etwas
noch da ist:

- schlägt der Puls des Workers noch? Er ist seit dem Routine-Trigger der
  Taktgeber — steht er, passiert gar nichts mehr.
- antwortet der MCP-Server auf seiner öffentlichen Adresse? Genau der war
  heute früh eine Stunde lang unerreichbar.
- liegt etwas Fertiges herum, das nie zugestellt wurde?

Er ist bewusst Python und kein Shell-Skript mehr. Die alte Fassung las die
`.env` mit `source`, und ein Wert mit einem `<` darin hat sie heute eine
Stunde lang lahmgelegt — vor jeder Prüfung, ohne einen Ton.
"""

import json
import logging
import os
import re
import urllib.error
import urllib.parse
import urllib.request
from typing import Any

import psycopg

from heim_agent import db, deliver, notify, oidc, routine

log = logging.getLogger("watchdog")

# Der Worker schreibt jede Minute. Zehn Minuten Schweigen sind kein
# Aussetzer mehr.
PULS_MINUTEN = 10

# Hoechstens eine Mail pro Stunde je Befund — ein Alarm, der im Minutentakt
# schrillt, wird weggeklickt und fehlt dann, wenn er recht hat.
STILLE_MINUTEN = 60


def _puls(conn: psycopg.Connection) -> str | None:
    row = conn.execute(
        "SELECT extract(epoch FROM now() - seen_at) FROM heartbeat WHERE name = 'worker'"
    ).fetchone()
    if row is None:
        return "Der Worker hat noch nie einen Puls geschrieben. Laeuft heim-worker ueberhaupt?"
    if row[0] > PULS_MINUTEN * 60:
        return (
            f"Der Worker schweigt seit {int(row[0] / 60)} Minuten.\n\n"
            "Seit dem Routine-Trigger ist er der Taktgeber: Steht er, wird "
            "keine Aufgabe mehr bearbeitet und nichts mehr zugestellt.\n\n"
            "Pruefen: systemctl status heim-worker; journalctl -u heim-worker -n 50"
        )
    return None


def _mcp(
    host_env: str = "MCP_PUBLIC_HOST",
    secret_env: str = "MCP_SECRET",
    marker: str = "MCP",
    pfad: str = "/mcp",
    issuer_env: str = "OIDC_ISSUER",
    issuer_fallback_env: str | None = None,
) -> str | None:
    """Antwortet der Connector auf der Adresse, die claude.ai kennt?

    Am 14.08. war der geheime Pfad geaendert und der Dienst neu gestartet
    worden, waehrend im Connector der alte stand. Jede Anfrage bekam 404 —
    eine Stunde lang, ohne dass etwas davon irgendwo auftauchte.

    host_env/secret_env/marker sind parametrisiert, weil es inzwischen zwei
    MCP-Connectoren gibt (Recherche und Sprachkurs) — derselbe Ausfallmodus
    kann beide treffen, und beide sollen denselben Notnagel haben.

    Zwei Arten je Connector (#64), gewaehlt nach derselben Regel wie im
    Server (oidc.betrieb): Ist issuer_env gesetzt, laeuft der Connector mit
    OAuth und wird so geprueft (_mcp_oauth), auch wenn das Secret noch in der
    .env steht. Sonst gilt bei gesetztem Secret der geheime Pfad.
    issuer_fallback_env wird nur gelesen, wenn auch kein Secret gesetzt ist.
    pfad ist der oeffentliche Pfad im OAuth-Fall.
    """
    host = os.environ.get(host_env, "")
    secret = os.environ.get(secret_env, "").strip()
    if not host:
        return None  # nicht konfiguriert ist kein Ausfall
    issuer = os.environ.get(issuer_env, "").strip()
    if not issuer and not secret and issuer_fallback_env:
        issuer = os.environ.get(issuer_fallback_env, "").strip()
    art = oidc.betrieb(issuer, secret)
    if art is None:
        return None
    if art == "oauth":
        if not oidc.issuer_ist_https(issuer):
            return (
                f"Der {marker}-Connector wird nicht geprueft: der Aussteller "
                f"({issuer_env}) beginnt nicht mit https://. Der Server selbst "
                "startet damit auch nicht.\n\nPruefen: die .env auf dem Pi."
            )
        return _mcp_oauth(host, pfad, issuer.rstrip("/"), marker, host_env)
    url = f"https://{host}/{secret}/mcp"
    daten = _INIT_ANFRAGE
    req = urllib.request.Request(
        url,
        data=daten,
        method="POST",
        headers={**_KOPF, "User-Agent": notify.USER_AGENT},
    )
    try:
        with urllib.request.urlopen(req, timeout=20) as antwort:
            if 200 <= antwort.status < 300:
                return None
            grund = f"Antwort {antwort.status}"
    except urllib.error.HTTPError as e:
        grund = f"Antwort {e.code}"
    except (urllib.error.URLError, OSError) as e:
        grund = f"nicht erreichbar ({e})"

    return (
        f"Der {marker}-Connector antwortet nicht wie erwartet: {grund}.\n\n"
        "In claude.ai sieht das aus, als waere der Server tot. Haeufigste "
        f"Ursache: {secret_env} wurde geaendert, im Connector steht noch der "
        "alte Pfad. Die richtige URL steht auf dem Pi:\n"
        f'  cd heim-agent && . ./.env && echo "https://${host_env}/${secret_env}/mcp"\n\n'
        "Pruefen: systemctl status home-mcp; tailscale funnel status"
    )


_INIT_ANFRAGE = json.dumps(
    {
        "jsonrpc": "2.0",
        "id": 1,
        "method": "initialize",
        "params": {
            "protocolVersion": "2025-06-18",
            "capabilities": {},
            "clientInfo": {"name": "watchdog", "version": "1"},
        },
    }
).encode()
_KOPF = {
    "Content-Type": "application/json",
    "Accept": "application/json, text/event-stream",
}


class _KeinRedirect(urllib.request.HTTPRedirectHandler):
    """Ein Redirect ist ein Befund, kein Weg. Sonst wuerde der Waechter einer
    Weiterleitung folgen, wohin auch immer sie zeigt."""

    def redirect_request(self, req, fp, code, msg, headers, newurl):  # noqa: ARG002
        return None  # urllib wirft dann HTTPError mit dem 3xx-Code


_opener = urllib.request.build_opener(_KeinRedirect)


def _oeffnen(req: urllib.request.Request, timeout: float):
    return _opener.open(req, timeout=timeout)


_RESOURCE_METADATA = re.compile(r'resource_metadata="([^"]+)"')


def _mcp_oauth(host: str, pfad: str, issuer: str, marker: str, host_env: str) -> str | None:
    """Prueft einen Connector, der OAuth verlangt, ohne ein Token zu haben.

    Ohne Token muss der Server mit 401 antworten und im WWW-Authenticate auf
    seine Metadaten zeigen; die Metadaten muessen den Aussteller nennen. Das
    ist, was claude.ai beim Verbinden und nach abgelaufener Anmeldung als
    Erstes abfragt. Ein Werkzeugaufruf ist ohne Token nicht moeglich und
    bleibt ungeprueft.
    """
    url = f"https://{host}{pfad}"
    req = urllib.request.Request(
        url,
        data=_INIT_ANFRAGE,
        method="POST",
        headers={**_KOPF, "User-Agent": notify.USER_AGENT},
    )
    kopf = ""
    try:
        with _oeffnen(req, timeout=20) as antwort:
            grund = f"Antwort {antwort.status} ohne Token (erwartet: 401)"
    except urllib.error.HTTPError as e:
        if e.code == 401:
            kopf = e.headers.get("WWW-Authenticate", "") if e.headers else ""
            grund = ""
        else:
            grund = f"Antwort {e.code} (erwartet: 401)"
    except (urllib.error.URLError, OSError) as e:
        grund = f"nicht erreichbar ({e})"
    if not grund:
        gefunden = _RESOURCE_METADATA.search(kopf)
        if not gefunden:
            grund = "401 ohne resource_metadata im WWW-Authenticate"
        else:
            grund = _metadaten_pruefen(gefunden.group(1), host, issuer)
    if not grund:
        return None
    return (
        f"Der {marker}-Connector (OAuth) antwortet nicht wie erwartet: {grund}.\n\n"
        "In claude.ai sieht das aus, als waere der Server tot oder die Anmeldung "
        "kaputt. Geprueft wurde ohne Token: POST auf "
        f"{url} muss 401 liefern, und die verlinkten Metadaten muessen den "
        "Aussteller nennen.\n\n"
        f"Pruefen: systemctl status home-mcp; tailscale funnel status; "
        f"stimmen {host_env} und OIDC_ISSUER in der .env?"
    )


def _metadaten_pruefen(url: str, host: str, issuer: str) -> str:
    """Leerer String heisst in Ordnung, sonst der Grund."""
    # Die URL stammt aus der Antwort des Servers. Wir folgen ihr nur, wenn
    # sie auf denselben Host zeigt.
    teile = urllib.parse.urlsplit(url)
    if teile.scheme != "https" or teile.netloc != host:
        return "resource_metadata zeigt auf einen anderen Host"
    req = urllib.request.Request(url, headers={"User-Agent": notify.USER_AGENT})
    try:
        with _oeffnen(req, timeout=20) as antwort:
            meta = json.loads(antwort.read())
    except urllib.error.HTTPError as e:
        return f"Metadaten: Antwort {e.code}"
    except (urllib.error.URLError, OSError, ValueError) as e:
        return f"Metadaten nicht lesbar ({type(e).__name__})"
    server = meta.get("authorization_servers") if isinstance(meta, dict) else None
    if not isinstance(server, list) or issuer not in [str(x).rstrip("/") for x in server]:
        return "die Metadaten nennen den Aussteller aus OIDC_ISSUER nicht"
    return ""


def _liegengeblieben(conn: psycopg.Connection) -> str | None:
    """Fertige Ergebnisse, die nie angekommen sind.

    Bisher schrieb der Zusteller nach dem letzten vergeblichen Versuch ein
    ERROR ins Log und schwieg. Logs liest niemand.
    """
    grenze = max(deliver.MAX_ATTEMPTS, deliver.CALLBACK_ATTEMPTS)
    rows = conn.execute(
        """
        SELECT id, description FROM tasks
        WHERE status = 'done'
          AND deliver_via IS NOT NULL
          AND delivered_at IS NULL
          AND delivery_attempts >= %s
        ORDER BY id
        """,
        (grenze,),
    ).fetchall()
    if not rows:
        return None
    liste = "\n".join(f"  #{i}: {b[:70]}" for i, b in rows)
    return (
        f"{len(rows)} fertige(s) Ergebnis(se) sind nach allen Versuchen nicht "
        f"zugestellt:\n\n{liste}\n\n"
        "Sie stehen in der Datenbank und warten. Nach der Ursache sehen, dann "
        "delivery_attempts zuruecksetzen."
    )


def _darf_melden(conn: psycopg.Connection, marke: str) -> bool:
    row = conn.execute(
        "SELECT extract(epoch FROM now() - seen_at) FROM heartbeat WHERE name = %s",
        (marke,),
    ).fetchone()
    if row is not None and row[0] < STILLE_MINUTEN * 60:
        return False
    conn.execute(
        "INSERT INTO heartbeat (name, seen_at) VALUES (%s, now()) "
        "ON CONFLICT (name) DO UPDATE SET seen_at = now()",
        (marke,),
    )
    conn.commit()
    return True


# Zweite Zeile in heartbeat je Marke: "<marke>_offen" steht dort, solange
# fuer einen Befund gemeldet wurde und er noch nicht verschwunden ist.
# seen_at haelt den Zeitpunkt der ersten Meldung. Dasselbe Muster wie
# antwort.FEHLER_SEIT_MARKE — kein neues Schema noetig.
OFFEN_SUFFIX = "_offen"

# Wofuer die Marken stehen, fuer den Betreff der Entwarnung.
WAS = {
    "wd_puls": "Der Worker schlaegt wieder",
    "wd_mcp": "Der MCP-Connector antwortet wieder",
    "wd_mcp_sprachkurs": "Der Sprachkurs-MCP-Connector antwortet wieder",
    "wd_liegengeblieben": "Keine unzustellbaren Ergebnisse mehr",
}


def _alarm_oeffnen(conn: psycopg.Connection, marke: str) -> None:
    conn.execute(
        "INSERT INTO heartbeat (name, seen_at) VALUES (%s, now()) ON CONFLICT (name) DO NOTHING",
        (marke + OFFEN_SUFFIX,),
    )
    conn.commit()


def _offene_alarme(conn: psycopg.Connection) -> dict[str, str]:
    """Marke -> Zeitpunkt der ersten Meldung (lokale Zeit, als Text)."""
    rows = conn.execute(
        "SELECT name, to_char(seen_at AT TIME ZONE 'Europe/Berlin', 'DD.MM. HH24:MI') "
        "FROM heartbeat WHERE name LIKE 'wd\\_%%' AND name LIKE %s",
        ("%" + OFFEN_SUFFIX,),
    ).fetchall()
    return {name.removesuffix(OFFEN_SUFFIX): seit for name, seit in rows}


def _alarm_schliessen(conn: psycopg.Connection, marke: str) -> None:
    # Mit der Offen-Zeile faellt auch das Stundensiegel aus _darf_melden.
    # Sonst haelt es einen Befund, der kurz nach der Entwarnung wiederkommt,
    # bis zu STILLE_MINUTEN still — und die letzte Mail sagt "alles gut" (#88).
    conn.execute(
        "DELETE FROM heartbeat WHERE name IN (%s, %s)",
        (marke + OFFEN_SUFFIX, marke),
    )
    conn.commit()


def pruefe(conn: psycopg.Connection) -> list[tuple[str, str]]:
    """Alle Pruefungen. Rueckgabe: (Marke, Befund) je Fund."""
    befunde = []
    for marke, pruefung in (
        ("wd_puls", lambda: _puls(conn)),
        ("wd_mcp", _mcp),
        (
            "wd_mcp_sprachkurs",
            lambda: _mcp(
                "SPRACHKURS_MCP_PUBLIC_HOST",
                "SPRACHKURS_MCP_SECRET",
                "Sprachkurs-MCP",
                # Der Funnel schneidet /sprachkurs ab, von aussen steht es davor.
                pfad="/sprachkurs/mcp",
                issuer_env="SPRACHKURS_MCP_OIDC_ISSUER",
                issuer_fallback_env="OIDC_ISSUER",
            ),
        ),
        ("wd_liegengeblieben", lambda: _liegengeblieben(conn)),
    ):
        try:
            text = pruefung()
        except Exception as e:  # noqa: BLE001 — eine kaputte Pruefung darf die
            # anderen nicht mitreissen. Genau das ist der Fehlermodus, den
            # dieser Waechter ueberhaupt erst behandeln soll.
            text = f"Die Pruefung '{marke}' ist selbst gescheitert: {type(e).__name__}: {e}"
        if text:
            befunde.append((marke, text))
    return befunde


def lauf(conn: psycopg.Connection, notifier: Any = None) -> int:
    """Ein Durchgang. Rueckgabe: wie viele Befunde gemeldet wurden."""
    melde = notifier or notify.send
    gemeldet = 0
    befunde = pruefe(conn)
    for marke, text in befunde:
        log.warning("%s: %s", marke, text.splitlines()[0])
        if _darf_melden(conn, marke):
            melde(f"Waechter: {text.splitlines()[0]}", text)
            _alarm_oeffnen(conn, marke)
            gemeldet += 1

    # Entwarnung: genau eine je Alarm, sobald der gemeldete Befund weg ist.
    # Am 10.10. kam die Alarm-Mail an, eine Entwarnung nicht — Stunden
    # spaeter sah es noch so aus, als stuende der Worker (#88).
    noch_da = {marke for marke, _ in befunde}
    for marke, seit in _offene_alarme(conn).items():
        if marke in noch_da:
            continue
        was = WAS.get(marke, f"Befund '{marke}' ist verschwunden")
        log.info("Entwarnung %s (gemeldet seit %s)", marke, seit)
        melde(
            f"Waechter: Entwarnung - {was}",
            f"{was}.\n\nGemeldet war der Befund seit {seit}; beim letzten Lauf "
            "des Waechters war er nicht mehr da.",
        )
        _alarm_schliessen(conn, marke)

    if not gemeldet:
        log.info("Alles in Ordnung")
    return gemeldet


def main() -> None:
    from dotenv import load_dotenv

    load_dotenv()
    logging.basicConfig(
        level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s"
    )
    # Seit Task 3 nimmt konfiguriert() ein Profil — der alte Aufruf ohne
    # Argument warf hier bei jedem Lauf eine TypeError, bevor ueberhaupt
    # etwas geprueft wurde. Der Waechter war damit tot, genau der zweite
    # stumm gebrochene Einstiegspunkt in dieser Codebase.
    aktive = [p.name for p in routine.PROFILE if routine.konfiguriert(p)]
    if not aktive:
        log.info("Hinweis: keine Routine konfiguriert")
    else:
        log.info("Aktive Routinen: %s", ", ".join(aktive))
    with db.connect(os.environ["TASKS_DATABASE_URL"], connect_timeout=15) as conn:
        lauf(conn)


if __name__ == "__main__":
    main()
