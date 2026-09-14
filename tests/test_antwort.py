import pytest

from heim_agent import antwort, queue


@pytest.fixture
def imap_env(monkeypatch):
    monkeypatch.setenv("IMAP_HOST", "imap.example.de")
    monkeypatch.setenv("IMAP_USER", "antwort@example.de")
    monkeypatch.setenv("IMAP_PASSWORD", "geheim")


class FakePostfach:
    """Postfach ohne Netz.

    Der Text wird nur auf Anforderung geliefert — und zaehlt mit, wofuer.
    Genau darauf ruht der Spam-Schutz: was keinen gueltigen Token hat, darf
    nie gelesen werden.
    """

    def __init__(self, mails):
        self.mails = mails  # [(uid, betreff, absender, text)]
        self.gelesen: list[str] = []
        self.markiert: list[str] = []

    def kandidaten(self):
        return [(uid, betreff, absender) for uid, betreff, absender, _ in self.mails]

    def text(self, uid):
        self.gelesen.append(uid)
        return next(t for u, _, _, t in self.mails if u == uid)

    def als_gelesen(self, uid):
        self.markiert.append(uid)


@pytest.fixture
def mails(monkeypatch):
    class Kasten(list):
        def send(self, subject, body, an=""):
            self.append((subject, body))
            return True

    kasten = Kasten()
    monkeypatch.setattr(antwort.notify, "send", kasten.send)
    return kasten


def _erledigt(db, **kw):
    """Eine erledigte Aufgabe mit Mail-Zustellung und Token."""
    kw.setdefault("deliver_via", "email")
    kw.setdefault("deliver_to", "florian")
    task_id = queue.add_task(
        db,
        source="telefon-ki",
        agent_type="research",
        description="Verbindung nach Bullerbue suchen",
        **kw,
    )
    queue.claim_task(db)
    queue.complete_task(db, task_id, "Sevedstorp in Smaland. Startort fehlt.")
    token = antwort.token_erzeugen(db, task_id)
    return task_id, token


# --- Betreff ----------------------------------------------------------------


@pytest.mark.parametrize(
    "betreff",
    [
        "Re: [Heim-Agent] Aufgabe erledigt [#26-f3a9c1x2ab]",
        "AW: [Heim-Agent] Aufgabe erledigt [#26-f3a9c1x2ab]",
        "Re: AW: Re: Aufgabe erledigt [#26-f3a9c1x2ab]",
        "[#26-f3a9c1x2ab]",
    ],
)
def test_token_wird_aus_dem_betreff_gelesen(betreff):
    assert antwort.betreff_zerlegen(betreff) == (26, "f3a9c1x2ab")


@pytest.mark.parametrize(
    "betreff",
    [
        "Re: Aufgabe erledigt",
        "",
        "[#26-kurz]",  # Token zu kurz
        "[#26 f3a9c1x2ab]",  # Trenner fehlt
        "Re: [Heim-Agent] Rechnung 26",
    ],
)
def test_betreff_ohne_gueltige_marke(betreff):
    assert antwort.betreff_zerlegen(betreff) is None


# --- Token ------------------------------------------------------------------


def test_gueltiger_token(db):
    task_id, token = _erledigt(db)
    assert antwort.pruefe_token(db, task_id, token)["id"] == task_id


def test_unbekannter_token(db):
    task_id, _ = _erledigt(db)
    assert antwort.pruefe_token(db, task_id, "xxxxxxxxxx") is None


def test_token_zur_falschen_aufgabe(db):
    """Die Nummer im Betreff allein reicht nicht."""
    _, token = _erledigt(db)
    zweite, _ = _erledigt(db)
    assert antwort.pruefe_token(db, zweite, token) is None


def test_verbrauchter_token(db):
    task_id, token = _erledigt(db)
    db.execute("UPDATE tasks SET reply_token_used_at = now() WHERE id = %s", (task_id,))
    db.commit()
    assert antwort.pruefe_token(db, task_id, token) is None


def test_abgelaufener_token(db):
    task_id, token = _erledigt(db)
    db.execute(
        "UPDATE tasks SET delivered_at = now() - interval '15 days' WHERE id = %s", (task_id,)
    )
    db.commit()
    assert antwort.pruefe_token(db, task_id, token) is None


# --- Text herausschaelen ----------------------------------------------------


@pytest.mark.parametrize(
    "roh",
    [
        "Abfahrt Stuttgart, Anfang September\n\n> Am 14.08. schrieb Heim-Agent:\n> Sevedstorp",
        "Abfahrt Stuttgart, Anfang September\n\nAm 14.08.2026 schrieb Heim-Agent:\n Sevedstorp",
        "Abfahrt Stuttgart, Anfang September\n\nOn Aug 14 2026, Heim-Agent wrote:\n Sevedstorp",
        "Abfahrt Stuttgart, Anfang September\n\nVon: Heim-Agent\nGesendet: 14.08.",
        "Abfahrt Stuttgart, Anfang September\n\n-----Ursprüngliche Nachricht-----\nalt",
    ],
)
def test_zitat_wird_abgeschnitten(roh):
    assert antwort.text_herausschaelen(roh) == "Abfahrt Stuttgart, Anfang September"


def test_ueberlanger_text_wird_gekappt():
    assert len(antwort.text_herausschaelen("x" * 5000)) == antwort.MAX_TEXT


@pytest.mark.parametrize("roh", ["", "   \n\n  ", "> nur zitat\n> mehr zitat"])
def test_leere_antwort_bleibt_leer(roh):
    assert antwort.text_herausschaelen(roh) == ""


# --- Der Durchlauf ----------------------------------------------------------


def test_antwort_erzeugt_folgeaufgabe(db, imap_env, mails):
    task_id, token = _erledigt(db)
    post = FakePostfach(
        [
            (
                "1",
                f"Re: Aufgabe erledigt [#{task_id}-{token}]",
                "florian@example.de",
                "Abfahrt Stuttgart, Anfang September",
            )
        ]
    )

    assert antwort.hole_antworten(db, postfach=post) == 1

    neu = queue.list_tasks(db, status="queued")[-1]
    assert neu["parent_task_id"] == task_id
    assert "Verbindung nach Bullerbue" in neu["description"]
    assert "Abfahrt Stuttgart" in neu["description"]
    assert neu["deliver_via"] == "email" and neu["deliver_to"] == "florian"
    assert neu["source"] == "mail"


def test_fremde_mail_wird_nicht_einmal_gelesen(db, imap_env, mails):
    """Der Kern des Spam-Schutzes: ohne Token kein Textabruf."""
    post = FakePostfach([("1", "Gewinnen Sie ein iPhone!", "spam@example.com", "Klicken Sie hier")])

    assert antwort.hole_antworten(db, postfach=post) == 0
    assert post.gelesen == []
    assert post.markiert == []


def test_zweiter_durchlauf_legt_nichts_nach(db, imap_env, mails):
    """Der verbrauchte Token sichert das, nicht ein Kennzeichen im Postfach."""
    task_id, token = _erledigt(db)
    post = FakePostfach(
        [("1", f"Re: [#{task_id}-{token}]", "florian@example.de", "Abfahrt Stuttgart")]
    )

    assert antwort.hole_antworten(db, postfach=post) == 1
    assert antwort.hole_antworten(db, postfach=post) == 0
    assert len(queue.list_tasks(db, status="queued")) == 1


def test_verarbeitete_mail_wird_als_gelesen_markiert(db, imap_env, mails):
    task_id, token = _erledigt(db)
    post = FakePostfach(
        [("7", f"Re: [#{task_id}-{token}]", "florian@example.de", "Abfahrt Stuttgart")]
    )
    antwort.hole_antworten(db, postfach=post)
    assert post.markiert == ["7"]


def test_leere_antwort_legt_nichts_an_und_meldet_sich(db, imap_env, mails):
    """'Danke' ist ein Missverstaendnis, kein Auftrag."""
    task_id, token = _erledigt(db)
    post = FakePostfach(
        [("1", f"Re: [#{task_id}-{token}]", "florian@example.de", "> nur das Zitat")]
    )

    assert antwort.hole_antworten(db, postfach=post) == 0
    assert queue.list_tasks(db, status="queued") == []
    assert len(mails) == 1


def test_antwort_auf_sprachkurs_aufgabe_erzeugt_keine_folgeaufgabe(db, imap_env, mails):
    """§4.9: der Reply-Flow ist fuer Karin geschlossen — trifft trotzdem
    eine passende Marke ein, geht sie an Florian statt in die Recherche."""
    task_id = queue.add_task(
        db,
        source="claude",
        agent_type="sprachkurs_auswertung",
        description="Sitzung auswerten",
        deliver_via="email",
        deliver_to="karin",
        konsument="sprachkurs",
    )
    # sprachkurs-mcp hat eigene claim_task/complete_task-Aequivalente
    # (anderes Repo, eigener konsument-Filter) — hier direkt per SQL erledigt,
    # damit der Test nicht an heim-agent-eigene Queue-Funktionen gebunden ist,
    # die konsument='heim-agent' voraussetzen.
    db.execute("UPDATE tasks SET status='done', result=%s WHERE id=%s", ("Bonjour Karin!", task_id))
    db.commit()
    token = antwort.token_erzeugen(db, task_id)

    post = FakePostfach(
        [("1", f"Re: [#{task_id}-{token}]", "karin@example.de", "Danke, das war toll heute!")]
    )

    assert antwort.hole_antworten(db, postfach=post) == 0
    anzahl = db.execute("SELECT count(*) FROM tasks").fetchone()[0]
    assert anzahl == 1  # keine Folgeaufgabe, nur die urspruengliche Zeile
    assert len(mails) == 1
    assert "Karin" in mails[0][0]
    assert "Danke, das war toll heute!" in mails[0][1]
    t = queue.get_task(db, task_id, konsument="sprachkurs")
    assert t["reply_token_used_at"] is not None


def test_antwort_auf_fremden_konsument_entscheidet_ueber_konsument_nicht_agent_type(
    db, imap_env, mails
):
    """#39: Sollte agent_type im sprachkurs-Repo je von 'sprachkurs_auswertung'
    abweichen, darf trotzdem keine heim-agent-Folgeaufgabe aus fremden Inhalten
    entstehen — massgeblich ist die konsument-Spalte."""
    task_id = queue.add_task(
        db,
        source="claude",
        agent_type="irgendwas_anderes",
        description="Sitzung auswerten",
        deliver_via="email",
        deliver_to="karin",
        konsument="sprachkurs",
    )
    db.execute("UPDATE tasks SET status='done', result=%s WHERE id=%s", ("Bonjour!", task_id))
    db.commit()
    token = antwort.token_erzeugen(db, task_id)

    post = FakePostfach(
        [("1", f"Re: [#{task_id}-{token}]", "karin@example.de", "Danke, das war toll heute!")]
    )

    assert antwort.hole_antworten(db, postfach=post) == 0
    anzahl = db.execute("SELECT count(*) FROM tasks").fetchone()[0]
    assert anzahl == 1  # keine Folgeaufgabe, obwohl agent_type nicht erkannt wird
    assert len(mails) == 1


def test_ohne_konfiguration_kein_verbindungsversuch(db, monkeypatch, mails):
    monkeypatch.delenv("IMAP_HOST", raising=False)
    monkeypatch.delenv("IMAP_USER", raising=False)
    monkeypatch.delenv("IMAP_PASSWORD", raising=False)

    def darf_nicht(*a, **k):
        raise AssertionError("es wurde trotzdem verbunden")

    monkeypatch.setattr(antwort, "Postfach", darf_nicht)
    assert antwort.hole_antworten(db) == 0
    assert antwort.konfiguriert() is False
