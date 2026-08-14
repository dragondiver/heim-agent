"""Der Wächter meldet, was fehlt — nicht nur, was kaputtgeht.

Am 14.08. waren vier von fünf Fehlern stumm. Jeder einzelne wäre hier
aufgefallen: der Connector mit 404, der stehende Worker, das Ergebnis, das
nie ankam.
"""
import urllib.error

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
    """Ohne Konfiguration prueft der Waechter den Connector nicht."""
    monkeypatch.delenv("MCP_PUBLIC_HOST", raising=False)
    monkeypatch.delenv("MCP_SECRET", raising=False)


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

    monkeypatch.setattr(watchdog.urllib.request, "urlopen",
                        lambda req, timeout=None: Antwort())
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


# --- Liegengebliebenes ------------------------------------------------------

def test_unzustellbares_ergebnis_wird_gemeldet(db, kein_mcp):
    """Bisher stand das nur als ERROR im Log, und Logs liest niemand."""
    _puls(db, 1)
    task_id = queue.add_task(db, source="telefon-ki", agent_type="research",
                             description="Faehrpreise?", deliver_via="email")
    queue.claim_task(db)
    queue.complete_task(db, task_id, "Ergebnis")
    db.execute("UPDATE tasks SET delivery_attempts = 5 WHERE id = %s", (task_id,))
    db.commit()

    befunde = dict(watchdog.pruefe(db))
    assert "wd_liegengeblieben" in befunde
    assert f"#{task_id}" in befunde["wd_liegengeblieben"]


def test_noch_laufende_versuche_sind_kein_befund(db, kein_mcp):
    _puls(db, 1)
    task_id = queue.add_task(db, source="telefon-ki", agent_type="research",
                             description="Faehrpreise?", deliver_via="email")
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
    db.execute("UPDATE heartbeat SET seen_at = now() - interval '61 minutes' "
               "WHERE name = 'wd_puls'")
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
    assert marken == ["wd_puls", "wd_mcp"]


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


def test_alarm_schickt_mail_mit_log(monkeypatch):
    from heim_agent import alarm

    gesendet = []
    monkeypatch.setattr(alarm.notify, "send",
                        lambda b, t: gesendet.append((b, t)) or True)
    monkeypatch.setattr(alarm.sys, "argv", ["alarm", "heim-watchdog.service"])
    monkeypatch.setattr(alarm.subprocess, "run",
                        lambda *a, **k: type("R", (), {"stdout": "Exit 2"})())

    alarm.main()

    assert "heim-watchdog.service" in gesendet[0][0]
    assert "Exit 2" in gesendet[0][1]
