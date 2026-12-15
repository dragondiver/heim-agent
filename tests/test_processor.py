import json
from datetime import datetime
from unittest.mock import MagicMock

import pytest
from anthropic.types import (
    CitationsWebSearchResultLocation,
    Message,
    ServerToolUsage,
    ServerToolUseBlock,
    TextBlock,
    Usage,
    WebSearchResultBlock,
    WebSearchToolResultBlock,
)

from heim_agent.processor import (
    HAIKU_IN_USD,
    HAIKU_LONG_IN_USD,
    HAIKU_LONG_OUT_USD,
    HAIKU_OUT_USD,
    MAX_CONTINUATIONS,
    SEARCH_USD,
    Verweigert,
    process_task,
    pruefe_links,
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
    out = process_task(_mock_client(payload), _task(), model="claude-haiku-5-5")
    assert out.result == "Etwa 25 Minuten über die A81."
    assert out.next_run is None
    erwartet = 1000 / 1e6 * HAIKU_IN_USD + 200 / 1e6 * HAIKU_OUT_USD
    assert abs(out.cost_usd - erwartet) < 1e-9


def _nutzertext_des_aufrufs(client):
    return client.messages.create.call_args.kwargs["messages"][0]["content"]


def test_folgeaufgabe_bekommt_bisheriges_ergebnis_im_prompt():
    payload = json.dumps({"answer": "ok", "recurring": False, "next_run": None})
    client = _mock_client(payload)
    task = _task(payload_json={"vorgaenger_id": 5, "bisheriges_ergebnis": "Liste A, B, C"})
    process_task(client, task, model="claude-haiku-5-5")
    text = _nutzertext_des_aufrufs(client)
    assert text.startswith("Aufgabe (research): Fahrzeit?")
    assert "Bisheriges Ergebnis" in text and "Liste A, B, C" in text


def test_aufgabe_ohne_bisheriges_ergebnis_hat_den_alten_prompt():
    payload = json.dumps({"answer": "ok", "recurring": False, "next_run": None})
    for task in (_task(), _task(payload_json=None), _task(payload_json={"session_id": 1})):
        client = _mock_client(payload)
        process_task(client, task, model="claude-haiku-5-5")
        assert _nutzertext_des_aufrufs(client) == "Aufgabe (research): Fahrzeit?"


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
        model="claude-haiku-5-5",
    )
    assert out.next_run == datetime.fromisoformat("2026-08-13T06:00:00+00:00")
    assert out.cost_usd > 2 * SEARCH_USD  # Web-Suchen eingepreist


def test_kaputtes_json_faellt_auf_rohtext_zurueck():
    out = process_task(_mock_client("kein json"), _task(id=3), model="claude-haiku-5-5")
    assert out.result == "kein json"
    assert out.next_run is None


def test_recurring_ohne_next_run_bleibt_einmalig():
    payload = json.dumps({"answer": "ok", "recurring": True, "next_run": None})
    out = process_task(_mock_client(payload), _task(id=4), model="claude-haiku-5-5")
    assert out.next_run is None


def test_json_im_markdown_zaun():
    """Haiku verpackt die Antwort real in ```json — das muss durchgehen."""
    payload = (
        '```json\n{"answer": "19 Minuten. Quelle: rome2rio.com", '
        '"recurring": false, "next_run": null}\n```'
    )
    out = process_task(_mock_client(payload), _task(id=6), model="claude-haiku-5-5")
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
    out = process_task(_mock_client(payload), _task(id=7), model="claude-haiku-5-5")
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
    out = process_task(client, _task(id=11), model="claude-haiku-5-5")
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
    out = process_task(_mock_client(payload), _task(id=14), model="claude-haiku-5-5")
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
    out = process_task(client, _task(id=12), model="claude-haiku-5-5")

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
    out = process_task(client, _task(id=13), model="claude-haiku-5-5")

    # Erstaufruf + MAX_CONTINUATIONS Fortsetzungen, dann Schluss.
    assert client.messages.create.call_count == 1 + MAX_CONTINUATIONS
    assert out.result == "Ich suche noch."


def test_fehlendes_server_tool_use_feld():
    """Aeltere/andere Antwortformen duerfen die Kostenrechnung nicht sprengen."""
    client = _mock_client(json.dumps({"answer": "ok", "recurring": False, "next_run": None}))
    del client.messages.create.return_value.usage.server_tool_use
    out = process_task(client, _task(id=5), model="claude-haiku-5-5")
    assert out.result == "ok"
    assert out.cost_usd > 0


# --- Link-Check (#65) ---------------------------------------------------------
#
# Eine praeparierte Seite in den Suchergebnissen kann das Modell anweisen, einen
# fremden Link in die Antwort zu schreiben. Deshalb duerfen in der Antwort nur
# URLs stehen, die die Web-Suche tatsaechlich als Treffer geliefert hat.


def test_linkcheck_treffer_url_bleibt():
    treffer = {"https://www.vvs.de/fahrplan"}
    text = "Abfahrt 7:12. Quelle: https://www.vvs.de/fahrplan"
    assert pruefe_links(text, treffer) == text


def test_linkcheck_treffer_url_mit_satzzeichen_dahinter():
    treffer = {"https://www.vvs.de/fahrplan/"}
    for text in (
        "Siehe https://www.vvs.de/fahrplan.",
        "Siehe https://www.vvs.de/fahrplan, dort steht es.",
        "(Quelle: https://www.vvs.de/fahrplan)",
        "Siehe https://www.vvs.de/fahrplan/!",
    ):
        assert pruefe_links(text, treffer) == text


def test_linkcheck_klammer_in_der_url_bleibt():
    treffer = {"https://de.wikipedia.org/wiki/Neckar_(Fluss)"}
    text = "Quelle: https://de.wikipedia.org/wiki/Neckar_(Fluss)"
    assert pruefe_links(text, treffer) == text


def test_linkcheck_fremde_url_wird_ersetzt():
    treffer = {"https://www.vvs.de/fahrplan"}
    text = "Jetzt bestaetigen: https://vvs-login.example.com/konto."
    assert pruefe_links(text, treffer) == "Jetzt bestaetigen: [Link entfernt]."


def test_linkcheck_nicht_domainbasiert():
    """Gleiche Domain, anderer Pfad ist trotzdem fremd."""
    treffer = {"https://www.vvs.de/fahrplan"}
    text = "Hier: https://www.vvs.de/redirect?to=https://boese.example"
    assert pruefe_links(text, treffer) == "Hier: [Link entfernt]"


def test_linkcheck_www_ohne_schema_wird_geprueft():
    treffer = {"https://www.vvs.de/fahrplan"}
    assert pruefe_links("Siehe www.vvs.de/fahrplan.", treffer) == "Siehe www.vvs.de/fahrplan."
    assert pruefe_links("Siehe www.boese.example/x.", treffer) == "Siehe [Link entfernt]."


def test_linkcheck_gemischter_text():
    treffer = {"https://www.vvs.de/fahrplan", "https://www.bahn.de/info"}
    text = (
        "Abfahrt 7:12 (https://www.vvs.de/fahrplan). Stoerung: https://boese.example/a, "
        "Details: https://www.bahn.de/info/ und [hier](https://phish.example/b)."
    )
    assert pruefe_links(text, treffer) == (
        "Abfahrt 7:12 (https://www.vvs.de/fahrplan). Stoerung: [Link entfernt], "
        "Details: https://www.bahn.de/info/ und [hier]([Link entfernt])."
    )


def test_linkcheck_ohne_treffer_werden_alle_urls_entfernt():
    text = "Nichts gefunden. Versucht: https://www.vvs.de und http://bahn.de/x."
    assert pruefe_links(text, set()) == (
        "Nichts gefunden. Versucht: [Link entfernt] und [Link entfernt]."
    )


def test_linkcheck_text_ohne_urls_bleibt_unveraendert():
    text = "19 Minuten. Quelle: rome2rio.com"
    assert pruefe_links(text, set()) == text


def _echte_suchantwort(answer_json: str) -> Message:
    """Antwort im Format der installierten SDK-Version, mit echtem
    web_search_tool_result-Block — kein MagicMock, damit ein geaendertes
    Antwortformat hier auffaellt."""
    return Message(
        id="msg_test",
        type="message",
        role="assistant",
        model="claude-haiku-5-5",
        stop_reason="end_turn",
        stop_sequence=None,
        content=[
            TextBlock(type="text", text="Ich recherchiere die Abfahrtszeiten."),
            ServerToolUseBlock(
                type="server_tool_use",
                id="srvtoolu_1",
                name="web_search",
                input={"query": "VVS Abfahrt"},
            ),
            WebSearchToolResultBlock(
                type="web_search_tool_result",
                tool_use_id="srvtoolu_1",
                content=[
                    WebSearchResultBlock(
                        type="web_search_result",
                        url="https://www.vvs.de/fahrplan",
                        title="VVS Fahrplan",
                        encrypted_content="xyz",
                        page_age=None,
                    )
                ],
            ),
            TextBlock(type="text", text=answer_json),
        ],
        usage=Usage(
            input_tokens=1000,
            output_tokens=200,
            server_tool_use=ServerToolUsage(web_search_requests=1, web_fetch_requests=0),
        ),
    )


def test_process_task_entfernt_fremde_links():
    payload = json.dumps(
        {
            "answer": "Abfahrt 7:12. Quelle: https://www.vvs.de/fahrplan. "
            "Bitte bestaetigen unter https://vvs-login.example.com/konto",
            "recurring": False,
            "next_run": None,
        }
    )
    client = _mock_client(responses=[_echte_suchantwort(payload)])
    out = process_task(client, _task(id=65), model="claude-haiku-5-5")
    assert out.result == (
        "Abfahrt 7:12. Quelle: https://www.vvs.de/fahrplan. Bitte bestaetigen unter [Link entfernt]"
    )


def test_process_task_sammelt_treffer_ueber_alle_runden():
    """Treffer aus einer pause_turn-Runde zaehlen auch fuer die Schlussantwort."""
    erste = _echte_suchantwort("{}")
    erste.stop_reason = "pause_turn"
    payload = json.dumps(
        {
            "answer": "Quelle: https://www.vvs.de/fahrplan und https://fremd.example/",
            "recurring": False,
            "next_run": None,
        }
    )
    client = _mock_client(responses=[erste, _response([_block("text", payload)])])
    out = process_task(client, _task(id=66), model="claude-haiku-5-5")
    assert out.result == "Quelle: https://www.vvs.de/fahrplan und [Link entfernt]"


def test_process_task_citation_url_zaehlt_als_treffer():
    payload = json.dumps(
        {"answer": "Quelle: https://www.bahn.de/info", "recurring": False, "next_run": None}
    )
    antwort = TextBlock(
        type="text",
        text=payload,
        citations=[
            CitationsWebSearchResultLocation(
                type="web_search_result_location",
                url="https://www.bahn.de/info",
                title="Bahn",
                cited_text="...",
                encrypted_index="abc",
            )
        ],
    )
    client = _mock_client(responses=[_response([antwort])])
    out = process_task(client, _task(id=67), model="claude-haiku-5-5")
    assert out.result == "Quelle: https://www.bahn.de/info"


def test_preise_haiku_5_5():
    """Haiku 5.5 bis und ueber 100K Prompt-Token, Web-Suche $10/1000 (Pricing-Seite, 05.12.2026)."""
    assert HAIKU_IN_USD == 0.10
    assert HAIKU_OUT_USD == 0.50
    assert HAIKU_LONG_IN_USD == 0.50
    assert HAIKU_LONG_OUT_USD == 2.50
    assert SEARCH_USD == 0.01


def test_thinking_wird_ausdruecklich_abgeschaltet():
    """Haiku 5.5 denkt ohne Angabe adaptiv mit — entschieden ist "aus" (#92)."""
    payload = json.dumps({"answer": "ok", "recurring": False, "next_run": None})
    client = _mock_client(payload)
    process_task(client, _task(id=92), model="claude-haiku-5-5")
    assert client.messages.create.call_args.kwargs["thinking"] == {"type": "disabled"}


def test_refusal_wird_laut():
    """Eine Verweigerung hat bei Haiku 5.5 kein Fallback. Sie darf nicht als
    leeres Ergebnis durchrutschen, sondern laeuft in den Fehlerweg des Workers."""
    resp = _response([], stop_reason="refusal")
    resp.stop_details = MagicMock(category="cyber")
    client = _mock_client(responses=[resp])
    with pytest.raises(Verweigert, match="cyber"):
        process_task(client, _task(id=93), model="claude-haiku-5-5")
    assert client.messages.create.call_count == 1


def _ein_text(input_tokens, output_tokens, stop_reason="end_turn"):
    payload = json.dumps({"answer": "ok", "recurring": False, "next_run": None})
    return _response(
        [_block("text", payload)],
        input_tokens=input_tokens,
        output_tokens=output_tokens,
        stop_reason=stop_reason,
    )


def test_kosten_ueber_100k_hoehere_stufe():
    client = _mock_client(responses=[_ein_text(150_000, 1_000)])
    out = process_task(client, _task(id=80), model="claude-haiku-5-5")
    erwartet = 150_000 / 1e6 * HAIKU_LONG_IN_USD + 1_000 / 1e6 * HAIKU_LONG_OUT_USD
    assert abs(out.cost_usd - erwartet) < 1e-9


def test_kosten_unter_100k_normale_stufe():
    client = _mock_client(responses=[_ein_text(50_000, 1_000)])
    out = process_task(client, _task(id=81), model="claude-haiku-5-5")
    erwartet = 50_000 / 1e6 * HAIKU_IN_USD + 1_000 / 1e6 * HAIKU_OUT_USD
    assert abs(out.cost_usd - erwartet) < 1e-9


def test_kosten_grenze_genau_100k_ist_normale_stufe():
    client = _mock_client(responses=[_ein_text(100_000, 1_000)])
    out = process_task(client, _task(id=82), model="claude-haiku-5-5")
    erwartet = 100_000 / 1e6 * HAIKU_IN_USD + 1_000 / 1e6 * HAIKU_OUT_USD
    assert abs(out.cost_usd - erwartet) < 1e-9


def test_kosten_je_fortsetzung_nur_lange_anfrage_teurer():
    """Zwei Durchgaenge: der erste unter, der zweite ueber der Grenze. Jeder
    zahlt seine eigene Stufe; die Summe der Token (130K) darf nicht reichen."""
    client = _mock_client(
        responses=[
            _ein_text(40_000, 500, stop_reason="pause_turn"),
            _ein_text(110_000, 2_000),
        ]
    )
    out = process_task(client, _task(id=83), model="claude-haiku-5-5")
    erwartet = (
        40_000 / 1e6 * HAIKU_IN_USD
        + 500 / 1e6 * HAIKU_OUT_USD
        + 110_000 / 1e6 * HAIKU_LONG_IN_USD
        + 2_000 / 1e6 * HAIKU_LONG_OUT_USD
    )
    assert abs(out.cost_usd - erwartet) < 1e-9
