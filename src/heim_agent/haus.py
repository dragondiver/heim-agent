"""Haus-Werkzeuge fuer home-mcp: Zustand lesen und schalten ueber Home Assistant (#83).

LLM urteilt, Code rechnet: claude.ai waehlt Entitaet und Aktion, dieser Code
prueft beides gegen die Freigabeliste (haus_freigabe.toml) und bestimmt den
HA-Dienst selbst. Es gibt keinen freien Dienstaufruf. Was nicht in der Liste
steht, wird abgewiesen, ohne dass HA etwas davon erfaehrt.

HA_URL und HA_TOKEN wie in ha_sensor.py. Der Token hat in HA volle Rechte;
die Begrenzung liegt allein in der Freigabeliste.
"""

import json
import logging
import os
import tomllib
import urllib.error
import urllib.request
from pathlib import Path
from typing import Literal

log = logging.getLogger("home-mcp.haus")

FREIGABE_PFAD = Path(__file__).with_name("haus_freigabe.toml")
TIMEOUT_SEKUNDEN = 5

Aktion = Literal["on", "off", "open", "close", "stop", "position"]

# Domain -> Aktion -> HA-Dienst. Die einzige Stelle, die Dienste benennt.
DIENSTE: dict[str, dict[str, str]] = {
    "cover": {
        "open": "open_cover",
        "close": "close_cover",
        "stop": "stop_cover",
        "position": "set_cover_position",
    },
    "light": {"on": "turn_on", "off": "turn_off"},
    "switch": {"on": "turn_on", "off": "turn_off"},
}


class FreigabeFehler(Exception):
    """Die Freigabeliste ist kaputt: Dienst startet nicht."""


def freigabe_laden(pfad: Path = FREIGABE_PFAD) -> dict[str, dict]:
    """Entity-ID -> {name, aktionen}. Prueft die Datei streng; ein Tippfehler
    soll beim Start auffallen, nicht erst beim Schalten."""
    try:
        roh = tomllib.loads(pfad.read_text(encoding="utf-8"))
    except (OSError, tomllib.TOMLDecodeError) as e:
        raise FreigabeFehler(f"Freigabeliste {pfad.name} nicht lesbar: {e}") from e
    liste: dict[str, dict] = {}
    for eintrag in roh.get("entity", []):
        eid = eintrag.get("id", "")
        domain = eid.partition(".")[0]
        if domain not in DIENSTE:
            raise FreigabeFehler(f"{eid!r}: Domain {domain!r} ist nicht vorgesehen")
        if eid in liste:
            raise FreigabeFehler(f"{eid!r} steht doppelt")
        aktionen = list(eintrag.get("aktionen", []))
        if not aktionen:
            raise FreigabeFehler(f"{eid!r}: keine Aktionen")
        unzulaessig = [a for a in aktionen if a not in DIENSTE[domain]]
        if unzulaessig:
            raise FreigabeFehler(f"{eid!r}: {unzulaessig} gibt es fuer {domain} nicht")
        liste[eid] = {"name": eintrag.get("name") or eid, "aktionen": aktionen}
    return liste


FREIGABE = freigabe_laden()


def konfiguriert() -> bool:
    return bool(os.environ.get("HA_URL")) and bool(os.environ.get("HA_TOKEN"))


def _ha(methode: str, pfad: str, body: dict | None = None):
    """Ein REST-Aufruf an HA. Wirft HaFehler mit einer Meldung ohne Token und URL."""
    url = os.environ["HA_URL"].rstrip("/") + pfad
    daten = json.dumps(body).encode() if body is not None else None
    try:
        req = urllib.request.Request(
            url,
            data=daten,
            method=methode,
            headers={
                "Authorization": f"Bearer {os.environ['HA_TOKEN']}",
                "Content-Type": "application/json",
            },
        )
        with urllib.request.urlopen(req, timeout=TIMEOUT_SEKUNDEN) as antwort:
            return json.loads(antwort.read() or b"null")
    except urllib.error.HTTPError as e:
        raise HaFehler(f"Home Assistant antwortet mit {e.code}") from e
    except (urllib.error.URLError, OSError, ValueError) as e:
        raise HaFehler(f"Home Assistant nicht erreichbar ({type(e).__name__})") from e


class HaFehler(Exception):
    pass


def _wer() -> str:
    try:
        from mcp.server.auth.middleware.auth_context import get_access_token

        token = get_access_token()
    except Exception:  # noqa: BLE001 — das Log darf das Schalten nie verhindern
        token = None
    sub = token.subject if token and token.subject else ""
    return f"...{sub[-4:]}" if sub else "unbekannt"


def haus_zustand(entity_id: str = "") -> str:
    """Zustand freigegebener Geraete im Haus lesen (Jalousien, Rollaeden, Steckdosen).

    entity_id leer: alle freigegebenen Geraete mit Name, Zustand und erlaubten
    Aktionen. Sonst nur dieses eine. Andere Geraete gibt es fuer dich nicht.
    """
    if entity_id and entity_id not in FREIGABE:
        return _unbekannt(entity_id)
    if not konfiguriert():
        return "Home Assistant ist nicht eingerichtet (HA_URL/HA_TOKEN fehlen)."
    ids = [entity_id] if entity_id else list(FREIGABE)
    zeilen = []
    for eid in ids:
        info = FREIGABE[eid]
        try:
            st = _ha("GET", f"/api/states/{eid}")
            zustand = st.get("state", "?")
            if (pos := (st.get("attributes") or {}).get("current_position")) is not None:
                zustand += f", Position {pos}"
        except HaFehler as e:
            zustand = f"nicht lesbar: {e}"
        zeilen.append(f"{eid} ({info['name']}): {zustand} — erlaubt: {', '.join(info['aktionen'])}")
    return "\n".join(zeilen)


def haus_schalten(entity_id: str, aktion: Aktion, position: int = -1) -> str:
    """Ein freigegebenes Geraet im Haus schalten: Jalousie oder Rollade oeffnen,
    schliessen, anhalten oder auf eine Position fahren; Steckdose ein oder aus.

    Welche entity_id es gibt und was jeweils erlaubt ist, sagt haus_zustand.
    position nur bei aktion="position": 0 (zu) bis 100 (offen). Das Geraet
    faehrt eine Weile; den Endzustand zeigt haus_zustand spaeter.
    """
    wer = _wer()
    ergebnis = _schalten(entity_id, aktion, position)
    # %r: entity_id und aktion kommen von aussen; Zeilenumbrueche duerfen
    # keine falschen Logzeilen erzeugen.
    log.info(
        "haus_schalten wer=%s entity=%r aktion=%r position=%r -> %s",
        wer,
        entity_id,
        aktion,
        position,
        ergebnis,
    )
    return ergebnis


def _schalten(entity_id: str, aktion: str, position: int) -> str:
    if entity_id not in FREIGABE:
        return _unbekannt(entity_id)
    info = FREIGABE[entity_id]
    if aktion not in info["aktionen"]:
        return (
            f"'{aktion}' ist fuer {entity_id} nicht freigegeben — nichts geschaltet. "
            f"Erlaubt: {', '.join(info['aktionen'])}."
        )
    domain = entity_id.partition(".")[0]
    daten: dict = {"entity_id": entity_id}
    if aktion == "position":
        if isinstance(position, bool) or not isinstance(position, int) or not 0 <= position <= 100:
            return "position muss zwischen 0 und 100 liegen — nichts geschaltet."
        daten["position"] = position
    if not konfiguriert():
        return "Home Assistant ist nicht eingerichtet (HA_URL/HA_TOKEN fehlen) — nichts geschaltet."
    try:
        _ha("POST", f"/api/services/{domain}/{DIENSTE[domain][aktion]}", daten)
    except HaFehler as e:
        return f"{info['name']}: nicht geschaltet. {e}."
    zusatz = f" auf {position}" if aktion == "position" else ""
    return f"{info['name']}: '{aktion}'{zusatz} ausgeloest."


def _unbekannt(entity_id: str) -> str:
    return (
        f"{entity_id!r} ist nicht freigegeben — nichts geschaltet. "
        f"Freigegeben: {', '.join(FREIGABE)}."
    )
