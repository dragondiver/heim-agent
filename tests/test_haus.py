import json
import logging
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer

import pytest

from heim_agent import haus


class FakeHa(BaseHTTPRequestHandler):
    zustaende: dict = {}
    aufrufe: list = []
    status: int = 200

    def log_message(self, *a):
        pass

    def _antwort(self, code, obj):
        body = json.dumps(obj).encode()
        self.send_response(code)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):
        FakeHa.aufrufe.append(("GET", self.path, None, self.headers.get("Authorization")))
        eid = self.path.removeprefix("/api/states/")
        if FakeHa.status != 200:
            return self._antwort(FakeHa.status, {})
        if eid in FakeHa.zustaende:
            return self._antwort(200, FakeHa.zustaende[eid])
        self._antwort(404, {"message": "Entity not found"})

    def do_POST(self):
        n = int(self.headers.get("Content-Length", 0))
        body = json.loads(self.rfile.read(n) or b"null")
        FakeHa.aufrufe.append(("POST", self.path, body, self.headers.get("Authorization")))
        self._antwort(FakeHa.status, [])


@pytest.fixture
def ha(monkeypatch):
    FakeHa.zustaende = {
        "cover.wohnzimmer_jalousie_links": {
            "state": "open",
            "attributes": {"current_position": 100},
        },
        "switch.buro_steckdose_buro_steckdose_2": {"state": "off", "attributes": {}},
    }
    FakeHa.aufrufe = []
    FakeHa.status = 200
    server = HTTPServer(("127.0.0.1", 0), FakeHa)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    monkeypatch.setenv("HA_URL", f"http://127.0.0.1:{server.server_port}")
    monkeypatch.setenv("HA_TOKEN", "geheim-token")
    yield FakeHa
    server.shutdown()


JAL = "cover.wohnzimmer_jalousie_links"
STECKDOSE = "switch.buro_steckdose_buro_steckdose_2"


def posts(ha):
    return [(p, b) for m, p, b, _ in ha.aufrufe if m == "POST"]


def test_schliessen_ruft_close_cover(ha):
    out = haus.haus_schalten(JAL, "close")
    assert "ausgeloest" in out
    assert posts(ha) == [("/api/services/cover/close_cover", {"entity_id": JAL})]
    assert ha.aufrufe[0][3] == "Bearer geheim-token"


def test_position_setzt_set_cover_position(ha):
    haus.haus_schalten(JAL, "position", 40)
    assert posts(ha) == [
        ("/api/services/cover/set_cover_position", {"entity_id": JAL, "position": 40})
    ]


@pytest.mark.parametrize("pos", [-1, 101])
def test_position_ausserhalb_wird_abgewiesen(ha, pos):
    assert "zwischen 0 und 100" in haus.haus_schalten(JAL, "position", pos)
    assert ha.aufrufe == []


@pytest.mark.parametrize("pos", [True, False, 50.5, "50"])
def test_position_bool_und_nichtganzzahl_werden_abgewiesen(ha, pos):
    assert "zwischen 0 und 100" in haus.haus_schalten(JAL, "position", pos)
    assert ha.aufrufe == []


@pytest.mark.parametrize(
    "eid",
    [
        "COVER.WOHNZIMMER_JALOUSIE_LINKS",
        "cover.wohnzimmer_jalousie_links ",
        "cover.x/../y",
        "cover.wohnzimmer jalousie links",
        "cover.wohnzimmer_jalousie_links\nINFO fake",
    ],
)
def test_manipulierte_entity_ids_rufen_ha_nicht_auf(ha, eid, caplog):
    with caplog.at_level(logging.INFO, logger="home-mcp.haus"):
        assert "nicht freigegeben" in haus.haus_schalten(eid, "close")
        assert "nicht freigegeben" in haus.haus_zustand(eid)
    assert ha.aufrufe == []
    # Das Log bekommt keine zweite Zeile durch einen Zeilenumbruch in der ID.
    assert all("\n" not in r.getMessage() for r in caplog.records)


def test_steckdose_on_off_ruft_switch_dienst(ha):
    haus.haus_schalten(STECKDOSE, "on")
    haus.haus_schalten(STECKDOSE, "off")
    assert [p for p, _ in posts(ha)] == [
        "/api/services/switch/turn_on",
        "/api/services/switch/turn_off",
    ]


def test_unbekannte_entitaet_wird_abgewiesen_ohne_ha_aufruf(ha):
    out = haus.haus_schalten("lock.haustuer", "open")
    assert "nicht freigegeben" in out
    assert ha.aufrufe == []


def test_bekannte_domain_aber_nicht_gelistet_wird_abgewiesen(ha):
    assert "nicht freigegeben" in haus.haus_schalten("switch.irgendwas", "on")
    assert ha.aufrufe == []


def test_nicht_erlaubte_aktion_wird_abgewiesen(ha):
    out = haus.haus_schalten(STECKDOSE, "open")
    assert "nicht freigegeben" in out
    assert ha.aufrufe == []


def test_unbekannte_aktion_wird_abgewiesen(ha):
    assert "nicht freigegeben" in haus.haus_schalten(JAL, "reload")
    assert ha.aufrufe == []


def test_ha_fehler_wird_sauber_gemeldet_ohne_token(ha):
    ha.status = 500
    out = haus.haus_schalten(JAL, "open")
    assert "nicht geschaltet" in out and "500" in out
    assert "geheim-token" not in out


def test_ha_nicht_erreichbar(monkeypatch):
    monkeypatch.setenv("HA_URL", "http://127.0.0.1:1")
    monkeypatch.setenv("HA_TOKEN", "t")
    out = haus.haus_schalten(JAL, "open")
    assert "nicht geschaltet" in out and "nicht erreichbar" in out


def test_ohne_ha_konfiguration(monkeypatch):
    monkeypatch.delenv("HA_URL", raising=False)
    monkeypatch.delenv("HA_TOKEN", raising=False)
    assert "nicht eingerichtet" in haus.haus_schalten(JAL, "open")
    assert "nicht eingerichtet" in haus.haus_zustand()


def test_zustand_listet_alle_freigegebenen(ha):
    out = haus.haus_zustand()
    assert f"{JAL} (Jalousie links (Wohnzimmer)): open, Position 100" in out
    assert f"{STECKDOSE} (Steckdose 2 (Buero)): off" in out
    # eine freigegebene Entitaet, die HA nicht kennt, bricht die Liste nicht
    assert "nicht lesbar" in out
    assert {p for m, p, _, _ in ha.aufrufe} <= {f"/api/states/{e}" for e in haus.FREIGABE}


def test_zustand_einzeln_und_unbekannt(ha):
    assert "open" in haus.haus_zustand(JAL)
    assert len(ha.aufrufe) == 1
    ha.aufrufe.clear()
    assert "nicht freigegeben" in haus.haus_zustand("sensor.kostal_power")
    assert ha.aufrufe == []


def test_schalten_wird_geloggt(ha, caplog):
    with caplog.at_level(logging.INFO, logger="home-mcp.haus"):
        haus.haus_schalten(JAL, "close")
        haus.haus_schalten("lock.haustuer", "open")
    text = caplog.text
    assert f"entity='{JAL}' aktion='close'" in text and "ausgeloest" in text
    assert "entity='lock.haustuer'" in text and "nicht freigegeben" in text
    assert "geheim-token" not in text


def test_mitgelieferte_freigabe_ist_gueltig_und_ohne_fremde_domains():
    assert haus.FREIGABE
    assert {e.partition(".")[0] for e in haus.FREIGABE} <= {"cover", "light", "switch"}


@pytest.mark.parametrize(
    "toml",
    [
        '[[entity]]\nid = "lock.tuer"\naktionen = ["open"]\n',
        '[[entity]]\nid = "switch.x"\naktionen = ["open"]\n',
        '[[entity]]\nid = "switch.x"\naktionen = []\n',
        '[[entity]]\nid = "switch.x"\naktionen = ["on"]\n[[entity]]\nid = "switch.x"\naktionen = ["on"]\n',
        "kaputt = [",
    ],
)
def test_kaputte_freigabe_wird_beim_laden_abgelehnt(tmp_path, toml):
    p = tmp_path / "f.toml"
    p.write_text(toml)
    with pytest.raises(haus.FreigabeFehler):
        haus.freigabe_laden(p)
