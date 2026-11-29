import json
import urllib.error

from heim_agent import notify


class FakeAntwort:
    def __init__(self, status=200, kennung="8211ee2f-fdd8-4c22-9ee0-c97a198f4570"):
        self.status = status
        self._rumpf = json.dumps({"id": kennung}).encode()

    def read(self):
        return self._rumpf

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False


def test_ohne_schluessel_kein_versand(monkeypatch, caplog):
    """Fehlende Konfiguration darf nicht als Erfolg durchgehen."""
    monkeypatch.delenv("RESEND_API_KEY", raising=False)
    monkeypatch.setenv("NOTIFY_EMAIL", "florian@example.com")
    assert notify.send("Betreff", "Text") is False


def test_mail_geht_an_resend(monkeypatch):
    gesendet = {}

    def fake_urlopen(req, timeout=None):
        gesendet["url"] = req.full_url
        gesendet["auth"] = req.get_header("Authorization")
        gesendet["body"] = json.loads(req.data)
        return FakeAntwort()

    monkeypatch.setenv("RESEND_API_KEY", "re_test")
    monkeypatch.setenv("NOTIFY_EMAIL", "florian@example.com")
    monkeypatch.setenv("NOTIFY_FROM", "Heim-Agent <a@b.de>")
    monkeypatch.setattr(notify.urllib.request, "urlopen", fake_urlopen)

    assert notify.send("Aufgabe erledigt", "93 km") is True
    assert gesendet["url"] == notify.API
    assert gesendet["auth"] == "Bearer re_test"
    assert gesendet["body"]["to"] == ["florian@example.com"]
    assert gesendet["body"]["subject"] == "[Heim-Agent] Aufgabe erledigt"
    assert gesendet["body"]["text"] == "93 km"


def test_abgelehnte_mail_meldet_fehlschlag(monkeypatch):
    """Ein abgelaufener Schluessel darf nicht als zugestellt gelten."""

    def fake_urlopen(req, timeout=None):
        raise urllib.error.HTTPError(
            notify.API, 401, "Unauthorized", {}, __import__("io").BytesIO(b'{"message":"invalid"}')
        )

    monkeypatch.setenv("RESEND_API_KEY", "re_alt")
    monkeypatch.setenv("NOTIFY_EMAIL", "florian@example.com")
    monkeypatch.setenv("NOTIFY_FROM", "Heim-Agent <a@b.de>")
    monkeypatch.setattr(notify.urllib.request, "urlopen", fake_urlopen)

    assert notify.send("Betreff", "Text") is False


def test_netzausfall_meldet_fehlschlag(monkeypatch):
    def fake_urlopen(req, timeout=None):
        raise urllib.error.URLError("kein Netz")

    monkeypatch.setenv("RESEND_API_KEY", "re_test")
    monkeypatch.setenv("NOTIFY_EMAIL", "florian@example.com")
    monkeypatch.setenv("NOTIFY_FROM", "Heim-Agent <a@b.de>")
    monkeypatch.setattr(notify.urllib.request, "urlopen", fake_urlopen)

    assert notify.send("Betreff", "Text") is False


def test_ohne_absender_kein_versand(monkeypatch):
    """Frueher stand hier als Rueckfall die Absenderadresse von mise-en-place.

    Sie ist bei Resend fuer den Versand eingerichtet — ohne NOTIFY_FROM waere
    also Post unter fremdem Briefkopf rausgegangen, klaglos und unbemerkt.
    """
    monkeypatch.setenv("RESEND_API_KEY", "re_test")
    monkeypatch.setenv("NOTIFY_EMAIL", "florian@example.com")
    monkeypatch.delenv("NOTIFY_FROM", raising=False)
    monkeypatch.setattr(
        notify.urllib.request,
        "urlopen",
        lambda *a, **k: (_ for _ in ()).throw(AssertionError("verschickt!")),
    )
    assert notify.send("Betreff", "Text") is False


def test_antwortadresse_geht_mit(monkeypatch):
    """Antworten sollen im ueberwachten Postfach landen, nicht beim Absender."""
    gesendet = {}

    def fake_urlopen(req, timeout=None):
        gesendet["body"] = json.loads(req.data)
        return FakeAntwort()

    monkeypatch.setenv("RESEND_API_KEY", "re_test")
    monkeypatch.setenv("NOTIFY_EMAIL", "florian@example.com")
    monkeypatch.setenv("NOTIFY_FROM", "Heim-Agent <a@b.de>")
    monkeypatch.setattr(notify.urllib.request, "urlopen", fake_urlopen)

    notify.send("Betreff", "Text", antwort_an="antwort@example.de")
    assert gesendet["body"]["reply_to"] == "antwort@example.de"

    notify.send("Betreff", "Text")
    assert "reply_to" not in gesendet["body"]


def test_resend_kennung_landet_im_log(monkeypatch, caplog):
    """Ohne die ID laesst sich eine verschwundene Mail nicht nachverfolgen."""

    def fake_urlopen(req, timeout=None):
        return FakeAntwort()

    monkeypatch.setenv("RESEND_API_KEY", "re_test")
    monkeypatch.setenv("NOTIFY_EMAIL", "florian@example.com")
    monkeypatch.setenv("NOTIFY_FROM", "Heim-Agent <a@b.de>")
    monkeypatch.setattr(notify.urllib.request, "urlopen", fake_urlopen)

    with caplog.at_level("INFO"):
        assert notify.send("Betreff", "Text") is True
    assert "8211ee2f" in caplog.text


def test_html_teil_geht_mit(monkeypatch):
    gesendet = {}

    def fake_urlopen(req, timeout=None):
        gesendet["body"] = json.loads(req.data)
        return FakeAntwort()

    monkeypatch.setenv("RESEND_API_KEY", "re_test")
    monkeypatch.setenv("NOTIFY_EMAIL", "florian@example.com")
    monkeypatch.setenv("NOTIFY_FROM", "agent@example.com")
    monkeypatch.setattr(notify.urllib.request, "urlopen", fake_urlopen)
    notify.send("Betreff", "Text", html="<p>Text</p>")
    assert gesendet["body"]["html"] == "<p>Text</p>"
    assert gesendet["body"]["text"] == "Text"
    notify.send("Betreff", "Text")
    assert "html" not in gesendet["body"]


def _resend_env(monkeypatch, aufrufe):
    monkeypatch.setenv("RESEND_API_KEY", "re_test")
    monkeypatch.setenv("NOTIFY_EMAIL", "florian@example.com")
    monkeypatch.setenv("NOTIFY_FROM", "Heim-Agent <a@b.de>")
    monkeypatch.setattr(
        notify.urllib.request,
        "urlopen",
        lambda req, timeout=None: aufrufe.append(json.loads(req.data)) or FakeAntwort(),
    )


def test_fremde_adresse_erreicht_resend_nie(monkeypatch, caplog):
    aufrufe = []
    _resend_env(monkeypatch, aufrufe)
    monkeypatch.delenv("NOTIFY_ERLAUBTE_ADRESSEN", raising=False)
    assert notify.send("x", "y", an="fremd@example.org") is False
    assert aufrufe == []
    assert "fremd@example.org" not in caplog.text


def test_gelistete_adresse_geht_an_resend(monkeypatch):
    aufrufe = []
    _resend_env(monkeypatch, aufrufe)
    monkeypatch.setenv("NOTIFY_ERLAUBTE_ADRESSEN", "a@example.org, B@Example.org")
    assert notify.send("x", "y", an="b@example.org") is True
    assert aufrufe[0]["to"] == ["b@example.org"]


def test_ziel_erlaubt(monkeypatch):
    monkeypatch.setenv("NOTIFY_ERLAUBTE_ADRESSEN", " a@example.org ,B@example.org,")
    assert notify.ziel_erlaubt("Florian")
    assert notify.ziel_erlaubt("karin")
    assert notify.ziel_erlaubt(" A@EXAMPLE.org")
    assert not notify.ziel_erlaubt("")
    assert not notify.ziel_erlaubt("otto")
    assert not notify.ziel_erlaubt("c@example.org")
    assert not notify.ziel_erlaubt("a@example.org, c@example.org")
    monkeypatch.delenv("NOTIFY_ERLAUBTE_ADRESSEN")
    assert not notify.ziel_erlaubt("a@example.org")
