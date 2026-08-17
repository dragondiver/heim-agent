# Sprachkurs-Auswertung (Plan 3 von 3) Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Der Kreis schließt sich: Nach jedem Anruf wertet eine eigene
Claude-Routine die Sitzung über den sprachkurs-MCP aus, und Karin bekommt
ihre E-Mail — Zusammenfassung, Fehler, Vokabeln, Mini-Aufgabe, Transkript.

**Architecture:** Die Queue trennt sich per `konsument`-Spalte in zwei
positive Zuständigkeiten. Eine zweite Routine mit eigener Fire-URL wird vom
bestehenden Worker mitgefeuert. Der sprachkurs-MCP wird wie der home-mcp
über streamable-http mit Geheimpfad erreichbar und läuft als Dienst auf
raspi-agent. Die Auswertungs-Anleitung (inkl. CEFR-Kriterien) ist eine
versionierte Datei im sprachkurs-Repo, die die Routine per Werkzeug abholt
— der Cloud-Prompt bleibt ein dünner, stabiler Stub.

**Tech Stack:** Python ≥ 3.11, psycopg, MCP SDK 2.0, systemd, pytest.

**Spec:** `../sprachkurs/docs/superpowers/specs/2026-08-14-telefon-ai-franzoesisch-design.md`
— bindend: §7.5 (Post-Call, Arbeitsteilung Anruf/E-Mail, Idempotenz),
§13 (Queue-Trennung, drei Selektionsstellen, deliver.py ungefiltert),
§4.9 (E-Mail ist ein netter Zettel, kein Zeugnis), §6 (CEFR langsam).
Dazu die Volltranskript-Regeln aus §7.5 (unter der Zusammenfassung, roh,
ASR-Vorbehalt).

## Global Constraints

- **Drei Repos, ein Plan.** Jeder Task nennt sein Repo. heim-agent-Arbeit
  im Worktree `/Users/florian/Development/heim-agent-sprachkurs` (Branch
  `sprachkurs-auswertung`); sprachkurs und telefon-ai je auf frischem
  Feature-Branch ab origin/main, Abschluss per PR (main ist überall
  push-geschützt).
- Konventionen je Repo unverändert: Deutsch in Doku/Docstrings/Kommentaren
  (heim-agent/sprachkurs schreiben Umlaute in Docstrings/Kommentaren aus),
  Identifier englisch wo API-nah, deutsche Funktionsnamen sind Hausstil.
- heim-agent-Tests: pytest gegen `TASKS_TEST_DATABASE_URL` (conftest
  TRUNCATEt tasks/monthly_spend/heartbeat). sprachkurs-Tests:
  `SPRACHKURS_TEST_DATABASE_URL`. telefon-ai: `uv run --extra dev python -m
  pytest` (nie nacktes pytest).
- **`deliver.py` bleibt ungefiltert** (§13) — es stellt zu, was fertig ist,
  egal von wem.
- **Keine Didaktik im heim-agent.** Alles Inhaltliche (Anleitung,
  CEFR-Kriterien, E-Mail-Bauplan) lebt im sprachkurs-Repo.
- Schema-Änderungen an `tasks` nur als angehängte idempotente
  `ALTER TABLE ... ADD COLUMN IF NOT EXISTS` mit datiertem Kommentar
  (Konvention am Dateiende von `db/schema.sql`).
- `KITELEFON_SPRACHKURS_ENQUEUE` bleibt aus, bis Task 9 die
  Ende-zu-Ende-Probe bestanden hat.

## Rulings (vorab entschieden, bindend)

1. **Positive Selektion, drei Stellen** (§13): `routine.kandidaten`,
   `queue.claim_task`, und die MCP-Werkzeuge des heim-agent filtern auf
   `konsument = 'heim-agent'`. Der sprachkurs-MCP filtert bereits auf
   `'sprachkurs'` (Plan 1, Task 10).
2. **Routine-Profile statt fester Modul-Variablen:** `routine.py` bekommt
   ein `RoutineProfil` (Name, URL-Env, Key-Env, konsument); der Worker
   feuert beide Profile. Die bestehende Recherche-Routine verhält sich
   danach byte-identisch (gleiche Env-Namen, gleiche Sperren).
3. **Anleitung als MCP-Werkzeug:** Der Cloud-Prompt der neuen Routine ist
   ein Vier-Zeilen-Stub; die eigentliche Anleitung liefert
   `auswertungs_anleitung()` aus einer versionierten Datei
   (`sprachkurs/src/sprachkurs/prompt/auswertung.md`). Grund: Didaktik
   gehört ins Repo (Review, Historie, Tests), nicht in ein Textfeld bei
   claude.ai, das niemand diffen kann.
4. **Transport wie home-mcp:** streamable-http, Geheimpfad =
   Zugangskontrolle, `TransportSecuritySettings`, eigene Env-Namen
   (`SPRACHKURS_MCP_SECRET`, `SPRACHKURS_MCP_PORT`,
   `SPRACHKURS_MCP_PUBLIC_HOST`). Gehostet auf raspi-agent (dort existieren
   Funnel-Route und Betriebsmuster), deployt über das erweiterte
   heim-agent-`push.sh`.
5. **Spool-Replay wohnt in telefon-ai** (dort liegen die Dateien), läuft
   einmalig beim Prozessstart im Thread, und nutzt die
   `session_finalisiert`-Markierung plus die Nur-Ungeschriebenes-Regel aus
   der Plan-2-Fixwelle als Duplikatschutz. Erfolgreich nachgetragene
   Spools wandern nach `sprachkurs_spool/erledigt/` (löschen wäre
   forensisch dumm).
6. **„Berlinerin" verlässt das Figur-Literal** des heim-agent-MCP ersatzlos;
   Camille kommt NICHT hinein (sie trägt keine Botenaufträge aus —
   Plan-2-Ruling R-T7-3).
7. **CEFR konservativ:** Die Anleitung erlaubt der Routine höchstens eine
   Stufe Änderung gegenüber dem gespeicherten Wert und verlangt für „hoch"
   als Konfidenz mehrere konsistente Sitzungen. Der Code (Plan 1) schreibt
   ohnehin nur fort, was geliefert wird — die Zügelung steht deshalb in der
   Anleitung.

---

## File Structure

| Repo | Datei | Änderung |
|---|---|---|
| H | `db/schema.sql` | +`konsument`-Migration |
| H | `src/heim_agent/queue.py` | Filter in `claim_task` |
| H | `src/heim_agent/routine.py` | `RoutineProfil`, Filter in `kandidaten` |
| H | `src/heim_agent/worker.py` | beide Profile feuern |
| H | `src/heim_agent/mcp_server.py` | Figur-Literal ohne Berlinerin; Filter in `list_tasks`/`claim_task`-Tool |
| H | `deploy/push.sh`, `deploy/sprachkurs-mcp.service` | sprachkurs mit deployen |
| H | `.env.example`, `README.md`, `CLAUDE.md` | zwei Routinen dokumentieren |
| S | `src/sprachkurs/mcp_server.py` | streamable-http-`main()`, +`auswertungs_anleitung` |
| S | `src/sprachkurs/prompt/auswertung.md` | **neu** — die Anleitung |
| T | `src/kitelefon/sprachkurs_call.py` | Spool um `level`/`started_at` ergänzt; Replay |
| T | `src/kitelefon/__main__.py` | Replay beim Start anstoßen |

---

## Task 1 (heim-agent): Migration `konsument`

**Files:**
- Modify: `db/schema.sql` (anhängen)
- Test: `tests/test_queue.py` (anhängen)

**Interfaces:**
- Produces: Spalte `tasks.konsument TEXT NOT NULL DEFAULT 'heim-agent'`

- [ ] **Step 1: Fehlschlagenden Test schreiben** — an `tests/test_queue.py`:

```python
def test_konsument_hat_heim_agent_als_vorgabe(db):
    db.execute(
        "INSERT INTO tasks (source, agent_type, description) "
        "VALUES ('test', 'research', 'x')"
    )
    db.commit()
    assert db.execute("SELECT konsument FROM tasks").fetchone()[0] == "heim-agent"
```

- [ ] **Step 2: Fehlschlag prüfen** (`column "konsument" does not exist` —
  die conftest-Fixture führt schema.sql aus, der Test schlägt fehl, weil
  die Spalte fehlt; falls die Fixture das Schema NICHT einspielt, Schema
  einmalig von Hand gegen die Test-DB laufen lassen und das im Report
  sagen)
- [ ] **Step 3: Migration anhängen** — an `db/schema.sql`, im Stil der
  bestehenden Blöcke:

```sql
-- Zwei Konsumenten, eine Tabelle (ab 2026-08-17): der Sprachkurs holt und
-- beendet seine Auswertungen selbst (sprachkurs-MCP), der heim-agent alles
-- andere. Jeder selektiert POSITIV auf seinen Wert — eine Blockliste
-- muesste an jeder Selektionsstelle gepflegt werden, und die vergessene
-- Stelle waere genau die, an der der falsche Agent zugreift.
-- deliver.py filtert bewusst NICHT: Zustellung ist gemeinsame
-- Infrastruktur.
ALTER TABLE tasks ADD COLUMN IF NOT EXISTS konsument TEXT NOT NULL DEFAULT 'heim-agent';
```

- [ ] **Step 4: Schema gegen Test-DB UND Produktiv-DB einspielen**
  (idempotent; Produktiv nach Rücksprache im Report vermerken), Test grün
- [ ] **Step 5: Commit** — `feat: konsument-Spalte — zwei Konsumenten, eine Tabelle`

---

## Task 2 (heim-agent): Positive Filter in Queue und Routine

**Files:**
- Modify: `src/heim_agent/queue.py` (`claim_task`), `src/heim_agent/routine.py` (`kandidaten`), `src/heim_agent/mcp_server.py` (`list_tasks`, `claim_task`-Tool falls es eigenes SQL hat — prüfen)
- Test: `tests/test_queue.py`, `tests/test_routine.py` (anhängen)

**Interfaces:**
- Consumes: Spalte aus Task 1
- Produces: kein heim-agent-Pfad fasst je einen `konsument='sprachkurs'`-Task an

- [ ] **Step 1: Fehlschlagende Tests** — an `tests/test_queue.py`:

```python
def _sprachkurs_task(db):
    db.execute(
        "INSERT INTO tasks (source, agent_type, description, konsument) "
        "VALUES ('telefon-ki', 'sprachkurs_auswertung', 'Sitzung auswerten', "
        "'sprachkurs')"
    )
    db.commit()


def test_claim_task_laesst_sprachkurs_aufgaben_liegen(db):
    _sprachkurs_task(db)
    assert queue.claim_task(db) is None
    # und der Status ist unangetastet:
    assert db.execute("SELECT status FROM tasks").fetchone()[0] == "queued"
```

An `tests/test_routine.py`:

```python
def test_kandidaten_sehen_keine_sprachkurs_aufgaben(db):
    db.execute(
        "INSERT INTO tasks (source, agent_type, description, konsument) "
        "VALUES ('telefon-ki', 'sprachkurs_auswertung', 'x', 'sprachkurs')"
    )
    db.commit()
    assert routine.kandidaten(db) == []
```

- [ ] **Step 2: Fehlschlag prüfen**
- [ ] **Step 3: Implementieren** — in `queue.claim_task` beide WHERE-Zweige
  (frisch UND liegengeblieben) um `AND konsument = 'heim-agent'` ergänzen.
  `routine.kandidaten` bekommt **schon jetzt** den Parameter
  `konsument: str = "heim-agent"` und filtert damit — so bricht Task 3
  die Signatur nicht, und der Test hier ruft weiter `kandidaten(db)` auf. In
  `mcp_server.py` jede eigene SELECT/UPDATE-Stelle auf tasks prüfen und
  gleich behandeln (`list_tasks` zeigt sonst fremde Aufgaben an, das
  verwirrt die Recherche-Routine). `get_task_result`/`cancel_task` per ID
  dürfen ungefiltert bleiben (explizite Nennung ist Absicht) — im Report
  begründen, falls anders vorgefunden.
- [ ] **Step 4: Grün**, volle Suite
- [ ] **Step 5: Commit** — `feat: heim-agent selektiert nur noch eigene Aufgaben`

---

## Task 3 (heim-agent): Routine-Profile

**Files:**
- Modify: `src/heim_agent/routine.py`, `src/heim_agent/worker.py`
- Test: `tests/test_routine.py`

**Interfaces:**
- Produces:

```python
@dataclass(frozen=True)
class RoutineProfil:
    name: str          # fuer Logzeilen und FEHLER_MARKE-Suffix
    url_env: str
    key_env: str
    konsument: str

RECHERCHE = RoutineProfil("recherche", "CLAUDE_ROUTINE_FIRE_URL",
                          "CLAUDE_ROUTINE_API_KEY", "heim-agent")
SPRACHKURS = RoutineProfil("sprachkurs", "CLAUDE_SPRACHKURS_FIRE_URL",
                           "CLAUDE_SPRACHKURS_API_KEY", "sprachkurs")
PROFILE = (RECHERCHE, SPRACHKURS)
```

  `konfiguriert(profil)`, `fire(profil)`, `maybe_fire(conn, profil,
  notifier=None)`; `maybe_fire` reicht `profil.konsument` an das in Task 2
  parametrisierte `kandidaten` durch. Sperr-Spalten
  (`routine_fired_at`, `routine_fires`) bleiben gemeinsam — sie hängen an
  der Aufgabe, und eine Aufgabe gehört genau einem Konsumenten.

- [ ] **Step 1: Fehlschlagende Tests** — bestehende `test_routine.py`-Tests
  auf die Profil-Signaturen umstellen (RECHERCHE einsetzen, Verhalten
  identisch) plus neu:

```python
def test_sprachkurs_profil_feuert_nur_fuer_sprachkurs_aufgaben(db, monkeypatch):
    monkeypatch.setenv("CLAUDE_SPRACHKURS_FIRE_URL", "https://x/fire")
    monkeypatch.setenv("CLAUDE_SPRACHKURS_API_KEY", "k")
    geschossen = []
    monkeypatch.setattr(routine, "fire", lambda profil: geschossen.append(profil.name) or "url")
    # nur eine heim-agent-Aufgabe da:
    db.execute("INSERT INTO tasks (source, agent_type, description) VALUES ('t','research','x')")
    db.commit()
    routine.maybe_fire(db, routine.SPRACHKURS)
    assert geschossen == []          # nichts fuer den Sprachkurs
    routine.maybe_fire(db, routine.RECHERCHE)
    assert geschossen == ["recherche"]
```

- [ ] **Step 2: Fehlschlag prüfen**
- [ ] **Step 3: Implementieren** — Modul-Konstanten der Fire-URL raus,
  Profil-Parameter rein; `FEHLER_MARKE` wird `f"routine_fire_error_{profil.name}"`
  (getrennte Fehlerstille je Routine). `worker.main`: die eine
  `routine.maybe_fire(conn)`-Stelle wird zur Schleife über
  `routine.PROFILE`; `konfiguriert(profil)` schützt wie bisher —
  unkonfiguriertes Profil wird still übersprungen (Log einmal beim Start:
  welches Profil aktiv ist).
- [ ] **Step 4: Grün**, volle Suite
- [ ] **Step 5: Commit** — `feat: zweite Routine — Profile statt fester Fire-URL`

---

## Task 4 (heim-agent): Figur-Literal ohne Berlinerin

**Files:**
- Modify: `src/heim_agent/mcp_server.py` (Literal `Figur`, Set `ROLLEN`)
- Test: `tests/test_mcp_server.py` (anhängen)

- [ ] **Step 1: Test** — `complete_task` mit `role_name="Berlinerin"` wird
  abgewiesen wie jeder unbekannte Name (bestehendes Verhalten für
  Tippfehler nutzen; Test analog zum vorhandenen Unbekannt-Fall).
  Camille darf NICHT aufgenommen werden — Negativ-Assertion:
  `"Camille" not in get_args(Figur)`.
- [ ] **Step 2–4: rot → Literal+Set bereinigen (Kommentar: Ziffer 3 ist
  seit 2026-08-17 der Französischkurs; Camille trägt keine Botenaufträge
  aus, Plan-2-Ruling) → grün**
- [ ] **Step 5: Commit** — `fix: Berlinerin aus dem Figur-Literal — Ziffer 3 ist jetzt der Sprachkurs`

---

## Task 5 (sprachkurs): MCP über streamable-http

**Files (Repo sprachkurs, Branch `feat/mcp-transport` ab origin/main):**
- Modify: `src/sprachkurs/mcp_server.py` (`main()`)
- Modify: `.env.example`
- Test: `tests/test_mcp_server.py` (anhängen)

**Interfaces:**
- Produces: `main()` liest `SPRACHKURS_MCP_SECRET` (Pflicht),
  `SPRACHKURS_MCP_PORT` (Default 8766), `SPRACHKURS_MCP_PUBLIC_HOST`
  (optional) und ruft `mcp.run(transport="streamable-http", host="127.0.0.1",
  port=…, streamable_http_path=f"/{secret}/mcp", transport_security=…)` —
  **exakt das Muster aus heim-agent `mcp_server.main()`** (dort abschreiben,
  inklusive der allowed_hosts-Logik und ihrer Kommentare; Quelle:
  `/Users/florian/Development/heim-agent/src/heim_agent/mcp_server.py`).

- [ ] **Step 1: Test** — `main()` ohne `SPRACHKURS_MCP_SECRET` wirft
  `KeyError` (monkeypatch delenv); mit gesetztem Secret und gemocktem
  `mcp.run` werden transport, port und der Geheimpfad korrekt übergeben
  (monkeypatch auf `mcp_server.mcp.run`, Aufrufargumente einsammeln).
- [ ] **Step 2–4: rot → implementieren → grün** (volle Suite, 131+)
- [ ] **Step 5: Commit** — `feat: MCP ueber streamable-http mit Geheimpfad, wie home-mcp`

---

## Task 6 (sprachkurs): Die Auswertungs-Anleitung

**Files (gleicher Branch wie Task 5):**
- Create: `src/sprachkurs/prompt/auswertung.md`
- Modify: `src/sprachkurs/mcp_server.py` (+`auswertungs_anleitung`)
- Modify: `src/sprachkurs/prompt/__init__.py` (+`anleitung()`)
- Test: `tests/test_prompt.py`, `tests/test_mcp_server.py` (anhängen)

**Interfaces:**
- Produces: `prompt.anleitung() -> str` (liest auswertung.md); MCP-Tool
  `auswertungs_anleitung() -> str` (kein DB-Zugriff).

Zusätzlich in diesem Task: `sitzung_lesen` (mcp_server.py) liefert die
Felder `cefr_bisher` und `cefr_confidence_bisher` des Learners mit —
sonst kann die Routine die Eine-Stufe-Regel der Anleitung nicht befolgen.
(Eine Query auf `learner` über `session.learner_id`, plus Test.)

- [ ] **Step 1: Tests** — `anleitung()` enthält die Pflicht-Stichworte
  (`auswertung_holen`, `sitzung_lesen`, `sitzung_auswerten`,
  `auswertung_abschliessen`, `unaufgefordert_korrekt`, `cefr_confidence`,
  `Spracherkennung`); MCP-Tool liefert denselben Text; Negativtest aus
  Plan 1 (Werkzeug-Allowlist) um `auswertungs_anleitung` erweitern.
- [ ] **Step 2: Fehlschlag prüfen**
- [ ] **Step 3: `auswertung.md` anlegen** — vollständiger Inhalt:

```markdown
# Auswertung einer Französisch-Sitzung

Du wertest genau eine Telefon-Sitzung aus. Du lieferst Beobachtungen —
gerechnet wird im Werkzeug. Setze nie Werte von Hand, schätze keine Level,
zähle keine Punkte: `sitzung_auswerten` besitzt alle Regeln.

## Ablauf, in dieser Reihenfolge

1. `auswertung_holen` — nimmt den nächsten offenen Auftrag. Kommt
   „nichts zu tun", beende dich kommentarlos.
2. `sitzung_lesen` mit der `session_id` aus dem Auftrag — **vor** der
   Auswertung, denn danach stehen die Fehler auf „bearbeitet" und die
   E-Mail bliebe ohne Korrekturen.
3. Extraktion erstellen (unten), `sitzung_auswerten` aufrufen.
4. E-Mail-Text verfassen (unten), `auswertung_abschliessen` mit dem Text.

Bricht ein Schritt ab, brich ehrlich ab — der Auftrag wird automatisch
wieder freigegeben und später erneut versucht. Rate nie Ersatzwerte.

## Die Extraktion

`extraktion_json` mit genau diesen Feldern:

- `vokabeln`: Wörter/Wendungen, die didaktisch zählen. `beobachtung` ist
  `unaufgefordert_korrekt` NUR, wenn Karin sie von sich aus richtig
  benutzt hat — nicht als Antwort auf eine Abfrage, nicht nachgesprochen.
  Falsch benutzt → `falsch`. Sonst → `gesehen`.
- `themen`: Themen, die Karin von sich aus aufbrachte oder sichtbar
  ausbaute (kleingeschrieben, ein bis zwei Wörter je Thema).
- `rescue_count`: wie oft sie um ein Wort bat („au secours", „hilf mir",
  erkennbares Steckenbleiben mit deutscher Nachfrage).
- `self_correction_rate`: Anteil der Fehlerarbeit-Nachfragen, die sie
  selbst reparierte (0–1; keine Fehlerarbeit in der Sitzung → 0).
- `fokus_accuracy`: Quote des aktuellen Zielphänomens in freier Rede
  (0–1), `null` wenn kein Zielphänomen aktiv oder zu wenig Belege.
- `camille_fakten`: was Camille über sich behauptet hat —
  `{"topic": "...", "statement": "..."}`, topic klein und knapp
  (`bruder`, `hund`, `wochenende`).
- `shared_history`: was Karin erzählt hat und worauf Camille nächstes Mal
  zurückkommen kann (ganze Sätze, deutsch).
- `cefr` und `cefr_confidence`: siehe unten. Weglassen ist erlaubt und
  besser als raten.

## CEFR einschätzen

Stütze dich nur auf Karins eigene Äußerungen (nicht auf Verstehen von
Camille, nicht auf nachgesprochene Sätze):

- **A1** — Einzelwörter, Floskeln, auswendige Wendungen; Präsens fast nur
  in der ich-Form; kaum zusammenhängende Sätze; Deutsch als Rückgrat.
- **A2** — einfache, aber vollständige Hauptsätze; Präsens sicher, erste
  passé-composé-Formen; Alltagswortschatz; Verknüpfung mit et/mais/parce
  que; versteht und beantwortet einfache Rückfragen ohne Wechsel ins
  Deutsche.
- **B1** — Nebensätze; mehrere Zeiten nebeneinander (passé composé,
  imparfait, futur proche); begründet Meinungen; umschreibt fehlende
  Wörter auf Französisch statt ins Deutsche zu fallen; hält ein Thema
  über mehrere Züge.
- **B2** — flüssig und spontan; korrigiert sich selbst nebenbei; wenig
  Ausweichbewegungen; argumentiert mit Struktur.

Regeln: höchstens **eine Stufe** Abweichung vom gespeicherten Wert —
`sitzung_lesen` nennt ihn dir als `cefr_bisher`. Im Zweifel nichts
liefern. `cefr_confidence`: `niedrig` bei
unter fünf Minuten Karin-Sprechzeit oder wenig Material, `mittel` als
Normalfall, `hoch` nur, wenn mehrere Sitzungen dasselbe Bild zeichneten.

## Die E-Mail

Deutsch, herzlich, eine Bildschirmseite bis zum Transkript. Ein netter
Zettel, kein Zeugnis: keine Noten, keine Prozentzahlen, kein Lob-Getöse.

1. **Zwei, drei Sätze** darüber, worüber gesprochen wurde — wie eine
   Freundin es erzählen würde.
2. **3–4 Fehler**, je: Originalsatz → richtige Fassung, EIN Satz warum,
   ein zweites Beispiel. Nimm bevorzugt die von `sitzung_lesen`
   gelieferten notierten Fehler; ergänze nur, wenn dort weniger als drei
   liegen.
3. **3 Vokabeln** (fr — de), die sich aus dem Gespräch ergeben haben.
4. **Eine Mini-Aufgabe** bis zum nächsten Anruf, ein Satz.
5. Überschrift **„Was wir gesprochen haben"**, darunter das Transkript
   aus `sitzung_lesen` — **wörtlich, ungeglättet**. Davor genau dieser
   Satz: „Deine Sätze stammen aus automatischer Spracherkennung — nicht
   jeder Holperer darin ist wirklich von dir; Camilles Sätze sind exakt."

Kein Betreff nötig, den setzt die Zustellung.
```

- [ ] **Step 4: `prompt/__init__.py`** — `ANLEITUNG = Path(__file__).with_name("auswertung.md")`
  und `def anleitung() -> str: return ANLEITUNG.read_text(encoding="utf-8")`.
  MCP-Tool in `mcp_server.py` (Docstring: „Hol dir das zuerst und folge ihm
  wörtlich."), kein DB-Zugriff.
- [ ] **Step 5: Grün**, volle Suite, Commit — `feat: Auswertungs-Anleitung als versioniertes Werkzeug`
- [ ] **Step 6: PR** für den sprachkurs-Branch (Tasks 5+6 zusammen), nicht mergen.

---

## Task 7 (telefon-ai): Spool-Replay

**Files (Repo telefon-ai, Branch `feat/spool-replay` ab origin/main):**
- Modify: `src/kitelefon/sprachkurs_call.py` (Spool-Felder + Replay)
- Modify: `src/kitelefon/__main__.py` (Anstoß beim Start)
- Test: `tests/test_sprachkurs_call.py` (anhängen)

**Interfaces:**
- `_spoolen`-JSON zusätzlich: `"level"`, `"started_at"` (ISO, UTC,
  Schreibzeitpunkt) — Leser tolerieren Fehlen (Altbestand).
- Produces: `spool_nachtragen(settings, queue) -> dict`
  (`{"nachgetragen": n, "fehlgeschlagen": m}`), synchron; `__main__` ruft
  es einmal beim Start via `asyncio.to_thread`, Fehler werden geloggt und
  geschluckt (ein kaputter Spool darf den Telefonstart nicht verhindern).

- [ ] **Step 1: Fehlschlagende Tests** (Wrapper-Fakes wie in Plan 2 T3):
  (a) Spool-Datei einer Offline-Sitzung (`session_id: null`,
  `session_finalisiert: false`, 2 Fehler, level 5) → Replay legt Sitzung
  an (difficulty_level 5), schließt sie ab, trägt beide Fehler nach,
  verschiebt die Datei nach `erledigt/`, enqueued bei Flag an
  (`konsument="sprachkurs"`); (b) `session_finalisiert: true` mit einem
  ungeschriebenen Fehler → KEINE neue Sitzung, nur der Fehler wird zur
  vorhandenen `session_id` nachgetragen; (c) unlesbare JSON-Datei →
  zählt als fehlgeschlagen, bleibt liegen, Replay läuft weiter;
  (d) Flag aus → kein enqueue, Rest identisch.
- [ ] **Step 2: Fehlschlag prüfen**
- [ ] **Step 3: Implementieren** — Wrapper wiederverwenden
  (`_verbinden`, `_sitzung_anlegen`, `_sitzung_abschliessen`,
  `_fehler_notieren`); `started_at` kann `sitzung_anlegen` nicht setzen —
  akzeptiert: die Sitzung trägt das Replay-Datum, das echte Datum steht
  im Spool-JSON, das in `erledigt/` überlebt (Kommentar im Code).
  `__main__`: nach dem Aufbau von settings+queue
  `asyncio.create_task(asyncio.to_thread(spool_nachtragen, settings, queue))`
  mit Log der Rückgabe.
- [ ] **Step 4: Grün** (`uv run --extra dev python -m pytest -q`, 239+)
- [ ] **Step 5: Commit + PR** — `feat: Spool-Replay — offline Gesammeltes wird nachgetragen`

---

## Task 8 (heim-agent): Deploy und Doku

**Files:**
- Create: `deploy/sprachkurs-mcp.service` (nach dem Muster von
  `home-mcp.service` — User, WorkingDirectory `~/sprachkurs`, `uv run
  sprachkurs-mcp`, Restart=always, EnvironmentFile auf die sprachkurs-.env)
- Modify: `deploy/push.sh` (auch `../sprachkurs` nach raspi-agent spiegeln
  — src/, db/, pyproject.toml, prompt-Dateien; danach `uv sync` dort und
  `systemctl restart sprachkurs-mcp` mit aufnehmen)
- Modify: `.env.example` (+`CLAUDE_SPRACHKURS_FIRE_URL=`,
  `+CLAUDE_SPRACHKURS_API_KEY=` mit je einem Satz), `README.md` +
  `CLAUDE.md` (Abschnitt: zwei Routinen, wer konsumiert was, Verweis auf
  Spec §13; Hinweis, dass die sprachkurs-.env auf raspi-agent
  `SPRACHKURS_DATABASE_URL`, `TASKS_DATABASE_URL` und die
  `SPRACHKURS_MCP_*`-Werte braucht)
- Test: `bash -n deploy/push.sh`; Suite unverändert grün

- [ ] **Steps: umsetzen → prüfen → Commit** — `docs+deploy: sprachkurs-MCP auf raspi-agent, zweite Routine dokumentiert`

---

## Task 9 (manuell, mit dem Partner): Ende-zu-Ende und Flag-Flip

Kein Code. Checkliste für den Abschluss, Schritt für Schritt mit Florian:

1. heim-agent-PR und die beiden anderen PRs mergen; raspi-agent per
   `deploy/push.sh` versorgen (fragt sudo), telefon-ki per Pull-Befehl aus
   der README. Auf raspi-agent die sprachkurs-`.env` füllen (DB-URLs +
   `SPRACHKURS_MCP_SECRET` aus `openssl rand -hex 16`, Port 8766) und die
   Funnel-Route für den neuen Pfad freigeben (wie beim home-mcp).
2. In claude.ai die **Routine „Sprachkurs-Auswertung"** anlegen. Prompt —
   wörtlich dieser Stub:

   > Verbinde dich mit dem sprachkurs-MCP. Rufe zuerst
   > `auswertungs_anleitung` auf und folge ihr wörtlich und vollständig.
   > Wenn `auswertung_holen` nichts zu tun meldet, beende dich ohne
   > weitere Ausgabe.

   Fire-URL + Key als `CLAUDE_SPRACHKURS_FIRE_URL`/`_API_KEY` in die
   heim-agent-.env auf raspi-agent, `systemctl restart heim-worker`.
3. **Probe ohne Telefon:** von Hand einen Task einstellen
   (`INSERT INTO tasks (source, agent_type, description, deliver_via,
   deliver_to, payload_json, konsument) VALUES ('probe',
   'sprachkurs_auswertung', 'Sitzung 6 auswerten', 'email', 'karin',
   '{"session_id": 6}', 'sprachkurs')`) — Karins echte Sitzung 6 wartet
   seit dem 17.08. genau darauf. Prüfen: Routine feuert, E-Mail kommt an,
   `state_change` zeigt die Auswertung, Fehlerliste/Transkript stimmen.
   **Gemeinsam die erste E-Mail lesen** — Ton und Inhalt sind
   Spec-§4.9-kritisch und nur menschlich beurteilbar.
4. Erst danach auf telefon-ki: `KITELEFON_SPRACHKURS_ENQUEUE=true` in die
   .env, Neustart. Ein kurzer Kontrollanruf; die E-Mail muss ohne
   Handarbeit eintreffen.
5. Doku-Schlussrunde (stehende Regel): README/CLAUDE.md beider Pis-Repos
   und das Spec-Diagramm §3 prüfen — das Diagramm bekommt den Ist-Stand
   (Routine → MCP-Transport), falls abweichend.

---

## Abschluss

Danach ist die Spec vollständig umgesetzt: Anruf → Sitzung → Routine →
E-Mail, mit Level-Regelung, Fokus-Gating und CEFR-Fortschreibung im
laufenden Betrieb. Offene Fäden, die bewusst NICHT hier landen:
gesprochene Fehleransage §7.6 (braucht ein Audio-Asset), `note_error`-
Zurückhaltung des Mini-Modells (erst nach ein paar echten Sitzungen
beurteilen), VAD-Anpassung innerhalb der Sitzung (§7.2, Spec-offen).
