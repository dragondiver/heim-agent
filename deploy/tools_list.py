"""Fragt den laufenden home-mcp direkt, welche Werkzeuge er anbietet.

Auf dem Pi laufen lassen:  .venv/bin/python deploy/tools_list.py

Gedacht fuer die Frage "was sieht claude.ai eigentlich?". Am 13.08. meldete
Cowork, ein Parameter existiere nicht — die Dateien sagten das Gegenteil,
und erst diese Abfrage zeigte, dass der Server ihn sehr wohl ausliefert.
Dateien anzuschauen beantwortet die Frage nicht; der laufende Prozess schon.
"""

import json
import os
import urllib.request

from dotenv import load_dotenv

load_dotenv()
URL = f"http://127.0.0.1:{os.environ.get('MCP_PORT', '8765')}/{os.environ['MCP_SECRET']}/mcp"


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
for w in nutzlast(roh)["result"]["tools"]:
    schema = w.get("inputSchema", {})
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
