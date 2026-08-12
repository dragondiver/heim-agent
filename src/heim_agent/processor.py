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

# Obergrenze fuer pause_turn-Fortsetzungen, damit ein Modell, das nie fertig
# wird, keine Endlosschleife (und keine unbegrenzten Kosten) ausloest.
MAX_CONTINUATIONS = 5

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
_ZAUN = re.compile(r"```(?:json)?\s*(.*?)\s*```", re.DOTALL)
# Die Web-Suche liefert Belegstellen als <cite index="...">…</cite> mit.
# Fuer den Menschen am Ende der Kette ist das Rauschen.
_CITE = re.compile(r"</?cite[^>]*>")


@dataclass
class ProcessResult:
    result: str
    cost_usd: float
    next_run: datetime | None


def _parse_json(text: str) -> Any:
    """Das JSON-Objekt aus einem Textblock, oder None.

    Drei Formen kommen real vor: reines JSON, ein Block der komplett aus
    einem Codezaun besteht, und — bei Aufgabe #11 beobachtet — Prosa mit
    einem eingebetteten Zaun. Deshalb erst die Zaeune von hinten, dann der
    ganze Text.
    """
    for kandidat in reversed(_ZAUN.findall(text)):
        try:
            return json.loads(kandidat)
        except (json.JSONDecodeError, TypeError, ValueError):
            continue
    try:
        return json.loads(text)
    except (json.JSONDecodeError, TypeError, ValueError):
        return None


def _pick_answer(texts: list[str]) -> str:
    """Aus allen Textbloecken den mit der eigentlichen Antwort waehlen.

    Bei serverseitiger Web-Suche steht vorne eine Ankuendigung ("Ich
    recherchiere ...") und erst hinter den Suchbloecken das Ergebnis. Der
    erste Textblock ist also fast immer der falsche — real beobachtet an den
    Aufgaben #10 und #11. Deshalb von hinten: der letzte Block, der sich als
    JSON lesen laesst; sonst schlicht der letzte.
    """
    for text in reversed(texts):
        if _parse_json(text) is not None:
            return text
    return texts[-1] if texts else ""


def process_task(
    client: anthropic.Anthropic, task: dict[str, Any], model: str
) -> ProcessResult:
    messages: list[dict[str, Any]] = [
        {
            "role": "user",
            "content": f"Aufgabe ({task['agent_type']}): {task['description']}",
        }
    ]

    texts: list[str] = []
    in_tokens = out_tokens = searches = 0

    # Erreicht die serverseitige Suchschleife ihr Iterationslimit, endet die
    # Antwort mit stop_reason "pause_turn" und muss fortgesetzt werden: bisherige
    # Assistant-Antwort anhaengen und erneut anfragen. Ohne das bleibt als
    # Ergebnis nur die Ankuendigung stehen.
    for _ in range(MAX_CONTINUATIONS + 1):
        resp = client.messages.create(
            model=model,
            max_tokens=2048,
            system=SYSTEM,
            # Haiku 4.5 unterstuetzt die _20260209-Variante mit dynamischer
            # Filterung nicht — hier ist die Basisvariante richtig.
            tools=[{"type": "web_search_20250305", "name": "web_search", "max_uses": 5}],
            messages=messages,
        )

        texts.extend(b.text for b in resp.content if b.type == "text")

        # Kosten jedes Durchgangs zaehlen, nicht nur die des letzten.
        in_tokens += resp.usage.input_tokens
        out_tokens += resp.usage.output_tokens
        stu = getattr(resp.usage, "server_tool_use", None)
        if stu is not None:
            searches += getattr(stu, "web_search_requests", 0) or 0

        if getattr(resp, "stop_reason", None) != "pause_turn":
            break

        messages = [*messages, {"role": "assistant", "content": resp.content}]
    else:
        log.warning(
            "Aufgabe #%s: nach %s Fortsetzungen immer noch pausiert — abgebrochen",
            task.get("id"),
            MAX_CONTINUATIONS,
        )

    text = _pick_answer(texts)

    cost = (
        in_tokens / 1e6 * HAIKU_IN_USD
        + out_tokens / 1e6 * HAIKU_OUT_USD
        + searches * SEARCH_USD
    )

    answer, next_run = text, None
    try:
        data = _parse_json(text)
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
