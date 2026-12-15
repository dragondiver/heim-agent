# Spec: Auf eine Ergebnis-Mail antworten und damit weiterarbeiten

Stand: 2026-08-14, nachmittags.

## 1. Worum es geht

Cowork schreibt regelmäßig zurück, dass etwas fehlt. Heute Vormittag zweimal:
„der Abfahrtsort fehlt", „Berlin und England passen nicht zusammen". Die
natürliche Reaktion darauf ist, auf **Antworten** zu drücken und „Stuttgart"
zu tippen. Heute geht das nicht — man muss zum Telefon greifen oder in den
Chat wechseln und den Zusammenhang von Hand wiederherstellen.

Ziel: Eine Antwort auf eine Ergebnis-Mail erzeugt eine Folgeaufgabe zur
**selben Sache**, und die läuft durch dieselbe Kette wie alles andere.

## 2. Was den Entwurf bestimmt hat

Drei Randbedingungen haben ihn mehr geformt als der Wunsch selbst.

**Angst vor Spam, und zwar berechtigt.** Ein Postfach ist öffentlich
erreichbar. Ein Filter, der eingehende Mail inhaltlich bewertet („ist das
eine Aufgabe?"), wäre die schlechteste denkbare Stelle — dort liest ein
Sprachmodell fremden Text und leitet Handlungen daraus ab. Deshalb keine
Bewertung, sondern ein **Token**: Wir nehmen nur an, was auf eine Mail
antwortet, die wir selbst verschickt haben.

**Kein Geld.** Der kostenlose Resend-Tarif erlaubt eine Domain, ein Upgrade
kostet 20 $ im Monat — mehr als das gesamte Budget. Der Empfang über einen
Resend-Webhook fiel damit weg.

**Das Postfach gibt es schon.** `antwort@resend.fhuber.com` liegt bei IONOS,
der MX-Eintrag zeigt dorthin, die Anmeldung ist geprüft. Damit wird der Weg
sogar einfacher als der ursprünglich geplante: **kein öffentlicher Endpunkt,
keine DNS-Änderung, keine Signaturprüfung.** Das Haus wird von außen nicht
erreichbarer, als es heute ist.

## 3. Ablauf

```mermaid
sequenceDiagram
    participant W as heim-worker (Pi)
    participant M as Postfach (IONOS)
    participant F as Florian
    participant DB as Warteschlange
    participant C as Cowork

    Note over W,DB: Aufgabe #26 ist fertig, Zustellung per Mail
    W->>DB: Token wuerfeln, an der Aufgabe speichern
    W->>F: "Aufgabe erledigt [#26-f3a9c1x2]"<br/>Reply-To: antwort@…
    F->>M: Antwort: "Abfahrt Stuttgart, Anfang September"

    loop alle 60 Sekunden
        W->>M: IMAP: Betreffzeilen der letzten 14 Tage
    end
    M-->>W: Kopfzeilen (BODY.PEEK — nichts wird angefasst)
    Note over W: Token im Betreff? Sonst: liegen lassen, Ende
    W->>DB: Token gueltig und unverbraucht?
    W->>M: erst jetzt den Text holen
    W->>DB: Folgeaufgabe #27, parent_task_id = 26,<br/>Token verbraucht
    Note over W,C: ab hier der bestehende Weg
    W->>C: Routine ausloesen
```

## 4. Der Token

### 4.1 Im Betreff, nicht in der Adresse

Ursprünglich war `antwort+26-f3a9c1@…` geplant. Ob IONOS Plus-Adressen
durchreicht, ist ungeprüft — und nichts Wichtiges sollte davon abhängen.
Der Betreff kommt bei jedem Mailprogramm als `Re: …` zurück:

    [Heim-Agent] Aufgabe erledigt [#26-f3a9c1x2]

Erkennung: `\[#(\d+)-([A-Za-z0-9_-]{8,})\]`. **Nur ASCII** — ein Trennzeichen
wie `·` überlebt die Umkodierung mancher Mailprogramme nicht zuverlässig.

### 4.2 Regeln

- Erzeugt beim Versand der Ergebnis-Mail (`deliver.py`), gespeichert an der
  Aufgabe. Andere Benachrichtigungen (Watchdog, Fehlermeldungen) bekommen
  keinen — auf die kann man nicht sinnvoll antworten.
- **Einmal gültig.** Die Antwort erzeugt eine Folgeaufgabe; deren
  Ergebnis-Mail trägt einen neuen Token. Die Kette läuft weiter, jedes Glied
  mit eigenem Schlüssel.
- **14 Tage.** Danach abgelaufen. Wer den Token später aus einer
  weitergeleiteten Mail fischt, kommt zu spät.
- `secrets.token_urlsafe(9)` — zwölf Zeichen, nicht erratbar.

## 5. Was der Worker mit dem Postfach macht

**Er fasst nichts an, was ihm nicht gehört.** Gelesen wird mit `BODY.PEEK`,
also ohne das Gelesen-Kennzeichen zu setzen. Eine Mail ohne gültigen Token
bleibt vollständig unberührt — sie wird nicht verschoben, nicht markiert,
und ihr Text wird nie abgerufen.

Gesucht wird über `SINCE` (14 Tage) und den Betreff, nicht über `UNSEEN`:
Wer die Mail vorher auf dem Telefon liest, soll die Verarbeitung nicht
verhindern. Dass nichts doppelt läuft, sichert der verbrauchte Token in der
Datenbank, nicht ein Kennzeichen im Postfach.

Nur die tatsächlich verarbeiteten Mails bekommen am Ende `\Seen` — dann
sieht man im Postfach, was angekommen ist.

### 5.1 Den Text herausschälen

Eine Antwort enthält die ursprüngliche Mail darunter. Ohne diesen Schritt
landet das alte Ergebnis in der neuen Aufgabe.

- `text/plain` bevorzugen; gibt es nur HTML, Marken grob entfernen.
- Abschneiden an der ersten Zeile, die zitiert: `^>`, `^Am … schrieb`,
  `^On … wrote`, `^Von: `, `-----Ursprüngliche Nachricht-----`.
- Auf 2000 Zeichen kappen.
- Bleibt nichts übrig, wird **keine** Aufgabe angelegt, sondern eine
  Benachrichtigung geschickt: eine leere Antwort ist ein Missverständnis,
  kein Auftrag.

### 5.2 Die Folgeaufgabe

    description = <urspruengliche Beschreibung>
                  "\n\nErgaenzung vom 14.08.: " + <Antworttext>
    deliver_via, deliver_to  wie beim Original
    source        = "mail"
    parent_task_id = 26

Mehr nicht. Eine Antwort kann **kein** fremdes Thema anfangen, niemanden
anrufen, nichts löschen und den Zustellweg nicht ändern. Wenn das eine
Weile gut geht, kann man lockern.

Nachtrag (#142): Die Folgeaufgabe bekommt zusätzlich im Payload
`vorgaenger_id` und `bisheriges_ergebnis`, das `result` des Originals. Es ist
auf 6000 Zeichen gekappt und am Absatzende geschnitten. Bei Kürzung steht der
Vermerk „[gekuerzt, volles Ergebnis: get_task_result <id>]“ dahinter. Ohne Ergebnis
bleibt der Payload leer. In `description` steht das Ergebnis bewusst nicht:
die landet in jeder Ergebnis-Mail und im Anruf. `claim_task` im MCP-Server
gibt beide Felder aus, wenn sie da sind; der Notnagel-Worker hängt sie als
Abschnitt „Bisheriges Ergebnis“ an den Prompt. Der Sprachkurs-Fall
(`sprachkurs_folgeaufgabe`) bleibt unverändert.

## 6. Was ehrlich offen bleibt

Wer eine gültige Antwort schicken kann, bestimmt den Text einer
Aufgabenbeschreibung, die Cowork später liest. Das ist dieselbe
Angriffsfläche wie beim Telefon — nur dass dort jemand im Flur stehen muss.
Der Token ist die einzige Tür, deshalb einmalig und befristet.

Zusätzlich, aber nicht als Verlass: Der Absender wird gegen die bekannten
Adressen geprüft und abweichende Absender werden protokolliert. Absender
lassen sich fälschen; das ist eine Beobachtung, keine Sperre.

## 7. Änderungen im Einzelnen

### 7.1 Datenbank

```sql
ALTER TABLE tasks ADD COLUMN IF NOT EXISTS reply_token TEXT;
ALTER TABLE tasks ADD COLUMN IF NOT EXISTS reply_token_used_at TIMESTAMPTZ;
ALTER TABLE tasks ADD COLUMN IF NOT EXISTS parent_task_id INT;
CREATE UNIQUE INDEX IF NOT EXISTS idx_tasks_reply_token
  ON tasks(reply_token) WHERE reply_token IS NOT NULL;
```

### 7.2 Neues Modul `src/heim_agent/antwort.py`

- `konfiguriert()` — sind Host, Benutzer und Passwort gesetzt?
- `token_erzeugen(conn, task_id) -> str`
- `betreff_zerlegen(betreff) -> tuple[int, str] | None`
- `text_herausschaelen(mail) -> str`
- `pruefe_token(conn, task_id, token) -> dict | None` — gültig, unverbraucht,
  keine 14 Tage alt?
- `folgeaufgabe(conn, original, text) -> int`
- `hole_antworten(conn) -> int` — der Durchlauf, Rückgabe: wie viele
  Folgeaufgaben entstanden sind.

`imaplib` und `email` sind Standardbibliothek — kein neues Paket.

### 7.3 `deliver.py`

`_mail()` erzeugt vor dem Versand den Token und hängt ihn an den Betreff.
Nur für Aufgaben, nicht für sonstige Benachrichtigungen.

### 7.4 `worker.py`

In der Schleife nach dem Zustellen, vor dem Auslösen der Routine — eine neue
Aufgabe soll im selben Durchlauf noch die Routine anstoßen:

```python
deliver.deliver_pending(conn)
antwort.hole_antworten(conn)  # neu
routine.maybe_fire(conn)
```

Fehler beim Postfachzugriff: protokollieren und höchstens einmal pro Stunde
benachrichtigen, wie beim Routine-Fehlschlag.

### 7.5 Nebenbefund, gehört mitgemacht

`notify.DEFAULT_FROM` zeigt auf `noreply@mise-en-place.app` — die Domain der
Rezeptverwaltung, hierher kopiert. Sie greift nie, weil `NOTIFY_FROM` gesetzt
ist, aber sie ist bei Resend für den Versand eingerichtet: Fiele die Variable
aus, ginge Post klaglos unter fremdem Absender raus. Der Rückfallwert
entfällt; fehlt `NOTIFY_FROM`, wird nicht verschickt und es steht im Log.

## 8. Tests

- `betreff_zerlegen`: erkennt `Re:`, `AW:`, `Re: AW:`, Betreff ohne Token,
  Token an falscher Stelle, verstümmelte Klammern.
- `pruefe_token`: gültig; unbekannt; verbraucht; 15 Tage alt; richtiger
  Token zur falschen Aufgabennummer.
- `text_herausschaelen`: `>`-Zitat, „Am … schrieb", `Von:`-Block, nur HTML,
  leere Antwort, Überlänge.
- `folgeaufgabe`: übernimmt Zustellweg und Empfänger, setzt `parent_task_id`,
  hängt an statt zu ersetzen.
- `hole_antworten`: Mail ohne Token wird nicht abgerufen (der Textabruf darf
  gar nicht aufgerufen werden); zweimal derselbe Durchlauf legt nur eine
  Aufgabe an; leere Antwort legt keine an und benachrichtigt.
- Nicht konfiguriert: kein Verbindungsversuch, kein Absturz.

IMAP wird in den Tests gefälscht — kein Netzzugriff aus der Testsuite.

## 9. Offene Frage

Ob das Postfach `antwort@resend.fhuber.com` ausschließlich diesem Zweck
dient oder auch anders genutzt wird. Bis das geklärt ist, gilt die
vorsichtige Fassung: nichts verschieben, nichts anfassen außer den eigenen
Mails.
