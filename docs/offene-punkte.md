# Offene Punkte — Stand 2026-08-12 (abends aktualisiert)

## Erledigt seit der ersten Fassung

- **E1** beantwortet: Cowork laeuft alle fuenf Minuten und ist der Taktgeber.
  Der Worker springt nur ein, was laenger als 30 Minuten liegenbleibt.
- **E3** beantwortet: Zustellung per Mail und per Rueckruf ueber telefon-ki.
- **C1** und **C2** gebaut (`deliver.py`, Watchdog-Pruefung).
- Wiederholungen: `add_task` nimmt jetzt einen Termin entgegen, Cowork kann
  die naechste Ausfuehrung selbst anlegen.

Priorisiert. Entscheidungen (E) blockieren teilweise Code-Aufgaben (C);
die Abhängigkeit steht jeweils dabei.

## P0 — blockiert

### C5. Rueckruf-Endpunkt in telefon-ai

`deliver.py` schickt einen POST auf `CALLBACK_URL`:

    {"task_id": 12, "agent_type": "research",
     "description": "...", "result": "..."}

optional mit `X-Agent-Token`. Antwort 2xx heisst angenommen. telefon-ki hat
noch keinen HTTP-Zuhoerer — bis der existiert, faellt jeder Rueckruf nach
drei Versuchen auf Mail zurueck.

### E2. Resend-Schluessel — jetzt der Engpass

Ein eigener API-Schluessel fuer heim-agent (nicht der von mise-en-place, der
soll sich sperren lassen, ohne dort die Anmeldung mitzureissen). Dann in die
`.env` auf raspi-agent:

    RESEND_API_KEY=re_...
    NOTIFY_EMAIL=florianhuber1963@gmail.com

Ohne den Schluessel stellt der Worker gar nichts zu, weder Mail noch
Rueckruf-Fallback. Erst eintragen, dann `heim-worker` aktivieren.

### E1 (erledigt, zur Nachlese). Wer bearbeitet terminierte Aufgaben?

Der Worker war das Einzige, was `scheduled_for` beachtet hat. Er ist aus,
seit Cowork übernimmt. Cowork lässt sich nicht von außen anstoßen — eine
Wiederholung läuft also nur, wenn zufällig jemand nachfragt. Drei Wege:

1. Worker bleibt an, aber nur für fällige terminierte Aufgaben. Kosten
   bleiben minimal (bisher $0.52 im Monat bei $9 Budget).
2. Wiederholungen entfallen; alles läuft manuell über Cowork.
3. Ein Zusteller schickt fällige Aufgaben aktiv an dich, du gibst sie in
   Cowork weiter. Umständlich, aber ohne API-Kosten.

Blockiert C1 und C2.

### C1. Watchdog alarmiert über einen absichtlich abgeschalteten Worker

`heim-watchdog.timer` prüft alle 10 Minuten den Worker-Heartbeat. Der ist
dauerhaft veraltet, also ruft der Watchdog jedes Mal `notify.send`. Still
bleibt das nur, weil der Mailweg fehlt — mit E2 kämen alle 10 Minuten Mails.

Fix: Watchdog prüft zuerst `systemctl is-enabled heim-worker` und schweigt,
wenn der Worker bewusst aus ist. Hängt an E1 (bei Weg 1 entfällt das Problem
teilweise, der Check ist trotzdem richtig).

### E2 (ersetzt, siehe oben). SMTP-Zugangsdaten

Gmail-App-Passwort in die `.env` auf raspi-agent. Ohne das ist jeder
Fehlerpfad stumm — `notify.send` loggt nur eine Warnung. Erst nach C1
eintragen, sonst spammt der Watchdog.

## P1 — der Agent ist ohne das nur halb nützlich

### E3. Wie kommen Ergebnisse zu dir?

Aktuell landet jedes Ergebnis in der Datenbank und wartet darauf, dass
jemand `get_task_result` fragt. `deliver_via` ist im Schema vorgesehen
(`email`, `callback`), aber kein Zusteller existiert. Aufgabe #12 stand auf
`callback` ohne Ziel. Optionen: Mail, Rückruf über telefon-ki, Push-Nachricht,
oder bewusst nichts.

Blockiert C2.

### C2. Zusteller für `deliver_via`

Erst nach E3. Umfang hängt vom gewählten Kanal ab; Mail ist der kleinste
Schritt und nutzt `notify` mit.

### E4. `heim-agent` auf GitHub?

Kein Git-Remote, Deployment läuft per `rsync`. Das Repo existiert nur auf
dem Mac — kein Backup, keine Historie außerhalb. Für ein Repo mit
Betriebsgeheimnissen in `.env.example`-Nähe: privates Repo.

## P2 — kann warten

### E5. OAuth für den MCP-Connector

Momentan schützt nur der geheime Pfad. Wer die URL hat, hat die Queue.
Ausreichend, solange sie nirgends steht — der Vorfall mit dem Screenshot
zeigt, wie schnell sie doch irgendwo steht. Vielversprechendster Weg: den
bestehenden OAuth-Server von mise-en-place mitbenutzen.

### C3. Versuchszähler bei der Rückholung hängengebliebener Aufgaben

`claim_task` gibt Aufgaben nach 30 Minuten wieder frei, zählt aber nicht,
wie oft. Eine Aufgabe, die jede Sitzung reißen lässt, käme ewig wieder.
Bei aktuellem Volumen irrelevant.

### C4. telefon-ai: Remote-Branches aufräumen

`feat/remote-task-queue` und `fix/realtime-sync-tool-handler` sind in `main`
gelandet und können weg.

### E6. Home Assistant

Eigene Spec, eigener Zeitpunkt. Der Agent soll HA als Werkzeug benutzen,
nicht ersetzen — die Reihenfolge ist also: erst Zustellung (E3), dann HA.
