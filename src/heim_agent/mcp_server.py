"""home-mcp — die Hände für claude.ai. Nur Queue-Werkzeuge, kein Shell, kein FS."""

import json
import logging
import os
from datetime import datetime
from typing import Literal, get_args

import psycopg
import uvicorn
from dotenv import load_dotenv
from mcp.server.mcpserver import MCPServer
from mcp.server.transport_security import TransportSecuritySettings

from heim_agent import queue

load_dotenv()
logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
log = logging.getLogger("home-mcp")

# Sekunden, die uvicorn beim Stopp auf offene Verbindungen wartet (#55).
GRACEFUL_SHUTDOWN_S = 5

# MCP-SDK 2.0: MCPServer ersetzt das frühere FastMCP; Host/Port/Pfad werden
# nicht mehr über .settings gesetzt, sondern als run()-Argumente übergeben.
mcp = MCPServer("agent-tasks")

# Ohne Zustellweg landet ein Ergebnis nur in der Datenbank. Deshalb ist das
# Feld beim Anlegen Pflicht — und wer die Wahl nicht kennt, soll fragen
# statt zu raten.
ZUSTELLWEGE = {"email", "callback", "elektra"}

# Als Literal in der Signatur wird daraus ein enum im JSON-Schema. Der
# Aufrufer sieht die zulaessigen Werte damit strukturell und nicht nur als
# Fliesstext in der Beschreibung — Konvention wird zu Validierung.
Zustellweg = Literal["email", "callback", "elektra"]
Aufgabenart = Literal["research", "reminder", "booking", "other"]

# Wer im Haus Post bekommen kann. Die Adressen stehen in der .env
# (NOTIFY_EMAIL_FLORIAN, NOTIFY_EMAIL_KARIN) — hier stehen nur die Namen,
# damit keine Mailadresse in einer Werkzeugbeschreibung landet und von dort
# irgendwann in einer Antwort auftaucht.
PERSONEN = {"florian", "karin"}

# Die Figuren aus telefon-ai (roles.py). Doppelt gefuehrt, weil die beiden
# Repos nichts voneinander wissen — dafuer weist der Server einen Tippfehler
# sofort ab, statt dass das Telefon spaeter stumm auf die Standardstimme
# zurueckfaellt.
# "Java-Entwickler aus Indien" fehlt bewusst: Ravi soll nicht anrufen.
# Berlinerin ist seit 2026-08-17 raus: Ziffer 3 ist jetzt der
# Franzoesischkurs, und Camille (die neue Figur dort) traegt keine
# Botenauftraege aus — sie ersetzt Berlinerin nicht (Plan-2-Ruling).
# Leerer String zuerst: das ist die Vorgabe "keine bestimmte Figur".
Figur = Literal[
    "",
    "Hamburger",
    "Schwabe",
    "Verrückter Professor",
    "Gärtnerin",
    "Französischer Koch",
    "Tech-Enthusiast",
    "Künstliche Intelligenz",
]
# Die gueltigen Figuren ohne die leere Vorgabe. Aus dem Literal abgeleitet,
# damit die Liste nur an einer Stelle steht (offene Punkte C6).
ROLLEN = frozenset(get_args(Figur)) - {""}


def _connect() -> psycopg.Connection:
    return psycopg.connect(os.environ["TASKS_DATABASE_URL"], connect_timeout=5)


class SecretPfadFilter(logging.Filter):
    """Ersetzt den geheimen Pfad im uvicorn-Access-Log durch '<secret>'.

    Das Startlog nennt das Secret schon lange nicht mehr (#40), aber
    uvicorn protokolliert bei jedem Request die volle URL — und das
    Journal auf raspi-agent ist persistent. Ohne diesen Filter steht das
    Secret bei jedem Aufruf erneut auf der SD-Karte (#44).
    """

    def __init__(self, secret: str) -> None:
        super().__init__()
        self._secret = secret

    def filter(self, record: logging.LogRecord) -> bool:
        if record.args:
            record.args = tuple(
                a.replace(self._secret, "<secret>") if isinstance(a, str) else a
                for a in record.args
            )
        if isinstance(record.msg, str):
            record.msg = record.msg.replace(self._secret, "<secret>")
        return True


@mcp.tool()
def add_task(
    description: str,
    deliver_via: Zustellweg,
    deliver_to: str = "",
    agent_type: Aufgabenart = "research",
    scheduled_for: str = "",
) -> str:
    """Einen Agent-Task anlegen — eine Aufgabe, die der Heim-Agent spaeter
    unbeaufsichtigt recherchiert und beantwortet (Fahrzeiten, Preise,
    Oeffnungszeiten, wiederkehrende Zusammenfassungen).

    deliver_via: WOHIN das Ergebnis geht: "email", "callback" (Telefon
    klingelt und liest vor) oder "elektra" (Kuvert auf dem Sprachgeraet im
    Wohnzimmer, ein Tipp liest vor). Pflichtangabe. FRAG NACH, wenn es nicht aus dem
    Gespraech hervorgeht — rate nicht. Die Aufgabe wird spaeter und
    unbeaufsichtigt bearbeitet; wer dann nicht weiss, wohin die Antwort soll,
    legt sie in der Datenbank ab, wo sie niemand liest.

    deliver_to: WER es bekommt. Bei deliver_via="email" Pflicht: "florian",
    "karin" oder eine Mailadresse. FRAG NACH, wenn es nicht aus dem Gespraech
    hervorgeht. Bei "callback" bleibt es leer — es klingelt das Telefon im
    Flur, das steht niemandem einzeln zu.

    scheduled_for: ISO-Zeitpunkt (z.B. "2026-08-17T05:00:00+02:00"), ab dem
    die Aufgabe faellig ist; leer heisst sofort. Damit legst du auch die
    naechste Wiederholung einer wiederkehrenden Aufgabe an — ohne das endet
    eine Wochenaufgabe nach ihrem ersten Durchlauf.
    """
    log.info("add_task: %s", description[:80])
    if deliver_via not in ZUSTELLWEGE:
        return (
            f"'{deliver_via}' ist kein Zustellweg — nichts angelegt. "
            f"Moeglich sind: {', '.join(sorted(ZUSTELLWEGE))}. "
            "Frag nach, wenn du es nicht weisst."
        )
    ziel = deliver_to.strip()
    if deliver_via == "email":
        if not ziel:
            return (
                "Fuer eine Mail fehlt der Empfaenger — nichts angelegt. "
                f"Moeglich: {', '.join(sorted(PERSONEN))} oder eine "
                "Mailadresse. Frag nach, an wen es gehen soll."
            )
        if "@" not in ziel and ziel.lower() not in PERSONEN:
            return (
                f"'{ziel}' kenne ich nicht — nichts angelegt. Moeglich: "
                f"{', '.join(sorted(PERSONEN))} oder eine Mailadresse."
            )
        ziel = ziel if "@" in ziel else ziel.lower()
    else:
        ziel = ""
    try:
        termin = datetime.fromisoformat(scheduled_for) if scheduled_for else None
    except ValueError:
        return (
            f"'{scheduled_for}' ist kein gueltiger ISO-Zeitpunkt — "
            "nichts angelegt. Beispiel: 2026-08-17T05:00:00+02:00"
        )
    conn = _connect()
    try:
        task_id = queue.add_task(
            conn,
            source="claude",
            agent_type=agent_type,
            description=description,
            deliver_via=deliver_via,
            deliver_to=ziel or None,
            scheduled_for=termin,
        )
    finally:
        conn.close()
    return f"Aufgabe #{task_id} angelegt."


@mcp.tool()
def list_tasks(status: str = "") -> str:
    """Agent-Tasks auflisten — was wartet, laeuft oder erledigt ist.

    status leer = alle; sonst queued | running | done | failed | cancelled.
    """
    conn = _connect()
    try:
        rows = queue.list_tasks(conn, status=status or None)
    finally:
        conn.close()
    if not rows:
        return "Keine Aufgaben gefunden."
    return "\n".join(
        f"#{r['id']} [{r['status']}] ({r['source']}) {r['description'][:100]}"
        # Ohne den Termin sieht eine terminierte Wiederholung aus wie
        # offene Arbeit — und wird zu frueh erledigt.
        + (f" — faellig {r['scheduled_for']:%Y-%m-%d %H:%M}" if r["scheduled_for"] else "")
        for r in rows
    )


@mcp.tool()
def claim_task() -> str:
    """Den naechsten faelligen Agent-Task uebernehmen, um ihn selbst zu bearbeiten.

    Setzt ihn auf 'running', damit niemand sonst dieselbe Arbeit macht.
    Danach recherchieren und das Ergebnis mit complete_task zurueckschreiben —
    sonst bleibt der Task haengen (er wird erst nach 10 Minuten wieder
    freigegeben).
    """
    conn = _connect()
    try:
        t = queue.claim_task(conn)
    finally:
        conn.close()
    if t is None:
        return "Nichts zu tun — kein faelliger Agent-Task."
    log.info("claim_task: #%s", t["id"])
    return json.dumps(
        {
            "id": t["id"],
            "agent_type": t["agent_type"],
            "description": t["description"],
            "source": t["source"],
            # Muss mit heraus: eine Wiederholung soll auf demselben Weg
            # zugestellt werden wie ihr Vorgaenger.
            "deliver_via": t["deliver_via"],
        },
        ensure_ascii=False,
        default=str,
    )


@mcp.tool()
def complete_task(task_id: int, result: str, role_name: Figur = "") -> str:
    """Das Ergebnis eines Agent-Tasks zurueckschreiben und ihn abschliessen.

    Nur moeglich fuer eine Aufgabe, die du zuvor mit claim_task uebernommen
    hast — eine ID aus list_tasks reicht nicht. Schreib das Ergebnis in
    Markdown (Absaetze, ## Ueberschriften, Aufzaehlungen, Tabellen zum
    Vergleichen) — die Mail wird daraus formatiert, fuers Vorlesen wird die
    Auszeichnung entfernt. Nenne im Ergebnis die Quellen (URLs). Hat die Recherche nichts ergeben, schreib das ehrlich hin — eine
    belegte Fehlanzeige ist brauchbar, eine plausible Erfindung nicht.

    role_name: WER es am Telefon vorliest. Waehl die Figur zum Thema —
    Hamburger (Wetter, Klima, Wirtschaft), Schwabe (Stuttgart und
    Baden-Wuerttemberg, auch Kultur dort), Verrückter Professor
    (Wissenschaft, Geschichte), Gärtnerin (Pflanzen, Garten, Haus),
    Französischer Koch (Essen, Trinken, Rezepte, Urlaub), Tech-Enthusiast
    (Technik, Computer, Programmieren), Künstliche Intelligenz (alles
    andere). Bei oertlichem Bezug entscheidet der Ort. Im Zweifel leer
    lassen.
    """
    if role_name and role_name not in ROLLEN:
        return (
            f"'{role_name}' ist keine bekannte Figur — nichts geaendert. "
            f"Moeglich: {', '.join(sorted(ROLLEN))}. Oder leer lassen."
        )
    conn = _connect()
    try:
        t = queue.get_task(conn, task_id)
        if t is None:
            return f"Aufgabe #{task_id} gibt es nicht."
        if not queue.complete_task(conn, task_id, result, role_name or None):
            return (
                f"Aufgabe #{task_id} steht auf '{t['status']}', nicht auf "
                "'running' — nicht abgeschlossen. Nimm sie erst mit "
                "claim_task an; terminierte Aufgaben gibt claim_task erst "
                "heraus, wenn sie faellig sind."
            )
    finally:
        conn.close()
    log.info("complete_task: #%s", task_id)
    return f"Aufgabe #{task_id} abgeschlossen."


@mcp.tool()
def get_task_result(task_id: int) -> str:
    """Ergebnis und Status eines Agent-Tasks abrufen."""
    conn = _connect()
    try:
        t = queue.get_task(conn, task_id)
    finally:
        conn.close()
    if t is None:
        return f"Aufgabe #{task_id} gibt es nicht."
    return json.dumps(
        {
            "id": t["id"],
            "status": t["status"],
            "description": t["description"],
            "result": t["result"],
            "error": t["error"],
        },
        ensure_ascii=False,
        default=str,
    )


@mcp.tool()
def cancel_task(task_id: int) -> str:
    """Einen Agent-Task abbrechen, der noch nicht gestartet ist."""
    conn = _connect()
    try:
        ok = queue.cancel_task(conn, task_id)
    finally:
        conn.close()
    return (
        f"Aufgabe #{task_id} abgebrochen."
        if ok
        else f"Aufgabe #{task_id} läuft schon oder ist fertig — nicht abgebrochen."
    )


def main() -> None:
    secret = os.environ["MCP_SECRET"]
    port = int(os.environ.get("MCP_PORT", "8765"))
    # Der Funnel reicht den oeffentlichen Hostnamen im Host-Header durch.
    # Ohne ihn in allowed_hosts weist der DNS-Rebinding-Schutz jede Anfrage
    # von aussen mit 421 ab — lokal per 127.0.0.1 faellt das nicht auf.
    public_host = os.environ.get("MCP_PUBLIC_HOST", "")
    erlaubt = ["127.0.0.1", "127.0.0.1:*", "localhost", "localhost:*"]
    if public_host:
        erlaubt += [public_host, f"{public_host}:*"]
    sicherheit = TransportSecuritySettings(
        allowed_hosts=erlaubt,
        allowed_origins=[f"https://{public_host}"] if public_host else [],
    )

    # Kein Stueck des Secrets ins Log — der geheime Pfad ist die einzige
    # Zugangskontrolle, und Logs wandern leichter als gedacht (sprachkurs#24).
    log.info(
        "home-mcp lauscht auf 127.0.0.1:%s/<secret, %d Zeichen>/mcp (oeffentlich: %s)",
        port,
        len(secret),
        public_host or "nur lokal",
    )
    # uvicorn protokolliert bei jedem Request die volle URL, Secret
    # eingeschlossen (#44), also maskiert ein Filter auf dem Access-Logger.
    logging.getLogger("uvicorn.access").addFilter(SecretPfadFilter(secret))
    app = mcp.streamable_http_app(
        # Der geheime Pfad IST die Zugangskontrolle: ohne ihn 404.
        streamable_http_path=f"/{secret}/mcp",
        transport_security=sicherheit,
        host="127.0.0.1",
    )
    # uvicorn selbst starten statt mcp.run(): das reicht keine uvicorn-Optionen
    # durch, und ohne timeout_graceful_shutdown wartet der Stopp auf offene
    # StreamableHTTP-Sitzungen von claude.ai — am 16.09.2026 64 s, in denen
    # der Funnel 502 lieferte (#55). Fuenf Sekunden reichen, die Sitzung
    # verbindet sich nach dem Start neu.
    uvicorn.run(
        app,
        host="127.0.0.1",
        port=port,
        log_level=mcp.settings.log_level.lower(),
        timeout_graceful_shutdown=GRACEFUL_SHUTDOWN_S,
    )


if __name__ == "__main__":
    main()
