"""Eine Aufgabe mit Haiku + Web-Suche erledigen. Reine Logik, kein DB-Zugriff."""
import json
import logging
import re
from dataclasses import dataclass
from datetime import datetime
from typing import Any

import anthropic

log = logging.getLogger("processor")

HAIKU_IN_USD = 1.00    # $/Mio. Input-Token  (claude-haiku-4-5)
HAIKU_OUT_USD = 5.00   # $/Mio. Output-Token
SEARCH_USD = 0.01      # $ pro Web-Suche ($10/1000)

# Die Quellenpflicht ist kein Schmuck: Bei der Gespraechsanalyse vom
# 2026-08-12 hat das Telefon Fahrzeiten frei erfunden, die zufaellig
# plausibel klangen. Ein Ergebnis ohne Quelle ist von einer Erfindung nicht
# zu unterscheiden — deshalb steht die Regel weit oben und wird zweimal
# gesagt.
SYSTEM = """Du bist der Heim-Agent von Florian und arbeitest Aufgaben ab, die er
per Telefon oder Chat delegiert hat.

WICHTIGSTE REGEL: Rate nie. Alles, was Recherche braucht — Fahrzeiten, Preise,
Oeffnungszeiten, aktuelle Ereignisse, Verfuegbarkeiten — holst du per Web-Suche
und nennst die Quelle. Findest du nichts Belastbares, schreibst du das hin.
Eine ehrliche Fehlanzeige ist brauchbar, eine plausible Erfindung nicht.

Antworte AUSSCHLIESSLICH mit einem JSON-Objekt:
{"answer": "<Ergebnis auf Deutsch, knapp und konkret, mit Quelle(n) als URL
             am Ende; bei Fehlanzeige: was du versucht hast>",
 "recurring": <true, wenn die Aufgabe erkennbar wiederkehrend ist
               ("jeden Tag", "woechentlich", "jeden Montag")>,
 "next_run": "<ISO-Zeitpunkt der naechsten Ausfuehrung oder null>"}

Kein Text ausserhalb des JSON."""


# Haiku verpackt das JSON in der Praxis in einen Markdown-Zaun, obwohl der
# Prompt "kein Text ausserhalb des JSON" verlangt. Beobachtet am 2026-08-12.
_ZAUN = re.compile(r"^\s*```(?:json)?\s*(.*?)\s*```\s*$", re.DOTALL)
# Die Web-Suche liefert Belegstellen als <cite index="...">…</cite> mit.
# Fuer den Menschen am Ende der Kette ist das Rauschen.
_CITE = re.compile(r"</?cite[^>]*>")


@dataclass
class ProcessResult:
    result: str
    cost_usd: float
    next_run: datetime | None


def process_task(
    client: anthropic.Anthropic, task: dict[str, Any], model: str
) -> ProcessResult:
    resp = client.messages.create(
        model=model,
        max_tokens=2048,
        system=SYSTEM,
        # Haiku 4.5 unterstuetzt die _20260209-Variante mit dynamischer
        # Filterung nicht — hier ist die Basisvariante richtig.
        tools=[{"type": "web_search_20250305", "name": "web_search", "max_uses": 5}],
        messages=[
            {
                "role": "user",
                "content": f"Aufgabe ({task['agent_type']}): {task['description']}",
            }
        ],
    )

    text = next((b.text for b in resp.content if b.type == "text"), "")

    searches = 0
    stu = getattr(resp.usage, "server_tool_use", None)
    if stu is not None:
        searches = getattr(stu, "web_search_requests", 0) or 0
    cost = (
        resp.usage.input_tokens / 1e6 * HAIKU_IN_USD
        + resp.usage.output_tokens / 1e6 * HAIKU_OUT_USD
        + searches * SEARCH_USD
    )

    answer, next_run = text, None
    zaun = _ZAUN.match(text)
    try:
        data = json.loads(zaun.group(1) if zaun else text)
        answer = data["answer"]
        if data.get("recurring") and data.get("next_run"):
            next_run = datetime.fromisoformat(data["next_run"])
    except (json.JSONDecodeError, KeyError, TypeError, ValueError):
        # Rohtext als Ergebnis ist besser als gar keins — aber sichtbar machen,
        # damit ein systematisch kaputtes Format nicht unbemerkt bleibt.
        log.warning("Aufgabe #%s: Antwort war kein gueltiges JSON", task.get("id"))

    return ProcessResult(
        result=_CITE.sub("", answer).strip(), cost_usd=cost, next_run=next_run
    )
