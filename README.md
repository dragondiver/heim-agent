# heim-agent

Der Haus-Agent: nimmt Aufgaben per Telefon oder MCP-Connector entgegen, legt
sie in einer gemeinsamen Postgres-Queue (`tasks`) ab und liefert fertige
Ergebnisse per Mail oder Rückruf aus. Läuft auf `raspi-agent.local`.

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
| Worker | `konsument = 'heim-agent'` |
| Sprachkurs-MCP (anderes Repo) | `konsument = 'sprachkurs'` |
| `deliver.py` | **kein Filter** — stellt weiterhin alles zu |

`deliver.py` bleibt bewusst ungefiltert: Zustellung ist gemeinsame
Infrastruktur, keine Zuständigkeitsfrage. Beide Routinen feuern über eigene
Fire-URLs (`CLAUDE_ROUTINE_FIRE_URL`/`CLAUDE_ROUTINE_API_KEY` für Recherche,
`CLAUDE_SPRACHKURS_FIRE_URL`/`CLAUDE_SPRACHKURS_API_KEY` für die
Sprachkurs-Auswertung, siehe `.env.example`).

## Deploy

Zwei Dienste laufen jetzt auf `raspi-agent.local`: `home-mcp`/`heim-worker`
aus diesem Repo, dazu `sprachkurs-mcp` aus dem Nachbar-Checkout
`~/sprachkurs`. `deploy/push.sh` spiegelt beide Repos und startet alle
Dienste neu; `deploy/sprachkurs-mcp.service` ist die systemd-Unit für den
zweiten Server.

Die `.env` von `sprachkurs` auf dem Pi braucht eigene Werte —
`SPRACHKURS_DATABASE_URL` (der Lernzustand, eigene Datenbank),
`TASKS_DATABASE_URL` (dieselbe Queue wie hier), `SPRACHKURS_MCP_SECRET`,
`SPRACHKURS_MCP_PORT` und `SPRACHKURS_MCP_PUBLIC_HOST`. Sie ist git-ignored
wie die von `heim-agent` und wird nicht von diesem Repo verwaltet.
