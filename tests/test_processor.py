import json
from datetime import datetime
from unittest.mock import MagicMock

from heim_agent.processor import (
    HAIKU_IN_USD,
    HAIKU_OUT_USD,
    MAX_CONTINUATIONS,
    SEARCH_USD,
    process_task,
)


def _block(type_: str, text: str | None = None):
    """Ein Antwort-Block. Nur type="text" traegt ueberhaupt .text."""
    block = MagicMock()
    block.type = type_
    if text is not None:
        block.text = text
    return block


def _response(blocks, input_tokens=1000, output_tokens=200, searches=0, stop_reason="end_turn"):
    resp = MagicMock()
    resp.content = blocks
    resp.stop_reason = stop_reason
    resp.usage.input_tokens = input_tokens
    resp.usage.output_tokens = output_tokens
    resp.usage.server_tool_use = MagicMock(web_search_requests=searches)
    return resp


def _mock_client(
    text: str | None = None,
    input_tokens=1000,
    output_tokens=200,
    searches=0,
    *,
    responses=None,
    repeat=None,
):
    """Client-Mock. Entweder ein einzelner Text, eine Liste von Antworten
    (nacheinander) oder eine Antwort, die endlos wiederholt wird (repeat)."""
    client = MagicMock()
    if repeat is not None:
        client.messages.create.return_value = repeat
    elif responses is not None:
        if len(responses) == 1:
            client.messages.create.return_value = responses[0]
        else:
            client.messages.create.side_effect = list(responses)
    else:
        client.messages.create.return_value = _response(
            [_block("text", text)], input_tokens, output_tokens, searches
        )
    return client


def _task(**kw):
    base = {"id": 1, "description": "Fahrzeit?", "agent_type": "research"}
    base.update(kw)
    return base


def test_einfache_aufgabe():
    payload = json.dumps(
        {"answer": "Etwa 25 Minuten über die A81.", "recurring": False, "next_run": None}
    )
    out = process_task(_mock_client(payload), _task(), model="claude-haiku-4-5")
    assert out.result == "Etwa 25 Minuten über die A81."
    assert out.next_run is None
    erwartet = 1000 / 1e6 * HAIKU_IN_USD + 200 / 1e6 * HAIKU_OUT_USD
    assert abs(out.cost_usd - erwartet) < 1e-9


def test_wiederkehrende_aufgabe_liefert_next_run():
    payload = json.dumps(
        {
            "answer": "Nachrichten: ...",
            "recurring": True,
            "next_run": "2026-08-13T06:00:00+00:00",
        }
    )
    out = process_task(
        _mock_client(payload, searches=2),
        _task(id=2, description="jeden Tag News"),
        model="claude-haiku-4-5",
    )
    assert out.next_run == datetime.fromisoformat("2026-08-13T06:00:00+00:00")
    assert out.cost_usd > 2 * SEARCH_USD  # Web-Suchen eingepreist


def test_kaputtes_json_faellt_auf_rohtext_zurueck():
    out = process_task(_mock_client("kein json"), _task(id=3), model="claude-haiku-4-5")
    assert out.result == "kein json"
    assert out.next_run is None


def test_recurring_ohne_next_run_bleibt_einmalig():
    payload = json.dumps({"answer": "ok", "recurring": True, "next_run": None})
    out = process_task(_mock_client(payload), _task(id=4), model="claude-haiku-4-5")
    assert out.next_run is None


def test_json_im_markdown_zaun():
    """Haiku verpackt die Antwort real in ```json — das muss durchgehen."""
    payload = (
        '```json\n{"answer": "19 Minuten. Quelle: rome2rio.com", '
        '"recurring": false, "next_run": null}\n```'
    )
    out = process_task(_mock_client(payload), _task(id=6), model="claude-haiku-4-5")
    assert out.result == "19 Minuten. Quelle: rome2rio.com"


def test_cite_tags_werden_entfernt():
    """Web-Suche liefert <cite>-Markup mit; das gehoert nicht ins Ergebnis."""
    payload = json.dumps(
        {
            "answer": '<cite index="10-2">19 Minuten bei 18,6 km</cite>. Quelle: rome2rio.com',
            "recurring": False,
            "next_run": None,
        }
    )
    out = process_task(_mock_client(payload), _task(id=7), model="claude-haiku-4-5")
    assert out.result == "19 Minuten bei 18,6 km. Quelle: rome2rio.com"
    assert "<cite" not in out.result


def test_letzter_textblock_gewinnt_bei_web_suche():
    """Bei serverseitiger Suche steht vorne eine Ankuendigung, hinten die Antwort.

    Real beobachtet an Aufgabe #11: als Ergebnis landete die Ankuendigung
    ("Ich recherchiere den Abfuhrkalender ...") statt der Antwort.
    """
    payload = json.dumps(
        {
            "answer": "Biotonne: alle 14 Tage, naechste am 14.08.",
            "recurring": False,
            "next_run": None,
        }
    )
    client = _mock_client(
        responses=[
            _response(
                [
                    _block("text", "Ich recherchiere den Abfuhrkalender für die Biotonne."),
                    _block("server_tool_use"),
                    _block("web_search_tool_result"),
                    _block("text", payload),
                ],
                searches=1,
            )
        ]
    )
    out = process_task(client, _task(id=11), model="claude-haiku-4-5")
    assert out.result == "Biotonne: alle 14 Tage, naechste am 14.08."


def test_json_zaun_mitten_im_fliesstext():
    """Real beobachtet: Haiku schreibt Prosa UND den JSON-Zaun in denselben Block.

    Aufgabe #11 lieferte dadurch Fliesstext plus rohes JSON als "Ergebnis".
    """
    payload = (
        "**Fehlanzeige:** Die Termine sind strassenspezifisch.\n\n"
        '```json\n{"answer": "Termine nur personalisiert bei der AVL abrufbar.", '
        '"recurring": false, "next_run": null}\n```'
    )
    out = process_task(_mock_client(payload), _task(id=14), model="claude-haiku-4-5")
    assert out.result == "Termine nur personalisiert bei der AVL abrufbar."


def test_pause_turn_wird_fortgesetzt_und_kosten_summiert():
    """pause_turn = Iterationslimit der Suchschleife; die Antwort muss weitergehen."""
    payload = json.dumps({"answer": "Fertig.", "recurring": False, "next_run": None})
    client = _mock_client(
        responses=[
            _response(
                [_block("text", "Ich suche weiter."), _block("server_tool_use")],
                input_tokens=1000,
                output_tokens=200,
                searches=2,
                stop_reason="pause_turn",
            ),
            _response(
                [_block("text", payload)],
                input_tokens=1500,
                output_tokens=300,
                searches=1,
                stop_reason="end_turn",
            ),
        ]
    )
    out = process_task(client, _task(id=12), model="claude-haiku-4-5")

    assert out.result == "Fertig."
    assert client.messages.create.call_count == 2
    # Die Fortsetzung muss die bisherige Assistant-Antwort mitschicken.
    zweiter_aufruf = client.messages.create.call_args_list[1]
    rollen = [m["role"] for m in zweiter_aufruf.kwargs["messages"]]
    assert rollen == ["user", "assistant"]
    # Kosten beider Durchgaenge, inklusive aller Web-Suchen.
    erwartet = 2500 / 1e6 * HAIKU_IN_USD + 500 / 1e6 * HAIKU_OUT_USD + 3 * SEARCH_USD
    assert abs(out.cost_usd - erwartet) < 1e-9


def test_pause_turn_fortsetzungslimit_greift():
    """Ein Modell, das nie fertig wird, darf keine Endlosschleife ausloesen."""
    dauerpause = _response(
        [_block("text", "Ich suche noch.")],
        input_tokens=100,
        output_tokens=10,
        stop_reason="pause_turn",
    )
    client = _mock_client(repeat=dauerpause)
    out = process_task(client, _task(id=13), model="claude-haiku-4-5")

    # Erstaufruf + MAX_CONTINUATIONS Fortsetzungen, dann Schluss.
    assert client.messages.create.call_count == 1 + MAX_CONTINUATIONS
    assert out.result == "Ich suche noch."


def test_fehlendes_server_tool_use_feld():
    """Aeltere/andere Antwortformen duerfen die Kostenrechnung nicht sprengen."""
    client = _mock_client(json.dumps({"answer": "ok", "recurring": False, "next_run": None}))
    del client.messages.create.return_value.usage.server_tool_use
    out = process_task(client, _task(id=5), model="claude-haiku-4-5")
    assert out.result == "ok"
    assert out.cost_usd > 0
