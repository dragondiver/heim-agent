# heim-agent

[Deutsche Fassung](README.de.md)

Project page (German and English): <https://dragondiver.github.io/heim-agent/projekt/>

Posts about the project on the blog: <https://fhuber.com/#p-heim-agent> (German), <https://fhuber.com/en/#p-heim-agent> (English).

The house agent. It takes tasks by phone or through an MCP connector and puts
them in a shared Postgres queue (`tasks`). It sends finished results by mail or
callback. It runs on `raspi-agent.local`.

Issues and pull requests in English or German are welcome.

## What runs on its own

This repo is one part of a private setup. Some parts run on their own, others need other systems.

- The queue (`db/schema.sql`), `home-mcp`, the worker and the watchdog need only a Postgres database (`TASKS_DATABASE_URL`). The tests need a second database with `db/schema.sql` loaded (`TASKS_TEST_DATABASE_URL`). See "Tests".
- `home-mcp` does not start without the four OIDC settings (`OIDC_ISSUER`, `OIDC_AUDIENCE`, `OIDC_SUBJECTS`, `MCP_PUBLIC_HOST`). `docs/zitadel.md` describes the setup with Zitadel.
- Mail goes through Resend (`RESEND_API_KEY`). The routines start through Claude routine URLs, and the fallback worker calls the Anthropic API (`ANTHROPIC_API_KEY`).
- The sprachkurs parts come from a private repo, `sprachkurs`. Examples are `sprachkurs-mcp`, the `sprachkurs` follow-up task in `antwort.py` and the mirror step in `deploy/push.sh`. The queue works without them. `push.sh` stops if the `../sprachkurs` checkout is missing, unless you set `SPRACHKURS_ALT_OK=1`, and then it has nothing to mirror.
- The queue is a Postgres database (`agent_tasks`) that other services of the same setup use too. Phone calls reach it through ki-telefon, which writes tasks with `TASKS_DATABASE_URL`. The delivery routes are `email`, `callback` and `elektra`. `callback` sends a POST to `CALLBACK_URL`, and `elektra` sends one to `ELEKTRA_URL`.
- The house tools `haus_zustand` and `haus_schalten` need Home Assistant (`HA_URL`, `HA_TOKEN`). Without them, both tools answer that Home Assistant is not set up. The worker then does not report the queue length.

## Services on raspi-agent

| systemd unit | What it does |
|---|---|
| `home-mcp` | MCP server for claude.ai (`mcp_server.py`): queue tools and the approved house tools (see "Controlling the house"), no shell, no file system. Access is OAuth through Zitadel, see "Access to the MCP servers" |
| `heim-worker` | Delivery and fallback worker (`worker.py`): sends results, starts the routine, fetches mail replies by IMAP |
| `heim-watchdog.timer` | runs `watchdog.py` every 10 minutes: heartbeat, MCP reachability (per connector: 401 with metadata when called without a token), results that got stuck |
| `heim-alarm@` | Mail when the watchdog run itself fails (`OnFailure=` on `heim-watchdog.service`, `alarm.py`) |
| `sprachkurs-mcp` | second MCP server from the neighbouring checkout `~/sprachkurs`, see "Deploy" |

## Layout

| Path | Content |
|---|---|
| `src/heim_agent/queue.py` | the queue on the table `tasks`, the contract between phone, MCP and worker |
| `src/heim_agent/deliver.py`, `notify.py` | delivery by callback (telefon-ai, Elektra) or by mail through Resend |
| `src/heim_agent/antwort.py` | a reply to a result mail creates a follow-up task, with `vorgaenger_id` and `bisheriges_ergebnis` in the payload |
| `src/heim_agent/oidc.py` | token check for `home-mcp` in OAuth mode (signature, issuer, audience, user ID) |
| `src/heim_agent/routine.py` | calls the Claude routine through its start URL when there is work |
| `src/heim_agent/processor.py` | fallback: does a task itself with Haiku and web search |
| `src/heim_agent/ha_sensor.py` | queue length as a sensor in Home Assistant |
| `src/heim_agent/haus.py`, `haus_freigabe.toml` | house tools of `home-mcp` and their approval list |
| `db/` | `schema.sql`, `bootstrap.sql` |
| `deploy/` | systemd units, `push.sh`, `pi-env-push.sh`, `install.sh`, `pi-status/`, `net-watchdog/` (network watchdog) |
| `docs/superpowers/` | specs and plans; `docs/archiv/` holds the old list of open items from August |

Open work is in the issues on the board, not in `docs/`.

## Tests

```bash
set -a; . ./.env; set +a
uv run --extra dev python -m pytest -q
uv run ruff check . && uv run ruff format --check .
```

The tests need `TASKS_TEST_DATABASE_URL` in the `.env`. It must be a separate
test database, never the real queue. The database must already contain the
tables: the tests only empty them, they do not create them. Each test run
deletes all rows in `tasks`, `monthly_spend` and `heartbeat`.

`db/schema.sql` grants rights to the role `agent`. Create that role first.
This recipe uses a throw-away Postgres in Docker on port 55432 (not 5432).
If that port is in use, change it in both places:

```bash
docker run -d --name heim-test-db -p 55432:5432 \
  -e POSTGRES_PASSWORD=test -e POSTGRES_DB=agent_tasks postgres:16
until docker exec heim-test-db pg_isready -h 127.0.0.1 -U postgres -d agent_tasks; do sleep 1; done
docker exec heim-test-db psql -U postgres -d agent_tasks -v ON_ERROR_STOP=1 -c "CREATE ROLE agent;"
docker exec -i heim-test-db psql -U postgres -d agent_tasks -v ON_ERROR_STOP=1 < db/schema.sql
export TASKS_TEST_DATABASE_URL=postgresql://postgres:test@localhost:55432/agent_tasks
export PGTZ=UTC
```

Then run the commands above. `PGTZ=UTC` is what the CI uses, because some tests
compare due dates as UTC strings. Remove the database with
`docker rm -f heim-test-db`.

## Who receives mail

Result mails go only to the names `florian` and `karin` (addresses from
`NOTIFY_EMAIL_FLORIAN` and `NOTIFY_EMAIL_KARIN`) and to addresses from
`NOTIFY_ERLAUBTE_ADRESSEN` (comma-separated, empty means none). `add_task`
rejects every other address. If such an address is in the queue anyway, for
example because ki-telefon wrote it directly, the mail goes to `NOTIFY_EMAIL`
and says there that another recipient was requested. One place makes this
check, `notify.ziel_erlaubt`.

## Two routines, one queue

Since the sprachkurs evaluation was added, two independent triggers share the
same `tasks` table:

- **Research**: the original routine. Cowork gets tasks with
  `konsument = 'heim-agent'` and works on them through the `home-mcp`
  connector.
- **Sprachkurs evaluation**: evaluates Karin's French sessions. It runs
  through its own second MCP server (`sprachkurs-mcp`, repo `sprachkurs`) and
  gets only tasks with `konsument = 'sprachkurs'`.

Each consumer selects its own tasks **positively**. It does not exclude the
tasks of others with a blocklist. With a blocklist, every place that selects
tasks needs a change for each new consumer. Details and reasons: spec §13 in
the `sprachkurs` repo
(`docs/superpowers/specs/2026-08-14-telefon-ai-franzoesisch-design.md`).

| Place | Filter |
|---|---|
| `routine.kandidaten()` | `konsument = 'heim-agent'` |
| `queue.claim_task()` | `konsument = 'heim-agent'` |
| `queue.get_task()` / `complete_task()` / `cancel_task()` / `fail_task()` | `konsument = 'heim-agent'` (default parameter) |
| Worker | `konsument = 'heim-agent'` |
| Sprachkurs MCP (other repo) | `konsument = 'sprachkurs'` |
| `deliver.py` | **no filter**: still delivers everything |
| `antwort.py` | `pruefe_token()` finds tasks of both consumers and decides by itself; the switch to the sprachkurs follow-up task (`sprachkurs_folgeaufgabe()`, #52) checks `konsument`, not `agent_type` |

`deliver.py` stays unfiltered on purpose: delivery is shared infrastructure,
not a question of who is responsible. Formatting by `agent_type` (for example
the own mail frame for `sprachkurs_auswertung`) is a separate matter. It does
not decide who gets a delivery, only how it looks. Both routines start through
their own start URLs (`CLAUDE_ROUTINE_FIRE_URL`/`CLAUDE_ROUTINE_API_KEY` for
research, `CLAUDE_SPRACHKURS_FIRE_URL`/`CLAUDE_SPRACHKURS_API_KEY` for the
sprachkurs evaluation, see `.env.example`).

When Karin replies by mail to a sprachkurs evaluation, `antwort.py` creates a
follow-up task for the sprachkurs worker (`konsument = 'sprachkurs'`,
`source = 'mail'`, Karin's text as `karin_antwort` in the payload; issue #52).
Florian gets a notice about it. `ANTWORT_MELDUNG_SPRACHKURS=0` turns off only the
notice, and the follow-up task is created anyway. The default is `1`, so the
variable does not need to be set.

A follow-up task for a result mail has `vorgaenger_id` in its payload (the task
that got the reply) and `bisheriges_ergebnis` (the result of that task, at most
6000 characters, cut at the end of a paragraph; issues #142, #145). This tells
the worker what the reply refers to. If the original task has no result, the
payload stays empty. If the result is cut, a note at the end points to
`get_task_result` with the `vorgaenger_id`. The prompt for this is in
`docs/coworkerprompt.txt`.

Mails from a phone call (`per_mail_schicken` in ki-telefon, recognizable by
`payload_json.quelle`) are not result mails. The subject is the one the model
wrote, without `[Heim-Agent] `, and the text is only the result, without a note
about replying. The mark `[#<id>-<token>]` is at the end of the subject (the
subject with the mark is at most 200 characters long). A reply to it becomes a
follow-up task, as with result mails (issue ki-telefon#74).

## Access to the MCP servers

`home-mcp` and `sprachkurs-mcp` run only with OAuth through Zitadel. The
connector in claude.ai points to `https://<MCP_PUBLIC_HOST>/mcp` and has the
client ID and secret of the Zitadel application. `OIDC_ISSUER`, `OIDC_AUDIENCE`
(project ID), `OIDC_SUBJECTS` (allowed user IDs) and `MCP_PUBLIC_HOST` are
mandatory. If one is missing, the server does not start. Setup and
troubleshooting: `docs/zitadel.md`.

## Controlling the house

`home-mcp` has two tools for Home Assistant (#83). `haus_zustand` reads the
state of the approved devices. `haus_schalten` opens, closes or stops a blind,
or moves it to a position (`position`, 0 to 100), and it switches sockets and
lights on or off. The path goes through `home-mcp`. Home Assistant itself is not
reachable from the internet. `home-mcp` calls HA by REST in the home network,
with `HA_URL` and `HA_TOKEN`. On the Pi both come from `/etc/pi-status.env`,
which `home-mcp.service` reads in addition.

The token has full rights in HA. For this reason the code sets the limits:
`src/heim_agent/haus_freigabe.toml` lists each device with its entity ID and
the allowed actions. `haus.py` rejects everything else before HA hears of it.
There is no free service call. The code chooses the HA service from the domain
and the action (`cover`: `open_cover`, `close_cover`, `stop_cover`,
`set_cover_position`; `light` and `switch`: `turn_on`, `turn_off`). Every
switch call is in the journal of `home-mcp` with the user's short name, device,
action and result (`journalctl -u home-mcp | grep haus_schalten`).

To add a device: create an `[[entity]]` block in `haus_freigabe.toml` (entity
ID from HA, plain-text name, `aktionen`), run the tests, deploy and restart
`home-mcp`. When the file is loaded, it rejects domains other than `cover`,
`light` and `switch`. A typo stops the service from starting.

The routines do not need the house tools, and they read web pages from other
people. For this reason, the setting `disallowed_tools` in both routines blocks
`mcp__heim-agent-oauth__haus_schalten`, `mcp__heim-agent-oauth__haus_zustand`
and `mcp__heim-agent-oauth__cancel_task`. `permitted_tools` on the connector
blocks nothing (measured on 28 December 2026). If you create a routine again,
set the block again. Then do a test run and make sure that `ToolSearch` does not
find the three tools.

Manual test after the deploy: reload the connector in claude.ai, then say "Move
the left blind in the living room to 50 percent and then fully up again." Check
that the blind moves, that `haus_zustand` reports the position and that the
journal shows both calls. As a counter-test, name a device that is not on the
list (for example the front door). The answer must say `nicht freigegeben` ("not approved").

## Deploy

The services of this repo run next to `sprachkurs-mcp` from the neighbouring
checkout `~/sprachkurs` on `raspi-agent.local`. `deploy/push.sh` mirrors both
repos by rsync and restarts `home-mcp`, `heim-worker` and `sprachkurs-mcp`.
`deploy/sprachkurs-mcp.service` is the systemd unit for the second server.

Before it mirrors, `push.sh` shows which packages would change on the Pi
(`uv.lock` from the Pi against the local one, for both repos; the comparison is
in `deploy/lock_diff.py`). It stops as long as the `sprachkurs` checkout is not
exactly the state on GitHub: it must be on `main`, `HEAD` must equal
`origin/main`, and there must be no uncommitted or untracked changes. Behind,
ahead, diverged, another branch, a detached HEAD, a missing `origin/main` and a
failed git call all stop it. With `SPRACHKURS_ALT_OK=1` it mirrors anyway.

The `.env` of `sprachkurs` on the Pi needs its own values:
`SPRACHKURS_DATABASE_URL` (the learning state, its own database),
`TASKS_DATABASE_URL` (the same queue as here, but a **separate database user**
`sprachkurs` with its own password; the value is different from the one in the
`heim-agent` `.env` on purpose and must not be copied from there. If you copy it,
sprachkurs runs under the worker user and the other way round),
`SPRACHKURS_MCP_PORT` and `SPRACHKURS_MCP_PUBLIC_HOST`. It is git-ignored, like
the one of `heim-agent`.

### The `.env` on the Pis

The only source for the `.env` files is 1Password: one environment `<repo>/.env`
per repo, valid for Mac and Pi (#87). On the Mac it is mounted in the repo as
`.env`, a named pipe. It gets to the Pis with

```bash
deploy/pi-env-push.sh heim-agent   # also: sprachkurs, rundfunk, telefon-ai, kuechen-display
```

The script compares per name by checksum and shows only names, never values. If
all are equal, it writes nothing. Otherwise it asks, saves the old file as
`.env.bak`, writes with mode 600 and measures afterwards. It does **not** restart
the services. It only names them. To change a value, change it in the
1Password app, then run `pi-env-push.sh`, then do the restart it names.

Anything that must differ only on the Pi and is not a secret does not belong in
the `.env`. Put it in the systemd unit with `Environment=` (example:
`KITELEFON_PLATFORM` in telefon-ai).

The sprachkurs MCP is public through the same Tailscale funnel as `home-mcp`. It
is mounted as a path on port 443, not as its own port:

```
tailscale funnel --bg --set-path /sprachkurs http://127.0.0.1:8766
```

Pi monitoring (CPU, load, RAM, disk, service status) in Home Assistant:
`deploy/pi-status/README.md`. It runs as its own systemd timer on raspi-agent
and telefon-ki, and `push.sh` and `install.sh` do not manage it.

The connector URL for claude.ai is `https://<PUBLIC_HOST>/sprachkurs/mcp`
(Tailscale removes the path prefix, and the server does not notice it). An own
funnel port such as 8443 does **not** work: claude.ai reaches custom connectors
only through port 443, and the server then sees no requests at all from
outside. The funnel entry survives restarts, so `push.sh` does not need to set
it. If claude.ai still says "no tools available" when you create the connector,
although `curl` against the URL returns the tool list: delete the connector and
create it again. The create flow is unreliable at the moment
(anthropics/claude-ai-mcp#552).

## License

MIT, see [LICENSE](LICENSE). The project page in `docs/projekt/` loads three
fonts (Sofia Sans Condensed, Source Serif 4, Spline Sans Mono) from Google
Fonts. They are not in the repo and have the SIL Open Font License 1.1.

## Glossary

The code, the database and the prompts use German names. These terms occur in
the code.

| Term | Where | Meaning |
|---|---|---|
| `konsument` | column in `tasks` | Who works on the task: `heim-agent` (default) or `sprachkurs` |
| `vorgaenger_id` | payload key | ID of the task that received the mail reply |
| `bisheriges_ergebnis` | payload key | Result of that task, at most 6000 characters |
| `karin_antwort` | payload key | Karin's reply text in a sprachkurs follow-up task |
| `quelle` | payload key | Origin of a mail; `per_mail_schicken` marks a mail from a phone call |
| `hole_antworten` | `antwort.py` | Fetches mail replies from the mailbox by IMAP |
| `pruefe_token` | `antwort.py` | Finds the task that belongs to the token in a reply subject |
| `folgeaufgabe` | `antwort.py` | Creates a follow-up task from a reply |
| `ergebnis_kuerzen` | `antwort.py` | Cuts a result to `MAX_ERGEBNIS` (6000) characters at a paragraph end |
| `kandidaten` | `routine.py` | Tasks that are due and have no routine start underway |
| `ziel_erlaubt` | `notify.py` | Checks whether a mail may go to a target |
| `empfaenger` | `notify.py` | Turns a name or an address into a mail address |
| `haus_zustand` | `haus.py` | Tool: reads the state of the approved devices |
| `haus_schalten` | `haus.py` | Tool: switches an approved device |
| `haus_freigabe.toml` | `src/heim_agent/` | Approval list of the devices; `aktionen` lists the allowed actions of each |
| `freigabe_laden` | `haus.py` | Loads and checks the approval list |
| `pruefe_links` | `processor.py` | Replaces each URL that is not a search hit with `[Link entfernt]` |
| `Verweigert` | `processor.py` | Exception when the model refuses a task |
| `LANG_ZEICHEN` | `deliver.py` | From 600 characters a result is too long to read out; Elektra then asks whether to read it in full or short, and the full text also goes by mail |
| `_kuvert` | `deliver.py` | Delivery to Elektra: the display shows an envelope, a tap reads it out |
| `PULS_MINUTEN` | `watchdog.py` | 10 minutes without a worker heartbeat count as a failure |
| `STILLE_MINUTEN` | `watchdog.py` | At most one alarm mail per finding in 60 minutes |
