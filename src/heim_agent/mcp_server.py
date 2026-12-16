"""home-mcp — die Hände für claude.ai. Queue-Werkzeuge und freigegebene Haus-Werkzeuge (haus.py), kein Shell, kein FS."""

import json
import logging
import os
from datetime import datetime
from typing import Literal, get_args

import psycopg
import uvicorn
from dotenv import load_dotenv
from mcp.server.auth.provider import TokenVerifier
from mcp.server.auth.settings import AuthSettings
from mcp.server.mcpserver import MCPServer
from mcp.server.transport_security import TransportSecuritySettings
from starlette.applications import Starlette

from heim_agent import db, oidc, queue
from heim_agent.haus import haus_schalten, haus_zustand
from heim_agent.notify import PERSONEN, ziel_erlaubt

load_dotenv()
logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
log = logging.getLogger("home-mcp")

# Sekunden, die uvicorn beim Stopp auf offene Verbindungen wartet (#55).
GRACEFUL_SHUTDOWN_S = 5

# Pfad des Connectors im OAuth-Modus. Der Funnel reicht ihn unveraendert durch.
OAUTH_PFAD = "/mcp"

# Ohne Zustellweg landet ein Ergebnis nur in der Datenbank. Deshalb ist das
# Feld beim Anlegen Pflicht — und wer die Wahl nicht kennt, soll fragen
# statt zu raten.
ZUSTELLWEGE = {"email", "callback", "elektra"}

# Als Literal in der Signatur wird daraus ein enum im JSON-Schema. Der
# Aufrufer sieht die zulaessigen Werte damit strukturell und nicht nur als
# Fliesstext in der Beschreibung — Konvention wird zu Validierung.
Zustellweg = Literal["email", "callback", "elektra"]
Aufgabenart = Literal["research", "reminder", "booking", "other"]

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
    return db.connect(os.environ["TASKS_DATABASE_URL"], connect_timeout=5)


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

    deliver_to: WER es bekommt. Bei deliver_via="email" Pflicht: "florian"
    oder "karin". Andere Mailadressen werden abgelehnt. FRAG NACH, wenn es nicht aus dem Gespraech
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
                f"Moeglich: {', '.join(sorted(PERSONEN))}. "
                "Frag nach, an wen es gehen soll."
            )
        if not ziel_erlaubt(ziel):
            if "@" in ziel:
                return (
                    "Diese Mailadresse ist nicht freigegeben — nichts angelegt. "
                    f"Moeglich: {', '.join(sorted(PERSONEN))}."
                )
            return (
                f"'{ziel}' kenne ich nicht — nichts angelegt. Moeglich: "
                f"{', '.join(sorted(PERSONEN))}."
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


def claim_task() -> str:
    """Den naechsten faelligen Agent-Task uebernehmen, um ihn selbst zu bearbeiten.

    Setzt ihn auf 'running', damit niemand sonst dieselbe Arbeit macht.
    Danach recherchieren und das Ergebnis mit complete_task zurueckschreiben —
    sonst bleibt der Task haengen (er wird erst nach 10 Minuten wieder
    freigegeben).

    Enthaelt die Antwort "vorgaenger_id" und "bisheriges_ergebnis", ist das
    eine Folgeaufgabe: bisheriges_ergebnis ist das Ergebnis der
    Vorgaengeraufgabe. Darauf aufbauen und nicht neu suchen, was dort schon
    steht. Den Volltext (falls gekuerzt) liefert get_task_result(vorgaenger_id).
    """
    conn = _connect()
    try:
        t = queue.claim_task(conn)
    finally:
        conn.close()
    if t is None:
        return "Nichts zu tun — kein faelliger Agent-Task."
    log.info("claim_task: #%s", t["id"])
    antwort = {
        "id": t["id"],
        "agent_type": t["agent_type"],
        "description": t["description"],
        "source": t["source"],
        # Muss mit heraus: eine Wiederholung soll auf demselben Weg
        # zugestellt werden wie ihr Vorgaenger.
        "deliver_via": t["deliver_via"],
    }
    # Nur bei einer Folgeaufgabe auf eine Ergebnis-Mail (#142); sonst bleibt
    # die Antwort wie sie war.
    payload = t.get("payload_json") or {}
    for feld in ("vorgaenger_id", "bisheriges_ergebnis"):
        if feld in payload:
            antwort[feld] = payload[feld]
    return json.dumps(antwort, ensure_ascii=False, default=str)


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


WERKZEUGE = (
    add_task,
    list_tasks,
    claim_task,
    complete_task,
    get_task_result,
    cancel_task,
    haus_zustand,
    haus_schalten,
)


def server_bauen(
    token_verifier: TokenVerifier | None = None, auth: AuthSettings | None = None
) -> MCPServer:
    """Ein MCPServer mit den Queue-Werkzeugen.

    token_verifier und auth sind Konstruktor-Argumente des SDK und lassen sich
    nicht nachtraeglich setzen. Die Werkzeuge sind deshalb einfache Funktionen
    und werden hier registriert, einmal pro Server. Ohne Argumente entsteht
    ein Server ohne Anmeldung; den braucht nur die Werkzeugliste (Tests,
    deploy/tools_list.py), erreichbar ist er nie.
    """
    # MCP-SDK 2.0: MCPServer ersetzt das frühere FastMCP; Host/Port/Pfad werden
    # nicht mehr über .settings gesetzt, sondern als run()-Argumente übergeben.
    server = MCPServer("agent-tasks", token_verifier=token_verifier, auth=auth)
    for werkzeug in WERKZEUGE:
        server.add_tool(werkzeug)
    return server


# Nur fuer die Werkzeugliste (Tests, deploy/tools_list.py). Der Server, der
# Anfragen annimmt, entsteht erst in main(), weil er Umgebungswerte braucht.
mcp = server_bauen()


def oauth_konfig(env: dict[str, str] | None = None) -> oidc.OidcConfig:
    """Die OIDC-Konfiguration aus der Umgebung. Wirft SystemExit, wenn etwas
    fehlt, mit einer Meldung, die sagt was (nie mit einem Wert)."""
    env = os.environ if env is None else env
    try:
        config = oidc.config_aus_env(env)
    except oidc.OidcKonfigFehler as e:
        raise SystemExit(f"home-mcp startet nicht: {e}") from e
    if not env.get("MCP_PUBLIC_HOST", "").strip():
        raise SystemExit(
            "home-mcp startet nicht: MCP_PUBLIC_HOST fehlt. "
            "Aus dem Host ergibt sich die Adresse, die claude.ai im Token-Verweis sieht."
        )
    return config


def oauth_server_bauen(config: oidc.OidcConfig, public_host: str) -> MCPServer:
    """Der Server im OAuth-Modus. required_scopes bleibt ungesetzt: das
    Zitadel-Token hat keinen scope, jede Anfrage waere sonst ein 403."""
    return server_bauen(
        token_verifier=oidc.OidcVerifier(config),
        auth=AuthSettings(
            issuer_url=config.issuer,
            resource_server_url=f"https://{public_host}{OAUTH_PFAD}",
            # Zitadel bindet das Token nicht an eine Resource-URL; die
            # Audience (Projekt-ID) prueft der Verifier selbst.
            validate_token_resource=False,
        ),
    )


def app_bauen(
    server: MCPServer, pfad: str, public_host: str, *, host: str = "127.0.0.1"
) -> Starlette:
    # Der Funnel reicht den oeffentlichen Hostnamen im Host-Header durch.
    # Ohne ihn in allowed_hosts weist der DNS-Rebinding-Schutz jede Anfrage
    # von aussen mit 421 ab — lokal per 127.0.0.1 faellt das nicht auf.
    erlaubt = ["127.0.0.1", "127.0.0.1:*", "localhost", "localhost:*"]
    if public_host:
        erlaubt += [public_host, f"{public_host}:*"]
    sicherheit = TransportSecuritySettings(
        allowed_hosts=erlaubt,
        allowed_origins=[f"https://{public_host}"] if public_host else [],
    )
    return server.streamable_http_app(
        streamable_http_path=pfad, transport_security=sicherheit, host=host
    )


def main() -> None:
    config = oauth_konfig()
    port = int(os.environ.get("MCP_PORT", "8765"))
    public_host = os.environ["MCP_PUBLIC_HOST"].strip()

    log.info(
        "home-mcp lauscht auf 127.0.0.1:%s%s, OAuth (Aussteller %s, oeffentlich: %s)",
        port,
        OAUTH_PFAD,
        config.issuer,
        public_host,
    )
    server = oauth_server_bauen(config, public_host)
    app = app_bauen(server, OAUTH_PFAD, public_host)
    # uvicorn selbst starten statt mcp.run(): das reicht keine uvicorn-Optionen
    # durch, und ohne timeout_graceful_shutdown wartet der Stopp auf offene
    # StreamableHTTP-Sitzungen von claude.ai — am 16.09.2026 64 s, in denen
    # der Funnel 502 lieferte (#55). Fuenf Sekunden reichen, die Sitzung
    # verbindet sich nach dem Start neu.
    uvicorn.run(
        app,
        host="127.0.0.1",
        port=port,
        log_level=server.settings.log_level.lower(),
        timeout_graceful_shutdown=GRACEFUL_SHUTDOWN_S,
    )


if __name__ == "__main__":
    main()
