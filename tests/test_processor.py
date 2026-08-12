import json
from datetime import datetime
from unittest.mock import MagicMock

from heim_agent.processor import HAIKU_IN_USD, HAIKU_OUT_USD, SEARCH_USD, process_task


def _mock_client(text: str, input_tokens=1000, output_tokens=200, searches=0):
    client = MagicMock()
    resp = MagicMock()
    block = MagicMock()
    block.type = "text"
    block.text = text
    resp.content = [block]
    resp.usage.input_tokens = input_tokens
    resp.usage.output_tokens = output_tokens
    resp.usage.server_tool_use = MagicMock(web_search_requests=searches)
    client.messages.create.return_value = resp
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


def test_fehlendes_server_tool_use_feld():
    """Aeltere/andere Antwortformen duerfen die Kostenrechnung nicht sprengen."""
    client = _mock_client(json.dumps({"answer": "ok", "recurring": False, "next_run": None}))
    del client.messages.create.return_value.usage.server_tool_use
    out = process_task(client, _task(id=5), model="claude-haiku-4-5")
    assert out.result == "ok"
    assert out.cost_usd > 0
