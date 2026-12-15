# Heim-Agent — Design

**Datum:** 2026-08-10
**Status:** abgestimmt, Umsetzung folgt

> Diese Spec zeigt den Plan vom August 2026. Der Code hat sich seitdem
> geändert, etwa bei Anmeldung, Modell, Budget und bei der Frage, wer die
> Aufgaben bearbeitet. Was gilt, steht im Code. Eine Beschreibung des
> aktuellen Stands ist die Projektseite unter `docs/projekt/`.

## Ausgangslage

Die Delegations-Spec in telefon-ai (2026-08-09) kündigt ein „eigenständiges
Infrastruktur-Vorhaben mit eigener Spec" an: einen Agenten, der die
Delegations-Queue des KI-Telefons abarbeitet. Dies ist diese Spec.

Im Brainstorming hat sich der Zuschnitt gegenüber der ursprünglichen Idee
(Hermes auf einem Mini-PC) dreimal gedreht:

1. **Hermes lief bereits als Experiment** auf `raspi-agent` (Pi 4, 8 GB),
   war aber nie mit der Queue verbunden. Florian hat es als Experiment
   deklariert.
2. **Kostenrealität:** Florian hat einen Claude-Pro-Plan. API-Aufrufe sind
   Zusatzkosten; Budget für den Agenten: **unter 10 €/Monat**. Ein
   API-getriebener Voll-Agent (Claude Agent SDK) passt nicht dazu.
3. **Die entscheidende Wendung:** „Ich will eigentlich nur eine zentrale
   Stelle, an die ich meine Anfragen richten kann." Diese zentrale Stelle
   existiert schon — Claude selbst (claude.ai, Mac-App, iPhone-App,
   Claude Code), abgedeckt vom Abo. Was fehlt, sind die **Hände im Haus**.

## Entscheidung: Claude ist das Gehirn, der Pi liefert die Hände

```
  Florian: claude.ai / Mac-App / iPhone-App / Claude Code   [Pro-Abo]
        │                                    ▲
        │ Custom Connector (MCP/HTTPS)       │ HA-App: Dashboards,
        ▼                                    │ Schalten, Push
  raspi-agent ─────────────────────────── Home Assistant
   ├─ home-mcp   MCP-Server ("Hände")     (Container, eigenes Vorhaben)
   └─ worker     API-Worker für unbeaufsichtigte Aufgaben
        │                ▲
        ▼                │ INSERT
  Railway-Postgres: Database "agent_tasks"  ◄── telefon-ki, künftige Dienste
```

Der Pi hört auf, ein Agent sein zu wollen, und wird Infrastruktur:

- **Interaktives** läuft über das Abo — jede Frage, jeder Werkzeugaufruf
  aus einer Claude-Oberfläche kostet nichts extra.
- **Unbeaufsichtigtes** (Queue-Abarbeitung, wiederkehrende Aufträge) läuft
  über einen kleinen API-Worker — der einzige API-Kostenpunkt.
- **Nachschauen und Schalten** im Haus macht die HA Companion App direkt;
  Claude ist für alles, was Denken erfordert. Nichts wird doppelt gebaut.

### Verworfene Alternativen

- **Claude Agent SDK / Claude Code headless als Dauer-Agent.** SDK = reine
  API-Kosten für jede Interaktion; headless auf dem Pro-Plan frisst das mit
  der täglichen Arbeit geteilte Kontingent und ist dafür nicht gedacht.
- **Managed Agents.** Ausführlich unten unter „Warum nicht Managed Agents"
  — das tragende Argument sind die Kosten, nicht die Technik.
- **Hermes ausbauen / Multi-Provider (Kimi, GLM …).** Billigere Modelle
  wären für die Grundlast eine Größenordnung günstiger, aber: Hausdaten an
  Drittanbieter waren nicht gewollt, und Florians Entscheidung war
  ausdrücklich „alles bei Claude". Hermes lief außerdem zwei Wochen mit
  4614 stillen Startfehlern des API-Servers, ohne dass es auffiel — kein
  Vertrauensbeweis für unbeaufsichtigten Betrieb.
- **SQLite-Queue über Tailscale lesen** (Modell der Delegations-Spec).
  SQLite über Netz mit mehreren Schreibern ist unzuverlässig; die Queue
  ist ein lebender Briefkasten (telefon-ki und künftige Dienste tragen
  jederzeit ein), kein Archiv.

## Warum nicht Managed Agents

Nachgetragen am 2026-08-12 auf Nachfrage. Die Entscheidung fiel in drei
Schritten, und der ausschlaggebende Grund hat sich unterwegs verschoben —
in der ursprünglichen Fassung stand nur der erste.

### 1. Der technische Grund (galt für „Agent auf dem Pi")

Solange die Idee ein Agent auf dem Pi war, hätte es die **self-hosted
Sandbox** gebraucht (`config: {type: "self_hosted"}`): Anthropic führt die
Schleife, die Werkzeuge laufen auf dem Pi, kein offener Port.

In dieser Betriebsart werden **Memory Stores nicht unterstützt**, ebenso
wenig tresorbasierte `environment_variable`-Zugangsdaten. Persistentes
Gedächtnis über Sitzungen hinweg gibt es nur in der Cloud-Sandbox — und die
erreicht das Heimnetz nicht. Die Wahl wäre also gewesen: **Gedächtnis oder
Zugriff aufs Haus.** Genau das Gedächtnis war der Ausgangswunsch.

### 2. Der tragende Grund (Kosten)

Wurde erst klar, als Pro-Plan und die Grenze „unter 10 €/Monat" auf dem
Tisch lagen. **Managed Agents läuft vollständig über die API** — jede
Sitzung, jeder Gesprächszug wird abgerechnet, dazu Sandbox-Laufzeit mit
0,08 $/Stunde.

Der gewählte Aufbau trennt die beiden Kostenarten:

| | Managed Agents | Dieser Aufbau |
|---|---|---|
| Chat, Fragen, Werkzeugnutzung | API, pro Token | Pro-Abo, 0 € |
| Unbeaufsichtigte Aufgaben | API | API, ~2,4 Cent/Aufgabe (gemessen) |

Bei ernsthafter täglicher Nutzung kommt der Chat-Anteil schnell auf eine
Million Token und mehr im Monat; über die API sind das je nach Modell
10–40 €. Über claude.ai, Mac-App und iPhone kostet dasselbe nichts extra.
Bei 10 € Budget ist das der Unterschied zwischen geht und geht nicht.

### 3. Die fehlende Oberfläche

Der Wunsch war „eine zentrale Stelle, an die ich meine Anfragen richten
kann". Managed Agents liefert **keine** Oberfläche — man baut sich einen
Client oder spricht über die API. Der Pro-Plan liefert vier fertige,
gepflegte Oberflächen mit gemeinsamem Verlauf.

### Was dadurch aufgegeben wurde

Kein kleiner Posten, deshalb ausdrücklich benannt:

- **Scheduled Deployments** — Cron mit Ausführungsprotokoll je Lauf.
  Ersatz hier: `scheduled_for` in der Queue plus ein Worker, der
  Folgeaufgaben selbst anlegt.
- **Versionierte Agenten-Konfiguration** mit Rollback. Gibt es hier nicht.
- **Webhooks** statt des selbstgebauten Watchdog-Timers.
- **Weniger Code.** Die vier Module hier sind zusammen rund 400 Zeilen,
  die jemand pflegen muss.

Bei einem Budget von 50 € statt 10 € wäre die Rechnung womöglich anders
ausgegangen.

### Die Tür bleibt offen

Der MCP-Server ist nicht Claude-spezifisch, er spricht Standard-MCP. Ein
späterer Managed Agent für autonome Nachtarbeit könnte denselben Server als
Werkzeugquelle nutzen — nichts müsste weggeworfen, nur etwas danebengestellt
werden.

**Wann die Entscheidung neu zu prüfen ist:** wenn die wiederkehrenden
Aufträge zahlreich und komplex werden. Dann wird der selbstgebaute
Terminplan zur Last, und Scheduled Deployments wären ihr Geld wert.

## Komponente 1: Task-Queue (Railway-Postgres)

Neue Database **`agent_tasks`** auf der bestehenden
mise-en-place-Postgres-Instanz (null Zusatzkosten), **eigener DB-Benutzer**
ohne Zugriff auf die App-Daten.

Schema, übernommen aus `tasks.db` plus Herkunftsfeld:

```sql
CREATE TABLE tasks (
  id           BIGSERIAL PRIMARY KEY,
  created_at   TIMESTAMPTZ NOT NULL DEFAULT now(),
  source       TEXT NOT NULL,              -- 'telefon-ki', 'claude', …
  agent_type   TEXT NOT NULL,
  description  TEXT NOT NULL,
  deliver_via  TEXT,
  deliver_to   TEXT,
  payload_json JSONB,
  scheduled_for TIMESTAMPTZ,                -- NULL = sofort fällig
  status       TEXT NOT NULL DEFAULT 'queued',
                -- queued | running | done | failed | cancelled
  result       TEXT,
  error        TEXT,
  started_at   TIMESTAMPTZ,
  finished_at  TIMESTAMPTZ
);
```

Abholen per `SELECT … FOR UPDATE SKIP LOCKED`, damit später mehrere Worker
möglich sind, ohne dass Aufgaben doppelt laufen.

### Vertragsänderung in telefon-ai

`TaskQueue.enqueue` schreibt per Postgres-`INSERT` statt in die lokale
SQLite. Bewusste Änderung der Spec vom 2026-08-09 — der richtige Zeitpunkt,
weil der Konsument jetzt entsteht. Die Anforderung „kein neuer Dienst auf
telefon-ki" bleibt erfüllt; es wird dort weniger, nicht mehr.

**Fallback-Puffer:** Schlägt der `INSERT` fehl (Netz weg, Railway down),
schreibt das Telefon in die lokale `tasks.db` und schiebt beim nächsten
erfolgreichen Kontakt nach. Das Telefon verliert nie eine Aufgabe.

## Komponente 2: home-mcp (der Connector)

MCP-Server auf `raspi-agent`, Streamable HTTP, als **Custom Connector** in
claude.ai eingebunden — damit haben Browser, Mac-App und iPhone-App
dieselben Werkzeuge.

**Werkzeuge Stufe 1:** `add_task`, `list_tasks`, `get_task_result`,
`cancel_task` — alle gegen die Railway-DB.

**Stufe 2 (nach dem HA-Vorhaben):** Home Assistant bringt eine eigene
MCP-Integration mit; sie wird als zweiter Connector angebunden. home-mcp
bleibt dafür unverändert.

### Erreichbarkeit und Absicherung — der heikelste Punkt

Custom Connectors werden von Anthropics Servern aufgerufen, nicht von
Florians Geräten; das Tailnet reicht nicht. Lösung: **Tailscale Funnel**
(öffentliches HTTPS ohne Portforwarding). Absicherung:

- Bearer-Token-Authentifizierung vor jedem Werkzeugaufruf; Token nur für
  diesen Zweck, rotierbar.
- Der MCP-Server kann ausschließlich, was seine Werkzeuge hergeben — kein
  Shell-Zugriff, kein Dateisystem, keine Weiterleitung ins Heimnetz über
  die definierten Werkzeuge hinaus.
- Anfragen-Protokoll (wer, wann, welches Werkzeug), damit Missbrauch
  auffällt.

## Komponente 3: Worker (der einzige API-Kostenpunkt)

Python-Dienst auf dem Pi (systemd, Restart-Policy), pollt die Queue.

- **Modell:** `claude-haiku-4-5` (1 $/5 $ pro Mio. Token) mit Web-Suche.
  Für Nachschlage-Aufgaben und Tageszusammenfassungen ausreichend;
  geschätzt wenige Cent pro Aufgabe.
- **Kostendeckel hart:** Der Worker führt den Monatsverbrauch in der DB
  mit und stellt bei Erreichen der Grenze ab — mit lauter Meldung, nicht
  still. Grenze konfigurierbar, Start: 8 €/Monat.
- **Wiederkehrende Aufträge** („jeden Tag News über
  Pattonville/Kornwestheim"): Der Worker erkennt Wiederkehr aus dem
  freien `description`-Text (wie in der Delegations-Spec vorgesehen) und
  legt nach Abschluss die Folgeaufgabe mit `scheduled_for` selbst an.
  Der Worker holt nur Aufgaben mit `scheduled_for IS NULL OR
  scheduled_for <= now()`. Kein Cron-Feld im Schema.

### Fehler sind laut — Konstruktionsprinzip

Lehre aus dem CCU-Backup (Cronjob meldete monatelang still Erfolg, Ziel
existierte nicht):

- Jeder Fehlschlag: Status `failed` + Begründung in `error` + Push über
  die HA Companion App (bis HA steht: E-Mail).
- Watchdog: Meldet sich, wenn der Worker länger als ein definiertes
  Intervall keinen Lebenszeichen-Zeitstempel geschrieben hat.
- Kein Fehlerpfad endet mit stillem `exit 0`.

## Komponente 4: Rückbau raspi-agent

- Hermes-Container stoppen und entfernen, Image (3,8 GB) löschen.
- Caddy bleibt (bedient home-mcp lokal; Zertifikat läuft 2026-09-26 ab —
  Erneuerung gehört in den Plan).
- 174 ausstehende Systemupdates einspielen; `rpcbind`, `cups`, `lightdm`,
  `wayvnc` deaktivieren. Die Kiste wird Infrastruktur und soll schlank
  und headless sein.

## Testen

- **Queue-Vertrag:** Ein gemeinsames Schema-Testskript, das in heim-agent
  und telefon-ai läuft (gleiche Spalten, gleiche Status-Werte) — der
  Vertrag zwischen den Repos wird erstmals getestet statt nur dokumentiert.
- **Worker:** pytest; Kernfälle: Aufgabe erfolgreich, API-Fehler,
  Kostendeckel erreicht, Wiederkehr-Erkennung, Watchdog.
- **home-mcp:** Werkzeug-Tests gegen eine Test-DB; Auth-Test (ohne Token
  → 401).
- **Ende-zu-Ende von Hand:** Aufgabe per Telefon einsprechen → in
  claude.ai per `list_tasks` sehen → Worker-Ergebnis per
  `get_task_result` abrufen.

## Ausdrücklich nicht in diesem Vorhaben

- **Home Assistant-Installation** — eigenes Vorhaben mit eigener Spec,
  direkt danach. Entscheidungen dazu sind gefallen: HA Container (nicht
  HA OS) im bestehenden Compose, HA ist die einzige Schnittstelle zum
  Haus (bindet die Homematic-CCU ein), HA-MCP als zweiter Connector.
- **Telefon-Rückkanal per Anruf** (Klingel + TTS) — bleibt offen wie in
  der Delegations-Spec; `deliver_via` transportiert die Präferenz weiter.
- **Multi-Provider-Modelle** — bewusst verworfen, alles bei Claude.
- **Web-Oberfläche auf dem Pi** — claude.ai und die HA-App decken alle
  gewünschten Oberflächen ab; nichts Eigenes bauen.

## Offene Punkte für den Plan (nicht für diese Spec)

- Genaue Funnel-Konfiguration und Token-Übergabe an den Connector.
- Migration der vier vorhandenen Aufgaben aus `tasks.db`.
- E-Mail-Versandweg für Benachrichtigungen bis HA steht.
