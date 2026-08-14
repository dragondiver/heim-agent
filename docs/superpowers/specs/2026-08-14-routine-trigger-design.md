# Spec: Die Warteschlange ruft Claude — Routine-Trigger statt Zeitplan

Stand: 2026-08-14. Ersetzt E7 aus `docs/offene-punkte.md`.

## 1. Worum es geht

Bisher fragt Cowork alle fünf Minuten nach, ob Arbeit da ist. 288 Läufe am
Tag, fast alle ohne Ergebnis. Am 12.08. hatte ich das als unvermeidlich
notiert: die Trigger-Schnittstelle von claude.ai kenne den Cowork-Zeitplan
nicht, also gebe es keinen Weg von außen.

Das war die falsche Richtung. Die Lösung ist nicht, den Zeitplan
anzustoßen, sondern ihn durch eine **Routine** zu ersetzen, die eine eigene
Fire-URL hat:

    POST https://api.anthropic.com/v1/claude_code/routines/<trigger-id>/fire
    Authorization: Bearer <oauth-token>
    anthropic-version: 2023-06-01
    anthropic-beta: experimental-cc-routine-2026-04-01
    Content-Type: application/json

Antwort:

    {"claude_code_session_id": "session_…",
     "claude_code_session_url": "https://claude.ai/code/session_…",
     "type": "routine_fire"}

Damit dreht sich die Richtung um: Nicht Claude fragt, ob Arbeit da ist —
die Warteschlange sagt Bescheid, wenn welche da ist.

## 2. Architektur-Review: was sich dadurch wirklich ändert

Das ist keine Optimierung, sondern eine Verschiebung der Zuständigkeit.
Vier Befunde, die vor dem Bauen auf dem Tisch liegen sollten.

### 2.1 Der Pi wird vom Handlanger zur Uhr

Bisher war der Taktgeber der Zeitplan in Cowork, und der Pi war Zusteller
und Notnagel. Künftig entscheidet der Worker auf dem Pi, **wann Claude
überhaupt läuft**. Das ist die zentrale Rolle im System.

Der naheliegende Einwand — „damit hängt alles am Pi" — trifft nicht, denn
es hing vorher schon alles am Pi: der MCP-Server läuft dort. Ist der Pi
aus, kommt auch der schönste Cowork-Zeitplan nicht an die Warteschlange.
Wir schaffen also keinen neuen Ausfallpunkt, wir machen einen bestehenden
sichtbarer.

Eine echte Änderung ist es trotzdem: `heim-worker` darf nicht mehr
abgeschaltet werden. Heute Morgen stand er auf `disabled`. In der neuen
Architektur heißt „Worker aus" nicht mehr „Zustellung pausiert", sondern
„es passiert gar nichts mehr, bis jemand von Hand einen Cowork-Lauf
startet".

### 2.2 Ein abgelaufener Token schaltet unbemerkt auf den teuren Weg

`sk-ant-oat01-…` ist ein OAuth-Token, kein API-Schlüssel — solche Token
laufen ab. Wenn das passiert, schlägt das Feuern fehl, nichts wird
bearbeitet, und nach 30 Minuten greift der Notnagel: der Worker erledigt
die Aufgabe selbst mit Haiku, über die API, gegen das Budget.

Das System läuft dann also **weiter** und liefert schlechtere Antworten für
Geld, statt stehenzubleiben. Ein stiller Fehlschlag, der Kosten erzeugt,
ist schlimmer als ein lauter, der es nicht tut. Deshalb: jeder
fehlgeschlagene Schuss wird benachrichtigt, nicht nur geloggt.

### 2.3 Die Schnittstelle ist ausdrücklich experimentell

`anthropic-beta: experimental-cc-routine-2026-04-01` sagt es im Namen. Sie
kann sich ändern oder verschwinden. Der Umgang damit ist der bestehende
Notnagel: fällt das Feuern aus, übernimmt der Worker nach 30 Minuten. Der
Aufbau degradiert also, statt zu brechen. Diese Eigenschaft ist der Grund,
warum wir uns überhaupt auf eine experimentelle Schnittstelle stützen
dürfen — sie darf nicht durch spätere Änderungen verlorengehen.

### 2.4 Rückkopplung: Cowork kann Aufgaben anlegen, die Cowork auslösen

Cowork legt über `add_task` Folgeaufgaben für Wiederholungen an. Eine
Aufgabe, die sofort fällig ist, würde unmittelbar den nächsten Schuss
auslösen. Bei terminierten Wiederholungen (`scheduled_for` in der Zukunft)
passiert das nicht, aber die Schleife ist konstruktiv möglich.

Die Obergrenze aus 4.3 begrenzt den Schaden pro Aufgabe; gegen eine Kette
immer neuer Aufgaben hilft sie nicht. Bei der aktuellen Größenordnung
(unter zehn Aufgaben am Tag) ist das theoretisch — es gehört als bekannte
Grenze notiert, nicht als Bauwerk.

## 3. Ablauf

```mermaid
sequenceDiagram
    participant T as Telefon / Chat
    participant DB as Warteschlange (Railway)
    participant W as heim-worker (Pi)
    participant R as Routine (claude.ai)
    participant M as home-mcp (Pi)

    T->>DB: add_task (queued)
    Note over W: Minutentakt
    W->>DB: Gibt es faellige Aufgaben ohne frischen Schuss?
    DB-->>W: ja, #30
    W->>R: POST …/fire
    R-->>W: 202 + session_url
    W->>DB: routine_fired_at = now() fuer alle Kandidaten
    R->>M: claim_task
    M->>DB: status = running
    R->>M: complete_task(result, role_name)
    M->>DB: status = done
    W->>DB: faellige Zustellungen?
    W->>T: Mail oder Rueckruf
```

## 4. Die Auslöseregel

### 4.1 Wann gefeuert wird

Kandidat ist jede Aufgabe, für die alles gilt:

- `status = 'queued'`
- fällig: `scheduled_for IS NULL OR scheduled_for <= now()`
- kein frischer Schuss: `routine_fired_at IS NULL OR routine_fired_at < now() - interval '10 minutes'`
- Obergrenze nicht erreicht: `routine_fires < 3`

Gibt es mindestens einen Kandidaten, wird **einmal** gefeuert. Nicht einmal
pro Aufgabe — eine Sitzung leert die ganze Warteschlange, der Prompt läuft
in einer Schleife bis „Nichts zu tun". Fünf gleichzeitig eintreffende
Aufgaben ergeben einen Schuss, nicht fünf.

Bei Erfolg werden **alle** Kandidaten markiert: `routine_fired_at = now()`,
`routine_fires = routine_fires + 1`.

### 4.2 Warum die Sperre an der Aufgabe hängt, nicht am Worker

Eine globale Sperre („höchstens alle zehn Minuten feuern") würde eine
Aufgabe, die um 10:01 eintrifft, bis 10:10 warten lassen, nur weil um 10:00
etwas anderes lief. Neue Arbeit soll sofort bearbeitet werden; die Sperre
soll nur verhindern, dass **dieselbe** Aufgabe im Minutentakt Sitzungen
erzeugt.

Angenehmer Nebeneffekt: eine Prüfung entfällt. Ich hatte zusätzlich
abfragen wollen, ob gerade etwas auf `running` steht — aber eine Aufgabe in
Bearbeitung ist nicht mehr `queued` und fällt automatisch heraus.

### 4.3 Warum eine Obergrenze

Ohne sie feuert eine Aufgabe, die Cowork verlässlich liegen lässt (Prompt
passt nicht, Recherche schlägt fehl, Modell bricht ab), alle zehn Minuten
eine neue Sitzung — für immer. Nach drei Versuchen ist klar, dass eine
weitere Sitzung nichts ändert. Der Notnagel greift ohnehin nach 30 Minuten,
und läuft der ins Budget-Limit, bleibt die Aufgabe liegen, statt still
Sitzungen zu verbrennen.

Drei Versuche über zehn Minuten Abstand decken sich mit dem 30-Minuten-
Fenster des Notnagels: Wenn er einspringt, hat die Routine ihre Chancen
gehabt.

## 5. Änderungen im Einzelnen

### 5.1 Datenbank

```sql
ALTER TABLE tasks ADD COLUMN IF NOT EXISTS routine_fired_at TIMESTAMPTZ;
ALTER TABLE tasks ADD COLUMN IF NOT EXISTS routine_fires INT NOT NULL DEFAULT 0;
```

Läuft als `agent`, kein Superuser nötig (Eigentümerwechsel am 13.08.).

### 5.2 Neues Modul `src/heim_agent/routine.py`

- `konfiguriert() -> bool` — sind URL und Token gesetzt?
- `fire() -> str | None` — POST, gibt bei Erfolg die Session-URL zurück,
  sonst `None`. Wie `notify.py` mit `urllib`, kein neues Paket, mit
  `User-Agent` (Cloudflare-Falle vom 12.08.).
- `kandidaten(conn) -> list[dict]` — die Abfrage aus 4.1.
- `markieren(conn, ids)` — Zeitstempel und Zähler hochsetzen.
- `maybe_fire(conn, notify) -> str | None` — die drei Schritte zusammen.

### 5.3 `worker.py`

In der Schleife, nach dem Zustellen und **vor** dem Notnagel:

```python
raus = deliver.deliver_pending(conn)
routine.maybe_fire(conn, notify.send)     # neu
while run_once(...):                       # Notnagel, unveraendert
```

Die Reihenfolge ist Absicht: Zustellen kostet nichts und soll nie warten;
Feuern ist der Normalfall; der Notnagel bleibt letzte Instanz.

Ist die Routine nicht konfiguriert, tut `maybe_fire` nichts und loggt das
einmalig beim Start — nicht bei jedem Durchlauf. Der Aufbau läuft dann wie
bisher.

### 5.4 Benachrichtigung bei Fehlschlag

Ein fehlgeschlagener Schuss meldet sich per Mail — aber höchstens einmal
pro Stunde, sonst wird aus einem abgelaufenen Token ein Postfach voller
Mails. Zustand dafür: `heartbeat` unter dem Namen `routine_fire_error`.

### 5.5 Watchdog

Fällt in denselben Durchlauf wie C9/C10 aus `offene-punkte.md`, ist aber
nicht Teil dieser Spec.

## 6. Sicherheit

Auf dem Pi liegen jetzt zwei Zugänge nebeneinander: der geheime MCP-Pfad
(wer ihn hat, hat die Warteschlange) und der Routine-Token (wer ihn hat,
kann Claude-Code-Sitzungen unter Florians Konto starten). Der Token wiegt
schwerer.

Beides gehört in die `.env`, mit Anführungszeichen (Falle vom 14.08.),
nichts davon in Code, Log oder Tool-Beschreibung. Die Session-URL im Log
ist unkritisch und ausdrücklich erwünscht — sie ist der Weg,
nachzusehen, was eine Sitzung getan hat.

## 7. Was danach messbar anders ist

| | vorher | nachher |
|---|---|---|
| Sitzungen pro Tag | 288, fast alle leer | eine je Arbeitsschub |
| Verzoegerung neue Aufgabe | bis 5 Minuten | bis 60 Sekunden (Poll-Takt) |
| Wiederholungen | nur wenn zufaellig ein Lauf faellt | zum Termin |
| Ausfall der Ausloesung | — | Notnagel nach 30 min, mit Mail |

## 8. Tests

- `kandidaten`: nimmt fällige `queued`; überspringt `running`, `done`,
  zukünftig terminierte, frisch gefeuerte, dreimal gefeuerte.
- `maybe_fire`: feuert einmal bei fünf Kandidaten und markiert alle fünf.
- `maybe_fire`: ohne Kandidaten kein POST.
- `fire`: 2xx gibt Session-URL zurück; 401 und Netzausfall geben `None`.
- `fire`: der POST trägt alle vier Header, `Authorization` mit dem Token
  aus der Umgebung.
- Fehlschlag benachrichtigt — und beim zweiten Mal innerhalb einer Stunde
  nicht noch einmal.
- Nicht konfiguriert: `maybe_fire` macht keinen POST und wirft nicht.

## 9. Offene Frage

Der Cowork-Zeitplan alle fünf Minuten wird überflüssig. Abschalten erst,
wenn ein Schuss nachweislich durchgelaufen ist — sonst steht die
Warteschlange still, falls die Routine anders anläuft als gedacht.
