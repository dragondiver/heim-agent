import json
import urllib.error

import pytest

from heim_agent import queue, routine


class FakeAntwort:
    def __init__(self, status=202, body=None):
        self.status = status
        self._body = json.dumps(
            body
            or {
                "claude_code_session_id": "session_01ABC",
                "claude_code_session_url": "https://claude.ai/code/session_01ABC",
                "type": "routine_fire",
            }
        ).encode()

    def read(self):
        return self._body

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False


@pytest.fixture
def routine_env(monkeypatch):
    monkeypatch.setenv(
        "CLAUDE_ROUTINE_FIRE_URL", "https://api.anthropic.com/v1/claude_code/routines/trig_X/fire"
    )
    monkeypatch.setenv("CLAUDE_ROUTINE_API_KEY", "sk-ant-oat01-testtoken")


@pytest.fixture
def schuesse(monkeypatch, routine_env):
    """Faengt die POSTs ab; Erfolg ist steuerbar."""

    class Protokoll(list):
        status = 202

        def urlopen(self, req, timeout=None):
            self.append(req)
            if self.status >= 400:
                raise urllib.error.HTTPError(
                    req.full_url,
                    self.status,
                    "Unauthorized",
                    {},
                    __import__("io").BytesIO(b'{"error":"expired"}'),
                )
            return FakeAntwort(self.status)

    p = Protokoll()
    monkeypatch.setattr(routine.urllib.request, "urlopen", p.urlopen)
    return p


@pytest.fixture
def mails(monkeypatch):
    class Kasten(list):
        def send(self, subject, body):
            self.append((subject, body))
            return True

    kasten = Kasten()
    monkeypatch.setattr(routine.notify, "send", kasten.send)
    return kasten


def _offen(db, **kw):
    return queue.add_task(
        db,
        source="telefon-ki",
        agent_type="research",
        description="Wie weit ist es nach Rom?",
        **kw,
    )


# --- Kandidaten -------------------------------------------------------------


def test_faellige_offene_aufgabe_ist_kandidat(db):
    task_id = _offen(db)
    assert [k["id"] for k in routine.kandidaten(db)] == [task_id]


def test_sprachkurs_profil_feuert_nur_fuer_sprachkurs_aufgaben(db, monkeypatch, routine_env):
    # routine_env setzt CLAUDE_ROUTINE_* — lokal stand das zufaellig in
    # der .env, auf dem CI-Runner nicht: dort feuerte RECHERCHE nie.
    monkeypatch.setenv("CLAUDE_SPRACHKURS_FIRE_URL", "https://x/fire")
    monkeypatch.setenv("CLAUDE_SPRACHKURS_API_KEY", "k")
    geschossen = []
    monkeypatch.setattr(routine, "fire", lambda profil: geschossen.append(profil.name) or "url")
    # nur eine heim-agent-Aufgabe da:
    db.execute("INSERT INTO tasks (source, agent_type, description) VALUES ('t','research','x')")
    db.commit()
    routine.maybe_fire(db, routine.SPRACHKURS)
    assert geschossen == []  # nichts fuer den Sprachkurs
    routine.maybe_fire(db, routine.RECHERCHE)
    assert geschossen == ["recherche"]


def test_aufgabe_in_arbeit_ist_kein_kandidat(db):
    _offen(db)
    queue.claim_task(db)
    assert routine.kandidaten(db) == []


def test_erledigte_aufgabe_ist_kein_kandidat(db):
    task_id = _offen(db)
    queue.claim_task(db)
    queue.complete_task(db, task_id, "1300 km")
    assert routine.kandidaten(db) == []


def test_zukuenftig_terminierte_aufgabe_ist_kein_kandidat(db):
    _offen(db)
    db.execute("UPDATE tasks SET scheduled_for = now() + interval '2 hours'")
    db.commit()
    assert routine.kandidaten(db) == []


def test_faellig_gewordener_termin_ist_kandidat(db):
    """Wiederholungen laufen ueber diesen Weg — der Termin macht sie faellig."""
    task_id = _offen(db)
    db.execute("UPDATE tasks SET scheduled_for = now() - interval '1 minute'")
    db.commit()
    assert [k["id"] for k in routine.kandidaten(db)] == [task_id]


def test_kandidaten_sehen_keine_sprachkurs_aufgaben(db):
    db.execute(
        "INSERT INTO tasks (source, agent_type, description, konsument) "
        "VALUES ('telefon-ki', 'sprachkurs_auswertung', 'x', 'sprachkurs')"
    )
    db.commit()
    assert routine.kandidaten(db) == []


def test_frisch_gefeuerte_aufgabe_ist_kein_kandidat(db):
    _offen(db)
    db.execute("UPDATE tasks SET routine_fired_at = now(), routine_fires = 1")
    db.commit()
    assert routine.kandidaten(db) == []


def test_nach_der_sperrfrist_wieder_kandidat(db):
    task_id = _offen(db)
    db.execute(
        "UPDATE tasks SET routine_fired_at = now() - interval '11 minutes', routine_fires = 1"
    )
    db.commit()
    assert [k["id"] for k in routine.kandidaten(db)] == [task_id]


def test_nach_drei_anlaeufen_wird_nicht_mehr_gefeuert(db):
    """Sonst erzeugt eine Aufgabe, die Cowork liegen laesst, ewig Sitzungen."""
    _offen(db)
    db.execute("UPDATE tasks SET routine_fired_at = now() - interval '1 hour', routine_fires = 3")
    db.commit()
    assert routine.kandidaten(db) == []


# --- Abgestuerzte (geclaimte, nie beendete) Auswertungen --------------------


def test_abgestuerzte_sprachkurs_aufgabe_wird_wieder_kandidat(db):
    """Eine Sitzung, die 'running' gesetzt und dann nie beendet hat — kein
    Notnagel im Worker fuer den Sprachkurs, also muss die Routine selbst
    nachfeuern, sonst waere die Aufgabe fuer immer unsichtbar."""
    row = db.execute(
        "INSERT INTO tasks (source, agent_type, description, konsument, "
        "status, started_at) VALUES ('telefon-ki', 'sprachkurs_auswertung', "
        "'x', 'sprachkurs', 'running', now() - interval '11 minutes') "
        "RETURNING id"
    ).fetchone()
    db.commit()
    assert [k["id"] for k in routine.kandidaten(db, konsument="sprachkurs")] == [row[0]]


def test_frisch_laufende_sprachkurs_aufgabe_ist_kein_kandidat(db):
    db.execute(
        "INSERT INTO tasks (source, agent_type, description, konsument, "
        "status, started_at) VALUES ('telefon-ki', 'sprachkurs_auswertung', "
        "'x', 'sprachkurs', 'running', now())"
    )
    db.commit()
    assert routine.kandidaten(db, konsument="sprachkurs") == []


def test_abgestuerzte_heim_agent_aufgabe_taucht_nicht_fuer_sprachkurs_auf(db):
    """Der Konsument-Filter gilt auch fuer den Stale-Zweig — sonst saehe die
    Sprachkurs-Routine fremde (heim-agent) Aufgaben."""
    _offen(db)
    queue.claim_task(db)
    db.execute("UPDATE tasks SET started_at = now() - interval '11 minutes'")
    db.commit()
    assert routine.kandidaten(db, konsument="sprachkurs") == []
    # Fuer heim-agent selbst ist sie weiterhin sichtbar:
    assert len(routine.kandidaten(db, konsument="heim-agent")) == 1


def test_haengengebliebener_auftrag_feuert_im_sperr_takt_nicht_im_poll_takt(db, monkeypatch, mails):
    """Wave-Nachpruefung: markieren() setzt routine_fired_at auch im
    Stale-Zweig, aber ohne dessen eigene Pacing-Bedingung waere derselbe
    abgestuerzte Auftrag bei jedem Poll (alle 60s) sofort wieder ein
    Kandidat — und haette seine drei Schuesse in ein paar Minuten
    verbrannt, statt im SPERRE_MINUTEN-Takt."""
    monkeypatch.setenv("CLAUDE_SPRACHKURS_FIRE_URL", "https://x/fire")
    monkeypatch.setenv("CLAUDE_SPRACHKURS_API_KEY", "k")
    geschossen = []
    monkeypatch.setattr(routine, "fire", lambda profil: geschossen.append(1) or "url")

    db.execute(
        "INSERT INTO tasks (source, agent_type, description, konsument, "
        "status, started_at) VALUES ('telefon-ki', 'sprachkurs_auswertung', "
        "'x', 'sprachkurs', 'running', now() - interval '11 minutes')"
    )
    db.commit()

    # Erster Schuss.
    assert routine.maybe_fire(db, routine.SPRACHKURS) == "url"
    assert len(geschossen) == 1

    # Sofort danach (Poll-Takt, ~60s): kein zweiter Schuss.
    assert routine.maybe_fire(db, routine.SPRACHKURS) is None
    assert len(geschossen) == 1

    # Erst nach Ablauf der Sperrfrist wieder faellig — zweiter Schuss.
    db.execute("UPDATE tasks SET routine_fired_at = now() - interval '11 minutes'")
    db.commit()
    assert routine.maybe_fire(db, routine.SPRACHKURS) == "url"
    assert len(geschossen) == 2

    # Dritter (letzter erlaubter) Schuss.
    db.execute("UPDATE tasks SET routine_fired_at = now() - interval '11 minutes'")
    db.commit()
    assert routine.maybe_fire(db, routine.SPRACHKURS) == "url"
    assert len(geschossen) == 3

    # routine_fires hat MAX_SCHUESSE erreicht: kein weiterer Schuss mehr,
    # selbst nach Ablauf der Sperrfrist.
    db.execute("UPDATE tasks SET routine_fired_at = now() - interval '11 minutes'")
    db.commit()
    assert routine.maybe_fire(db, routine.SPRACHKURS) is None
    assert len(geschossen) == 3


# --- Feuern -----------------------------------------------------------------


def test_ein_schuss_fuer_mehrere_aufgaben(db, schuesse, mails):
    """Eine Sitzung leert die ganze Warteschlange — fuenf Aufgaben, ein POST."""
    for _ in range(5):
        _offen(db)
    assert routine.maybe_fire(db, routine.RECHERCHE) is not None
    assert len(schuesse) == 1
    rows = db.execute("SELECT routine_fired_at, routine_fires FROM tasks").fetchall()
    assert all(r[0] is not None and r[1] == 1 for r in rows)
    assert len(rows) == 5


def test_ohne_arbeit_kein_schuss(db, schuesse, mails):
    assert routine.maybe_fire(db, routine.RECHERCHE) is None
    assert schuesse == []


def test_zweiter_durchlauf_feuert_nicht_nochmal(db, schuesse, mails):
    _offen(db)
    routine.maybe_fire(db, routine.RECHERCHE)
    assert routine.maybe_fire(db, routine.RECHERCHE) is None
    assert len(schuesse) == 1


def test_schuss_traegt_kopfzeilen_und_token(db, schuesse, mails):
    _offen(db)
    routine.maybe_fire(db, routine.RECHERCHE)
    req = schuesse[0]
    assert req.method == "POST"
    assert req.get_header("Authorization") == "Bearer sk-ant-oat01-testtoken"
    assert req.get_header("Anthropic-version") == "2023-06-01"
    assert req.get_header("Anthropic-beta") == routine.BETA
    assert req.get_header("Content-type") == "application/json"
    assert req.get_header("User-agent") == routine.notify.USER_AGENT


def test_erfolg_gibt_die_session_url_zurueck(db, schuesse, mails):
    """Die URL ist der Weg nachzusehen, was die Sitzung getan hat."""
    _offen(db)
    assert routine.maybe_fire(db, routine.RECHERCHE) == "https://claude.ai/code/session_01ABC"


# --- Fehlschlaege -----------------------------------------------------------


def test_fehlschlag_markiert_nicht(db, schuesse, mails):
    """Sonst waere die Aufgabe zehn Minuten gesperrt, ohne dass je jemand lief."""
    _offen(db)
    schuesse.status = 401
    assert routine.maybe_fire(db, routine.RECHERCHE) is None
    row = db.execute("SELECT routine_fired_at, routine_fires FROM tasks").fetchone()
    assert row == (None, 0)


def test_fehlschlag_benachrichtigt(db, schuesse, mails):
    """Ein abgelaufener Token schaltet still auf den teuren Notnagel um."""
    _offen(db)
    schuesse.status = 401
    routine.maybe_fire(db, routine.RECHERCHE)
    assert len(mails) == 1
    assert "Routine" in mails[0][0]


def test_fehlschlag_benachrichtigt_nur_einmal_pro_stunde(db, schuesse, mails):
    _offen(db)
    schuesse.status = 401
    routine.maybe_fire(db, routine.RECHERCHE)
    routine.maybe_fire(db, routine.RECHERCHE)
    assert len(mails) == 1


def test_nach_einer_stunde_wieder_eine_mail(db, schuesse, mails):
    _offen(db)
    schuesse.status = 401
    routine.maybe_fire(db, routine.RECHERCHE)
    db.execute(
        "UPDATE heartbeat SET seen_at = now() - interval '61 minutes' WHERE name = %s",
        (f"routine_fire_error_{routine.RECHERCHE.name}",),
    )
    db.commit()
    routine.maybe_fire(db, routine.RECHERCHE)
    assert len(mails) == 2


def test_netzausfall_ist_kein_absturz(db, schuesse, mails, monkeypatch):
    _offen(db)

    def kaputt(req, timeout=None):
        raise urllib.error.URLError("kein Netz")

    monkeypatch.setattr(routine.urllib.request, "urlopen", kaputt)
    assert routine.maybe_fire(db, routine.RECHERCHE) is None
    assert len(mails) == 1


# --- Nicht konfiguriert -----------------------------------------------------


def test_ohne_konfiguration_passiert_nichts(db, monkeypatch, mails):
    """Ohne Routine laeuft der Aufbau wie vorher: Cowork fragt selbst nach."""
    monkeypatch.delenv("CLAUDE_ROUTINE_FIRE_URL", raising=False)
    monkeypatch.delenv("CLAUDE_ROUTINE_API_KEY", raising=False)
    gerufen = []
    monkeypatch.setattr(routine.urllib.request, "urlopen", lambda *a, **k: gerufen.append(a))
    _offen(db)
    assert routine.maybe_fire(db, routine.RECHERCHE) is None
    assert gerufen == []
    assert mails == []
    assert routine.konfiguriert(routine.RECHERCHE) is False
