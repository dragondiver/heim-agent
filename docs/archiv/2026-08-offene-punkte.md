> **Archiv, Stand 27.09.2026.** Diese Liste stammt aus der Zeit vor den
> GitHub-Issues und wird nicht mehr gepflegt. Offene Arbeit steht auf dem Board
> (https://github.com/users/dragondiver/projects/3). Verbleib der hier als offen
> geführten Punkte:
>
> | Punkt | Stand |
> |---|---|
> | C2, C5, E2, E3 | erledigt — Zustellung per Mail und Rückruf läuft (`deliver.py`, telefon-ai `/api/agent/callback`) |
> | C3 Versuchszähler | offen als heim-agent#66 |
> | C6 Figurenliste | erledigt — `ROLLEN` wird aus dem `Figur`-Literal abgeleitet |
> | C7 Gespräch ohne Obergrenze | gehört nach telefon-ai, dort als telefon-ai#86 |
> | C8 Unzustellbares | erledigt — `watchdog._liegengeblieben()` |
> | E5 OAuth | offen als heim-agent#64 |
> | E6 Home Assistant | heim-agent#25, #56, #28 |
> | E7 Rest (5-Minuten-Zeitplan in Cowork abschalten) | nicht prüfbar aus dem Repo |

# Offene Punkte — Stand 2026-08-14, abends

## Vorfall am 14.08.: Connector nicht erreichbar

Zwei unabhaengige Fehler, die sich gegenseitig verdeckt haben.

1. `MCP_SECRET` auf dem Pi wurde geaendert und `home-mcp` um 08:00 neu
   gestartet — im Connector auf claude.ai stand weiter der alte Pfad. Der
   Dienst lief, der Funnel stand, jede Anfrage bekam 404. Von aussen sieht
   das aus wie "Server tot".
2. Der Watchdog, der so etwas melden soll, war selbst still: er liest die
   `.env` mit `source`, und `NOTIFY_FROM` stand unquotiert mit einem `<`
   darin. Fuer bash ist das eine Umleitung, das Skript brach vor jeder
   Pruefung ab — alle zehn Minuten, ohne Alarm.

Behoben: Werte in der `.env` gequotet, `MCP_SECRET` frisch gewuerfelt,
Connector-URL neu eingetragen, `heim-worker` wieder `enable --now` (er war
nur `disable`d, haette einen Neustart also nicht ueberlebt).

## Gebaut am 14.08., nachmittags: Antwort per Mail

Auf eine Ergebnis-Mail antworten legt eine Folgeaufgabe zur selben Sache an.
Spec: `docs/superpowers/specs/2026-08-14-mail-antwort-design.md`.

Erster echter Durchlauf um 15:31: Antwort auf #27 → Folgeaufgabe #29,
zwei Sekunden spaeter lief der Cowork-Lauf. Zitat sauber abgeschnitten,
Token verbraucht.

Der Transport wurde unterwegs zweimal gewechselt, und beide Male wurde es
einfacher: erst Resend-Webhook (scheiterte am Tarif — eine Domain frei,
Upgrade 20 $), dann MX auf Resend umstellen (ging nicht, an
`resend.fhuber.com` kommt echte Post an), schliesslich IMAP im Worker. Damit
faellt der oeffentliche Endpunkt weg, die DNS-Aenderung, die
Signaturpruefung — und das Haus wird von aussen nicht erreichbarer als
vorher.

Nicht gebaut, bewusst: Signatur und Grussformel aus dem Antworttext
schneiden. Ohne KI-Aufruf wird das nicht sauber ("Viele Gruesse" ist
manchmal Signatur, manchmal der letzte Satz) — und wer den Text liest, ist
ohnehin ein Modell. Cowork ueberliest das muehelos.

### C13. Abgehoben ist nicht zugestellt (behoben)

Am 14.08. um 16:36 klingelte das Telefon, Marlene meldete sich, fragte "Hast
du 'nen Moment?" — und dann 57 Sekunden nichts. Das fertige Ergebnis (2435
Zeichen, mit dem Hinweis, dass "Konwestsheim" wohl Kornwestheim heissen
sollte) wurde nie vorgelesen. Trotzdem stand die Aufgabe danach auf
zugestellt: der Zusteller sieht nur sein 202 vom Abheben.

Damit gab es keinen zweiten Versuch und keinen Rueckfall auf Mail. Das
Ergebnis war unerreichbar.

Drei Aenderungen:

1. **Der Zusteller hakt nicht mehr beim Klingeln ab.** 202 zaehlt einen
   Versuch; `delivered_at` setzt telefon-ki, wenn nach der Begruessung
   mindestens 200 Zeichen gesprochen wurden. Nur dort ist sichtbar, ob der
   Text herauskam. Nach drei stummen Anrufen kommt die Mail (bis 13.09. fuenf).
2. **Schweigt der Anrufer, wird trotzdem vorgelesen.** Nach zehn Sekunden
   ohne erkennbare Antwort stupst das Telefon das Modell an, zweimal. Die
   Rueckfrage ist eine Hoeflichkeit, das Ergebnis ist der Zweck.
3. **Die Beschreibung wird nicht mehr woertlich vorgelesen.** "Es geht um
   'ne Zugverbindung von Kornwestheim nach London fuer zwei Personen SUCHEN"
   klingt nach abgelesenem Zettel.

### C14. Doppelte response.create (behoben)

Dreimal am 14.08. meldete der Server
`conversation_already_has_active_response`. Nach jedem Werkzeugergebnis ging
bedingungslos ein `response.create` raus, auch waehrend der Server schon
antwortete. Im Gespraech mit Karin ergab das vier Antworten in sieben
Sekunden, jede mit "Alles klar" davor — sie hat die Floskel bemerkt, die
Ursache war das Dazwischenreden.

Der Anstoss unterbleibt jetzt, solange eine Antwort laeuft.

### C15. Der lokale Puffer kannte drei Methoden nicht (behoben)

`TaskQueue` (SQLite) implementierte `nachtraeglich_per_mail`,
`zustellung_aendern` und `als_zugestellt_melden` nicht — die Vorgaben im
`Protocol` greifen nur bei ausdruecklicher Vererbung. Faellt Postgres beim
Start aus und das Telefon nimmt den lokalen Puffer, warf ein Rueckruf einen
`AttributeError`. Sie melden jetzt ehrlich `False`.

### C12. `deliver_to` wurde nie durchgereicht (behoben)

`_mail()` rief `notify.send(betreff, text)` ohne `an=`. Damit ging JEDE
Ergebnis-Mail an `NOTIFY_EMAIL`, also an Florian. Eine Aufgabe mit
`deliver_to='karin'` waere bei ihm gelandet, und aufgefallen waere es nie,
weil seine Adresse der Standard ist. Der Empfaenger stand seit dem 13.08. im
MCP-Schema, wurde am Telefon abgefragt, gespeichert — und verworfen.

Behoben und mit einem Test festgenagelt. Steht hier, weil es die Lehre
festhaelt: ein Feld, das durch vier Schichten gereicht wird, braucht einen
Test am Ende der Kette, nicht nur am Anfang.

## Der Waechter, neu gebaut (14.08., abends) — C8 bis C11 erledigt

Von den fuenf Fehlern des Tages waren vier stumm. Das Muster: Das System
meldet zuverlaessig, wenn etwas **fehlschlaegt**, und schweigt, wenn etwas
**ausgelassen** wird. Ein Fehlschlag hat einen Fehlerpfad, eine Auslassung
hat keinen.

Der Waechter prueft deshalb nicht mehr nur, ob etwas kaputtgeht, sondern ob
etwas noch da ist:

- **Puls des Workers** (C11). Er ist seit dem Routine-Trigger der Taktgeber.
  Die alte `is-enabled`-Ausnahme ist weg: "Worker aus" ist jetzt der
  schwerste denkbare Ausfall, kein Normalzustand.
- **MCP-Connector** (C9): ein POST auf die oeffentliche Adresse, Erwartung
  2xx. Der 404 von heute frueh waere nach zehn Minuten aufgefallen statt
  nach einer Stunde — samt Hinweis auf die haeufigste Ursache.
- **Liegengebliebenes** (C8): fertige Ergebnisse, die nach allen Versuchen
  nicht zugestellt sind. Bisher stand das nur als ERROR im Log.
- **Der Waechter selbst** (C10): `OnFailure=heim-alarm@%n.service` schickt
  eine Mail, wenn eine Einheit scheitert. Heute frueh starb er fuenfmal
  hintereinander mit Exit 2, folgenlos.

Ausserdem ist er jetzt Python statt bash — das Lesen der `.env` mit `source`
war heute frueh die Ursache. 15 Tests; die alte `deploy/watchdog.sh` ist weg.

**Noch zu tun (braucht sudo):** die geaenderten Einheiten installieren.

    ssh -t raspi-agent.local 'cd heim-agent && sudo cp deploy/heim-watchdog.service deploy/heim-alarm@.service /etc/systemd/system/ && sudo systemctl daemon-reload && sudo systemctl start heim-watchdog'

### C11. `heim-worker` darf nicht mehr abgeschaltet werden

Seit dem Routine-Trigger ist der Worker der Taktgeber. "Worker aus" heisst
nicht mehr "Zustellung pausiert", sondern "es passiert gar nichts mehr".
Heute Morgen stand er auf `disabled`. Der Watchdog schweigt in genau diesem
Fall absichtlich (`is-enabled`-Pruefung von C1) — das war richtig, solange
Cowork den Takt gab, und ist es jetzt nicht mehr.

### C9. Der Watchdog prueft den MCP-Server nicht

Er kennt nur den Herzschlag des Workers. Genau der Dienst, an dem heute
alles haengt, ist ungeprueft — ein POST auf die eigene oeffentliche URL mit
Erwartung 200 waere der Test. Gehoert zusammen mit C8 in denselben Durchlauf.

### C10. Niemand prueft den Waechter

Der Watchdog kann fehlschlagen (heute: Exit 2) und niemand erfaehrt es.
`systemd` kennt dafuer `OnFailure=` — eine Einheit, die bei Fehlschlag eine
Mail schickt. Ohne das ist jede Watchdog-Erweiterung nur so verlaesslich wie
die Annahme, dass er ueberhaupt laeuft.

## Erledigt am 13.08.

- Rueckruf gebaut und im Betrieb bewaehrt (Aufgabe #17, 10:36 Uhr): am
  Telefon delegiert, von Cowork bearbeitet, per Rueckruf zugestellt, auf
  Bitte hin zusaetzlich per Mail.
- Zustellung per Resend statt SMTP. Eigener Schluessel.
- Empfaenger: `deliver_to` nimmt florian, karin oder eine Mailadresse.
- Vorlesende Figur: Cowork waehlt sie mit `role_name` beim Abschliessen.
- Geschlossene Wertelisten stehen als `enum` im MCP-Schema.
- `ergebnis_per_mail`: Mailwunsch mitten im Rueckruf.
- `deploy/push.sh` (spiegeln + neu starten) und `deploy/tools_list.py`
  (was liefert der laufende Server wirklich aus?).

## Noch offen

### C6. Figurenliste steht an drei Stellen

`ROLLEN` und das `Figur`-Literal in heim-agent, `ROLES` in telefon-ai. Die
Doppelung zwischen den Repos ist gewollt — sie wissen nichts voneinander und
sollen es nicht. Die dritte Stelle ist es nicht: `ROLLEN` laesst sich aus
dem Literal ableiten.

### C7. Gespraech ohne Obergrenze

Am 13.08. hing ein Rueckruf sieben Minuten im Zustand `in_call`, weil das
Auflegen die Hauptschleife nicht erreichte. Behoben — aber ein Zustand, der
nur beim Betreten geprueft wird und sich nie von selbst zuruecksetzt, ist
dieselbe Falle wie die Aufgaben auf `running`. Dort gibt es die Rueckholung
nach zehn Minuten; beim Telefon fehlt das Gegenstueck.

### C8. Unzustellbares faellt niemandem auf

Nach der letzten vergeblichen Zustellung schreibt der Zusteller ein ERROR
ins Log und schweigt. Niemand liest Logs. Der Watchdog koennte auch nach
unzugestellten Ergebnissen schauen, nicht nur nach dem Herzschlag.

### E7 (erledigt am 14.08.). Takt von Cowork

Meine Feststellung "ein Ausloesen von aussen ist nicht moeglich" war falsch —
ich hatte nur gesucht, wie man den *Zeitplan* anstoesst. Florian hat den
Zeitplan durch eine **Routine** ersetzt, und die hat eine eigene Fire-URL.
Der Worker feuert sie jetzt, wenn Arbeit da ist.

Spec: `docs/superpowers/specs/2026-08-14-routine-trigger-design.md`.
Gebaut: `src/heim_agent/routine.py`, zwei Spalten auf `tasks`, 19 Tests.

Rest davon: den 5-Minuten-Zeitplan in Cowork abschalten, sobald ein Schuss
nachweislich durchgelaufen ist.

---

## Aeltere Punkte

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

### E4 (erledigt am 13.08.). `heim-agent` auf GitHub?

Privates Repo `dragondiver/heim-agent`, `main` gepusht. Das Deployment laeuft
weiter per `rsync` aus dem Arbeitsverzeichnis — der Pi hat keinen Klon. Damit
kann dort Code laufen, den es in keinem Commit gibt.

Urspruengliche Fassung:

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

### C4 (erledigt am 13.08.). telefon-ai: Remote-Branches aufräumen

`feat/remote-task-queue` und `fix/realtime-sync-tool-handler` waren in `main`
enthalten (mit `git merge-base --is-ancestor` geprueft) und sind geloescht.

### E6. Home Assistant

Eigene Spec, eigener Zeitpunkt. Der Agent soll HA als Werkzeug benutzen,
nicht ersetzen — die Reihenfolge ist also: erst Zustellung (E3), dann HA.
