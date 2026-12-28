import email.message

import psycopg
import pytest
from psycopg.pq import TransactionStatus
from psycopg.rows import dict_row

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
        self.mails = mails  # [(uid, betreff, absender, text[, message_id])]
        self.gelesen: list[str] = []
        self.markiert: list[str] = []

    def kandidaten(self):
        # Optional ein fuenftes Element: die Message-ID. Ohne -> leer.
        return [(m[0], m[1], m[2], m[4] if len(m) > 4 else "") for m in self.mails]

    def text(self, uid):
        self.gelesen.append(uid)
        return next(m[3] for m in self.mails if m[0] == uid)

    def als_gelesen(self, uid):
        self.markiert.append(uid)


@pytest.fixture(autouse=True)
def _gemeldet_leeren():
    """Die Merkliste ist Modulzustand und darf nicht zwischen Tests lecken."""
    antwort._GEMELDET.clear()
    antwort._LEER_GEMELDET.clear()
    antwort._KOPF_GEMELDET.clear()
    yield
    antwort._GEMELDET.clear()
    antwort._LEER_GEMELDET.clear()
    antwort._KOPF_GEMELDET.clear()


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


VORSATZ = "Abfahrt Stuttgart, Anfang September\n\n"


@pytest.mark.parametrize(
    "kopf",
    [
        # Outlook deutsch und englisch
        "Von: Heim-Agent <a@x.de>\nGesendet: Montag, 14. August 2026 09:00\nAn: Florian\nBetreff: Ergebnis",
        "From: Heim-Agent <a@x.de>\nSent: Monday, August 14, 2026 9:00 AM\nTo: Florian\nSubject: Ergebnis",
        # Gmail-Weiterleitung: kein "Sent", aber "Subject"
        "From: Heim-Agent <a@x.de>\nDate: Mon, 14 Aug 2026\nSubject: Ergebnis\nTo: Florian",
        # Apple Mail
        "Von: Heim-Agent <a@x.de>\n\nBetreff: Ergebnis\nDatum: 14. August 2026",
        "from: Heim-Agent\nsubject: Ergebnis",
    ],
)
def test_von_zeile_mit_mailkopf_schneidet_ab(kopf):
    assert antwort.text_herausschaelen(VORSATZ + kopf + "\n\nalter Text") == VORSATZ.strip()


def test_von_zeile_in_echter_antwort_bleibt():
    roh = "Von: Stuttgart Hbf\nNach: Berlin\nDatum: 5. Januar\nAn: Karin"
    assert antwort.text_herausschaelen(roh) == roh


@pytest.mark.parametrize(
    "roh",
    [
        "Von: Stuttgart\nDatum: 5. Januar\nAn: Karin",
        "From: Stuttgart\nDate: Jan 5\nTo: Berlin",
    ],
)
def test_datum_und_an_reichen_nicht_als_zitatkopf(roh):
    assert antwort.text_herausschaelen(roh) == roh


def test_beweiszeile_nach_mehr_als_fuenf_zeilen_zaehlt_nicht():
    roh = "Von: Stuttgart\n1\n2\n3\n4\n5\nBetreff: Berlin"
    assert antwort.text_herausschaelen(roh) == roh


def test_leere_zeilen_zaehlen_bei_der_reichweite_nicht():
    roh = "Von: Stuttgart\n\n\n1\n\n2\n3\n4\nBetreff: Berlin"
    # Fuenf nicht leere Zeilen nach "Von:", die fuenfte ist "Betreff:".
    assert antwort.text_herausschaelen("Hallo\n" + roh) == "Hallo"


@pytest.mark.parametrize(
    "kopf",
    [
        # Gmail deutsch und englisch, an der Adresse umbrochen
        "Am Mo., 14. Aug. 2026 um 09:00 Uhr schrieb Heim-Agent <\nagent@example.com>:",
        "On Mon, Aug 14, 2026 at 9:00\u202fAM Heim-Agent <agent@example.com>\nwrote:",
        "On Mon, Aug 14, 2026 at 9:00\nAM Heim-Agent <agent@example.com> wrote:",
        # drei Zeilen
        "Am Mo., 14. Aug. 2026 um 09:00 Uhr schrieb\n"
        "Heim-Agent vom Beispielverein Musterstadt <\nagent@example.com>:",
        # Apple Mail
        "Am 14.08.2026 um 09:00 schrieb Heim-Agent <agent@example.com>:",
        "On 14 Aug 2026, at 09:00, Heim-Agent <agent@example.com> wrote:",
        # Outlook
        'Am 14.08.26, 09:00 schrieb "Heim-Agent" <agent@example.com>:',
        "On 8/14/26 9:00 AM, Heim-Agent wrote:",
    ],
)
def test_zitatkopf_der_mailprogramme_schneidet_ab(kopf):
    # Ohne ">" davor: nur der Kopf selbst kann den Schnitt ausloesen.
    assert antwort.text_herausschaelen(f"{VORSATZ}{kopf}\n\n alter Text") == VORSATZ.strip()


def test_langer_anzeigename_wird_erkannt():
    kopf = (
        "On Monday, August 14, 2026 at 9:00 AM Heim-Agent vom Beispielverein "
        "Musterstadt und Umgebung <heim-agent.benachrichtigung@example.com> wrote:"
    )
    assert antwort.text_herausschaelen(f"{VORSATZ}{kopf}\n\n> alt") == VORSATZ.strip()


def test_zitatkopf_ohne_doppelpunkt_mit_zitat_darunter():
    roh = f"{VORSATZ}Am 14.08.2026 um 09:00 schrieb Heim-Agent\n\n> Sevedstorp"
    assert antwort.text_herausschaelen(roh) == VORSATZ.strip()


@pytest.mark.parametrize(
    "roh",
    [
        "Am Freitag schrieb mir Karin, dass sie später kommt.\nBitte Abfahrt Stuttgart ergänzen.",
        "Passt so.\nAm Freitag schrieb mir Karin, dass sie später kommt.",
        "On Friday Karin wrote me that she will be late.\nPlease add Stuttgart.",
        # Doppelpunkt, aber kein Datum: eigener Text darunter bleibt.
        "Am Freitag schrieb Karin:\nIch komme erst um 9.",
        # Datum, aber kein Beleg
        "Am 14.08.2026 schrieb mir Karin, dass sie spaeter kommt.\nBitte aendern.",
        # ueber mehrere Zeilen ohne Adresse ist kein Kopf
        "Am 14.08.2026 um 09:00 kommt der Zug.\nKarin schrieb mir dazu:\nBitte abholen.",
    ],
)
def test_satz_mit_am_schrieb_bleibt(roh):
    assert antwort.text_herausschaelen(roh) == roh


def test_eigene_zeile_direkt_vor_dem_kopf_bleibt():
    roh = "Am 1.8. passt es\nAm 14.08.2026 um 09:00 schrieb Heim-Agent <a@example.com>:\n alt"
    assert antwort.text_herausschaelen(roh) == "Am 1.8. passt es"


@pytest.mark.parametrize(
    "roh",
    [
        "On the way back we should stop at 14:30 in Ulm because my mother, as you may "
        "remember from last week, wrote down these things:\n- bread",
        "Am 14.08.2026 um 09:00 kommt der Zug.\nKarin schrieb mir von karin@example.com "
        "dazu:\nBitte abholen.",
        "Am Freitag um 9:00 schrieb Karin:\nIch komme spaeter.",
        "Am Freitag schrieb der Vermieter zu Wohnung 1204:\nBitte pruefen.",
        "Am 3.8. hatte ich Folgendes geschrieben:\nBitte Stuttgart",
        # vier Zeilen sind kein umbrochener Kopf
        "Am 14.08.2026 um 09:00\nkommt der Zug\nmit Karin\nsie schrieb <k@example.com>:",
        # eine Leerzeile beendet den Kopf
        "Am 14.08.2026 um 09:00 kommt der Zug\n\nKarin schrieb <k@example.com>:\nBitte.",
    ],
)
def test_eigener_text_mit_am_oder_on_bleibt(roh):
    assert antwort.text_herausschaelen(roh) == roh


def test_zitatzeile_beendet_den_kopf():
    roh = "Am 14.08.2026 um 09:00 kommt der Zug\n> Karin schrieb <k@example.com>:"
    assert antwort.text_herausschaelen(roh) == "Am 14.08.2026 um 09:00 kommt der Zug"


@pytest.mark.parametrize(
    "kopf",
    [
        "Am Montag, 28. Dezember 2026 um 17:53:00 MEZ hat Heim-Agent <a@example.com> "
        "Folgendes geschrieben:",
        "Am Montag, 28. Dezember 2026 um 17:53:00 MEZ hat Heim-Agent <a@example.com> "
        "Folgendes\ngeschrieben:",
        "Am Montag, 28. Dezember schrieb Heim-Agent:",
        "Am 28.12.2026 um 17:53 schrieb Heim-Agent <a@example.com>:\u200e",
        "Am 28.12.2026 um 17:53 schrieb\nOn Behalf Team <a@example.com>:",
        "On Dec 28, 2026, at 5:53\u202fPM, Heim-Agent <a@example.com> wrote:",
    ],
)
def test_weitere_zitatkoepfe_schneiden_ab(kopf):
    assert antwort.text_herausschaelen(f"{VORSATZ}{kopf}\n\n alter Text") == VORSATZ.strip()


ADRESSE = '&lt;<a href="mailto:a@example.com">a@example.com</a>&gt;'
ATTR = f"Am Mo., 28. Dez. 2026 um 17:53 Uhr schrieb Heim-Agent {ADRESSE}:"


@pytest.mark.parametrize("einzeilig", [True, False])
@pytest.mark.parametrize(
    "quelle",
    [
        # Gmail
        f'<div dir="ltr">Abfahrt 9 Uhr</div>\n<br>\n<div class="gmail_quote">\n'
        f'<div class="gmail_attr">{ATTR}<br></div>\n'
        f"<blockquote>Ergebnis ALT</blockquote></div>",
        # Apple Mail
        f'<div>Abfahrt 9 Uhr</div>\n<blockquote type="cite">\n<div>Am 28.12.2026 um 17:53 '
        f"schrieb Heim-Agent {ADRESSE}:</div>\n<br>\n<div>Ergebnis ALT</div></blockquote>",
        # Absaetze, englisch
        "<p>Abfahrt 9 Uhr</p>\n<p>On 12/28/26 5:53 PM, Heim-Agent wrote:</p>"
        "<blockquote><p>Ergebnis ALT</p></blockquote>",
    ],
)
def test_zitat_in_reiner_html_mail_wird_abgeschnitten(quelle, einzeilig):
    mail = email.message.EmailMessage()
    mail.set_content(quelle.replace("\n", "") if einzeilig else quelle, subtype="html")
    assert antwort.text_herausschaelen(antwort._nur_text(mail)) == "Abfahrt 9 Uhr"


def test_html_zeichen_werden_dekodiert():
    mail = email.message.EmailMessage()
    mail.set_content("<ul><li>M&uuml;ller &amp; Co</li><li>9&nbsp;Uhr</li></ul>", subtype="html")
    zeilen = [z.strip() for z in antwort._nur_text(mail).splitlines() if z.strip()]
    assert zeilen == ["Müller & Co", "9\xa0Uhr"]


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


def test_antwort_auf_per_mail_schicken_erzeugt_folgeaufgabe(db, imap_env, mails):
    """#74: Marke hinten am Modellbetreff, Ursprung quelle=per_mail_schicken."""
    task_id, token = _erledigt(db, payload={"quelle": "per_mail_schicken"})
    post = FakePostfach(
        [
            (
                "1",
                f"Re: Rezept: Labskaus [#{task_id}-{token}]",
                "florian@example.de",
                "Mach daraus eine Einkaufsliste",
            )
        ]
    )

    assert antwort.hole_antworten(db, postfach=post) == 1

    neu = queue.list_tasks(db, status="queued")[-1]
    assert neu["parent_task_id"] == task_id
    assert "Einkaufsliste" in neu["description"]


def test_folgeaufgabe_traegt_das_bisherige_ergebnis_im_payload(db, imap_env, mails):
    """#142: das Ergebnis steht im Payload, nicht in description."""
    task_id, token = _erledigt(db)
    post = FakePostfach(
        [("1", f"Re: Aufgabe erledigt [#{task_id}-{token}]", "florian@example.de", "nur Zug")]
    )
    antwort.hole_antworten(db, postfach=post)

    neu = queue.list_tasks(db, status="queued")[-1]
    assert neu["payload_json"] == {
        "vorgaenger_id": task_id,
        "bisheriges_ergebnis": "Sevedstorp in Smaland. Startort fehlt.",
    }
    assert "Sevedstorp" not in neu["description"]


def test_langes_ergebnis_landet_gekuerzt_im_payload(db, imap_env, mails):
    task_id, token = _erledigt(db)
    absatz = "x" * 900
    lang = "\n\n".join([absatz] * 12)  # ueber 10000 Zeichen
    assert len(lang) > 10000
    db.execute("UPDATE tasks SET result=%s WHERE id=%s", (lang, task_id))
    db.commit()
    post = FakePostfach(
        [("1", f"Re: Aufgabe erledigt [#{task_id}-{token}]", "florian@example.de", "nur Zug")]
    )
    antwort.hole_antworten(db, postfach=post)

    ergebnis = queue.list_tasks(db, status="queued")[-1]["payload_json"]["bisheriges_ergebnis"]
    vermerk = f"[gekuerzt, volles Ergebnis: get_task_result {task_id}]"
    assert ergebnis.endswith(vermerk)
    koerper = ergebnis[: -len(vermerk)].rstrip()
    assert len(koerper) <= antwort.MAX_ERGEBNIS
    assert koerper.endswith("x" * 900)  # am Absatzende geschnitten


def test_folgeaufgabe_ohne_vorgaenger_ergebnis_bleibt_wie_bisher(db, imap_env, mails):
    task_id, token = _erledigt(db)
    db.execute("UPDATE tasks SET result=NULL WHERE id=%s", (task_id,))
    db.commit()
    post = FakePostfach(
        [("1", f"Re: Aufgabe erledigt [#{task_id}-{token}]", "florian@example.de", "nur Zug")]
    )
    antwort.hole_antworten(db, postfach=post)

    neu = queue.list_tasks(db, status="queued")[-1]
    assert neu["payload_json"] is None
    assert neu["parent_task_id"] == task_id


def test_ergebnis_kuerzen_kurzer_text_bleibt():
    assert antwort.ergebnis_kuerzen("kurz", 7) == "kurz"
    assert antwort.ergebnis_kuerzen("", 7) == ""


def test_ergebnis_kuerzen_genau_an_der_grenze_bleibt_ungekuerzt():
    text = "z" * 6000
    assert antwort.ergebnis_kuerzen(text, 1) == text
    assert antwort.ergebnis_kuerzen(text + "z", 1).endswith("get_task_result 1]")


def test_ergebnis_kuerzen_absatz_vor_der_haelfte_zaehlt_nicht():
    # Einziger Absatzwechsel bei 100 von 6000 Zeichen: hart schneiden.
    text = "a" * 100 + "\n\n" + "b" * 7000
    out = antwort.ergebnis_kuerzen(text, 1)
    assert out.startswith("a" * 100 + "\n\n" + "b" * 100)
    assert len(out.split("\n\n[gekuerzt")[0]) == 6000


def test_ergebnis_kuerzen_ohne_absatz_schneidet_hart():
    out = antwort.ergebnis_kuerzen("y" * 7000, 9)
    assert out.startswith("y" * 6000 + "\n\n[gekuerzt")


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


def _sprachkurs_erledigt(db, agent_type="sprachkurs_auswertung"):
    """Eine erledigte Sprachkurs-Auswertung mit Token, wie telefon-ai sie anlegt."""
    task_id = queue.add_task(
        db,
        source="claude",
        agent_type=agent_type,
        description="Sitzung auswerten",
        deliver_via="email",
        deliver_to="karin",
        payload={"session_id": 42},
        konsument="sprachkurs",
    )
    # sprachkurs-mcp hat eigene claim_task/complete_task-Aequivalente
    # (anderes Repo, eigener konsument-Filter) — hier direkt per SQL erledigt,
    # damit der Test nicht an heim-agent-eigene Queue-Funktionen gebunden ist,
    # die konsument='heim-agent' voraussetzen.
    db.execute("UPDATE tasks SET status='done', result=%s WHERE id=%s", ("Bonjour Karin!", task_id))
    db.commit()
    return task_id, antwort.token_erzeugen(db, task_id)


def _karin_antwortet(task_id, token, text="Danke, das war toll heute!"):
    return FakePostfach([("1", f"Re: [#{task_id}-{token}]", "karin@example.de", text)])


def test_antwort_auf_sprachkurs_aufgabe_erzeugt_sprachkurs_folgeaufgabe(db, imap_env, mails):
    """#52: Karins Antwort wird zur Folgeaufgabe fuer den sprachkurs-Worker —
    im Format, das dragondiver/sprachkurs#34 erwartet."""
    task_id, token = _sprachkurs_erledigt(db)

    assert antwort.hole_antworten(db, postfach=_karin_antwortet(task_id, token)) == 1

    with db.cursor(row_factory=dict_row) as cur:
        neue = cur.execute("SELECT * FROM tasks WHERE id <> %s ORDER BY id", (task_id,)).fetchall()
    assert len(neue) == 1  # genau eine Folgeaufgabe
    neu = neue[0]
    assert neu["konsument"] == "sprachkurs"
    assert neu["source"] == "mail"
    assert neu["agent_type"] == "sprachkurs_auswertung"
    assert neu["deliver_via"] == "email" and neu["deliver_to"] == "karin"
    assert neu["status"] == "queued"
    assert neu["payload_json"] == {"session_id": 42, "karin_antwort": "Danke, das war toll heute!"}
    assert "bisheriges_ergebnis" not in neu["payload_json"]  # #142 gilt nur fuer folgeaufgabe
    assert neu["parent_task_id"] == task_id
    assert queue.list_tasks(db, status="queued") == []  # keine heim-agent-Aufgabe

    t = queue.get_task(db, task_id, konsument="sprachkurs")
    assert t["reply_token_used_at"] is not None
    assert antwort.hole_antworten(db, postfach=_karin_antwortet(task_id, token)) == 0


def test_sprachkurs_antwort_wird_standardmaessig_gemeldet(db, imap_env, mails, monkeypatch):
    monkeypatch.delenv("ANTWORT_MELDUNG_SPRACHKURS", raising=False)
    task_id, token = _sprachkurs_erledigt(db)

    antwort.hole_antworten(db, postfach=_karin_antwortet(task_id, token))

    assert len(mails) == 1
    assert "Karin" in mails[0][0]
    assert "Danke, das war toll heute!" in mails[0][1]


def test_sprachkurs_antwort_ohne_meldung_legt_trotzdem_folgeaufgabe_an(
    db, imap_env, mails, monkeypatch
):
    monkeypatch.setenv("ANTWORT_MELDUNG_SPRACHKURS", "0")
    task_id, token = _sprachkurs_erledigt(db)

    assert antwort.hole_antworten(db, postfach=_karin_antwortet(task_id, token)) == 1

    assert mails == []
    anzahl = db.execute("SELECT count(*) FROM tasks WHERE konsument = 'sprachkurs'").fetchone()[0]
    assert anzahl == 2


def test_antwort_auf_fremden_konsument_entscheidet_ueber_konsument_nicht_agent_type(
    db, imap_env, mails
):
    """#39: Sollte agent_type im sprachkurs-Repo je von 'sprachkurs_auswertung'
    abweichen, darf trotzdem keine heim-agent-Folgeaufgabe aus fremden Inhalten
    entstehen — massgeblich ist die konsument-Spalte."""
    task_id, token = _sprachkurs_erledigt(db, agent_type="irgendwas_anderes")

    assert antwort.hole_antworten(db, postfach=_karin_antwortet(task_id, token)) == 1

    assert queue.list_tasks(db, status="queued") == []  # nichts fuer heim-agent
    with db.cursor(row_factory=dict_row) as cur:
        neu = cur.execute("SELECT * FROM tasks WHERE id <> %s", (task_id,)).fetchone()
    assert neu["konsument"] == "sprachkurs"
    assert neu["agent_type"] == "irgendwas_anderes"  # wie das Original, nicht geraten


def test_ohne_konfiguration_kein_verbindungsversuch(db, monkeypatch, mails):
    monkeypatch.delenv("IMAP_HOST", raising=False)
    monkeypatch.delenv("IMAP_USER", raising=False)
    monkeypatch.delenv("IMAP_PASSWORD", raising=False)

    def darf_nicht(*a, **k):
        raise AssertionError("es wurde trotzdem verbunden")

    monkeypatch.setattr(antwort, "Postfach", darf_nicht)
    assert antwort.hole_antworten(db) == 0
    assert antwort.konfiguriert() is False


class KaputtesPostfach:
    """Wie ein Postfach, dessen Server gerade nicht aufloesbar ist."""

    def kandidaten(self):
        raise OSError(-5, "No address associated with hostname")


def _fehler_seit(db, minuten):
    db.execute(
        "UPDATE heartbeat SET seen_at = now() - make_interval(mins => %s) WHERE name = %s",
        (minuten, antwort.FEHLER_SEIT_MARKE),
    )
    db.commit()


def _melder():
    meldungen = []
    return meldungen, lambda titel, text: meldungen.append(titel)


def test_einzelner_aussetzer_meldet_sich_nicht(db, imap_env):
    """Ein DNS-Schluckauf beim Minutenabruf ist kein Ausfall — am 29.09.2026
    kamen so fuenf Alarm-Mails an einem Tag, obwohl jeder naechste Abruf klappte."""
    meldungen, melde = _melder()
    assert antwort.hole_antworten(db, KaputtesPostfach(), melde) == 0
    assert meldungen == []


def test_anhaltender_ausfall_meldet_sich(db, imap_env):
    meldungen, melde = _melder()
    antwort.hole_antworten(db, KaputtesPostfach(), melde)
    _fehler_seit(db, antwort.FEHLER_GEDULD_MINUTEN)

    antwort.hole_antworten(db, KaputtesPostfach(), melde)
    assert meldungen == ["Postfach nicht erreichbar"]

    antwort.hole_antworten(db, KaputtesPostfach(), melde)
    assert len(meldungen) == 1  # die Stunden-Sperre gilt weiter


def test_erfolgreicher_abruf_setzt_die_geduld_zurueck(db, imap_env, mails):
    meldungen, melde = _melder()
    antwort.hole_antworten(db, KaputtesPostfach(), melde)
    _fehler_seit(db, antwort.FEHLER_GEDULD_MINUTEN)

    antwort.hole_antworten(db, FakePostfach([]), melde)
    antwort.hole_antworten(db, KaputtesPostfach(), melde)

    assert meldungen == []  # neuer Aussetzer, neue Frist


# --- Signatur abschneiden ---------------------------------------------------

SIGNATUR = "Beispielweg 1\n70000 Musterstadt\nTel. 0711 000000\nmax@example.org"


def test_trenner_schneidet_signatur_ab():
    roh = f"Abfahrt 9 Uhr\n\n-- \nMax Muster\n{SIGNATUR}"
    assert antwort.text_herausschaelen(roh) == "Abfahrt 9 Uhr"


def test_trenner_ohne_leerzeichen():
    assert antwort.text_herausschaelen("Ja\n--\nMax") == "Ja"


@pytest.mark.parametrize(
    "rest",
    ["\n".join(f"Punkt {i}" for i in range(9)), "Bitte Stuttgart, nicht Berlin. " * 3],
)
def test_trenner_mit_langem_rest_bleibt(rest):
    roh = f"Hallo\n--\n{rest.strip()}"
    assert antwort.text_herausschaelen(roh) == roh


def test_zweiter_trenner_schneidet_die_signatur_ab():
    eigen = "Hallo\n--\n" + "\n".join(f"Punkt {i}" for i in range(9))
    assert antwort.text_herausschaelen(f"{eigen}\n-- \nMax Muster") == eigen


@pytest.mark.parametrize(
    "gruss",
    [
        "Viele Gr\u00fc\u00dfe",
        "freundliche gr\u00fc\u00dfe,",
        "Mit freundlichen Gr\u00fc\u00dfen",
        "Beste Gr\u00fc\u00dfe",
        "Liebe Gr\u00fc\u00dfe Max",
        "LG",
        "Gru\u00df, Max",
    ],
)
def test_grusszeile_schneidet_signatur_ab(gruss):
    roh = f"Abfahrt 9 Uhr\n\n{gruss}\nMax Muster\n{SIGNATUR}"
    assert antwort.text_herausschaelen(roh) == "Abfahrt 9 Uhr"


def test_gruss_mit_langem_rest_bleibt():
    rest = "\n".join(f"Zeile {i}" for i in range(9))
    roh = f"Erst\nViele Gr\u00fc\u00dfe\n{rest}"
    assert "Viele Gr\u00fc\u00dfe" in antwort.text_herausschaelen(roh)


def test_gruss_mit_langer_zeile_bleibt():
    roh = "Erst\nViele Gr\u00fc\u00dfe\n" + "x" * 81
    assert "Viele Gr\u00fc\u00dfe" in antwort.text_herausschaelen(roh)


def test_gruss_mitten_im_satz_bleibt():
    assert antwort.text_herausschaelen("Danke, Gru\u00df Florian") == "Danke, Gru\u00df Florian"


def test_danke_gruss_florian_nur_danke_bleibt():
    roh = "Danke\nGru\u00df Florian"
    assert antwort.text_herausschaelen(roh) == "Danke"


@pytest.mark.parametrize(
    "roh",
    [
        "Gru\u00df an Karin\nBitte X erledigen",
        "Viele Gr\u00fc\u00dfe an Oma und Opa\n- Milch\n- Brot",
        "Erst\nViele Gr\u00fc\u00dfe von Tom",
        "Erst\nLG w\u00e4re toll",
        "Erst\nLiebe Gr\u00fc\u00dfe an alle, bis morgen",
        "Erst\nLiebe Gr\u00fc\u00dfe an alle\nBitte X",
    ],
)
def test_gruss_im_inhalt_bleibt(roh):
    assert antwort.text_herausschaelen(roh) == roh


def test_gruss_in_erster_zeile_ist_anrede():
    roh = "Viele Gr\u00fc\u00dfe\nBitte Milch kaufen"
    assert antwort.text_herausschaelen(roh) == roh


def test_gruss_mit_zwei_namenswoertern_schneidet():
    roh = "Ja\nViele Gr\u00fc\u00dfe Max Muster\nBeispielweg 1"
    assert antwort.text_herausschaelen(roh) == "Ja"


# --- eine Zeile je Mail im Log (#157) ---------------------------------------

ZEILE = "Marke ohne gueltigen Token"


def _zeilen(caplog):
    return [r for r in caplog.records if ZEILE in r.getMessage()]


def _verbraucht(db):
    task_id, token = _erledigt(db)
    db.execute("UPDATE tasks SET reply_token_used_at = now() WHERE id = %s", (task_id,))
    db.commit()
    return task_id, token


def test_verbrauchte_marke_wird_nur_einmal_gemeldet(db, imap_env, mails, caplog):
    task_id, token = _verbraucht(db)
    p = FakePostfach([("1", f"Re: x [#{task_id}-{token}]", "a@x.de", "Hallo", "<a@x>")])
    with caplog.at_level("INFO", logger="antwort"):
        antwort.hole_antworten(db, postfach=p)
        antwort.hole_antworten(db, postfach=p)
    assert len(_zeilen(caplog)) == 1
    assert p.gelesen == []  # fremd bleibt ungelesen


def test_zwei_mails_mit_derselben_marke_melden_je_einmal(db, imap_env, mails, caplog):
    task_id, token = _verbraucht(db)
    betreff = f"Re: x [#{task_id}-{token}]"
    p = FakePostfach(
        [("1", betreff, "a@x.de", "A", "<a@x>"), ("2", betreff, "a@x.de", "B", "<b@x>")]
    )
    with caplog.at_level("INFO", logger="antwort"):
        antwort.hole_antworten(db, postfach=p)
        antwort.hole_antworten(db, postfach=p)
    assert len(_zeilen(caplog)) == 2


def test_sequenznummer_verschiebt_sich_gleiche_mail_bleibt_still(db, imap_env, mails, caplog):
    task_id, token = _verbraucht(db)
    betreff = f"Re: x [#{task_id}-{token}]"
    with caplog.at_level("INFO", logger="antwort"):
        antwort.hole_antworten(db, FakePostfach([("5", betreff, "a@x.de", "A", "<a@x>")]))
        antwort.hole_antworten(db, FakePostfach([("4", betreff, "a@x.de", "A", "<a@x>")]))
    assert len(_zeilen(caplog)) == 1


def test_gueltige_antwort_wird_weiter_verarbeitet_und_danach_still(db, imap_env, mails, caplog):
    task_id, token = _erledigt(db)
    p = FakePostfach([("1", f"Re: x [#{task_id}-{token}]", "a@x.de", "Ergaenzung", "<a@x>")])
    with caplog.at_level("INFO", logger="antwort"):
        assert antwort.hole_antworten(db, postfach=p) == 1
        assert antwort.hole_antworten(db, postfach=p) == 0
    assert _zeilen(caplog) == []


def test_speicher_schrumpft_wenn_mail_aus_dem_fenster_faellt(db, imap_env, mails, caplog):
    task_id, token = _verbraucht(db)
    betreff = f"Re: x [#{task_id}-{token}]"
    alt = FakePostfach([("1", betreff, "a@x.de", "A", "<a@x>")])
    with caplog.at_level("INFO", logger="antwort"):
        antwort.hole_antworten(db, postfach=alt)
        assert len(antwort._GEMELDET) == 1
        antwort.hole_antworten(db, postfach=FakePostfach([]))
        assert antwort._GEMELDET == set()
        # Taucht sie wieder auf (z. B. nach Neustart), darf sie wieder melden.
        antwort.hole_antworten(db, postfach=alt)
    assert len(_zeilen(caplog)) == 2


def test_ohne_message_id_gilt_betreff_und_absender(db, imap_env, mails, caplog):
    task_id, token = _verbraucht(db)
    betreff = f"Re: x [#{task_id}-{token}]"
    p = FakePostfach([("1", betreff, "a@x.de", "A"), ("2", betreff, "b@x.de", "B")])
    with caplog.at_level("INFO", logger="antwort"):
        antwort.hole_antworten(db, postfach=p)
        antwort.hole_antworten(db, postfach=p)
    assert len(_zeilen(caplog)) == 2  # zwei Absender, je einmal


# --- Postfach.kandidaten() gegen ein gefaelschtes imaplib-Objekt -------------


class FakeImap:
    def __init__(self, koepfe):
        self.koepfe = koepfe  # {nr: bytes}

    def search(self, *_):
        return "OK", [" ".join(self.koepfe).encode()]

    def fetch(self, nr, _teile):
        return "OK", [(b"x", self.koepfe[nr.decode()])]


def _kandidaten(*roh_koepfe):
    p = antwort.Postfach.__new__(antwort.Postfach)
    p._m = FakeImap({str(i + 1): k for i, k in enumerate(roh_koepfe)})
    return p.kandidaten()


def test_kandidaten_normale_message_id():
    k = _kandidaten(b"Subject: Re: x\r\nFrom: a@x.de\r\nMessage-ID: <abc@x.de>\r\n\r\n")
    assert k == [("1", "Re: x", "a@x.de", "<abc@x.de>")]


def test_kandidaten_gefaltete_message_id():
    k = _kandidaten(b"Subject: Re: x\r\nFrom: a@x.de\r\nMessage-ID:\r\n <abc@x.de>\r\n\r\n")
    assert k[0][3] == "<abc@x.de>"


def test_kandidaten_ohne_message_id_ist_leer():
    k = _kandidaten(b"Subject: Re: x\r\nFrom: a@x.de\r\n\r\n")
    assert k[0][3] == ""


def test_kandidaten_message_id_mit_rohen_8bit_bytes_stuerzt_nicht_ab():
    k = _kandidaten(b"Subject: Re: x\r\nFrom: a@x.de\r\nMessage-ID: <\xe4\xf6@x.de>\r\n\r\n")
    assert len(k) == 1
    assert isinstance(k[0][3], str)


# --- leere Antwort nur einmal melden (#160) ---------------------------------


def _leer(task_id, token, uid="1", mid="<l@x>"):
    return (uid, f"Re: x [#{task_id}-{token}]", "a@x.de", "> nur das Zitat", mid)


def test_leere_antwort_wird_nur_einmal_gemeldet_und_nur_einmal_geholt(db, imap_env, mails):
    task_id, token = _erledigt(db)
    p = FakePostfach([_leer(task_id, token)])
    antwort.hole_antworten(db, postfach=p)
    antwort.hole_antworten(db, postfach=p)
    assert len(mails) == 1
    assert p.gelesen == ["1"]  # im zweiten Durchlauf nicht erneut geholt


def test_leere_antwort_laesst_die_marke_gueltig(db, imap_env, mails):
    task_id, token = _erledigt(db)
    antwort.hole_antworten(db, postfach=FakePostfach([_leer(task_id, token)]))
    assert antwort.pruefe_token(db, task_id, token) is not None


def test_gescheiterte_meldung_wird_nicht_vermerkt(db, imap_env, monkeypatch):
    task_id, token = _erledigt(db)
    versuche = []

    def kaputt(subject, body, an=""):
        versuche.append(subject)
        return False

    monkeypatch.setattr(antwort.notify, "send", kaputt)
    p = FakePostfach([_leer(task_id, token)])
    antwort.hole_antworten(db, postfach=p)
    antwort.hole_antworten(db, postfach=p)
    assert len(versuche) == 2


def test_zweite_richtige_antwort_kommt_nach_leerer_an_und_alte_leere_bleibt_still(
    db, imap_env, mails, caplog
):
    task_id, token = _erledigt(db)
    leer = _leer(task_id, token)
    antwort.hole_antworten(db, postfach=FakePostfach([leer]))
    richtig = ("2", f"Re: x [#{task_id}-{token}]", "a@x.de", "Abfahrt Stuttgart", "<r@x>")
    p = FakePostfach([leer, richtig])
    with caplog.at_level("INFO", logger="antwort"):
        assert antwort.hole_antworten(db, postfach=p) == 1
        assert antwort.hole_antworten(db, postfach=p) == 0
    assert p.gelesen == ["2"]
    assert _zeilen(caplog) == []  # die alte leere Mail macht keine neue Zeile
    assert len(mails) == 1


def test_zweite_andere_leere_mail_bekommt_eigene_meldung(db, imap_env, mails):
    task_id, token = _erledigt(db)
    p = FakePostfach([_leer(task_id, token), _leer(task_id, token, "2", "<m@x>")])
    antwort.hole_antworten(db, postfach=p)
    antwort.hole_antworten(db, postfach=p)
    assert len(mails) == 2


def _richtig(task_id, token, uid="2", mid=""):
    return (uid, f"Re: x [#{task_id}-{token}]", "a@x.de", "Abfahrt Stuttgart", mid)


def test_ohne_message_id_leer_dann_richtig_getrennte_durchlaeufe(db, imap_env, mails):
    task_id, token = _erledigt(db)
    antwort.hole_antworten(db, postfach=FakePostfach([_leer(task_id, token, mid="")]))
    p = FakePostfach([_leer(task_id, token, mid=""), _richtig(task_id, token)])
    assert antwort.hole_antworten(db, postfach=p) == 1
    assert len(queue.list_tasks(db, status="queued")) == 1
    assert len(mails) == 1


@pytest.mark.parametrize("leer_zuerst", [True, False])
def test_ohne_message_id_leer_und_richtig_im_selben_durchlauf(db, imap_env, mails, leer_zuerst):
    task_id, token = _erledigt(db)
    leer, richtig = _leer(task_id, token, mid=""), _richtig(task_id, token)
    p = FakePostfach([leer, richtig] if leer_zuerst else [richtig, leer])
    assert antwort.hole_antworten(db, postfach=p) == 1
    assert len(queue.list_tasks(db, status="queued")) == 1


def test_ohne_message_id_leere_mail_ueber_zwei_durchlaeufe_eine_meldung(db, imap_env, mails):
    task_id, token = _erledigt(db)
    p = FakePostfach([_leer(task_id, token, mid="")])
    antwort.hole_antworten(db, postfach=p)
    antwort.hole_antworten(db, postfach=p)
    assert len(mails) == 1


def test_ohne_message_id_alte_leere_mail_bleibt_nach_richtiger_still(db, imap_env, mails, caplog):
    task_id, token = _erledigt(db)
    leer, richtig = _leer(task_id, token, mid=""), _richtig(task_id, token)
    antwort.hole_antworten(db, postfach=FakePostfach([leer]))
    antwort.hole_antworten(db, postfach=FakePostfach([leer, richtig]))
    with caplog.at_level("INFO", logger="antwort"):
        antwort.hole_antworten(db, postfach=FakePostfach([leer, richtig]))
    assert _zeilen(caplog) == []
    assert len(mails) == 1


def test_unbekannter_zeichensatz_im_betreff_wirft_nicht():
    # =?foo-bar?q?...?= liess LookupError bis in den Worker laufen.
    assert antwort._entziffern("=?foo-bar?q?hallo?=") == "hallo"


def test_unbekannter_zeichensatz_im_text_wirft_nicht():
    import email

    roh = (
        b"Subject: x\r\nContent-Type: text/plain; charset=x-unknown\r\n"
        b"Content-Transfer-Encoding: 8bit\r\n\r\nAntwort\r\n"
    )
    assert antwort._nur_text(email.message_from_bytes(roh)).strip() == "Antwort"


@pytest.mark.parametrize("zeichensatz", ["utf\x00", "idna"])
def test_unbrauchbarer_zeichensatz_faellt_auf_utf8_zurueck(zeichensatz):
    assert antwort._dekodieren("Grüße".encode(), zeichensatz) == "Grüße"


def test_abweichender_absender_steht_nicht_im_log(db, imap_env, mails, caplog, monkeypatch):
    monkeypatch.setenv("NOTIFY_EMAIL_FLORIAN", "florian@example.com")
    task_id, token = _erledigt(db)
    absender = "Fremd <fremd@example.com>\nERROR gefaelscht"
    p = FakePostfach([("1", f"Re: x [#{task_id}-{token}]", absender, "Hallo", "<a@x>")])
    with caplog.at_level("INFO", logger="antwort"):
        assert antwort.hole_antworten(db, postfach=p) == 1
    warnungen = [r.getMessage() for r in caplog.records if r.levelname == "WARNING"]
    assert len(warnungen) == 1
    assert "fremd@example.com" not in warnungen[0]
    assert "\n" not in warnungen[0]


# --- eine kaputte Mail haelt die anderen nicht auf --------------------------


class WerfendesPostfach(FakePostfach):
    """text() wirft fuer die genannten Nummern."""

    def __init__(self, mails, kaputt, fehler=None):
        super().__init__(mails)
        self.kaputt = kaputt
        self.fehler = fehler or ValueError("GEHEIMER-INHALT")

    def text(self, uid):
        if uid in self.kaputt:
            raise self.fehler
        return super().text(uid)


def _antwort_fehler(caplog):
    return [r for r in caplog.records if r.levelname == "ERROR" and r.name == "antwort"]


def _zwei_mails(db):
    a = _erledigt(db)
    b = _erledigt(db)
    return (
        a,
        b,
        [
            ("1", f"Re: x [#{a[0]}-{a[1]}]", "a@x.de", "Erste", "<a@x>"),
            ("2", f"Re: x [#{b[0]}-{b[1]}]", "a@x.de", "Zweite", "<b@x>"),
        ],
    )


def test_kaputte_mail_wird_uebersprungen_die_naechste_laeuft(db, imap_env, mails, caplog):
    _, _, m = _zwei_mails(db)
    p = WerfendesPostfach(m, kaputt={"1"})
    with caplog.at_level("INFO", logger="antwort"):
        assert antwort.hole_antworten(db, postfach=p) == 1
    fehler = _antwort_fehler(caplog)
    assert len(fehler) == 1
    assert "ValueError" in fehler[0].getMessage()
    assert "GEHEIMER-INHALT" not in fehler[0].getMessage()
    assert fehler[0].exc_info is None  # kein Traceback mit Ausnahmetext


def test_kaputte_mail_steht_nur_einmal_im_log(db, imap_env, mails, caplog):
    _, _, m = _zwei_mails(db)
    p = WerfendesPostfach(m, kaputt={"1"})
    with caplog.at_level("INFO", logger="antwort"):
        antwort.hole_antworten(db, postfach=p)
        antwort.hole_antworten(db, postfach=p)
        antwort.hole_antworten(db, postfach=p)
    assert len(_antwort_fehler(caplog)) == 1


def test_kaputte_mail_bringt_keinen_inhalt_ins_log(db, imap_env, mails, caplog):
    a, _, m = _zwei_mails(db)
    m[0] = (m[0][0], m[0][1], "geheim@absender.de", m[0][3], m[0][4])
    with caplog.at_level("DEBUG", logger="antwort"):
        antwort.hole_antworten(db, postfach=WerfendesPostfach(m, kaputt={"1"}))
    log = "\n".join(r.getMessage() for r in caplog.records)
    assert "geheim@absender.de" not in log
    assert "Erste" not in log
    assert "Re: x" not in log


def test_abgebrochene_transaktion_haengt_nicht_an_der_verbindung(db, imap_env, mails, monkeypatch):
    _, _, m = _zwei_mails(db)
    echt = antwort.folgeaufgabe

    def halb(conn, original, text):
        if text == "Erste":
            conn.execute("UPDATE tasks SET result = 'halb' WHERE id = %s", (original["id"],))
            raise RuntimeError("nach dem Schreiben")
        return echt(conn, original, text)

    monkeypatch.setattr(antwort, "folgeaufgabe", halb)
    assert antwort.hole_antworten(db, postfach=FakePostfach(m)) == 1
    assert db.info.transaction_status == TransactionStatus.IDLE
    # Die halbe Schreibung ist zurueckgenommen.
    assert db.execute("SELECT count(*) FROM tasks WHERE result = 'halb'").fetchone()[0] == 0


def test_fehler_nach_dem_anlegen_legt_keine_zweite_folgeaufgabe_an(
    db, imap_env, mails, monkeypatch
):
    task_id, token = _sprachkurs_erledigt(db)
    p = FakePostfach([("1", f"Re: x [#{task_id}-{token}]", "a@x.de", "Antwort", "<a@x>")])

    def kaputt(*a, **k):
        raise RuntimeError("Mail raus ging nicht")

    monkeypatch.setattr(antwort.notify, "send", kaputt)
    antwort.hole_antworten(db, postfach=p)
    antwort.hole_antworten(db, postfach=p)
    n = db.execute("SELECT count(*) FROM tasks WHERE parent_task_id = %s", (task_id,)).fetchone()[0]
    assert n == 1


@pytest.mark.parametrize(
    "fehler",
    [psycopg.OperationalError("db weg"), OSError("netz weg")],
)
def test_verbindungsfehler_gehen_weiter_nach_oben(db, imap_env, fehler):
    task_id, token = _erledigt(db)
    p = WerfendesPostfach(
        [("1", f"Re: x [#{task_id}-{token}]", "a@x.de", "Hallo", "<a@x>")],
        kaputt={"1"},
        fehler=fehler,
    )
    if isinstance(fehler, psycopg.Error):
        with pytest.raises(psycopg.Error):
            antwort._durchlauf(db, p, lambda *a: True)
    else:
        # hole_antworten kennt OSError schon: meldet es als Ausfall, wirft nicht.
        assert antwort.hole_antworten(db, postfach=p, notifier=lambda *a: True) == 0


def test_kandidaten_kaputte_kopfzeile_haelt_die_uebrigen_nicht_auf(caplog):
    class Kaputt(FakeImap):
        def fetch(self, nr, teile):
            if nr == b"1":
                raise ValueError("GEHEIMER-KOPF")
            return super().fetch(nr, teile)

    p = antwort.Postfach.__new__(antwort.Postfach)
    p._m = Kaputt({"1": b"", "2": b"Subject: Re: x\r\nFrom: a@x.de\r\n\r\n"})
    with caplog.at_level("INFO", logger="antwort"):
        assert p.kandidaten() == [("2", "Re: x", "a@x.de", "")]
        p.kandidaten()
    fehler = _antwort_fehler(caplog)
    assert len(fehler) == 1
    assert "GEHEIMER-KOPF" not in fehler[0].getMessage()
