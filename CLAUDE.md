# heim-agent — Hinweise für Claude

Tests: `set -a; . ./.env; set +a; uv run pytest -q` (die `.env` ist
git-ignored, nie lesen/ausgeben/committen). Code-Kommentare auf Deutsch,
ae/oe/ue statt Umlaute; Prosa in Doku/Commits mit echten Umlauten.

## Zwei Routinen, eine Queue

Seit der Sprachkurs-Auswertung dazukam, bearbeiten zwei unabhängige Routinen
dieselbe `tasks`-Tabelle: die ursprüngliche **Recherche**-Routine über den
`home-mcp`-Connector, und die neue **Sprachkurs-Auswertung** über einen
zweiten, eigenständigen MCP-Server (`sprachkurs-mcp`, Repo `sprachkurs`,
Nachbar-Checkout auf `raspi-agent.local`).

Die Trennung läuft über die Spalte `konsument` (Default `'heim-agent'`),
positiv gefiltert an jeder Selektionsstelle — keine Blockliste:

| Stelle | Filter |
|---|---|
| `routine.kandidaten()` | `konsument = 'heim-agent'` |
| `queue.claim_task()` | `konsument = 'heim-agent'` |
| `queue.get_task()` / `complete_task()` / `cancel_task()` / `fail_task()` | `konsument = 'heim-agent'` (Default-Parameter) |
| Worker | `konsument = 'heim-agent'` |
| Sprachkurs-MCP (anderes Repo) | `konsument = 'sprachkurs'` |
| `deliver.py` | **kein Filter** — stellt weiterhin alles zu |
| `antwort.py` | `pruefe_token()` findet Tasks beider Konsumenten (muss selbst entscheiden); `folgeaufgabe()` legt die Folgeaufgabe explizit mit `original["konsument"]` an, und die Weiche zwischen Recherche-Folgeaufgabe und Sprachkurs-Folgeaufgabe (`sprachkurs_folgeaufgabe()`, #52) prueft `konsument`, nicht `agent_type` |

`deliver.py` bleibt absichtlich ungefiltert: Zustellung ist gemeinsame
Infrastruktur, keine Zuständigkeitsfrage. Formatierung nach `agent_type`
(z. B. der eigene Mailrahmen für `sprachkurs_auswertung` in `_mail()`) ist
davon unabhängig legitim — sie entscheidet nicht, wer beliefert wird, nur
wie. Details und Begründung: Spec §13 im `sprachkurs`-Repo
(`docs/superpowers/specs/2026-08-14-telefon-ai-franzoesisch-design.md`).

## Deploy

`deploy/push.sh` spiegelt beide Repos (`heim-agent` und `../sprachkurs`)
nach `raspi-agent.local` und startet `home-mcp`, `heim-worker` und
`sprachkurs-mcp` neu. Die `sprachkurs`-`.env` auf dem Pi braucht eigene
Werte: `SPRACHKURS_DATABASE_URL`, `TASKS_DATABASE_URL` (dieselbe Queue,
aber eigener Datenbankbenutzer `sprachkurs` — bewusst ein anderer Wert als in
der `heim-agent`-`.env`, nie voneinander kopieren), `SPRACHKURS_MCP_SECRET`,
`SPRACHKURS_MCP_PORT`, `SPRACHKURS_MCP_PUBLIC_HOST` — git-ignored, nicht Teil
dieses Repos.
