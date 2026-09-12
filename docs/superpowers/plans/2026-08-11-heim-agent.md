# Heim-Agent Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Task-Queue auf Railway-Postgres, MCP-Server („Hände") und API-Worker auf raspi-agent — Claude (Pro-Abo) wird die zentrale Anlaufstelle, das Telefon liefert Aufgaben zu.

**Architecture:** Drei Repos berühren sich: `heim-agent` (neu — Worker + MCP-Server + Schema), `telefon-ai` (enqueue wandert nach Postgres, lokale SQLite bleibt Offline-Fallback), Railway-Projekt „Mise en Place" (zweite Database `agent_tasks` auf der bestehenden Postgres-Instanz). Spec: `docs/superpowers/specs/2026-08-10-heim-agent-design.md`.

**Tech Stack:** Python ≥ 3.11, psycopg 3 (sync), `mcp`-SDK (FastMCP, Streamable HTTP), `anthropic`-SDK, pytest. Deployment auf raspi-agent per systemd; öffentlicher Zugang per Tailscale Funnel.

## Global Constraints

- Worker-Modell: `claude-haiku-4-5` (Web-Suche: Tool-Typ `web_search_20250305` — die `_20260209`-Variante unterstützt Haiku nicht).
- Harter Kostendeckel: `WORKER_MONTHLY_BUDGET_USD=9.0` (≈ 8 €); bei Erreichen stoppt der Worker LAUT (Mail + failed-Status), niemals still.
- Kein Fehlerpfad endet mit stillem Erfolg — jedes `except` schreibt `error` in die DB und benachrichtigt.
- Sprache: Doku/Kommentare/UX-Strings Deutsch, Identifier Englisch (Konvention aus telefon-ai).
- telefon-ai: `enqueue`-Signatur bleibt EXAKT `enqueue(*, agent_type, description, deliver_via, deliver_to, payload) -> int` — `tools.py` wird nicht angefasst.
- Railway-Projekt: „Mise en Place", `projectId=2b432923-2735-4eee-8068-9a364c010ea5`, Postgres-Service heißt `Postgres`.
- Status-Werte remote: `queued | running | done | failed | cancelled` (lokale SQLite behält `pending`).
- Secrets nie ins Repo: `.env` (gitignored), `.env.example` mit leeren Werten.

---

### Task 1: Railway-Database `agent_tasks` anlegen

**Files:**
- Create: `~/Development/heim-agent/db/schema.sql`
- Create: `~/Development/heim-agent/db/bootstrap.sql`

**Interfaces:**
- Produces: Database `agent_tasks` mit Tabelle `tasks` und User `agent` auf der mise-en-place-Postgres-Instanz; Connection-URL-Muster `postgresql://agent:<pw>@<host>:<port>/agent_tasks`.

- [ ] **Step 1: Railway-Projekt verlinken**

```bash
cd ~/Development/mise-en-place
railway link --project 2b432923-2735-4eee-8068-9a364c010ea5 --environment production
railway status
```

Expected: Projekt „Mise en Place" verlinkt.

- [ ] **Step 2: bootstrap.sql schreiben** (Database + User; Passwort wird beim Ausführen eingesetzt)

```sql
-- db/bootstrap.sql — einmalig als postgres-Superuser ausführen.
-- :'agent_pw' wird via psql -v agent_pw='...' übergeben.
CREATE DATABASE agent_tasks;
CREATE USER agent WITH PASSWORD :'agent_pw';
GRANT CONNECT ON DATABASE agent_tasks TO agent;
```

- [ ] **Step 3: schema.sql schreiben** (exakt das Spec-Schema)

```sql
-- db/schema.sql — idempotent, läuft in der Database agent_tasks.
CREATE TABLE IF NOT EXISTS tasks (
  id            BIGSERIAL PRIMARY KEY,
  created_at    TIMESTAMPTZ NOT NULL DEFAULT now(),
  source        TEXT NOT NULL,
  agent_type    TEXT NOT NULL,
  description   TEXT NOT NULL,
  deliver_via   TEXT,
  deliver_to    TEXT,
  payload_json  JSONB,
  scheduled_for TIMESTAMPTZ,
  status        TEXT NOT NULL DEFAULT 'queued'
                CHECK (status IN ('queued','running','done','failed','cancelled')),
  result        TEXT,
  error         TEXT,
  started_at    TIMESTAMPTZ,
  finished_at   TIMESTAMPTZ
);
CREATE INDEX IF NOT EXISTS idx_tasks_claim
  ON tasks(status, scheduled_for) WHERE status = 'queued';

CREATE TABLE IF NOT EXISTS monthly_spend (
  month   TEXT PRIMARY KEY,          -- 'YYYY-MM'
  usd     NUMERIC(10,4) NOT NULL DEFAULT 0
);

CREATE TABLE IF NOT EXISTS heartbeat (
  name    TEXT PRIMARY KEY,          -- 'worker'
  seen_at TIMESTAMPTZ NOT NULL
);

GRANT ALL ON ALL TABLES IN SCHEMA public TO agent;
GRANT ALL ON ALL SEQUENCES IN SCHEMA public TO agent;
```

- [ ] **Step 4: Ausführen gegen Railway**

Passwort erzeugen und beides einspielen (`DATABASE_PUBLIC_URL` zeigt auf die Default-DB `railway`; für das Schema die URL auf `/agent_tasks` umbiegen):

```bash
cd ~/Development/heim-agent
AGENT_PW=$(openssl rand -base64 24 | tr -d '/+=' | head -c 24)
echo "agent_pw NOTIEREN: $AGENT_PW"
cd ~/Development/mise-en-place
railway run --service Postgres sh -c \
  'psql "$DATABASE_PUBLIC_URL" -v agent_pw='"'$AGENT_PW'"' -f ~/Development/heim-agent/db/bootstrap.sql'
railway run --service Postgres sh -c \
  'psql "${DATABASE_PUBLIC_URL%/*}/agent_tasks" -f ~/Development/heim-agent/db/schema.sql'
```

- [ ] **Step 5: Verifizieren**

```bash
cd ~/Development/mise-en-place
railway run --service Postgres sh -c \
  'psql "${DATABASE_PUBLIC_URL%/*}/agent_tasks" -c "\d tasks" -c "SELECT count(*) FROM tasks;"'
```

Expected: 14 Spalten, `count = 0`. Die fertige URL (`postgresql://agent:<pw>@<host>:<port>/agent_tasks`, Host/Port aus `DATABASE_PUBLIC_URL`) für die folgenden Tasks als `TASKS_DATABASE_URL` notieren.

- [ ] **Step 6: Commit (heim-agent)**

```bash
cd ~/Development/heim-agent && git add db/ && git commit -m "feat(db): Schema und Bootstrap für agent_tasks auf Railway"
```

---

### Task 2: heim-agent-Projektgerüst

**Files:**
- Create: `pyproject.toml`, `.gitignore`, `.env.example`, `src/heim_agent/__init__.py`, `tests/__init__.py`, `tests/conftest.py`

**Interfaces:**
- Produces: installierbares Paket `heim_agent`; pytest-Fixture `db` (Verbindung auf `TASKS_TEST_DATABASE_URL`, Tabellen geleert).

- [ ] **Step 1: Projektdateien schreiben**

`pyproject.toml`:

```toml
[project]
name = "heim-agent"
version = "0.1.0"
requires-python = ">=3.11"
dependencies = [
    "psycopg[binary]>=3.2",
    "anthropic>=0.40",
    "mcp>=1.2",
    "python-dotenv>=1.0",
]

[project.optional-dependencies]
dev = ["pytest>=7.4"]

[build-system]
requires = ["hatchling"]
build-backend = "hatchling.build"

[tool.hatch.build.targets.wheel]
packages = ["src/heim_agent"]
```

`.gitignore`:

```
.env
__pycache__/
*.egg-info/
.venv/
```

`.env.example`:

```
TASKS_DATABASE_URL=
TASKS_TEST_DATABASE_URL=
ANTHROPIC_API_KEY=
WORKER_MONTHLY_BUDGET_USD=9.0
WORKER_MODEL=claude-haiku-4-5
MCP_SECRET=
MCP_PORT=8765
SMTP_HOST=smtp.gmail.com
SMTP_PORT=587
SMTP_USER=
SMTP_PASSWORD=
NOTIFY_EMAIL=
```

`src/heim_agent/__init__.py` und `tests/__init__.py`: leer.

- [ ] **Step 2: Test-Database anlegen** (gleiche Instanz, eigener Name)

```bash
cd ~/Development/mise-en-place
railway run --service Postgres sh -c \
  'psql "$DATABASE_PUBLIC_URL" -c "CREATE DATABASE agent_tasks_test;" -c "GRANT CONNECT ON DATABASE agent_tasks_test TO agent;"'
railway run --service Postgres sh -c \
  'psql "${DATABASE_PUBLIC_URL%/*}/agent_tasks_test" -f ~/Development/heim-agent/db/schema.sql'
```

- [ ] **Step 3: conftest.py schreiben**

```python
# tests/conftest.py
import os

import psycopg
import pytest
from dotenv import load_dotenv

load_dotenv()


@pytest.fixture
def db():
    url = os.environ["TASKS_TEST_DATABASE_URL"]
    with psycopg.connect(url) as conn:
        conn.execute("TRUNCATE tasks, monthly_spend, heartbeat")
        conn.commit()
        yield conn
```

- [ ] **Step 4: Installieren, .env füllen, Smoke-Test**

```bash
cd ~/Development/heim-agent
python3 -m venv .venv && .venv/bin/pip install -e ".[dev]"
cp .env.example .env   # TASKS_*-URLs aus Task 1 eintragen
.venv/bin/pytest --collect-only
```

Expected: keine Fehler (0 Tests ist ok).

- [ ] **Step 5: Commit**

```bash
git add -A && git commit -m "feat: Projektgerüst mit Test-Fixture gegen agent_tasks_test"
```

---

### Task 3: Queue-Modul (claim / complete / fail)

**Files:**
- Create: `src/heim_agent/queue.py`
- Test: `tests/test_queue.py`

**Interfaces:**
- Consumes: Schema aus Task 1, Fixture `db` aus Task 2.
- Produces:
  - `add_task(conn, *, source: str, agent_type: str, description: str, deliver_via: str | None = None, deliver_to: str | None = None, payload: dict | None = None, scheduled_for: datetime | None = None) -> int`
  - `claim_task(conn) -> dict | None` — holt EINE fällige Aufgabe (`FOR UPDATE SKIP LOCKED`), setzt `running` + `started_at`.
  - `complete_task(conn, task_id: int, result: str) -> None` — `done` + `finished_at`.
  - `fail_task(conn, task_id: int, error: str) -> None` — `failed` + `error` + `finished_at`.
  - `list_tasks(conn, status: str | None = None, limit: int = 20) -> list[dict]`
  - `get_task(conn, task_id: int) -> dict | None`
  - `cancel_task(conn, task_id: int) -> bool` — nur wenn noch `queued`.

- [ ] **Step 1: Fehlschlagende Tests schreiben**

```python
# tests/test_queue.py
from datetime import datetime, timedelta, timezone

from heim_agent import queue


def _add(db, **kw):
    defaults = dict(source="test", agent_type="research", description="Fahrzeit?")
    defaults.update(kw)
    return queue.add_task(db, **defaults)


def test_add_and_claim(db):
    task_id = _add(db)
    task = queue.claim_task(db)
    assert task["id"] == task_id
    assert task["status"] == "running"
    assert queue.claim_task(db) is None  # nichts mehr fällig


def test_scheduled_for_future_is_not_claimed(db):
    _add(db, scheduled_for=datetime.now(timezone.utc) + timedelta(hours=1))
    assert queue.claim_task(db) is None


def test_complete_and_fail(db):
    t1, t2 = _add(db), _add(db)
    queue.claim_task(db), queue.claim_task(db)
    queue.complete_task(db, t1, "300 km")
    queue.fail_task(db, t2, "API kaputt")
    assert queue.get_task(db, t1)["status"] == "done"
    failed = queue.get_task(db, t2)
    assert failed["status"] == "failed" and failed["error"] == "API kaputt"


def test_cancel_only_queued(db):
    t = _add(db)
    assert queue.cancel_task(db, t) is True
    assert queue.cancel_task(db, t) is False  # schon cancelled


def test_list_filters_by_status(db):
    _add(db)
    done = _add(db)
    queue.claim_task(db)
    # zweite claimen und abschließen
    queue.claim_task(db)
    queue.complete_task(db, done, "ok")
    assert len(queue.list_tasks(db, status="done")) == 1
```

- [ ] **Step 2: Laufen lassen — muss fehlschlagen**

Run: `.venv/bin/pytest tests/test_queue.py -v` — Expected: FAIL (`No module named 'heim_agent.queue'`).

- [ ] **Step 3: queue.py implementieren**

```python
# src/heim_agent/queue.py
"""Task-Queue auf agent_tasks — der Vertrag zwischen Telefon, MCP und Worker."""

import json
from datetime import datetime
from typing import Any

import psycopg
from psycopg.rows import dict_row


def add_task(
    conn: psycopg.Connection,
    *,
    source: str,
    agent_type: str,
    description: str,
    deliver_via: str | None = None,
    deliver_to: str | None = None,
    payload: dict[str, Any] | None = None,
    scheduled_for: datetime | None = None,
) -> int:
    row = conn.execute(
        """
        INSERT INTO tasks (source, agent_type, description, deliver_via,
                           deliver_to, payload_json, scheduled_for)
        VALUES (%s, %s, %s, %s, %s, %s, %s) RETURNING id
        """,
        (
            source,
            agent_type,
            description,
            deliver_via,
            deliver_to,
            json.dumps(payload) if payload is not None else None,
            scheduled_for,
        ),
    ).fetchone()
    conn.commit()
    return row[0]


def claim_task(conn: psycopg.Connection) -> dict[str, Any] | None:
    with conn.cursor(row_factory=dict_row) as cur:
        row = cur.execute(
            """
            UPDATE tasks SET status = 'running', started_at = now()
            WHERE id = (
                SELECT id FROM tasks
                WHERE status = 'queued'
                  AND (scheduled_for IS NULL OR scheduled_for <= now())
                ORDER BY id
                FOR UPDATE SKIP LOCKED
                LIMIT 1
            )
            RETURNING *
            """
        ).fetchone()
    conn.commit()
    return row


def complete_task(conn: psycopg.Connection, task_id: int, result: str) -> None:
    conn.execute(
        "UPDATE tasks SET status='done', result=%s, finished_at=now() WHERE id=%s",
        (result, task_id),
    )
    conn.commit()


def fail_task(conn: psycopg.Connection, task_id: int, error: str) -> None:
    conn.execute(
        "UPDATE tasks SET status='failed', error=%s, finished_at=now() WHERE id=%s",
        (error, task_id),
    )
    conn.commit()


def list_tasks(
    conn: psycopg.Connection, status: str | None = None, limit: int = 20
) -> list[dict[str, Any]]:
    with conn.cursor(row_factory=dict_row) as cur:
        if status:
            rows = cur.execute(
                "SELECT * FROM tasks WHERE status=%s ORDER BY id DESC LIMIT %s",
                (status, limit),
            ).fetchall()
        else:
            rows = cur.execute("SELECT * FROM tasks ORDER BY id DESC LIMIT %s", (limit,)).fetchall()
    return rows


def get_task(conn: psycopg.Connection, task_id: int) -> dict[str, Any] | None:
    with conn.cursor(row_factory=dict_row) as cur:
        return cur.execute("SELECT * FROM tasks WHERE id=%s", (task_id,)).fetchone()


def cancel_task(conn: psycopg.Connection, task_id: int) -> bool:
    cur = conn.execute(
        "UPDATE tasks SET status='cancelled', finished_at=now() WHERE id=%s AND status='queued'",
        (task_id,),
    )
    conn.commit()
    return cur.rowcount == 1
```

- [ ] **Step 4: Tests laufen lassen**

Run: `.venv/bin/pytest tests/test_queue.py -v` — Expected: 5 passed.

- [ ] **Step 5: Commit**

```bash
git add src/heim_agent/queue.py tests/test_queue.py
git commit -m "feat(queue): claim/complete/fail mit SKIP LOCKED"
```

---

### Task 4: telefon-ai — RemoteTaskQueue mit Offline-Fallback

**Files (Repo `~/Development/telefon-ai`):**
- Modify: `src/kitelefon/tasks.py` (Klasse hinzufügen, Bestand unangetastet)
- Modify: `src/kitelefon/config.py:12` (ein Feld dazu)
- Modify: `src/kitelefon/__main__.py:117`
- Test: `tests/test_remote_queue.py`

**Interfaces:**
- Consumes: Remote-Schema aus Task 1 (Spalten inkl. `source`), lokale `TaskQueue` (bestehend).
- Produces: `RemoteTaskQueue(database_url: str, fallback: TaskQueue)` mit EXAKT derselben `enqueue`-Signatur wie `TaskQueue` — `tools.py:249` funktioniert unverändert. `psycopg>=3.2` kommt zu den telefon-ai-Dependencies.

- [ ] **Step 1: Fehlschlagende Tests schreiben** (nutzen `KITELEFON_TASKS_TEST_DATABASE_URL` aus telefon-ai `.env`; zeigt auf `agent_tasks_test`)

```python
# tests/test_remote_queue.py
import os

import psycopg
import pytest

from kitelefon.tasks import RemoteTaskQueue, TaskQueue

TEST_URL = os.environ.get("KITELEFON_TASKS_TEST_DATABASE_URL")
pytestmark = pytest.mark.skipif(not TEST_URL, reason="keine Test-DB konfiguriert")


@pytest.fixture
def remote(tmp_path):
    with psycopg.connect(TEST_URL) as conn:
        conn.execute("TRUNCATE tasks")
        conn.commit()
    fallback = TaskQueue(tmp_path / "fallback.db")
    return RemoteTaskQueue(TEST_URL, fallback=fallback)


def _enqueue(q):
    return q.enqueue(
        agent_type="research",
        description="Fahrzeit Stuttgart-Sindelfingen",
        deliver_via="email",
        deliver_to="x@example.com",
        payload={"a": 1},
    )


def test_enqueue_schreibt_remote(remote):
    task_id = _enqueue(remote)
    with psycopg.connect(TEST_URL) as conn:
        row = conn.execute(
            "SELECT source, status, description FROM tasks WHERE id=%s", (task_id,)
        ).fetchone()
    assert row == ("telefon-ki", "queued", "Fahrzeit Stuttgart-Sindelfingen")


def test_fallback_bei_db_ausfall(tmp_path):
    fallback = TaskQueue(tmp_path / "fb.db")
    q = RemoteTaskQueue("postgresql://agent:falsch@127.0.0.1:1/nix", fallback=fallback)
    task_id = _enqueue(q)
    assert task_id > 0
    assert len(fallback.list_pending()) == 1  # lokal gepuffert, nichts verloren


def test_flush_schiebt_lokale_aufgaben_nach(remote, tmp_path):
    # Aufgabe liegt im lokalen Puffer, Verbindung ist wieder da
    remote._fallback.enqueue(
        agent_type="reminder",
        description="Brot!",
        deliver_via="email",
        deliver_to=None,
        payload={},
    )
    _enqueue(remote)  # erfolgreicher enqueue stößt flush an
    with psycopg.connect(TEST_URL) as conn:
        n = conn.execute("SELECT count(*) FROM tasks").fetchone()[0]
    assert n == 2
    assert remote._fallback.list_pending() == []
```

- [ ] **Step 2: Laufen lassen — muss fehlschlagen**

Run: `cd ~/Development/telefon-ai && .venv/bin/pytest tests/test_remote_queue.py -v`
Expected: FAIL (`cannot import name 'RemoteTaskQueue'`).

- [ ] **Step 3: RemoteTaskQueue in tasks.py ergänzen** (unter der bestehenden Klasse; Import `import psycopg` oben ergänzen)

```python
class RemoteTaskQueue:
    """Schreibt in die Railway-Queue; bei Netzausfall in die lokale SQLite.

    Der Realtime-Handler ist synchron und läuft mitten im Gespräch —
    deshalb connect_timeout=2 und sofortiger Fallback statt Retry.
    """

    SOURCE = "telefon-ki"

    def __init__(self, database_url: str, fallback: TaskQueue):
        self._url = database_url
        self._fallback = fallback

    def enqueue(
        self,
        *,
        agent_type: str,
        description: str,
        deliver_via: str,
        deliver_to: str | None,
        payload: dict[str, Any],
    ) -> int:
        if agent_type not in VALID_AGENT_TYPES:
            raise ValueError(f"invalid agent_type: {agent_type!r}")
        if deliver_via not in VALID_DELIVER_VIA:
            raise ValueError(f"invalid deliver_via: {deliver_via!r}")
        try:
            task_id = self._insert(agent_type, description, deliver_via, deliver_to, payload)
            self._flush_fallback()
            return task_id
        except psycopg.Error:
            return self._fallback.enqueue(
                agent_type=agent_type,
                description=description,
                deliver_via=deliver_via,
                deliver_to=deliver_to,
                payload=payload,
            )

    def _insert(self, agent_type, description, deliver_via, deliver_to, payload) -> int:
        with psycopg.connect(self._url, connect_timeout=2) as conn:
            row = conn.execute(
                """
                INSERT INTO tasks (source, agent_type, description,
                                   deliver_via, deliver_to, payload_json)
                VALUES (%s, %s, %s, %s, %s, %s) RETURNING id
                """,
                (
                    self.SOURCE,
                    agent_type,
                    description,
                    deliver_via,
                    deliver_to,
                    json.dumps(payload),
                ),
            ).fetchone()
            conn.commit()
            return row[0]

    def _flush_fallback(self) -> None:
        """Lokal gepufferte Aufgaben nachschieben; Fehler hier sind nicht fatal."""
        for task in self._fallback.list_pending():
            try:
                self._insert(
                    task["agent_type"],
                    task["description"],
                    task["deliver_via"],
                    task["deliver_to"],
                    json.loads(task["payload_json"]) if task["payload_json"] else {},
                )
            except psycopg.Error:
                return  # Verbindung wieder weg — Rest bleibt im Puffer
            with self._fallback._connect() as conn:
                conn.execute("UPDATE tasks SET status='synced' WHERE id=?", (task["id"],))
```

- [ ] **Step 4: config.py und __main__.py verdrahten**

`config.py` (in `Settings`, nach `db_path`):

```python
    tasks_database_url: str | None = None  # KITELEFON_TASKS_DATABASE_URL
```

`__main__.py:117` — aus

```python
    queue = TaskQueue(settings.db_path)
```

wird

```python
    local_queue = TaskQueue(settings.db_path)
    if settings.tasks_database_url:
        queue = RemoteTaskQueue(settings.tasks_database_url, fallback=local_queue)
    else:
        queue = local_queue
```

(Import oben ergänzen: `from kitelefon.tasks import RemoteTaskQueue, TaskQueue`.)

`pyproject.toml`: `"psycopg[binary]>=3.2",` zu `dependencies` hinzufügen; `.venv/bin/pip install -e .` ausführen. In `.env`: `KITELEFON_TASKS_DATABASE_URL=` und `KITELEFON_TASKS_TEST_DATABASE_URL=` ergänzen (Werte aus Task 1/2).

- [ ] **Step 5: Tests laufen lassen**

Run: `.venv/bin/pytest tests/test_remote_queue.py tests/test_tasks.py tests/test_tools.py -v`
Expected: alle grün (Bestandstests beweisen, dass nichts kaputtging).

- [ ] **Step 6: Commit (telefon-ai)**

```bash
git add -A && git commit -m "feat(tasks): Delegationen wandern nach Railway, lokale SQLite als Offline-Puffer"
```

- [ ] **Step 7: Auf telefon-ki ausrollen + Altbestand migrieren**

> ⚠️ **telefon-ki nutzt uv, nicht pip** — und `uv sync` OHNE `--extra pi`
> deinstalliert `gpiozero`/`lgpio`. Das Telefon startet dann nicht mehr
> (`ModuleNotFoundError: No module named 'gpiozero'`, Restart-Schleife, kein
> Klingeln). Immer `uv sync --extra pi`. Passiert am 2026-08-12 genau so.

```bash
ssh telefon-ki "cd ~/telefon-ai && git pull && ~/.local/bin/uv sync --extra pi"
# KITELEFON_TASKS_DATABASE_URL in die .env auf telefon-ki eintragen, Dienst neu starten.
# Migration der offenen Aufgaben (einmalig, vom Mac):
scp telefon-ki:~/telefon-ai/tasks.db /tmp/telefon-tasks.db
cd ~/Development/heim-agent && .venv/bin/python - <<'EOF'
import json, os, sqlite3
import psycopg
from dotenv import load_dotenv
load_dotenv()
src = sqlite3.connect("/tmp/telefon-tasks.db"); src.row_factory = sqlite3.Row
rows = src.execute("SELECT * FROM tasks WHERE status='pending'").fetchall()
with psycopg.connect(os.environ["TASKS_DATABASE_URL"]) as conn:
    for r in rows:
        conn.execute(
            "INSERT INTO tasks (source, agent_type, description, deliver_via, deliver_to, payload_json) "
            "VALUES ('telefon-ki', %s, %s, %s, %s, %s)",
            (r["agent_type"], r["description"], r["deliver_via"], r["deliver_to"], r["payload_json"]))
    conn.commit()
print(f"{len(rows)} Aufgaben migriert")
EOF
```

Expected: „4 Aufgaben migriert" (Stand 2026-08-09; ggf. mehr).

---

### Task 5: home-mcp — MCP-Server mit Task-Werkzeugen

**Files:**
- Create: `src/heim_agent/mcp_server.py`
- Test: `tests/test_mcp_server.py`

**Interfaces:**
- Consumes: `queue.add_task / list_tasks / get_task / cancel_task` (Task 3).
- Produces: FastMCP-App `mcp` mit Tools `add_task`, `list_tasks`, `get_task_result`, `cancel_task`; Streamable-HTTP unter Pfad `/{MCP_SECRET}/mcp` auf Port `MCP_PORT`.

- [ ] **Step 1: Fehlschlagende Tests schreiben** (Werkzeug-Logik direkt, ohne HTTP)

```python
# tests/test_mcp_server.py
import heim_agent.mcp_server as srv
from heim_agent import queue


def test_add_und_list(db, monkeypatch):
    monkeypatch.setattr(srv, "_connect", lambda: db)
    out = srv.add_task.fn(description="Wetter morgen?", agent_type="research")
    assert "angelegt" in out and "#1" in out
    listing = srv.list_tasks.fn()
    assert "Wetter morgen?" in listing


def test_result_und_cancel(db, monkeypatch):
    monkeypatch.setattr(srv, "_connect", lambda: db)
    tid = queue.add_task(db, source="claude", agent_type="research", description="x")
    queue.claim_task(db)
    queue.complete_task(db, tid, "42")
    assert "42" in srv.get_task_result.fn(task_id=tid)
    tid2 = queue.add_task(db, source="claude", agent_type="research", description="y")
    assert "abgebrochen" in srv.cancel_task.fn(task_id=tid2)
```

- [ ] **Step 2: Laufen lassen — muss fehlschlagen**

Run: `.venv/bin/pytest tests/test_mcp_server.py -v` — Expected: FAIL (Modul fehlt).

- [ ] **Step 3: mcp_server.py implementieren**

```python
# src/heim_agent/mcp_server.py
"""home-mcp — die Hände für claude.ai. Nur Queue-Werkzeuge, kein Shell, kein FS."""

import json
import logging
import os

import psycopg
from dotenv import load_dotenv
from mcp.server.fastmcp import FastMCP

load_dotenv()
logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
log = logging.getLogger("home-mcp")

mcp = FastMCP("heim-agent")


def _connect() -> psycopg.Connection:
    return psycopg.connect(os.environ["TASKS_DATABASE_URL"], connect_timeout=5)


@mcp.tool()
def add_task(description: str, agent_type: str = "research") -> str:
    """Neue Aufgabe in die Heim-Queue legen. agent_type: research|reminder|booking|other."""
    from heim_agent import queue

    log.info("add_task: %s", description[:80])
    conn = _connect()
    try:
        task_id = queue.add_task(
            conn, source="claude", agent_type=agent_type, description=description
        )
    finally:
        conn.close()
    return f"Aufgabe #{task_id} angelegt."


@mcp.tool()
def list_tasks(status: str = "") -> str:
    """Aufgaben auflisten. status leer = alle; sonst queued|running|done|failed|cancelled."""
    from heim_agent import queue

    conn = _connect()
    try:
        rows = queue.list_tasks(conn, status=status or None)
    finally:
        conn.close()
    if not rows:
        return "Keine Aufgaben gefunden."
    return "\n".join(
        f"#{r['id']} [{r['status']}] ({r['source']}) {r['description'][:100]}" for r in rows
    )


@mcp.tool()
def get_task_result(task_id: int) -> str:
    """Ergebnis und Status einer Aufgabe abrufen."""
    from heim_agent import queue

    conn = _connect()
    try:
        t = queue.get_task(conn, task_id)
    finally:
        conn.close()
    if t is None:
        return f"Aufgabe #{task_id} gibt es nicht."
    return json.dumps(
        {
            "id": t["id"],
            "status": t["status"],
            "description": t["description"],
            "result": t["result"],
            "error": t["error"],
        },
        ensure_ascii=False,
        default=str,
    )


@mcp.tool()
def cancel_task(task_id: int) -> str:
    """Noch nicht gestartete Aufgabe abbrechen."""
    from heim_agent import queue

    conn = _connect()
    try:
        ok = queue.cancel_task(conn, task_id)
    finally:
        conn.close()
    return (
        f"Aufgabe #{task_id} abgebrochen."
        if ok
        else f"Aufgabe #{task_id} läuft schon oder ist fertig — nicht abgebrochen."
    )


def main() -> None:
    secret = os.environ["MCP_SECRET"]
    port = int(os.environ.get("MCP_PORT", "8765"))
    mcp.settings.host = "127.0.0.1"
    mcp.settings.port = port
    # Geheimer Pfad ist die Zugangskontrolle: ohne ihn 404.
    mcp.settings.streamable_http_path = f"/{secret}/mcp"
    log.info("home-mcp lauscht auf 127.0.0.1:%s/%s/mcp", port, secret[:4] + "…")
    mcp.run(transport="streamable-http")


if __name__ == "__main__":
    main()
```

- [ ] **Step 4: Tests laufen lassen**

Run: `.venv/bin/pytest tests/test_mcp_server.py -v` — Expected: 2 passed.

Hinweis für den Implementierer: Falls `mcp.settings.streamable_http_path` in der installierten SDK-Version anders heißt, `python -c "from mcp.server.fastmcp import FastMCP; help(FastMCP)"` konsultieren — Ziel ist: Streamable-HTTP-Endpunkt unter geheimem Pfadpräfix, Host 127.0.0.1.

- [ ] **Step 5: Commit**

```bash
git add src/heim_agent/mcp_server.py tests/test_mcp_server.py
git commit -m "feat(mcp): home-mcp mit add/list/result/cancel"
```

---

### Task 6: home-mcp auf raspi-agent ausrollen + Connector anbinden

**Files:**
- Create: `deploy/home-mcp.service`
- Create: `deploy/install.sh`

**Interfaces:**
- Consumes: `mcp_server.main()` (Task 5).
- Produces: laufender Dienst auf raspi-agent, öffentlich über Tailscale Funnel `https://raspi-agent.tailc3487d.ts.net/{MCP_SECRET}/mcp`.

- [ ] **Step 1: systemd-Unit schreiben**

```ini
# deploy/home-mcp.service
[Unit]
Description=home-mcp (Heim-Agent MCP-Server)
After=network-online.target
Wants=network-online.target

[Service]
User=florian
WorkingDirectory=/home/florian/heim-agent
EnvironmentFile=/home/florian/heim-agent/.env
ExecStart=/home/florian/heim-agent/.venv/bin/python -m heim_agent.mcp_server
Restart=always
RestartSec=5

[Install]
WantedBy=multi-user.target
```

- [ ] **Step 2: install.sh schreiben**

```bash
#!/bin/bash
# deploy/install.sh — auf raspi-agent ausführen.
set -euo pipefail
cd /home/florian/heim-agent
python3 -m venv .venv
.venv/bin/pip install -e .
sudo cp deploy/home-mcp.service /etc/systemd/system/
sudo systemctl daemon-reload
sudo systemctl enable --now home-mcp
systemctl status home-mcp --no-pager | head -5
```

- [ ] **Step 3: Ausrollen**

```bash
cd ~/Development/heim-agent
MCP_SECRET=$(openssl rand -hex 24)
echo "MCP_SECRET NOTIEREN: $MCP_SECRET"
rsync -a --exclude .venv --exclude .git ~/Development/heim-agent/ raspi-agent.local:~/heim-agent/
ssh raspi-agent.local "cd ~/heim-agent && cp .env.example .env"
# .env auf dem Pi füllen: TASKS_DATABASE_URL, MCP_SECRET (obiger Wert)
ssh raspi-agent.local "cd ~/heim-agent && bash deploy/install.sh"
ssh raspi-agent.local "curl -s -o /dev/null -w '%{http_code}\n' http://127.0.0.1:8765/$MCP_SECRET/mcp"
```

Expected: HTTP-Code ≠ 404 unter dem geheimen Pfad (405/406 ist ok — Streamable HTTP erwartet POST/SSE); `404` unter `/falsch/mcp`.

- [ ] **Step 4: Tailscale Funnel aktivieren** — MANUELL (Florian):
  1. Tailscale-Admin-Console → DNS/Access Controls: Funnel für den Tailnet erlauben (`"funnel"`-Attribut in der Policy, falls noch nicht gesetzt).
  2. Auf dem Pi: `sudo tailscale funnel --bg 8765`
  3. Prüfen: `tailscale funnel status` → `https://raspi-agent.tailc3487d.ts.net/` aktiv.
  4. Von extern (Mobilnetz!): `curl -s -o /dev/null -w '%{http_code}' https://raspi-agent.tailc3487d.ts.net/<MCP_SECRET>/mcp` → nicht 404; mit falschem Pfad → 404.

- [ ] **Step 5: Custom Connector in claude.ai anlegen** — MANUELL (Florian):
  Settings → Connectors → „Add custom connector" → URL `https://raspi-agent.tailc3487d.ts.net/<MCP_SECRET>/mcp`. Danach in einem claude.ai-Chat testen: „Liste meine Heim-Aufgaben" → `list_tasks` wird aufgerufen, die migrierten Aufgaben erscheinen.

- [ ] **Step 6: Commit**

```bash
git add deploy/ && git commit -m "feat(deploy): systemd-Unit und Install-Script für home-mcp"
```

---

### Task 7: Worker — Aufgaben abarbeiten mit Haiku + Web-Suche

**Files:**
- Create: `src/heim_agent/processor.py`
- Test: `tests/test_processor.py`

**Interfaces:**
- Consumes: nichts aus anderen Tasks (reine Anthropic-Logik, Task-dict rein).
- Produces: `process_task(client: anthropic.Anthropic, task: dict, model: str) -> ProcessResult` mit `ProcessResult(result: str, cost_usd: float, next_run: datetime | None)`.

- [ ] **Step 1: Fehlschlagende Tests schreiben** (Anthropic-Client gemockt)

```python
# tests/test_processor.py
import json
from datetime import datetime
from unittest.mock import MagicMock

from heim_agent.processor import HAIKU_IN_USD, HAIKU_OUT_USD, process_task


def _mock_client(text: str, input_tokens=1000, output_tokens=200, searches=0):
    client = MagicMock()
    resp = MagicMock()
    block = MagicMock()
    block.type = "text"
    block.text = text
    resp.content = [block]
    resp.usage.input_tokens = input_tokens
    resp.usage.output_tokens = output_tokens
    resp.usage.server_tool_use = MagicMock(web_search_requests=searches)
    client.messages.create.return_value = resp
    return client


def test_einfache_aufgabe():
    payload = json.dumps(
        {"answer": "Etwa 25 Minuten über die A81.", "recurring": False, "next_run": None}
    )
    client = _mock_client(payload)
    out = process_task(
        client,
        {"id": 1, "description": "Fahrzeit?", "agent_type": "research"},
        model="claude-haiku-4-5",
    )
    assert out.result == "Etwa 25 Minuten über die A81."
    assert out.next_run is None
    expected = 1000 / 1e6 * HAIKU_IN_USD + 200 / 1e6 * HAIKU_OUT_USD
    assert abs(out.cost_usd - expected) < 1e-9


def test_wiederkehrende_aufgabe_liefert_next_run():
    payload = json.dumps(
        {"answer": "Nachrichten: ...", "recurring": True, "next_run": "2026-08-12T06:00:00+00:00"}
    )
    client = _mock_client(payload, searches=2)
    out = process_task(
        client,
        {"id": 2, "description": "jeden Tag News", "agent_type": "research"},
        model="claude-haiku-4-5",
    )
    assert out.next_run == datetime.fromisoformat("2026-08-12T06:00:00+00:00")
    assert out.cost_usd > 2 * 0.01  # Web-Suchen eingepreist


def test_kaputtes_json_faellt_auf_rohtext_zurueck():
    client = _mock_client("kein json")
    out = process_task(
        client, {"id": 3, "description": "x", "agent_type": "other"}, model="claude-haiku-4-5"
    )
    assert out.result == "kein json"
    assert out.next_run is None
```

- [ ] **Step 2: Laufen lassen — muss fehlschlagen**

Run: `.venv/bin/pytest tests/test_processor.py -v` — Expected: FAIL (Modul fehlt).

- [ ] **Step 3: processor.py implementieren**

```python
# src/heim_agent/processor.py
"""Eine Aufgabe mit Haiku + Web-Suche erledigen. Reine Logik, kein DB-Zugriff."""

import json
from dataclasses import dataclass
from datetime import datetime
from typing import Any

import anthropic

HAIKU_IN_USD = 1.00  # $/Mio. Input-Token  (claude-haiku-4-5)
HAIKU_OUT_USD = 5.00  # $/Mio. Output-Token
SEARCH_USD = 0.01  # $ pro Web-Suche ($10/1000)

SYSTEM = """Du bist der Heim-Agent von Florian und arbeitest Aufgaben ab, die er
per Telefon oder Chat delegiert hat. Recherchiere mit der Web-Suche, wo nötig.
Antworte AUSSCHLIESSLICH mit einem JSON-Objekt:
{"answer": "<Ergebnis auf Deutsch, knapp und konkret>",
 "recurring": <true wenn die Aufgabe erkennbar wiederkehrend ist ("jeden Tag", "wöchentlich")>,
 "next_run": "<ISO-Zeitpunkt der nächsten Ausführung oder null>"}"""


@dataclass
class ProcessResult:
    result: str
    cost_usd: float
    next_run: datetime | None


def process_task(client: anthropic.Anthropic, task: dict[str, Any], model: str) -> ProcessResult:
    resp = client.messages.create(
        model=model,
        max_tokens=2048,
        system=SYSTEM,
        tools=[{"type": "web_search_20250305", "name": "web_search", "max_uses": 5}],
        messages=[
            {"role": "user", "content": f"Aufgabe ({task['agent_type']}): {task['description']}"}
        ],
    )
    text = next((b.text for b in resp.content if b.type == "text"), "")

    searches = 0
    stu = getattr(resp.usage, "server_tool_use", None)
    if stu is not None:
        searches = getattr(stu, "web_search_requests", 0) or 0
    cost = (
        resp.usage.input_tokens / 1e6 * HAIKU_IN_USD
        + resp.usage.output_tokens / 1e6 * HAIKU_OUT_USD
        + searches * SEARCH_USD
    )

    answer, next_run = text, None
    try:
        data = json.loads(text)
        answer = data["answer"]
        if data.get("recurring") and data.get("next_run"):
            next_run = datetime.fromisoformat(data["next_run"])
    except (json.JSONDecodeError, KeyError, TypeError, ValueError):
        pass  # Rohtext als Ergebnis ist besser als gar keins

    return ProcessResult(result=answer, cost_usd=cost, next_run=next_run)
```

- [ ] **Step 4: Tests laufen lassen**

Run: `.venv/bin/pytest tests/test_processor.py -v` — Expected: 3 passed.

- [ ] **Step 5: Commit**

```bash
git add src/heim_agent/processor.py tests/test_processor.py
git commit -m "feat(processor): Haiku mit Web-Suche, Kostenrechnung, Wiederkehr-Erkennung"
```

---

### Task 8: Worker — Schleife, Budget, laute Fehler

**Files:**
- Create: `src/heim_agent/notify.py`
- Create: `src/heim_agent/worker.py`
- Test: `tests/test_worker.py`

**Interfaces:**
- Consumes: `queue.*` (Task 3), `process_task` (Task 7).
- Produces: `run_once(conn, client, *, model: str, budget_usd: float, notify) -> bool` (True = Aufgabe verarbeitet); `main()` als Endlosschleife mit Heartbeat; `notify.send(subject: str, body: str) -> None`.

- [ ] **Step 1: Fehlschlagende Tests schreiben**

```python
# tests/test_worker.py
from unittest.mock import MagicMock, patch

from heim_agent import queue
from heim_agent.processor import ProcessResult
from heim_agent.worker import run_once


def _task(db, desc="Fahrzeit?"):
    return queue.add_task(db, source="test", agent_type="research", description=desc)


def test_erfolg_setzt_done_und_bucht_kosten(db):
    tid = _task(db)
    notify = MagicMock()
    with patch(
        "heim_agent.worker.process_task", return_value=ProcessResult("25 Minuten", 0.002, None)
    ):
        assert run_once(db, MagicMock(), model="m", budget_usd=9.0, notify=notify) is True
    t = queue.get_task(db, tid)
    assert t["status"] == "done" and t["result"] == "25 Minuten"
    spend = db.execute("SELECT usd FROM monthly_spend").fetchone()
    assert float(spend[0]) > 0
    notify.assert_called_once()  # Ergebnis-Benachrichtigung


def test_fehler_setzt_failed_und_benachrichtigt(db):
    tid = _task(db)
    notify = MagicMock()
    with patch("heim_agent.worker.process_task", side_effect=RuntimeError("API kaputt")):
        run_once(db, MagicMock(), model="m", budget_usd=9.0, notify=notify)
    t = queue.get_task(db, tid)
    assert t["status"] == "failed" and "API kaputt" in t["error"]
    assert "fehlgeschlagen" in notify.call_args[0][0]


def test_budget_erreicht_stoppt_laut(db):
    db.execute("INSERT INTO monthly_spend (month, usd) VALUES (to_char(now(),'YYYY-MM'), 9.5)")
    db.commit()
    _task(db)
    notify = MagicMock()
    processed = run_once(db, MagicMock(), model="m", budget_usd=9.0, notify=notify)
    assert processed is False
    assert "Budget" in notify.call_args[0][0]
    # Aufgabe bleibt queued — wird nach Budget-Erhöhung abgearbeitet
    assert queue.list_tasks(db, status="queued")


def test_wiederkehr_legt_folgeaufgabe_an(db):
    _task(db, desc="jeden Tag News")
    from datetime import datetime, timezone

    nxt = datetime(2026, 8, 12, 6, 0, tzinfo=timezone.utc)
    with patch(
        "heim_agent.worker.process_task", return_value=ProcessResult("News: ...", 0.01, nxt)
    ):
        run_once(db, MagicMock(), model="m", budget_usd=9.0, notify=MagicMock())
    queued = queue.list_tasks(db, status="queued")
    assert len(queued) == 1 and queued[0]["scheduled_for"] is not None
```

- [ ] **Step 2: Laufen lassen — muss fehlschlagen**

Run: `.venv/bin/pytest tests/test_worker.py -v` — Expected: FAIL.

- [ ] **Step 3: notify.py implementieren**

```python
# src/heim_agent/notify.py
"""Benachrichtigungen. Bis Home Assistant steht: E-Mail via SMTP."""

import logging
import os
import smtplib
from email.message import EmailMessage

log = logging.getLogger("notify")


def send(subject: str, body: str) -> None:
    host = os.environ.get("SMTP_HOST")
    if not host:
        log.warning("SMTP nicht konfiguriert — Benachrichtigung nur im Log: %s", subject)
        return
    msg = EmailMessage()
    msg["Subject"] = f"[Heim-Agent] {subject}"
    msg["From"] = os.environ["SMTP_USER"]
    msg["To"] = os.environ["NOTIFY_EMAIL"]
    msg.set_content(body)
    with smtplib.SMTP(host, int(os.environ.get("SMTP_PORT", "587"))) as s:
        s.starttls()
        s.login(os.environ["SMTP_USER"], os.environ["SMTP_PASSWORD"])
        s.send_message(msg)
```

- [ ] **Step 4: worker.py implementieren**

```python
# src/heim_agent/worker.py
"""Der einzige API-Kostenpunkt: pollt die Queue, arbeitet mit Haiku ab.

Konstruktionsprinzip: Kein Fehlerpfad endet still. Jeder Fehlschlag steht in
der DB UND wird benachrichtigt. Das Budget ist ein harter Deckel.
"""

import logging
import os
import time

import anthropic
import psycopg
from dotenv import load_dotenv

from heim_agent import notify, queue
from heim_agent.processor import process_task

log = logging.getLogger("worker")
POLL_SECONDS = 60


def _month_spend(conn) -> float:
    row = conn.execute(
        "SELECT usd FROM monthly_spend WHERE month = to_char(now(), 'YYYY-MM')"
    ).fetchone()
    return float(row[0]) if row else 0.0


def _add_spend(conn, usd: float) -> None:
    conn.execute(
        """
        INSERT INTO monthly_spend (month, usd)
        VALUES (to_char(now(), 'YYYY-MM'), %s)
        ON CONFLICT (month) DO UPDATE SET usd = monthly_spend.usd + EXCLUDED.usd
        """,
        (usd,),
    )
    conn.commit()


def _heartbeat(conn) -> None:
    conn.execute(
        "INSERT INTO heartbeat (name, seen_at) VALUES ('worker', now()) "
        "ON CONFLICT (name) DO UPDATE SET seen_at = now()"
    )
    conn.commit()


def run_once(conn, client, *, model: str, budget_usd: float, notify) -> bool:
    """Eine fällige Aufgabe verarbeiten. False = nichts getan (leer oder Budget)."""
    if _month_spend(conn) >= budget_usd:
        if queue.list_tasks(conn, status="queued"):
            notify(
                "Budget erreicht — Worker pausiert",
                f"Monatsbudget von {budget_usd:.2f} $ ist aufgebraucht. "
                "Aufgaben bleiben liegen, bis WORKER_MONTHLY_BUDGET_USD erhöht wird.",
            )
        return False

    task = queue.claim_task(conn)
    if task is None:
        return False

    log.info("Aufgabe #%s: %s", task["id"], task["description"][:80])
    try:
        out = process_task(client, task, model=model)
    except Exception as e:  # noqa: BLE001 — jeder Fehler wird laut
        queue.fail_task(conn, task["id"], f"{type(e).__name__}: {e}")
        notify(
            f"Aufgabe #{task['id']} fehlgeschlagen",
            f"{task['description']}\n\nFehler: {e}",
        )
        return True

    queue.complete_task(conn, task["id"], out.result)
    _add_spend(conn, out.cost_usd)
    if out.next_run is not None:
        queue.add_task(
            conn,
            source="worker",
            agent_type=task["agent_type"],
            description=task["description"],
            deliver_via=task.get("deliver_via"),
            deliver_to=task.get("deliver_to"),
            scheduled_for=out.next_run,
        )
    notify(
        f"Aufgabe #{task['id']} erledigt",
        f"{task['description']}\n\nErgebnis:\n{out.result}",
    )
    return True


def main() -> None:
    load_dotenv()
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    model = os.environ.get("WORKER_MODEL", "claude-haiku-4-5")
    budget = float(os.environ.get("WORKER_MONTHLY_BUDGET_USD", "9.0"))
    client = anthropic.Anthropic()
    url = os.environ["TASKS_DATABASE_URL"]
    log.info("Worker startet: model=%s budget=%.2f$", model, budget)
    while True:
        try:
            with psycopg.connect(url, connect_timeout=10) as conn:
                _heartbeat(conn)
                while run_once(conn, client, model=model, budget_usd=budget, notify=notify.send):
                    _heartbeat(conn)
        except psycopg.Error as e:
            log.error("DB nicht erreichbar: %s", e)  # nächster Poll versucht es neu
        time.sleep(POLL_SECONDS)


if __name__ == "__main__":
    main()
```

- [ ] **Step 5: Tests laufen lassen**

Run: `.venv/bin/pytest tests/test_worker.py -v` — Expected: 4 passed. Danach Gesamtsuite: `.venv/bin/pytest -v` — alle grün.

- [ ] **Step 6: Commit**

```bash
git add src/heim_agent/notify.py src/heim_agent/worker.py tests/test_worker.py
git commit -m "feat(worker): Queue-Schleife mit hartem Budget und lauten Fehlern"
```

---

### Task 9: Worker + Watchdog ausrollen, Ende-zu-Ende-Test

**Files:**
- Create: `deploy/heim-worker.service`
- Create: `deploy/watchdog.sh`, `deploy/heim-watchdog.service`, `deploy/heim-watchdog.timer`

**Interfaces:**
- Consumes: `worker.main()` (Task 8), Heartbeat-Tabelle (Task 1).
- Produces: laufender Worker-Dienst; Watchdog-Timer, der bei > 10 min Heartbeat-Stille eine Mail schickt.

- [ ] **Step 1: Worker-Unit schreiben**

```ini
# deploy/heim-worker.service
[Unit]
Description=Heim-Agent Worker (Queue-Abarbeitung)
After=network-online.target
Wants=network-online.target

[Service]
User=florian
WorkingDirectory=/home/florian/heim-agent
EnvironmentFile=/home/florian/heim-agent/.env
ExecStart=/home/florian/heim-agent/.venv/bin/python -m heim_agent.worker
Restart=always
RestartSec=30

[Install]
WantedBy=multi-user.target
```

- [ ] **Step 2: Watchdog schreiben** (prüft den Heartbeat in der DB — meldet auch, wenn der ganze Pi-Dienst tot ist, solange irgendwer den Timer ausführt; deshalb läuft er zusätzlich zur Not per Cron auf dem Mac denkbar — Stufe 1: auf dem Pi)

```bash
#!/bin/bash
# deploy/watchdog.sh — meldet, wenn der Worker >10 min keinen Heartbeat schrieb.
set -euo pipefail
cd /home/florian/heim-agent
set -a; source .env; set +a
STALE=$(.venv/bin/python - <<'EOF'
import os, psycopg
with psycopg.connect(os.environ["TASKS_DATABASE_URL"], connect_timeout=10) as conn:
    row = conn.execute(
        "SELECT extract(epoch FROM now() - seen_at) FROM heartbeat WHERE name='worker'"
    ).fetchone()
print(int(row[0]) if row else 999999)
EOF
)
if [ "$STALE" -gt 600 ]; then
    .venv/bin/python - <<EOF
from heim_agent import notify
notify.send("Worker-Heartbeat fehlt", "Letztes Lebenszeichen vor ${STALE}s. systemctl status heim-worker prüfen.")
EOF
fi
```

```ini
# deploy/heim-watchdog.service
[Unit]
Description=Heim-Agent Watchdog (einmaliger Check)

[Service]
Type=oneshot
User=florian
ExecStart=/bin/bash /home/florian/heim-agent/deploy/watchdog.sh
```

```ini
# deploy/heim-watchdog.timer
[Unit]
Description=Heim-Agent Watchdog alle 10 Minuten

[Timer]
OnBootSec=10min
OnUnitActiveSec=10min

[Install]
WantedBy=timers.target
```

- [ ] **Step 3: Ausrollen** (`.env` auf dem Pi vorher um `ANTHROPIC_API_KEY`, `SMTP_*`, `NOTIFY_EMAIL` ergänzen — Gmail-App-Passwort verwenden)

```bash
rsync -a --exclude .venv --exclude .git --exclude .env ~/Development/heim-agent/ raspi-agent.local:~/heim-agent/
ssh raspi-agent.local 'cd ~/heim-agent && .venv/bin/pip install -e . && \
  sudo cp deploy/heim-worker.service deploy/heim-watchdog.service deploy/heim-watchdog.timer /etc/systemd/system/ && \
  sudo systemctl daemon-reload && \
  sudo systemctl enable --now heim-worker heim-watchdog.timer && \
  sleep 5 && systemctl status heim-worker --no-pager | head -5'
```

Expected: `active (running)`.

- [ ] **Step 4: Ende-zu-Ende-Test von Hand**
  1. Am Telefon eine Aufgabe einsprechen („Erinnere mich…" / „Finde heraus…").
  2. In claude.ai: „Liste meine Heim-Aufgaben" → Aufgabe erscheint als `queued` mit `source=telefon-ki`.
  3. ≤ 2 Minuten warten → E-Mail „Aufgabe #N erledigt" kommt an.
  4. In claude.ai: „Was kam bei Aufgabe N raus?" → `get_task_result` liefert das Ergebnis.
  5. Kostenkontrolle: `SELECT * FROM monthly_spend;` → Betrag im Cent-Bereich.

- [ ] **Step 5: Commit**

```bash
git add deploy/ && git commit -m "feat(deploy): Worker-Dienst und Heartbeat-Watchdog"
```

---

### Task 10: Rückbau raspi-agent

**Files:** keine (reine Systemarbeit auf dem Pi).

- [ ] **Step 1: Hermes stilllegen**

```bash
ssh raspi-agent.local 'cd ~/projects && docker compose down && \
  docker rm -f hermes caddy 2>/dev/null; \
  docker rmi nousresearch/hermes-agent:latest && docker system prune -f'
```

Expected: ~3,8 GB frei. Hinweis: Caddy fällt mit weg — home-mcp braucht es nicht (Funnel terminiert TLS selbst). Die Zertifikate in `~/projects/certs` damit obsolet; `~/projects` als Archiv liegen lassen oder löschen (Florian fragen).

- [ ] **Step 2: Systemupdates einspielen**

```bash
ssh raspi-agent.local 'sudo apt-get update && sudo DEBIAN_FRONTEND=noninteractive apt-get upgrade -y && \
  [ -f /var/run/reboot-required ] && echo "REBOOT NÖTIG" || echo "kein Reboot nötig"'
# Falls Reboot nötig: sudo reboot, danach prüfen:
ssh raspi-agent.local 'systemctl is-active home-mcp heim-worker tailscaled docker'
```

Expected: nach etwaigem Reboot alle vier `active`.

- [ ] **Step 3: Unnötige Dienste abschalten**

```bash
ssh raspi-agent.local 'sudo systemctl disable --now rpcbind cups lightdm wayvnc-control 2>&1 | grep -v "not loaded"; \
  ss -tlnH | grep ":111" || echo "rpcbind zu — gut"'
```

Expected: „rpcbind zu — gut"; Port 111 lauscht nicht mehr.

- [ ] **Step 4: Abschluss-Verifikation**

```bash
ssh raspi-agent.local 'free -h | head -2 && df -h / | tail -1 && \
  systemctl is-active home-mcp heim-worker heim-watchdog.timer'
```

Expected: alle Dienste aktiv, spürbar mehr freier Speicher/Platz.

---

## Self-Review (erledigt)

- **Spec-Abdeckung:** Queue (T1/T3), Vertragsänderung telefon-ai + Fallback + Migration (T4), home-mcp + Funnel + Connector (T5/T6), Worker + Budget + Wiederkehr + laute Fehler + Watchdog (T7–T9), Rückbau (T10). E-Mail als Interims-Benachrichtigung (Spec „bis HA steht: E-Mail") in T8.
- **Offen/bewusst draußen:** HA-Installation (Folge-Vorhaben), Telefon-Rückkanal per Anruf, HA-Push (ersetzt E-Mail später in `notify.py` — einzige Austauschstelle).
- **Typkonsistenz:** `enqueue`-Signatur identisch zu Bestand; `ProcessResult`-Felder in T7 definiert und in T8 exakt so konsumiert; Status-Werte überall `queued|running|done|failed|cancelled`.
