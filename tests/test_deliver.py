import json
import urllib.error

import pytest

from heim_agent import antwort, deliver, queue


def _fertig(db, **kw):
    """Eine erledigte Aufgabe mit Zustellwunsch."""
    kw.setdefault("deliver_via", "email")
    task_id = queue.add_task(
        db, source="telefon-ki", agent_type="research", description="Fahrzeit?", **kw
    )
    queue.claim_task(db)
    queue.complete_task(db, task_id, "Zwei Stunden. Quelle: bahn.de")
    return task_id


@pytest.fixture
def mails(monkeypatch):
    """Sammelt Mails statt sie zu verschicken; Erfolg ist steuerbar."""

    class Kasten(list):
        ok = True

        def send(self, subject, body, an="", antwort_an="", praefix=True, html=""):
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
    queue.add_task(
        db,
        source="telefon-ki",
        agent_type="research",
        description="laeuft noch",
        deliver_via="email",
    )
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
    # Null zugestellt: das Telefon klingelt erst. Zugestellt meldet
    # telefon-ki, wenn wirklich vorgelesen wurde.
    assert deliver.deliver_pending(db) == 0
    assert gesendet["body"]["task_id"] == task_id
    assert "Zwei Stunden" in gesendet["body"]["result"]
    # Ohne die Figur liest immer dieselbe Stimme vor. Genau das ist am
    # 13.08. passiert: die Spalte war da, das Werkzeug bot sie an, nur der
    # Zusteller schickte sie nicht mit.
    assert "role_name" in gesendet["body"]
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


def _altern(db, task_id, minuten):
    db.execute(
        "UPDATE tasks SET last_attempt_at = now() - make_interval(mins => %s) WHERE id = %s",
        (minuten, task_id),
    )
    db.commit()


def test_rueckruf_ohne_token_warnt_laut(db, monkeypatch, mails, caplog):
    """Fehlschlaege enden nie still — auch ein vergessenes CALLBACK_TOKEN nicht:
    der Rueckruf geht dann unauthentifiziert raus, aber leise war das noch nie."""
    gesendet = {}
    _fake_post(monkeypatch, gesendet, status=202)
    monkeypatch.setenv("CALLBACK_URL", "http://telefon-ki.local:8080/api/agent/callback")
    monkeypatch.delenv("CALLBACK_TOKEN", raising=False)
    with caplog.at_level("WARNING", logger="deliver"):
        _fertig(db, deliver_via="callback")
        deliver.deliver_pending(db)
    assert gesendet["token"] is None
    assert "CALLBACK_TOKEN" in caplog.text


def test_rueckruf_wartet_zwischen_versuchen(db, monkeypatch, mails):
    """Sofort wieder anzurufen hilft nicht — der Anrufer telefoniert ja noch."""
    monkeypatch.setenv("CALLBACK_URL", "http://telefon-ki.local:8090/api/agent/callback")
    monkeypatch.setattr(
        deliver.urllib.request,
        "urlopen",
        lambda req, timeout=None: (_ for _ in ()).throw(urllib.error.URLError("besetzt")),
    )
    task_id = _fertig(db, deliver_via="callback")

    deliver.deliver_pending(db)  # erster Versuch, scheitert
    assert queue.get_task(db, task_id)["delivery_attempts"] == 1
    deliver.deliver_pending(db)  # sofort danach: noch nicht dran
    assert queue.get_task(db, task_id)["delivery_attempts"] == 1

    _altern(db, task_id, deliver.CALLBACK_WAIT_MINUTES[1] + 1)
    deliver.deliver_pending(db)  # nach der Wartezeit wieder
    assert queue.get_task(db, task_id)["delivery_attempts"] == 2


def test_rueckruf_klingelt_dreimal_ueber_einige_minuten(db, monkeypatch, mails):
    """Drei Versuche mit Abstand, dann Mail — ein kurzes Telefonat soll den
    Rückruf nicht sofort auf Mail werfen, aber ewig warten soll er auch nicht."""
    monkeypatch.setenv("CALLBACK_URL", "http://telefon-ki.local:8090/api/agent/callback")
    monkeypatch.setattr(
        deliver.urllib.request,
        "urlopen",
        lambda req, timeout=None: (_ for _ in ()).throw(urllib.error.URLError("besetzt")),
    )
    task_id = _fertig(db, deliver_via="callback")

    for _ in range(deliver.CALLBACK_ATTEMPTS):
        deliver.deliver_pending(db)
        _altern(db, task_id, 60)  # genug Abstand für den nächsten Versuch

    t = queue.get_task(db, task_id)
    assert t["delivery_attempts"] == deliver.CALLBACK_ATTEMPTS
    assert t["delivered_at"] is not None  # zuletzt doch angekommen …
    assert len(mails) == 1 and "gescheitert" in mails[0][1]  # … per Mail
    assert deliver.CALLBACK_ATTEMPTS == 3
    assert deliver.CALLBACK_WAIT_MINUTES == [0, 2, 5]


def test_mail_bleibt_bei_drei_versuchen(db, mails):
    """Für Mail gilt die kurze Grenze — da wartet niemand auf ein Gespräch."""
    mails.ok = False
    _fertig(db, deliver_via="email")
    for _ in range(6):
        deliver.deliver_pending(db)
    assert len(mails) == deliver.MAX_ATTEMPTS


def test_figur_geht_mit_dem_rueckruf_raus(db, monkeypatch, mails):
    gesendet = {}

    class FakeAntwort:
        status = 202

        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False

    def fake_urlopen(req, timeout=None):
        gesendet["body"] = json.loads(req.data)
        return FakeAntwort()

    monkeypatch.setenv("CALLBACK_URL", "http://telefon-ki.local:8090/api/agent/callback")
    monkeypatch.setattr(deliver.urllib.request, "urlopen", fake_urlopen)

    task_id = queue.add_task(
        db,
        source="claude",
        agent_type="research",
        description="Pflanzen fuer den Vorgarten?",
        deliver_via="callback",
    )
    queue.claim_task(db)
    queue.complete_task(db, task_id, "Lavendel, Salbei, Thymian.", "Gärtnerin")

    assert deliver.deliver_pending(db) == 0  # klingelt, noch nicht zugestellt
    assert gesendet["body"]["role_name"] == "Gärtnerin"


def test_mail_geht_an_den_gewuenschten_empfaenger(db, monkeypatch):
    """deliver_to wurde nie an notify.send durchgereicht.

    Damit ging jede Ergebnis-Mail an NOTIFY_EMAIL — eine Aufgabe mit
    deliver_to='karin' landete bei Florian, ohne dass es auffiel.
    """
    gesehen = {}

    def fake(subject, body, an="", antwort_an="", praefix=True, html=""):
        gesehen["an"] = an
        gesehen["betreff"] = subject
        return True

    monkeypatch.setattr(deliver.notify, "send", fake)
    _fertig(db, deliver_to="karin")
    assert deliver.deliver_pending(db) == 1
    assert gesehen["an"] == "karin"


def test_betreff_traegt_den_antwort_token(db, monkeypatch):
    gesehen = {}

    def fake(subject, body, an="", antwort_an="", praefix=True, html=""):
        gesehen["betreff"] = subject
        return True

    monkeypatch.setattr(deliver.notify, "send", fake)
    task_id = _fertig(db)
    deliver.deliver_pending(db)

    from heim_agent import antwort

    assert antwort.betreff_zerlegen(gesehen["betreff"])[0] == task_id
    gespeichert = queue.get_task(db, task_id)["reply_token"]
    assert antwort.betreff_zerlegen(gesehen["betreff"])[1] == gespeichert


def test_sprachkurs_mail_traegt_keinen_bericht(db, monkeypatch):
    """R-F5/§4.9: Karins Ergebnis-Mail ist Camilles Brief, kein Report-Rahmen.

    `agent_type == 'sprachkurs_auswertung'` bekommt einen eigenen, blanken
    Betreff und den blanken `result` als Text — ohne Beschreibungszeile, ohne
    das "Ergebnis:"-Geruest. Seit #52 traegt der Betreff die Marke mit dem
    Antwort-Token, damit Karins Antwort zur Folgeaufgabe wird; im Text bleibt
    es blank: kein Antwort-Hinweis, kein "[Heim-Agent] "-Praefix.
    """
    gesehen = {}

    def fake(subject, body, an="", antwort_an="", praefix=True, html=""):
        gesehen["betreff"] = subject
        gesehen["body"] = body
        gesehen["praefix"] = praefix
        return True

    monkeypatch.setattr(deliver.notify, "send", fake)
    monkeypatch.setenv("NOTIFY_REPLY_TO", "reply@example.com")
    task_id = queue.add_task(
        db,
        source="claude",
        agent_type="sprachkurs_auswertung",
        description="Sitzung auswerten",
        deliver_via="email",
    )
    queue.claim_task(db)
    queue.complete_task(
        db, task_id, "Bonjour Karin, heute hast du toll ueber deinen Urlaub gesprochen!"
    )

    assert deliver.deliver_pending(db) == 1
    assert gesehen["betreff"].startswith("Französisch mit Camille [#")
    zerlegt = antwort.betreff_zerlegen(gesehen["betreff"])
    assert zerlegt is not None and zerlegt[0] == task_id
    assert antwort.pruefe_token(db, *zerlegt) is not None  # Marke ist ein gueltiger Token
    assert "Ergebnis:" not in gesehen["body"]
    assert "Sitzung auswerten" not in gesehen["body"]
    assert gesehen["body"].startswith("Bonjour Karin, heute hast du toll")
    assert "antworten" not in gesehen["body"]  # der Antwort-Hinweis ist weg
    assert gesehen["praefix"] is False


def test_research_mail_bleibt_unveraendert(db, monkeypatch):
    """Gegenprobe: fuer alle anderen agent_type aendert sich kein Byte."""
    gesehen = {}

    def fake(subject, body, an="", antwort_an="", praefix=True, html=""):
        gesehen["betreff"] = subject
        gesehen["body"] = body
        return True

    monkeypatch.setattr(deliver.notify, "send", fake)
    task_id = _fertig(db)
    deliver.deliver_pending(db)

    assert gesehen["betreff"].startswith(f"Aufgabe erledigt [#{task_id}-")
    assert "Fahrzeit?" in gesehen["body"]
    assert "Ergebnis:\nZwei Stunden" in gesehen["body"]


def test_angenommener_rueckruf_ist_noch_keine_zustellung(db, monkeypatch, mails):
    """Am 14.08. hob jemand ab, hoerte die Rueckfrage — und dann nichts.

    Der Zusteller sah sein 202 und hakte ab. Damit gab es keinen zweiten
    Versuch und keinen Rueckfall auf Mail; 2435 Zeichen Recherche waren
    unerreichbar. Zugestellt meldet jetzt telefon-ki, wenn wirklich
    vorgelesen wurde.
    """

    class FakeAntwort:
        status = 202

        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False

    monkeypatch.setenv("CALLBACK_URL", "http://telefon-ki.local:8080/x")
    monkeypatch.setattr(deliver.urllib.request, "urlopen", lambda req, timeout=None: FakeAntwort())

    task_id = _fertig(db, deliver_via="callback")
    assert deliver.deliver_pending(db) == 0

    t = queue.get_task(db, task_id)
    assert t["delivered_at"] is None
    assert t["delivery_attempts"] == 1


def test_stummer_rueckruf_faellt_nach_fuenf_versuchen_auf_mail(db, monkeypatch, mails):
    """Der Rettungsweg, der am 14.08. nicht griff, weil abgehakt wurde."""

    class FakeAntwort:
        status = 202

        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False

    monkeypatch.setenv("CALLBACK_URL", "http://telefon-ki.local:8080/x")
    monkeypatch.setattr(deliver.urllib.request, "urlopen", lambda req, timeout=None: FakeAntwort())

    task_id = _fertig(db, deliver_via="callback")
    for _ in range(deliver.CALLBACK_ATTEMPTS):
        db.execute("UPDATE tasks SET last_attempt_at = NULL WHERE id = %s", (task_id,))
        db.commit()
        deliver.deliver_pending(db)

    assert queue.get_task(db, task_id)["delivered_at"] is not None
    assert mails, "nach fuenf stummen Rueckrufen muss die Mail kommen"


def _fake_post(monkeypatch, gesendet, status=200):
    class FakeAntwort:
        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False

    FakeAntwort.status = status

    def fake_urlopen(req, timeout=None):
        gesendet["url"] = req.full_url
        gesendet["body"] = json.loads(req.data)
        gesendet["token"] = req.get_header("X-agent-token")
        return FakeAntwort()

    monkeypatch.setattr(deliver.urllib.request, "urlopen", fake_urlopen)


def test_elektra_bekommt_das_ergebnis_als_kuvert(db, monkeypatch, mails):
    """13.09.2026: Florian delegierte an Elektra, das Telefon klingelte fuenfmal
    (niemand da), Florian stand am Geraet. Elektra ist ein eigener Weg: die
    Bridge nimmt die Nachricht an, zeigt ein Kuvert, ein Tipp liest vor —
    angenommen heisst zugestellt, kein Klingel-Backoff."""
    gesendet = {}
    _fake_post(monkeypatch, gesendet)
    monkeypatch.setenv("ELEKTRA_URL", "http://raspi-agent.local:8003/rundfunk/nachricht")
    monkeypatch.setenv("ELEKTRA_TOKEN", "geheim")
    task_id = _fertig(db, deliver_via="elektra")
    assert deliver.deliver_pending(db) == 1
    assert gesendet["url"].endswith("/rundfunk/nachricht")
    assert gesendet["body"]["task_id"] == task_id
    assert gesendet["body"]["art"] == "rueckruf"
    assert "Zwei Stunden" in gesendet["body"]["result"]
    assert gesendet["token"] == "geheim"
    assert queue.get_task(db, task_id)["delivered_at"] is not None
    assert mails == []


def test_elektra_ohne_token_warnt_laut(db, monkeypatch, mails, caplog):
    gesendet = {}
    _fake_post(monkeypatch, gesendet)
    monkeypatch.setenv("ELEKTRA_URL", "http://raspi-agent.local:8003/rundfunk/nachricht")
    monkeypatch.delenv("ELEKTRA_TOKEN", raising=False)
    with caplog.at_level("WARNING", logger="deliver"):
        _fertig(db, deliver_via="elektra")
        deliver.deliver_pending(db)
    assert gesendet["token"] is None
    assert "ELEKTRA_TOKEN" in caplog.text


def test_ohne_elektra_url_sofort_per_mail(db, monkeypatch, mails):
    monkeypatch.delenv("ELEKTRA_URL", raising=False)
    task_id = _fertig(db, deliver_via="elektra")
    assert deliver.deliver_pending(db) == 1
    assert "Elektra" in mails[0][1]
    assert queue.get_task(db, task_id)["delivered_at"] is not None


def test_elektra_nicht_erreichbar_nach_drei_versuchen_per_mail(db, monkeypatch, mails):
    def kaputt(req, timeout=None):
        raise urllib.error.URLError("Bridge aus")

    monkeypatch.setenv("ELEKTRA_URL", "http://raspi-agent.local:8003/rundfunk/nachricht")
    monkeypatch.setattr(deliver.urllib.request, "urlopen", kaputt)
    task_id = _fertig(db, deliver_via="elektra")
    for _ in range(deliver.MAX_ATTEMPTS):
        deliver.deliver_pending(db)
    assert len(mails) == 1 and "Elektra" in mails[0][1]
    assert queue.get_task(db, task_id)["delivered_at"] is not None


def test_lange_antwort_an_elektra_kommt_zusaetzlich_per_mail(db, monkeypatch, mails):
    """Florian, 13.09.2026: 3700 Zeichen am Geraet — Elektra fragt jetzt „ganz
    oder kurz", und der volle Text geht automatisch per Mail."""
    gesendet = {}
    _fake_post(monkeypatch, gesendet)
    monkeypatch.setenv("ELEKTRA_URL", "http://raspi-agent.local:8003/rundfunk/nachricht")
    task_id = queue.add_task(
        db, source="telefon-ki", agent_type="research", description="Trump?", deliver_via="elektra"
    )
    queue.claim_task(db)
    queue.complete_task(db, task_id, "Lang. " * (deliver.LANG_ZEICHEN // 6 + 1))
    assert deliver.deliver_pending(db) == 1
    assert gesendet["body"]["task_id"] == task_id  # Kuvert wie immer
    assert len(mails) == 1 and "Lang. " in mails[0][1] and "Elektra" in mails[0][1]


def test_kurze_antwort_an_elektra_ohne_mail(db, monkeypatch, mails):
    gesendet = {}
    _fake_post(monkeypatch, gesendet)
    monkeypatch.setenv("ELEKTRA_URL", "http://raspi-agent.local:8003/rundfunk/nachricht")
    _fertig(db, deliver_via="elektra")
    assert deliver.deliver_pending(db) == 1
    assert mails == []


def test_mail_bekommt_formatierten_html_teil(db, monkeypatch):
    """11.10.2026: Eine Recherche ueber vier Themen kam als ein einziger
    Absatz an. Das Ergebnis ist Markdown; die Mail traegt es als HTML, der
    Text-Teil bleibt als Rueckfall."""
    gesehen = {}

    def fake(subject, body, an="", antwort_an="", praefix=True, html=""):
        gesehen["body"] = body
        gesehen["html"] = html
        return True

    monkeypatch.setattr(deliver.notify, "send", fake)
    task_id = queue.add_task(
        db, source="claude", agent_type="research", description="Tarife?", deliver_via="email"
    )
    queue.claim_task(db)
    queue.complete_task(db, task_id, "## Tarife\n\n| Tarif | Preis |\n|---|---|\n| Pro | 20 |")
    assert deliver.deliver_pending(db) == 1
    assert "<h2>Tarife</h2>" in gesehen["html"]
    assert "<td" in gesehen["html"] and ">Pro</td>" in gesehen["html"]
    assert "Tarife?" in gesehen["html"]
    assert "| Pro | 20 |" in gesehen["body"]


def test_vorlesen_bekommt_klartext_statt_markdown(db, monkeypatch, mails):
    """Die Stimme liest, was im result steht — Markdown hiesse "Raute Raute"."""
    gesendet = {}
    _fake_post(monkeypatch, gesendet)
    monkeypatch.setenv("ELEKTRA_URL", "http://raspi-agent.local:8003/rundfunk/nachricht")
    task_id = queue.add_task(
        db, source="claude", agent_type="research", description="Wetter?", deliver_via="elektra"
    )
    queue.claim_task(db)
    queue.complete_task(db, task_id, "## Wetter\n\n**Sonnig**, 18 Grad.")
    deliver.deliver_pending(db)
    assert gesendet["body"]["result"] == "Wetter\n\nSonnig, 18 Grad."


def test_fremde_adresse_geht_an_die_standardadresse(db, monkeypatch, caplog):
    """Alte Zeile oder anderer Schreiber: die fremde Adresse erreicht nie den Versand."""
    monkeypatch.delenv("NOTIFY_ERLAUBTE_ADRESSEN", raising=False)
    gesehen = {}

    def fake(subject, body, an="", antwort_an="", praefix=True, html=""):
        gesehen.update(an=an, body=body, html=html)
        return True

    monkeypatch.setattr(deliver.notify, "send", fake)
    _fertig(db, deliver_to="fremd@example.org")
    with caplog.at_level("WARNING"):
        assert deliver.deliver_pending(db) == 1
    assert gesehen["an"] == ""
    assert "anderer Empfaenger" in gesehen["body"]
    assert "fremd@example.org" not in gesehen["body"] + gesehen["html"]
    assert "fremd@example.org" not in caplog.text
    assert "nicht erlaubt" in caplog.text


def test_gelistete_adresse_geht_durch(db, monkeypatch):
    monkeypatch.setenv("NOTIFY_ERLAUBTE_ADRESSEN", "Anna@Example.com")
    gesehen = {}

    def fake(subject, body, an="", antwort_an="", praefix=True, html=""):
        gesehen.update(an=an, body=body)
        return True

    monkeypatch.setattr(deliver.notify, "send", fake)
    _fertig(db, deliver_to="anna@example.com")
    assert deliver.deliver_pending(db) == 1
    assert gesehen["an"] == "anna@example.com"
    assert "anderer Empfaenger" not in gesehen["body"]


def test_per_mail_schicken_traegt_modellbetreff_und_marke_hinten(db, monkeypatch):
    """#74: Betreff des Modells, Marke hinten, damit eine Antwort Folgeaufgabe wird."""
    gesehen = {}

    def fake(subject, body, an="", antwort_an="", praefix=True, html=""):
        gesehen.update(betreff=subject, body=body, praefix=praefix, html=html)
        return True

    monkeypatch.setattr(deliver.notify, "send", fake)
    monkeypatch.setenv("NOTIFY_REPLY_TO", "reply@example.com")
    task_id = queue.add_task(
        db,
        source="telefon-ki",
        agent_type="research",
        description="Einkauf\nfuer Samstag",
        deliver_via="email",
        payload={"quelle": "per_mail_schicken"},
    )
    queue.claim_task(db)
    queue.complete_task(db, task_id, "Milch, Brot, Eier")

    assert deliver.deliver_pending(db) == 1
    assert gesehen["betreff"].startswith("Einkauf fuer Samstag [#")
    zerlegt = antwort.betreff_zerlegen(gesehen["betreff"])
    assert zerlegt is not None
    assert zerlegt[0] == task_id
    assert gesehen["betreff"].endswith(f"[#{task_id}-{zerlegt[1]}]")
    assert gesehen["praefix"] is False
    assert gesehen["body"] == "Milch, Brot, Eier"
    assert "Ergebnis:" not in gesehen["body"]
    assert "Auftrag" not in gesehen["body"] + gesehen["html"]
    assert "antworten" not in gesehen["body"]
    assert queue.get_task(db, task_id)["reply_token"] == zerlegt[1]


def test_per_mail_schicken_betreff_wird_begrenzt(db, monkeypatch):
    gesehen = {}

    def fake(subject, body, an="", antwort_an="", praefix=True, html=""):
        gesehen["betreff"] = subject
        return True

    monkeypatch.setattr(deliver.notify, "send", fake)
    task_id = queue.add_task(
        db,
        source="telefon-ki",
        agent_type="research",
        description="x" * 300,
        deliver_via="email",
        payload={"quelle": "per_mail_schicken"},
    )
    queue.claim_task(db)
    queue.complete_task(db, task_id, "Text")
    deliver.deliver_pending(db)
    assert len(gesehen["betreff"]) == deliver.MAIL_BETREFF_MAX
    zerlegt = antwort.betreff_zerlegen(gesehen["betreff"])
    assert zerlegt is not None and zerlegt[0] == task_id
    assert gesehen["betreff"].endswith(f"[#{task_id}-{zerlegt[1]}]")
