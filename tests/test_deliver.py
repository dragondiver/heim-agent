import json
import urllib.error

import pytest

from heim_agent import deliver, queue


def _fertig(db, **kw):
    """Eine erledigte Aufgabe mit Zustellwunsch."""
    kw.setdefault("deliver_via", "email")
    task_id = queue.add_task(db, source="telefon-ki", agent_type="research",
                             description="Fahrzeit?", **kw)
    queue.claim_task(db)
    queue.complete_task(db, task_id, "Zwei Stunden. Quelle: bahn.de")
    return task_id


@pytest.fixture
def mails(monkeypatch):
    """Sammelt Mails statt sie zu verschicken; Erfolg ist steuerbar."""
    class Kasten(list):
        ok = True

        def send(self, subject, body):
            self.append((subject, body))
            return self.ok

    kasten = Kasten()
    monkeypatch.setattr(deliver.notify, "send", kasten.send)
    return kasten


def test_ergebnis_geht_per_mail_raus(db, mails):
    task_id = _fertig(db)
    assert deliver.deliver_pending(db) == 1
    assert "Zwei Stunden" in mails[0][1]
    assert queue.get_task(db, task_id)["delivered_at"] is not None


def test_zugestelltes_geht_nicht_nochmal_raus(db, mails):
    _fertig(db)
    deliver.deliver_pending(db)
    assert deliver.deliver_pending(db) == 0
    assert len(mails) == 1


def test_ohne_zustellwunsch_passiert_nichts(db, mails):
    _fertig(db, deliver_via=None)
    assert deliver.deliver_pending(db) == 0
    assert mails == []


def test_offene_aufgabe_wird_nicht_zugestellt(db, mails):
    queue.add_task(db, source="telefon-ki", agent_type="research",
                   description="laeuft noch", deliver_via="email")
    assert deliver.deliver_pending(db) == 0


def test_gescheiterte_mail_gilt_nicht_als_zugestellt(db, mails):
    mails.ok = False
    task_id = _fertig(db)
    assert deliver.deliver_pending(db) == 0
    t = queue.get_task(db, task_id)
    assert t["delivered_at"] is None and t["delivery_attempts"] == 1


def test_nach_drei_fehlversuchen_ruht_der_zusteller(db, mails):
    """Sonst laeuft dieselbe Aufgabe im Minutentakt gegen dieselbe Wand."""
    mails.ok = False
    _fertig(db)
    for _ in range(5):
        deliver.deliver_pending(db)
    assert len(mails) == deliver.MAX_ATTEMPTS


def test_rueckruf_ruft_telefon_ki(db, monkeypatch, mails):
    gesendet = {}

    class FakeAntwort:
        status = 202

        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False

    def fake_urlopen(req, timeout=None):
        gesendet["url"] = req.full_url
        gesendet["body"] = json.loads(req.data)
        gesendet["token"] = req.get_header("X-agent-token")
        return FakeAntwort()

    monkeypatch.setenv("CALLBACK_URL", "http://telefon-ki.local:8080/api/agent/callback")
    monkeypatch.setenv("CALLBACK_TOKEN", "geheim")
    monkeypatch.setattr(deliver.urllib.request, "urlopen", fake_urlopen)

    task_id = _fertig(db, deliver_via="callback")
    assert deliver.deliver_pending(db) == 1
    assert gesendet["body"]["task_id"] == task_id
    assert "Zwei Stunden" in gesendet["body"]["result"]
    assert gesendet["token"] == "geheim"
    assert mails == []  # kein Umweg ueber Mail, wenn der Rueckruf klappt


def test_ohne_callback_url_sofort_per_mail(db, monkeypatch, mails):
    """Ein fehlendes Ziel ist kein Fehlversuch — dreimal warten hilft niemandem."""
    monkeypatch.delenv("CALLBACK_URL", raising=False)
    task_id = _fertig(db, deliver_via="callback")
    assert deliver.deliver_pending(db) == 1
    assert "Zwei Stunden" in mails[0][1]
    assert "Rueckruf" in mails[0][1]  # der Umweg steht in der Mail
    assert queue.get_task(db, task_id)["delivered_at"] is not None


def test_rueckruf_faellt_nach_fehlversuchen_auf_mail_zurueck(db, monkeypatch, mails):
    """Ein Ergebnis, das niemand sieht, ist schlimmer als der falsche Kanal."""
    def kaputt(req, timeout=None):
        raise urllib.error.URLError("Telefon aus")

    monkeypatch.setenv("CALLBACK_URL", "http://telefon-ki.local:8080/api/agent/callback")
    monkeypatch.setattr(deliver.urllib.request, "urlopen", kaputt)
    _fertig(db, deliver_via="callback")
    for _ in range(deliver.MAX_ATTEMPTS):
        deliver.deliver_pending(db)
    assert len(mails) == 1
    assert "Zwei Stunden" in mails[0][1]
