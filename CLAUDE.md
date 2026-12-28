# heim-agent — Hinweise für Claude

Überblick, Dienste, Aufbau und die `konsument`-Tabelle stehen im README (`README.de.md`; `README.md` ist die englische Fassung).
Diese Datei hält nur, was man beim Arbeiten sonst falsch macht.

## Tests

```bash
set -a; . ./.env; set +a
uv run --extra dev python -m pytest -q
```

Nicht `uv run pytest`: pytest steckt im Extra `dev`, ohne `--extra dev`
greift ein fremdes pytest und scheitert an `import psycopg`. Die Tests laufen
gegen `TASKS_TEST_DATABASE_URL`, nie gegen die echte Queue. Die `.env` ist
git-ignored — nie lesen, ausgeben oder committen, nur sourcen.

## Konventionen

- Neue Code-Kommentare und neue Doku auf Englisch. Bestehende deutsche Texte bleiben,
  bis ein Auftrag sie umstellt. Commits, PRs und Issues bleiben Deutsch. Deutsche
  Code-Kommentare schreiben ae/oe/ue, Prosa in Doku und Commits echte Umlaute.
- Neue Selektionsstellen auf `tasks` filtern **positiv** auf ihren
  `konsument` (Tabelle in `README.de.md`). `deliver.py` bleibt absichtlich ungefiltert.
- `README.md` ist Englisch, `README.de.md` ist Deutsch. Eine Änderung an einer Fassung
  gehört im selben PR in die andere.
- Offene Arbeit gehört in Issues, nicht in `docs/`. `docs/archiv/` ist
  Geschichte und wird nicht mehr gepflegt.

## Deploy

`deploy/push.sh` spiegelt `heim-agent` **und** `../sprachkurs` nach
`raspi-agent.local` und startet `home-mcp`, `heim-worker` und `sprachkurs-mcp`
neu. Die `sprachkurs`-`.env` auf dem Pi hat einen **eigenen**
`TASKS_DATABASE_URL` (Datenbankbenutzer `sprachkurs`) — nie aus der
`heim-agent`-`.env` kopieren. Details in `README.de.md`, Abschnitt „Deploy“.
