"""Zeigt, welche Werkzeuge home-mcp anbietet.

Auf dem Pi laufen lassen:  .venv/bin/python deploy/tools_list.py

Gedacht fuer die Frage "was sieht claude.ai eigentlich?". Am 13.08. meldete
Cowork, ein Parameter existiere nicht — die Dateien sagten das Gegenteil,
und erst diese Abfrage zeigte, dass der Server ihn sehr wohl ausliefert.
Dateien anzuschauen beantwortet die Frage nicht; der laufende Prozess schon.

Das Skript hat kein Token und kann den laufenden Server nicht fragen. Es
baut den Server im eigenen Prozess aus dem Code auf der Platte und listet
seine Werkzeuge. Das ist nicht der laufende Prozess: nach einem Deploy ohne
Neustart weichen beide voneinander ab.
"""

import asyncio

from heim_agent import mcp_server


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


print(
    "Die Liste kommt aus dem Code auf der Platte, im Prozess dieses Skripts. "
    "Sie ist nicht die Antwort des laufenden home-mcp."
)
# Dieselben Werkzeuge wie im OAuth-Server: beide entstehen in server_bauen().
zeige(
    {
        "name": t.name,
        "description": t.description or "",
        "inputSchema": t.input_schema,
    }
    for t in asyncio.run(mcp_server.mcp.list_tools())
)
