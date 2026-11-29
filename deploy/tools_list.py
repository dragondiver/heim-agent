"""Zeigt, welche Werkzeuge home-mcp anbietet.

Auf dem Pi laufen lassen:  .venv/bin/python deploy/tools_list.py

Gedacht fuer die Frage "was sieht claude.ai eigentlich?". Am 13.08. meldete
Cowork, ein Parameter existiere nicht — die Dateien sagten das Gegenteil,
und erst diese Abfrage zeigte, dass der Server ihn sehr wohl ausliefert.
Dateien anzuschauen beantwortet die Frage nicht; der laufende Prozess schon.

Im Secret-Modus fragt das Skript den laufenden Prozess ueber HTTP. Im
OAuth-Modus (OIDC_ISSUER gesetzt) hat das Skript kein Token und kann den
Server nicht fragen. Dort baut es den Server im eigenen Prozess aus dem Code
auf der Platte und listet seine Werkzeuge. Das ist nicht der laufende Prozess:
nach einem Deploy ohne Neustart weichen beide voneinander ab.
"""

import json
import os
import urllib.request

from dotenv import load_dotenv

load_dotenv()
OAUTH = bool(os.environ.get("OIDC_ISSUER", "").strip())
URL = (
    f"http://127.0.0.1:{os.environ.get('MCP_PORT', '8765')}/{os.environ['MCP_SECRET']}/mcp"
    if not OAUTH
    else ""
)


def ruf(methode, params=None, sitzung=None, ist_notiz=False):
    nachricht = {"jsonrpc": "2.0", "method": methode, "params": params or {}}
    if not ist_notiz:
        nachricht["id"] = 1
    kopf = {
        "Content-Type": "application/json",
        "Accept": "application/json, text/event-stream",
    }
    if sitzung:
        kopf["Mcp-Session-Id"] = sitzung
    req = urllib.request.Request(
        URL, data=json.dumps(nachricht).encode(), headers=kopf, method="POST"
    )
    with urllib.request.urlopen(req, timeout=15) as a:
        return a.headers.get("Mcp-Session-Id"), a.read().decode()


def nutzlast(text):
    for zeile in text.splitlines():
        if zeile.startswith("data: "):
            return json.loads(zeile[6:])
    return json.loads(text) if text.strip() else {}


def zeige(werkzeuge):
    for w in werkzeuge:
        schema = w["inputSchema"]
        eigenschaften = schema.get("properties", {})
        pflicht = schema.get("required", [])
        print(f"{w['name']}  (Beschreibung {len(w['description'])} Zeichen)")
        for feld, angaben in eigenschaften.items():
            marke = "Pflicht" if feld in pflicht else "optional"
            # Geschlossene Wertelisten stehen als enum im Schema — nur so sieht
            # der Aufrufer sie, statt sie aus der Beschreibung lesen zu muessen.
            werte = angaben.get("enum")
            zusatz = f"  = {werte}" if werte else ""
            print(f"    {feld} ({angaben.get('type', '?')}, {marke}){zusatz}")


if OAUTH:
    import asyncio

    from heim_agent import mcp_server

    print(
        "OAuth-Modus: Die Liste kommt aus dem Code auf der Platte, im Prozess dieses "
        "Skripts. Sie ist nicht die Antwort des laufenden home-mcp."
    )
    # Dieselben Werkzeuge wie im OAuth-Server: beide entstehen in server_bauen().
    werkzeuge = [
        {
            "name": t.name,
            "description": t.description or "",
            "inputSchema": t.input_schema,
        }
        for t in asyncio.run(mcp_server.mcp.list_tools())
    ]
    zeige(werkzeuge)
else:
    sid, roh = ruf(
        "initialize",
        {
            "protocolVersion": "2025-06-18",
            "capabilities": {},
            "clientInfo": {"name": "pruefung", "version": "0"},
        },
    )
    ruf("notifications/initialized", sitzung=sid, ist_notiz=True)
    _, roh = ruf("tools/list", sitzung=sid)
    zeige({**w, "inputSchema": w.get("inputSchema", {})} for w in nutzlast(roh)["result"]["tools"])
