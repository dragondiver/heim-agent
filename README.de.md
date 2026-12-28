# heim-agent

[English version](README.md)

Projektseite (Deutsch und Englisch): <https://dragondiver.github.io/heim-agent/projekt/>

Beiträge zum Projekt im Blog: <https://fhuber.com/#p-heim-agent> (Deutsch), <https://fhuber.com/en/#p-heim-agent> (English).

Der Haus-Agent: nimmt Aufgaben per Telefon oder MCP-Connector entgegen, legt
sie in einer gemeinsamen Postgres-Queue (`tasks`) ab und liefert fertige
Ergebnisse per Mail oder Rückruf aus. Läuft auf `raspi-agent.local`.

Issues und Pull Requests sind auf Deutsch und auf Englisch willkommen.

## Dienste auf raspi-agent

| systemd-Einheit | Was sie tut |
|---|---|
| `home-mcp` | MCP-Server für claude.ai (`mcp_server.py`): Queue-Werkzeuge und die freigegebenen Haus-Werkzeuge (siehe „Haus schalten“), kein Shell, kein Dateisystem. Zugang per OAuth über Zitadel, siehe „Zugang zu den MCP-Servern“ |
| `heim-worker` | Zusteller und Notnagel (`worker.py`): stellt Ergebnisse zu, feuert die Routine, holt Mail-Antworten per IMAP |
| `heim-watchdog.timer` | alle 10 Minuten `watchdog.py`: Herzschlag, MCP-Erreichbarkeit (je Connector: 401 mit Metadaten ohne Token), liegengebliebene Ergebnisse |
| `heim-alarm@` | Mail, wenn der Watchdog-Lauf selbst fehlschlägt (`OnFailure=` an `heim-watchdog.service`, `alarm.py`) |
| `sprachkurs-mcp` | zweiter MCP-Server aus dem Nachbar-Checkout `~/sprachkurs`, siehe „Deploy“ |

## Aufbau

| Pfad | Inhalt |
|---|---|
| `src/heim_agent/queue.py` | die Queue auf der Tabelle `tasks` — der Vertrag zwischen Telefon, MCP und Worker |
| `src/heim_agent/deliver.py`, `notify.py` | Zustellung per Rückruf (telefon-ai, Elektra) oder Mail über Resend |
| `src/heim_agent/antwort.py` | Antwort auf eine Ergebnis-Mail legt eine Folgeaufgabe an, mit `vorgaenger_id` und `bisheriges_ergebnis` im Payload |
| `src/heim_agent/oidc.py` | Token-Prüfung für `home-mcp` im OAuth-Modus (Signatur, Aussteller, Audience, Benutzer-ID) |
| `src/heim_agent/routine.py` | ruft die Claude-Routine per Fire-URL, wenn Arbeit da ist |
| `src/heim_agent/processor.py` | Notnagel: erledigt eine Aufgabe selbst mit Haiku und Web-Suche |
| `src/heim_agent/ha_sensor.py` | Queue-Länge als Sensor an Home Assistant |
| `src/heim_agent/haus.py`, `haus_freigabe.toml` | Haus-Werkzeuge von `home-mcp` und ihre Freigabeliste |
| `db/` | `schema.sql`, `bootstrap.sql` |
| `deploy/` | systemd-Einheiten, `push.sh`, `pi-env-push.sh`, `install.sh`, `pi-status/`, `net-watchdog/` (Netz-Wächter) |
| `docs/superpowers/` | Specs und Pläne; `docs/archiv/` hält die alte Liste offener Punkte vom August |

Offene Arbeit steht als Issues auf dem Board, nicht in `docs/`.

## Tests

```bash
set -a; . ./.env; set +a
uv run --extra dev python -m pytest -q
uv run ruff check . && uv run ruff format --check .
```

Die Tests brauchen `TASKS_TEST_DATABASE_URL` in der `.env`. Das muss eine
eigene Test-Datenbank sein, nie die echte Queue. In der Datenbank müssen die
Tabellen schon liegen: Die Tests leeren sie nur, sie legen sie nicht an. Jeder
Testlauf löscht alle Zeilen in `tasks`, `monthly_spend` und `heartbeat`.

`db/schema.sql` vergibt Rechte an die Rolle `agent`. Diese Rolle muss vorher
existieren. Das Rezept nimmt ein Wegwerf-Postgres in Docker auf Port 55432
(nicht 5432). Ist der Port belegt, ändere ihn an beiden Stellen:

```bash
docker run -d --name heim-test-db -p 55432:5432 \
  -e POSTGRES_PASSWORD=test -e POSTGRES_DB=agent_tasks postgres:16
until docker exec heim-test-db pg_isready -h 127.0.0.1 -U postgres -d agent_tasks; do sleep 1; done
docker exec heim-test-db psql -U postgres -d agent_tasks -v ON_ERROR_STOP=1 -c "CREATE ROLE agent;"
docker exec -i heim-test-db psql -U postgres -d agent_tasks -v ON_ERROR_STOP=1 < db/schema.sql
export TASKS_TEST_DATABASE_URL=postgresql://postgres:test@localhost:55432/agent_tasks
export PGTZ=UTC
```

Danach die Befehle oben ausführen. `PGTZ=UTC` setzt auch die CI, weil einzelne
Tests Fälligkeiten als UTC-Strings vergleichen. Die Datenbank entfernt
`docker rm -f heim-test-db`.

## Wer Mails bekommt

Ergebnis-Mails gehen nur an die Namen `florian` und `karin` (Adressen aus
`NOTIFY_EMAIL_FLORIAN` und `NOTIFY_EMAIL_KARIN`) und an Adressen aus
`NOTIFY_ERLAUBTE_ADRESSEN` (kommagetrennt, leer heißt keine). `add_task`
lehnt jede andere Adresse ab. Steht sie trotzdem in der Queue, etwa weil
ki-telefon sie direkt eingetragen hat, geht die Mail an `NOTIFY_EMAIL` und
sagt dort, dass ein anderer Empfänger gewünscht war. Die Prüfung steht an
einer Stelle, `notify.ziel_erlaubt`.

## Zwei Routinen, eine Queue

Seit der Sprachkurs-Auswertung dazukam, teilen sich zwei unabhängige
Auslöser dieselbe `tasks`-Tabelle:

- **Recherche** — die ursprüngliche Routine. Cowork holt Aufgaben mit
  `konsument = 'heim-agent'` ab und bearbeitet sie über den `home-mcp`-
  Connector.
- **Sprachkurs-Auswertung** — wertet Karins Französisch-Sitzungen aus.
  Läuft über einen eigenen, zweiten MCP-Server (`sprachkurs-mcp`, Repo
  `sprachkurs`) und holt sich nur Aufgaben mit `konsument = 'sprachkurs'`.

Jeder Konsument selektiert **positiv** seine eigenen Aufgaben, statt fremde
per Blockliste auszuschließen — sonst müsste jede Stelle, die Aufgaben
selektiert, bei jedem neuen Konsumenten mitgepflegt werden. Details und
Begründung: Spec §13 im `sprachkurs`-Repo
(`docs/superpowers/specs/2026-08-14-telefon-ai-franzoesisch-design.md`).

| Stelle | Filter |
|---|---|
| `routine.kandidaten()` | `konsument = 'heim-agent'` |
| `queue.claim_task()` | `konsument = 'heim-agent'` |
| `queue.get_task()` / `complete_task()` / `cancel_task()` / `fail_task()` | `konsument = 'heim-agent'` (Default-Parameter) |
| Worker | `konsument = 'heim-agent'` |
| Sprachkurs-MCP (anderes Repo) | `konsument = 'sprachkurs'` |
| `deliver.py` | **kein Filter** — stellt weiterhin alles zu |
| `antwort.py` | `pruefe_token()` findet Tasks beider Konsumenten und entscheidet selbst; die Weiche zur Sprachkurs-Folgeaufgabe (`sprachkurs_folgeaufgabe()`, #52) prüft `konsument`, nicht `agent_type` |

`deliver.py` bleibt bewusst ungefiltert: Zustellung ist gemeinsame
Infrastruktur, keine Zuständigkeitsfrage. Formatierung nach `agent_type`
(etwa der eigene Mailrahmen für `sprachkurs_auswertung`) ist davon
unabhängig: Sie entscheidet nicht, wer beliefert wird, nur wie. Beide Routinen feuern über eigene
Fire-URLs (`CLAUDE_ROUTINE_FIRE_URL`/`CLAUDE_ROUTINE_API_KEY` für Recherche,
`CLAUDE_SPRACHKURS_FIRE_URL`/`CLAUDE_SPRACHKURS_API_KEY` für die
Sprachkurs-Auswertung, siehe `.env.example`).

Antwortet Karin per Mail auf eine Sprachkurs-Auswertung, legt `antwort.py`
daraus eine Folgeaufgabe für den Sprachkurs-Worker an (`konsument =
'sprachkurs'`, `source = 'mail'`, Karins Text als `karin_antwort` im Payload;
Issue #52). Florian bekommt dazu eine Meldung — `ANTWORT_MELDUNG_SPRACHKURS=0`
schaltet nur die Meldung ab, die Folgeaufgabe entsteht trotzdem. Standard ist
`1`, die Variable muss nicht gesetzt werden.

Eine Folgeaufgabe auf eine Ergebnis-Mail trägt im Payload `vorgaenger_id` (die Aufgabe, auf
die geantwortet wurde) und `bisheriges_ergebnis` (deren Ergebnis, höchstens 6000 Zeichen,
am Absatzende gekürzt; Issue #142, #145). So weiß der Worker, worauf sich die Antwort
bezieht. Hat die ursprüngliche Aufgabe kein Ergebnis, bleibt der Payload leer. Ist das Ergebnis gekürzt, steht am Ende ein Hinweis auf `get_task_result` mit der
`vorgaenger_id`. Der Prompt dazu steht in `docs/coworkerprompt.txt`.

Mails aus dem Telefonat (`per_mail_schicken` in ki-telefon, erkennbar an
`payload_json.quelle`) sind keine Ergebnis-Mails: Der Betreff ist der des Modells, ohne
`[Heim-Agent] `, der Text ist nur das Ergebnis, ohne Antwort-Hinweis. Hinten am Betreff
hängt die Marke `[#<id>-<token>]` (der Betreff ist samt Marke höchstens 200 Zeichen lang).
Eine Antwort darauf wird wie bei Ergebnis-Mails zur Folgeaufgabe (Issue ki-telefon#74).

## Zugang zu den MCP-Servern

`home-mcp` und `sprachkurs-mcp` laufen nur mit OAuth über Zitadel. Der
Connector in claude.ai zeigt auf `https://<MCP_PUBLIC_HOST>/mcp` und hat Client
ID und Secret der Zitadel-Anwendung. `OIDC_ISSUER`, `OIDC_AUDIENCE` (Projekt-ID),
`OIDC_SUBJECTS` (erlaubte Benutzer-IDs) und `MCP_PUBLIC_HOST` sind Pflicht;
fehlt eins, startet der Server nicht. Einrichtung und Fehlersuche:
`docs/zitadel.md`.

## Haus schalten

`home-mcp` bietet zwei Werkzeuge für Home Assistant (#83): `haus_zustand` liest
den Zustand der freigegebenen Geräte, `haus_schalten` öffnet, schließt, stoppt
oder fährt eine Jalousie auf eine Position (`position`, 0 bis 100) und schaltet
Steckdosen und Lichter ein oder aus. Der Weg läuft über `home-mcp`, Home
Assistant selbst ist nicht aus dem Internet erreichbar. `home-mcp` ruft HA per
REST im Heimnetz auf, mit `HA_URL` und `HA_TOKEN`. Auf dem Pi kommen beide aus
`/etc/pi-status.env`, das `home-mcp.service` zusätzlich einliest.

Der Token hat in HA volle Rechte. Begrenzt wird deshalb im Code:
`src/heim_agent/haus_freigabe.toml` listet jedes Gerät mit Entity-ID und den
erlaubten Aktionen. Alles andere weist `haus.py` ab, bevor HA etwas davon
erfährt. Es gibt keinen freien Dienstaufruf; den HA-Dienst bestimmt der Code aus
Domain und Aktion (`cover`: `open_cover`, `close_cover`, `stop_cover`,
`set_cover_position`; `light` und `switch`: `turn_on`, `turn_off`). Jeder
Schaltaufruf steht im Journal von `home-mcp` mit Benutzer-Kürzel, Gerät, Aktion
und Ergebnis (`journalctl -u home-mcp | grep haus_schalten`).

Ein Gerät ergänzen: einen `[[entity]]`-Block in `haus_freigabe.toml` anlegen
(Entity-ID aus HA, Klartext-Name, `aktionen`), Tests laufen lassen, deployen und
`home-mcp` neu starten. Domains außer `cover`, `light` und `switch` lehnt das
Laden der Datei ab; ein Tippfehler lässt den Dienst nicht starten.

Die Routinen brauchen die Haus-Werkzeuge nicht und lesen fremde Webseiten.
Deshalb sperrt die Einstellung `disallowed_tools` in beiden Routinen
`mcp__heim-agent-oauth__haus_schalten`, `mcp__heim-agent-oauth__haus_zustand`
und `mcp__heim-agent-oauth__cancel_task`. `permitted_tools` am Connector sperrt
nichts (gemessen am 28.12.2026). Wer eine Routine neu anlegt, trägt die Sperre
wieder ein und prüft in einem Testlauf, dass `ToolSearch` die drei nicht findet.

Handprobe nach dem Deploy: in claude.ai den Connector neu laden, dann
„Fahr die Jalousie links im Wohnzimmer auf 50 Prozent und danach wieder ganz
auf“ sagen. Prüfen, dass die Jalousie fährt, `haus_zustand` die Position
meldet und das Journal beide Aufrufe zeigt. Zum Gegentest ein Gerät nennen, das
nicht in der Liste steht (zum Beispiel die Haustür): die Antwort muss „nicht
freigegeben“ lauten.

## Deploy

Die Dienste dieses Repos laufen neben `sprachkurs-mcp` aus dem
Nachbar-Checkout `~/sprachkurs` auf `raspi-agent.local`. `deploy/push.sh`
spiegelt beide Repos per rsync und startet `home-mcp`, `heim-worker` und
`sprachkurs-mcp` neu; `deploy/sprachkurs-mcp.service` ist die systemd-Unit für den
zweiten Server.

Vor dem Spiegeln zeigt `push.sh`, welche Pakete sich auf dem Pi ändern würden
(`uv.lock` vom Pi gegen die lokale, für beide Repos; Vergleich in
`deploy/lock_diff.py`), und bricht ab, solange der `sprachkurs`-Checkout nicht
exakt dem Stand auf GitHub entspricht: Er muss auf `main` stehen, `HEAD` gleich `origin/main` sein und keine
uncommitteten oder untracked Änderungen haben. Hinten, vorne, abgezweigt, anderer
Branch, detached HEAD, fehlendes `origin/main` und ein gescheiterter git-Aufruf
brechen ab. Mit `SPRACHKURS_ALT_OK=1` wird trotzdem gespiegelt.

Die `.env` von `sprachkurs` auf dem Pi braucht eigene Werte —
`SPRACHKURS_DATABASE_URL` (der Lernzustand, eigene Datenbank),
`TASKS_DATABASE_URL` (dieselbe Queue wie hier, aber **eigener
Datenbankbenutzer** `sprachkurs` mit eigenem Passwort — der Wert ist absichtlich
ein anderer als in der `heim-agent`-`.env` und darf nicht von dort kopiert
werden; wer das tut, lässt den Sprachkurs unter dem Worker-Benutzer laufen und
umgekehrt), `SPRACHKURS_MCP_PORT` und
`SPRACHKURS_MCP_PUBLIC_HOST`. Sie ist git-ignored wie die von `heim-agent`.

### Die `.env` auf den Pis

Die einzige Quelle für die `.env`-Dateien ist 1Password: ein Environment
`<repo>/.env` pro Repo, das für Mac und Pi gilt (#87). Auf dem Mac ist es
im Repo als `.env` eingehängt, eine Named Pipe. Auf die Pis kommt es mit

```bash
deploy/pi-env-push.sh heim-agent   # auch: sprachkurs, rundfunk, telefon-ai, kuechen-display
```

Das Skript vergleicht pro Name über Prüfsummen und zeigt nur Namen, nie Werte.
Ist alles gleich, schreibt es nichts. Sonst fragt es nach, sichert die alte
Datei als `.env.bak`, schreibt mit Rechten 600 und misst nach. Die Dienste
startet es **nicht** neu, es nennt sie nur. Einen Wert ändert man also in der
1Password-App, dann `pi-env-push.sh`, dann den genannten Neustart.

Was nur auf dem Pi anders sein muss und kein Geheimnis ist, gehört nicht in die
`.env`, sondern per `Environment=` in die systemd-Unit (Beispiel:
`KITELEFON_PLATFORM` in telefon-ai).

Öffentlich erreichbar ist der Sprachkurs-MCP über denselben
Tailscale-Funnel wie `home-mcp` — als Pfad auf Port 443 eingehängt, nicht
als eigener Port:

```
tailscale funnel --bg --set-path /sprachkurs http://127.0.0.1:8766
```

Pi-Monitoring (CPU, Last, RAM, Platte, Dienst-Status) in Home Assistant:
`deploy/pi-status/README.md`. Läuft als eigener systemd-Timer auf raspi-agent
und telefon-ki, wird nicht von `push.sh` oder `install.sh` verwaltet.

Die Connector-URL für claude.ai lautet `https://<PUBLIC_HOST>/sprachkurs/mcp`
(Tailscale streift den Pfad-Präfix ab, der Server merkt nichts davon). Ein eigener
Funnel-Port wie 8443 funktioniert **nicht**: claude.ai erreicht
Custom-Connectoren nur über Port 443 — von außen sieht der Server dann gar
keine Anfragen. Der Funnel-Eintrag überlebt Neustarts, `push.sh` muss ihn
nicht setzen. Wenn claude.ai beim Anlegen trotzdem „no tools available"
meldet, obwohl `curl` gegen die URL die Tool-Liste liefert: Connector
löschen und neu anlegen — der Anlege-Flow ist derzeit launisch
(anthropics/claude-ai-mcp#552).

## Lizenz

MIT, siehe [LICENSE](LICENSE). Die Projektseite unter `docs/projekt/` lädt drei Schriften
(Sofia Sans Condensed, Source Serif 4, Spline Sans Mono) von Google Fonts. Sie liegen nicht
im Repo und stehen unter der SIL Open Font License 1.1.
