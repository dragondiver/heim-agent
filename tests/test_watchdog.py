"""Der Wächter meldet, was fehlt — nicht nur, was kaputtgeht.

Am 14.08. waren vier von fünf Fehlern stumm. Jeder einzelne wäre hier
aufgefallen: der Connector mit 404, der stehende Worker, das Ergebnis, das
nie ankam.
"""

import json
import urllib.error
import urllib.request
from typing import Any

import pytest

from heim_agent import queue, watchdog


@pytest.fixture
def mails(monkeypatch):
    class Kasten(list):
        def send(self, subject, body):
            self.append((subject, body))
            return True

    kasten = Kasten()
    monkeypatch.setattr(watchdog.notify, "send", kasten.send)
    return kasten


@pytest.fixture
def kein_mcp(monkeypatch):
    """Ohne Konfiguration prueft der Waechter keinen der beiden Connectoren.

    Beide MCP_*-Paare raeumen, sonst wuerde ein in der echten .env
    konfigurierter Sprachkurs-Connector Tests stoeren, die mit ihm gar
    nichts zu tun haben.
    """
    monkeypatch.delenv("MCP_PUBLIC_HOST", raising=False)
    monkeypatch.delenv("MCP_SECRET", raising=False)
    monkeypatch.delenv("SPRACHKURS_MCP_PUBLIC_HOST", raising=False)
    monkeypatch.delenv("SPRACHKURS_MCP_SECRET", raising=False)


def _puls(db, alter_minuten=0):
    db.execute(
        "INSERT INTO heartbeat (name, seen_at) VALUES ('worker', "
        "now() - make_interval(mins => %s)) "
        "ON CONFLICT (name) DO UPDATE SET seen_at = EXCLUDED.seen_at",
        (alter_minuten,),
    )
    db.commit()


# --- Puls -------------------------------------------------------------------


def test_frischer_puls_ist_kein_befund(db, kein_mcp):
    _puls(db, 1)
    assert watchdog.pruefe(db) == []


def test_stehender_worker_wird_gemeldet(db, kein_mcp):
    """Seit dem Routine-Trigger ist er der Taktgeber."""
    _puls(db, 30)
    marken = [m for m, _ in watchdog.pruefe(db)]
    assert marken == ["wd_puls"]


def test_gar_kein_puls_wird_gemeldet(db, kein_mcp):
    assert [m for m, _ in watchdog.pruefe(db)] == ["wd_puls"]


# --- MCP --------------------------------------------------------------------


@pytest.fixture
def mcp_env(monkeypatch):
    monkeypatch.setenv("MCP_PUBLIC_HOST", "raspi.example.ts.net")
    monkeypatch.setenv("MCP_SECRET", "geheim123")


def test_erreichbarer_connector_ist_kein_befund(db, monkeypatch, mcp_env):
    _puls(db, 1)

    class Antwort:
        status = 200

        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False

    monkeypatch.setattr(watchdog.urllib.request, "urlopen", lambda req, timeout=None: Antwort())
    assert watchdog.pruefe(db) == []


def test_404_am_connector_wird_gemeldet(db, monkeypatch, mcp_env):
    """Der Fall vom 14.08.: Pfad geaendert, Connector zeigt auf den alten."""
    _puls(db, 1)

    def fake(req, timeout=None):
        raise urllib.error.HTTPError(req.full_url, 404, "Not Found", {}, None)

    monkeypatch.setattr(watchdog.urllib.request, "urlopen", fake)
    befunde = dict(watchdog.pruefe(db))
    assert "wd_mcp" in befunde
    assert "404" in befunde["wd_mcp"]
    assert "MCP_SECRET" in befunde["wd_mcp"]


def test_connector_offline_wird_gemeldet(db, monkeypatch, mcp_env):
    _puls(db, 1)

    def fake(req, timeout=None):
        raise urllib.error.URLError("kein Netz")

    monkeypatch.setattr(watchdog.urllib.request, "urlopen", fake)
    assert "wd_mcp" in dict(watchdog.pruefe(db))


# --- Zweiter MCP-Probe (Sprachkurs) ------------------------------------------


@pytest.fixture
def sprachkurs_mcp_env(monkeypatch):
    monkeypatch.setenv("SPRACHKURS_MCP_PUBLIC_HOST", "raspi.example.ts.net")
    monkeypatch.setenv("SPRACHKURS_MCP_SECRET", "geheim456")


def test_ohne_sprachkurs_konfiguration_kein_befund(db, kein_mcp):
    """Nicht konfiguriert ist bei beiden Connectoren kein Ausfall."""
    _puls(db, 1)
    assert watchdog.pruefe(db) == []


def test_sprachkurs_mcp_404_wird_gemeldet(db, monkeypatch, kein_mcp, sprachkurs_mcp_env):
    _puls(db, 1)

    def fake(req, timeout=None):
        raise urllib.error.HTTPError(req.full_url, 404, "Not Found", {}, None)

    monkeypatch.setattr(watchdog.urllib.request, "urlopen", fake)
    befunde = dict(watchdog.pruefe(db))
    assert "wd_mcp_sprachkurs" in befunde
    assert "404" in befunde["wd_mcp_sprachkurs"]
    assert "SPRACHKURS_MCP_SECRET" in befunde["wd_mcp_sprachkurs"]


def test_beide_mcp_connectoren_werden_unabhaengig_geprueft(
    db, monkeypatch, mcp_env, sprachkurs_mcp_env
):
    """Ein toter Sprachkurs-Connector darf den Recherche-Connector nicht verdecken."""
    _puls(db, 1)

    def fake(req, timeout=None):
        if "geheim456" in req.full_url:
            raise urllib.error.HTTPError(req.full_url, 500, "Boom", {}, None)

        class Antwort:
            status = 200

            def __enter__(self):
                return self

            def __exit__(self, *a):
                return False

        return Antwort()

    monkeypatch.setattr(watchdog.urllib.request, "urlopen", fake)
    marken = [m for m, _ in watchdog.pruefe(db)]
    assert marken == ["wd_mcp_sprachkurs"]


# --- OAuth-Connectoren (#64) --------------------------------------------------

ISSUER = "https://zitadel.example.test"
HOST = "raspi.example.ts.net"


class _Antwort:
    def __init__(self, body: bytes = b"", status: int = 200):
        self.status = status
        self._body = body

    def read(self):
        return self._body

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False


def _oauth_fake(pfad, *, status=401, kopf=None, meta=None, meta_status=200):
    """Server, der OAuth verlangt. Gibt (fake, aufgerufene URLs) zurueck."""
    meta_url = f"https://{HOST}/.well-known/oauth-protected-resource{pfad}"
    kopf = f'Bearer error="invalid_token", resource_metadata="{meta_url}"' if kopf is None else kopf
    meta = {"resource": f"https://{HOST}{pfad}", "authorization_servers": [ISSUER + "/"]} | (
        meta or {}
    )
    urls = []

    def fake(req, timeout=None):
        urls.append((req.get_method(), req.full_url, req.headers.get("Authorization")))
        if req.full_url == f"https://{HOST}{pfad}":
            if status == 200:
                return _Antwort()
            h = {"WWW-Authenticate": kopf} if kopf else {}
            raise urllib.error.HTTPError(req.full_url, status, "x", h, None)
        if req.full_url == meta_url:
            if meta_status != 200:
                raise urllib.error.HTTPError(req.full_url, meta_status, "x", {}, None)
            return _Antwort(json.dumps(meta).encode())
        raise AssertionError(f"unerwartete URL {req.full_url}")

    return fake, urls


@pytest.fixture
def oauth_env(monkeypatch, kein_mcp):
    monkeypatch.setenv("MCP_PUBLIC_HOST", HOST)
    monkeypatch.setenv("OIDC_ISSUER", ISSUER)


def test_oauth_connector_in_ordnung(db, monkeypatch, oauth_env):
    _puls(db, 1)
    fake, urls = _oauth_fake("/mcp")
    monkeypatch.setattr(watchdog, "_oeffnen", fake)
    assert watchdog.pruefe(db) == []
    # ohne Token, und nie mit dem Secret-Pfad
    assert all(auth is None for _, _, auth in urls)
    assert [m for m, _, _ in urls] == ["POST", "GET"]


@pytest.mark.parametrize(
    "fehler, erwartet",
    [
        ({"status": 404}, "404"),
        ({"status": 200}, "ohne Token"),
        ({"kopf": 'Bearer realm="x"'}, "resource_metadata"),
        ({"meta_status": 404}, "Metadaten: Antwort 404"),
        ({"meta": {"authorization_servers": ["https://anderer.example.test"]}}, "Aussteller"),
        ({"meta": {"authorization_servers": []}}, "Aussteller"),
    ],
)
def test_oauth_connector_fehler(db, monkeypatch, oauth_env, fehler, erwartet):
    _puls(db, 1)
    fake, _ = _oauth_fake("/mcp", **fehler)
    monkeypatch.setattr(watchdog, "_oeffnen", fake)
    befunde = dict(watchdog.pruefe(db))
    assert erwartet in befunde["wd_mcp"]
    # im OAuth-Fall keine Hinweise mehr auf das Secret
    assert "SECRET" not in befunde["wd_mcp"]
    assert "geheim" not in befunde["wd_mcp"].lower()


def test_oauth_connector_nicht_erreichbar(db, monkeypatch, oauth_env):
    _puls(db, 1)

    def fake(req, timeout=None):
        raise urllib.error.URLError("kein Netz")

    monkeypatch.setattr(watchdog, "_oeffnen", fake)
    assert "nicht erreichbar" in dict(watchdog.pruefe(db))["wd_mcp"]


def test_oauth_metadaten_auf_fremdem_host_werden_nicht_abgerufen(db, monkeypatch, oauth_env):
    _puls(db, 1)
    fake, urls = _oauth_fake("/mcp", kopf='Bearer resource_metadata="https://boese.example.test/x"')
    monkeypatch.setattr(watchdog, "_oeffnen", fake)
    assert "anderen Host" in dict(watchdog.pruefe(db))["wd_mcp"]
    assert len(urls) == 1


def test_oauth_ohne_issuer_ist_nicht_konfiguriert(db, monkeypatch, oauth_env):
    """Host ohne Secret und ohne Aussteller: nichts zu pruefen, kein Alarm."""
    _puls(db, 1)
    monkeypatch.delenv("OIDC_ISSUER")
    monkeypatch.setattr(watchdog, "_oeffnen", lambda *a, **k: 1 / 0)
    assert watchdog.pruefe(db) == []


def test_sprachkurs_oauth_nutzt_den_oeffentlichen_pfad(db, monkeypatch, kein_mcp):
    _puls(db, 1)
    monkeypatch.setenv("SPRACHKURS_MCP_PUBLIC_HOST", HOST)
    monkeypatch.setenv("OIDC_ISSUER", ISSUER)
    fake, urls = _oauth_fake("/sprachkurs/mcp")
    monkeypatch.setattr(watchdog, "_oeffnen", fake)
    assert watchdog.pruefe(db) == []
    assert urls[0][1] == f"https://{HOST}/sprachkurs/mcp"


def test_sprachkurs_eigener_aussteller_hat_vorrang(db, monkeypatch, kein_mcp):
    """Solange home-mcp noch im Secret-Modus laeuft, darf OIDC_ISSUER in
    dessen .env nicht stehen. Der Waechter liest dann den eigenen Wert."""
    _puls(db, 1)
    monkeypatch.setenv("SPRACHKURS_MCP_PUBLIC_HOST", HOST)
    monkeypatch.setenv("SPRACHKURS_MCP_OIDC_ISSUER", ISSUER)
    monkeypatch.setenv("OIDC_ISSUER", "https://anderer.example.test")
    fake, _ = _oauth_fake("/sprachkurs/mcp")
    monkeypatch.setattr(watchdog, "_oeffnen", fake)
    assert watchdog.pruefe(db) == []


def _urls_sammeln(monkeypatch):
    urls = []

    def alt(req, timeout=None):
        urls.append(("secret", req.full_url))
        return _Antwort()

    fake, oauth_urls = _oauth_fake("/mcp")

    def neu(req, timeout=None):
        urls.append(("oauth", req.full_url))
        return fake(req, timeout)

    monkeypatch.setattr(watchdog.urllib.request, "urlopen", alt)
    monkeypatch.setattr(watchdog, "_oeffnen", neu)
    return urls


@pytest.mark.parametrize(
    "issuer, secret, erwartet",
    [
        (ISSUER, "", "oauth"),
        (ISSUER, "geheim123", "oauth"),  # OAuth gewinnt, wie im Server
        ("", "geheim123", "secret"),
        ("  ", "geheim123", "secret"),
        (ISSUER, "   ", "oauth"),
        ("", "", None),
        ("", "  ", None),
    ],
)
def test_home_connector_art_folgt_der_regel_des_servers(
    db, monkeypatch, kein_mcp, issuer, secret, erwartet
):
    _puls(db, 1)
    monkeypatch.setenv("MCP_PUBLIC_HOST", HOST)
    monkeypatch.setenv("OIDC_ISSUER", issuer)
    monkeypatch.setenv("MCP_SECRET", secret)
    urls = _urls_sammeln(monkeypatch)
    assert watchdog.pruefe(db) == []
    if erwartet is None:
        assert urls == []
    else:
        assert {art for art, _ in urls} == {erwartet}
    if erwartet == "secret":
        assert urls == [("secret", f"https://{HOST}/geheim123/mcp")]


@pytest.mark.parametrize(
    "eigener, allgemein, secret, erwartet",
    [
        (ISSUER, "", "", "oauth"),
        (ISSUER, "", "geheim456", "oauth"),  # eigener Aussteller gewinnt gegen das Secret
        ("", ISSUER, "geheim456", "secret"),  # allgemeines OIDC_ISSUER stellt nicht um
        ("", ISSUER, "", "oauth"),  # ohne Secret gilt der Rueckfall
        ("", "", "geheim456", "secret"),
        ("", "", "", None),
        ("", ISSUER, "  ", "oauth"),
    ],
)
def test_sprachkurs_art_entscheidet_der_eigene_aussteller(
    db, monkeypatch, kein_mcp, eigener, allgemein, secret, erwartet
):
    _puls(db, 1)
    monkeypatch.setenv("SPRACHKURS_MCP_PUBLIC_HOST", HOST)
    monkeypatch.setenv("SPRACHKURS_MCP_OIDC_ISSUER", eigener)
    monkeypatch.setenv("OIDC_ISSUER", allgemein)
    monkeypatch.setenv("SPRACHKURS_MCP_SECRET", secret)
    urls = []
    fake, _ = _oauth_fake("/sprachkurs/mcp")

    def alt(req, timeout=None):
        urls.append(("secret", req.full_url))
        return _Antwort()

    def neu(req, timeout=None):
        urls.append(("oauth", req.full_url))
        return fake(req, timeout)

    monkeypatch.setattr(watchdog.urllib.request, "urlopen", alt)
    monkeypatch.setattr(watchdog, "_oeffnen", neu)
    assert watchdog.pruefe(db) == []
    if erwartet is None:
        assert urls == []
    else:
        assert {art for art, _ in urls} == {erwartet}


@pytest.mark.parametrize(
    "env, marke",
    [
        ({"MCP_PUBLIC_HOST": HOST, "OIDC_ISSUER": "http://zitadel.example.test"}, "wd_mcp"),
        (
            {
                "SPRACHKURS_MCP_PUBLIC_HOST": HOST,
                "SPRACHKURS_MCP_OIDC_ISSUER": "http://zitadel.example.test",
                "SPRACHKURS_MCP_SECRET": "geheim456",
            },
            "wd_mcp_sprachkurs",
        ),
    ],
)
def test_aussteller_ohne_https_ist_ein_befund_ohne_anfrage(db, monkeypatch, kein_mcp, env, marke):
    _puls(db, 1)
    for k, v in env.items():
        monkeypatch.setenv(k, v)
    monkeypatch.setattr(watchdog, "_oeffnen", lambda *a, **k: 1 / 0)
    monkeypatch.setattr(watchdog.urllib.request, "urlopen", lambda *a, **k: 1 / 0)
    befunde = dict(watchdog.pruefe(db))
    assert "https://" in befunde[marke]


@pytest.mark.parametrize("fehler", [{"status": 302}, {"meta_status": 301}])
def test_redirect_ist_ein_befund(db, monkeypatch, oauth_env, fehler):
    _puls(db, 1)
    fake, urls = _oauth_fake("/mcp", **fehler)
    monkeypatch.setattr(watchdog, "_oeffnen", fake)
    befund = dict(watchdog.pruefe(db))["wd_mcp"]
    assert "30" in befund


def test_opener_folgt_keinem_redirect():
    """Echter Server, der weiterleitet: der Opener des Waechters liefert den
    3xx als Fehler, statt der Weiterleitung zu folgen."""
    import threading
    from http.server import BaseHTTPRequestHandler, HTTPServer

    besucht = []

    class H(BaseHTTPRequestHandler):
        def do_GET(self):
            besucht.append(self.path)
            if self.path == "/a":
                self.send_response(302)
                self.send_header("Location", "/b")
                self.end_headers()
            else:
                self.send_response(200)
                self.end_headers()

        def log_message(self, *a):
            pass

    srv = HTTPServer(("127.0.0.1", 0), H)
    t = threading.Thread(target=srv.serve_forever, daemon=True)
    t.start()
    try:
        req = urllib.request.Request(f"http://127.0.0.1:{srv.server_port}/a")
        with pytest.raises(urllib.error.HTTPError) as e:
            watchdog._oeffnen(req, timeout=5)
        assert e.value.code == 302
        assert besucht == ["/a"]
    finally:
        srv.shutdown()


# --- Liegengebliebenes ------------------------------------------------------


def test_unzustellbares_ergebnis_wird_gemeldet(db, kein_mcp):
    """Bisher stand das nur als ERROR im Log, und Logs liest niemand."""
    _puls(db, 1)
    task_id = queue.add_task(
        db,
        source="telefon-ki",
        agent_type="research",
        description="Faehrpreise?",
        deliver_via="email",
    )
    queue.claim_task(db)
    queue.complete_task(db, task_id, "Ergebnis")
    db.execute("UPDATE tasks SET delivery_attempts = 5 WHERE id = %s", (task_id,))
    db.commit()

    befunde = dict(watchdog.pruefe(db))
    assert "wd_liegengeblieben" in befunde
    assert f"#{task_id}" in befunde["wd_liegengeblieben"]


def test_noch_laufende_versuche_sind_kein_befund(db, kein_mcp):
    _puls(db, 1)
    task_id = queue.add_task(
        db,
        source="telefon-ki",
        agent_type="research",
        description="Faehrpreise?",
        deliver_via="email",
    )
    queue.claim_task(db)
    queue.complete_task(db, task_id, "Ergebnis")
    db.execute("UPDATE tasks SET delivery_attempts = 1 WHERE id = %s", (task_id,))
    db.commit()

    assert watchdog.pruefe(db) == []


# --- Melden -----------------------------------------------------------------


def test_befund_geht_als_mail_raus(db, kein_mcp, mails):
    _puls(db, 30)
    assert watchdog.lauf(db, notifier=mails.send) == 1
    assert "Waechter" in mails[0][0]


def test_zweiter_lauf_meldet_nicht_nochmal(db, kein_mcp, mails):
    """Ein Alarm, der alle zehn Minuten schrillt, wird weggeklickt."""
    _puls(db, 30)
    watchdog.lauf(db, notifier=mails.send)
    watchdog.lauf(db, notifier=mails.send)
    assert len(mails) == 1


def test_nach_einer_stunde_wieder(db, kein_mcp, mails):
    _puls(db, 30)
    watchdog.lauf(db, notifier=mails.send)
    db.execute(
        "UPDATE heartbeat SET seen_at = now() - interval '61 minutes' WHERE name = 'wd_puls'"
    )
    db.commit()
    _puls(db, 30)
    watchdog.lauf(db, notifier=mails.send)
    assert len(mails) == 2


def test_ohne_befund_keine_mail(db, kein_mcp, mails):
    _puls(db, 1)
    assert watchdog.lauf(db, notifier=mails.send) == 0
    assert mails == []


def test_eine_kaputte_pruefung_reisst_die_anderen_nicht_mit(db, monkeypatch, kein_mcp):
    """Genau der Fehlermodus, den dieser Waechter behandeln soll."""
    _puls(db, 30)

    def kaputt():
        raise RuntimeError("Boom")

    monkeypatch.setattr(watchdog, "_mcp", kaputt)
    marken = [m for m, _ in watchdog.pruefe(db)]
    # Beide MCP-Probes rufen dieselbe (jetzt kaputte) Funktion —
    # entsprechend faellt keine der drei Pruefungen unter den Tisch.
    assert marken == ["wd_puls", "wd_mcp", "wd_mcp_sprachkurs"]


# --- Der Waechter wird selbst bewacht ---------------------------------------


def test_watchdog_einheit_meldet_eigenes_scheitern():
    """Am 14.08. starb der Waechter fuenfmal, ohne dass es jemand erfuhr."""
    from pathlib import Path

    einheit = Path("deploy/heim-watchdog.service").read_text()
    assert "OnFailure=heim-alarm@%n.service" in einheit
    # Kein bash mehr: die .env mit `source` zu lesen war der Grund.
    assert "watchdog.sh" not in einheit
    assert "heim_agent.watchdog" in einheit

    alarm = Path("deploy/heim-alarm@.service").read_text()
    assert "heim_agent.alarm" in alarm


class _FakeConn:
    """Steht fuer die psycopg-Verbindung — main() soll sie nie wirklich oeffnen."""

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False


def _main_umgebung(monkeypatch, *, konfiguriert: bool):
    monkeypatch.setenv("TASKS_DATABASE_URL", "postgresql://irrelevant/db")
    if konfiguriert:
        monkeypatch.setenv("CLAUDE_ROUTINE_FIRE_URL", "https://example.com/fire")
        monkeypatch.setenv("CLAUDE_ROUTINE_API_KEY", "geheim")
    else:
        monkeypatch.delenv("CLAUDE_ROUTINE_FIRE_URL", raising=False)
        monkeypatch.delenv("CLAUDE_ROUTINE_API_KEY", raising=False)
    monkeypatch.delenv("CLAUDE_SPRACHKURS_FIRE_URL", raising=False)
    monkeypatch.delenv("CLAUDE_SPRACHKURS_API_KEY", raising=False)
    monkeypatch.setattr(watchdog.psycopg, "connect", lambda *a, **k: _FakeConn())
    laeufe: list[Any] = []
    monkeypatch.setattr(watchdog, "lauf", lambda conn, notifier=None: laeufe.append(conn) or 0)
    return laeufe


def test_main_laeuft_ohne_fehler_wenn_konfiguriert(monkeypatch):
    """Der eigentliche Fehler: main() rief routine.konfiguriert() ohne Profil
    und starb an jedem Lauf mit TypeError, bevor ueberhaupt etwas geprueft
    wurde — der zweite stumm kaputte Einstiegspunkt dieser Codebase."""
    laeufe = _main_umgebung(monkeypatch, konfiguriert=True)
    watchdog.main()
    assert len(laeufe) == 1


def test_main_laeuft_ohne_fehler_wenn_unkonfiguriert(monkeypatch):
    laeufe = _main_umgebung(monkeypatch, konfiguriert=False)
    watchdog.main()
    assert len(laeufe) == 1


def test_alarm_schickt_mail_mit_log(monkeypatch):
    from heim_agent import alarm

    gesendet = []
    monkeypatch.setattr(alarm.notify, "send", lambda b, t: gesendet.append((b, t)) or True)
    monkeypatch.setattr(alarm.sys, "argv", ["alarm", "heim-watchdog.service"])
    monkeypatch.setattr(
        alarm.subprocess, "run", lambda *a, **k: type("R", (), {"stdout": "Exit 2"})()
    )

    alarm.main()

    assert "heim-watchdog.service" in gesendet[0][0]
    assert "Exit 2" in gesendet[0][1]


def _alarm_umgebung(monkeypatch, antworten):
    """Alarm mit vorgegebener Folge von send-Ergebnissen; Pausen werden gezaehlt."""
    from heim_agent import alarm

    ergebnisse = list(antworten)
    aufrufe, pausen = [], []
    monkeypatch.setattr(alarm.notify, "send", lambda b, t: aufrufe.append(b) or ergebnisse.pop(0))
    monkeypatch.setattr(alarm.time, "sleep", lambda s: pausen.append(s))
    monkeypatch.setattr(alarm.sys, "argv", ["alarm", "heim-watchdog.service"])
    monkeypatch.setattr(
        alarm.subprocess, "run", lambda *a, **k: type("R", (), {"stdout": "Exit 2"})()
    )
    return alarm, aufrufe, pausen


def test_alarm_versucht_es_nach_netzfehler_erneut(monkeypatch):
    """Am 05.09. fiel das DNS der Fritzbox eine Minute aus. Der Watchdog kam
    zehn Minuten spaeter wieder, der Alarm nicht — ein Versuch, eine Logzeile,
    Exit 0. Ein kurzer Aussetzer darf die Meldung nicht verschlucken."""
    alarm, aufrufe, pausen = _alarm_umgebung(monkeypatch, [False, False, True])

    alarm.main()

    assert len(aufrufe) == 3
    assert pausen == [30, 60]


def test_alarm_endet_laut_wenn_alle_versuche_scheitern(monkeypatch):
    """Scheitert auch der letzte Versuch, muss die Unit auf failed stehen —
    Exit 0 waere ein stiller Fehlerpfad."""
    import pytest

    alarm, aufrufe, pausen = _alarm_umgebung(monkeypatch, [False] * 5)

    with pytest.raises(SystemExit) as exc:
        alarm.main()

    assert exc.value.code == 1
    assert len(aufrufe) == 5
    assert pausen == [30, 60, 120, 240]


# --- Entwarnung (#88) ---------------------------------------------------------


def _entwarnungen(mails):
    return [b for b, _ in mails if "Entwarnung" in b]


def test_verschwundener_befund_gibt_genau_eine_entwarnung(db, kein_mcp, mails):
    """Am 10.10. kam die Alarm-Mail, eine Entwarnung nicht. Stunden spaeter
    sah es noch so aus, als stuende der Worker."""
    _puls(db, 30)
    watchdog.lauf(db, notifier=mails.send)
    assert len(mails) == 1

    _puls(db, 1)
    watchdog.lauf(db, notifier=mails.send)
    assert len(_entwarnungen(mails)) == 1
    assert "Worker schlaegt wieder" in _entwarnungen(mails)[0]

    watchdog.lauf(db, notifier=mails.send)
    assert len(_entwarnungen(mails)) == 1
    assert len(mails) == 2


def test_keine_entwarnung_solange_befund_bleibt(db, kein_mcp, mails):
    _puls(db, 30)
    watchdog.lauf(db, notifier=mails.send)
    watchdog.lauf(db, notifier=mails.send)
    assert _entwarnungen(mails) == []


def test_keine_entwarnung_ohne_vorherigen_alarm(db, kein_mcp, mails):
    _puls(db, 1)
    watchdog.lauf(db, notifier=mails.send)
    assert mails == []


def test_entwarnung_nur_fuer_die_verschwundene_marke(db, monkeypatch, mcp_env, mails):
    """Kommt der Worker zurueck, waehrend der Connector weiter tot ist, gibt
    es nur fuer den Worker Entwarnung."""

    def fake(req, timeout=None):
        raise urllib.error.HTTPError(req.full_url, 404, "Not Found", {}, None)

    monkeypatch.setattr(watchdog.urllib.request, "urlopen", fake)
    monkeypatch.delenv("SPRACHKURS_MCP_PUBLIC_HOST", raising=False)
    monkeypatch.delenv("SPRACHKURS_MCP_SECRET", raising=False)
    _puls(db, 30)
    watchdog.lauf(db, notifier=mails.send)
    assert len(mails) == 2

    _puls(db, 1)
    watchdog.lauf(db, notifier=mails.send)
    assert len(_entwarnungen(mails)) == 1
    assert "Worker" in _entwarnungen(mails)[0]


def test_neuer_alarm_nach_entwarnung_gibt_neue_entwarnung(db, kein_mcp, mails):
    """Genau eine je Alarm — nicht eine fuer alle Zeiten."""
    _puls(db, 30)
    watchdog.lauf(db, notifier=mails.send)
    _puls(db, 1)
    watchdog.lauf(db, notifier=mails.send)

    _puls(db, 30)
    watchdog.lauf(db, notifier=mails.send)
    _puls(db, 1)
    watchdog.lauf(db, notifier=mails.send)
    assert len(_entwarnungen(mails)) == 2
    assert len(mails) == 4


def test_wiederkehr_nach_entwarnung_meldet_sofort(db, kein_mcp, mails):
    """Nach einer Entwarnung darf das Stundensiegel einen zurueckgekehrten
    Befund nicht verschlucken. Sonst sagt die letzte Mail "alles gut",
    waehrend der Worker schon wieder steht — bis zu 60 Minuten lang (#88)."""
    _puls(db, 30)
    assert watchdog.lauf(db, notifier=mails.send) == 1
    assert len(mails) == 1

    _puls(db, 1)
    watchdog.lauf(db, notifier=mails.send)
    assert len(_entwarnungen(mails)) == 1
    assert len(mails) == 2

    _puls(db, 30)
    assert watchdog.lauf(db, notifier=mails.send) == 1
    assert len(mails) == 3
    assert "Entwarnung" not in mails[2][0]
    assert "Worker schweigt" in mails[2][0]
