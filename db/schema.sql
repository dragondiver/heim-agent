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

-- Zustellung (ab 2026-08-12): der Worker verschickt Ergebnisse, statt sie
-- selbst zu erarbeiten. delivered_at haelt fest, was raus ist; ohne das
-- kaeme dieselbe Antwort bei jedem Durchlauf erneut an.
ALTER TABLE tasks ADD COLUMN IF NOT EXISTS delivered_at TIMESTAMPTZ;
ALTER TABLE tasks ADD COLUMN IF NOT EXISTS delivery_attempts INT NOT NULL DEFAULT 0;
CREATE INDEX IF NOT EXISTS idx_tasks_deliver ON tasks(id)
  WHERE status = 'done' AND deliver_via IS NOT NULL AND delivered_at IS NULL;

-- Rueckrufe bekommen mehr Geduld als Mails: 'besetzt' heisst, dass gerade
-- telefoniert wird. last_attempt_at haelt fest, wann zuletzt versucht wurde,
-- damit die Abstaende wachsen koennen statt im Minutentakt zu haemmern.
ALTER TABLE tasks ADD COLUMN IF NOT EXISTS last_attempt_at TIMESTAMPTZ;

-- Wer das Ergebnis am Telefon vorliest. Cowork waehlt beim Abschliessen die
-- Figur, die zum Inhalt passt — die Gaertnerin fuer Lavendel, der
-- Java-Entwickler fuer Technik. Leer heisst: die neutrale KI-Stimme.
ALTER TABLE tasks ADD COLUMN IF NOT EXISTS role_name TEXT;

-- Ausloesen der Cowork-Routine (ab 2026-08-14): der Worker feuert die
-- Routine, wenn Arbeit da ist, statt dass Cowork alle fuenf Minuten
-- nachschaut. Die Sperre haengt an der Aufgabe, nicht am Worker — neue
-- Arbeit soll sofort laufen, nur dieselbe Aufgabe darf nicht im Minutentakt
-- Sitzungen erzeugen. routine_fires begrenzt Aufgaben, die Cowork
-- verlaesslich liegen laesst: nach drei Anlaeufen uebernimmt der Notnagel.
ALTER TABLE tasks ADD COLUMN IF NOT EXISTS routine_fired_at TIMESTAMPTZ;
ALTER TABLE tasks ADD COLUMN IF NOT EXISTS routine_fires INT NOT NULL DEFAULT 0;

-- Antwort per Mail (ab 2026-08-14): auf eine Ergebnis-Mail antworten und
-- damit eine Folgeaufgabe zur selben Sache anlegen. Der Token im Betreff ist
-- die einzige Tuer — wir nehmen nur an, was auf eine Mail antwortet, die wir
-- selbst verschickt haben. Einmal gueltig, vierzehn Tage.
ALTER TABLE tasks ADD COLUMN IF NOT EXISTS reply_token TEXT;
ALTER TABLE tasks ADD COLUMN IF NOT EXISTS reply_token_used_at TIMESTAMPTZ;
ALTER TABLE tasks ADD COLUMN IF NOT EXISTS parent_task_id INT;
-- Kein Eindeutigkeitsindex auf reply_token: die Rolle 'agent' darf im Schema
-- public keine Indizes anlegen, und gebraucht wird er nicht — nachgeschlagen
-- wird ueber Aufgabennummer UND Token, eine Kollision ueber Aufgaben hinweg
-- waere also folgenlos.

-- Zwei Konsumenten, eine Tabelle (ab 2026-08-17): der Sprachkurs holt und
-- beendet seine Auswertungen selbst (sprachkurs-MCP), der heim-agent alles
-- andere. Jeder selektiert POSITIV auf seinen Wert — eine Blockliste
-- muesste an jeder Selektionsstelle gepflegt werden, und die vergessene
-- Stelle waere genau die, an der der falsche Agent zugreift.
-- deliver.py filtert bewusst NICHT: Zustellung ist gemeinsame
-- Infrastruktur.
ALTER TABLE tasks ADD COLUMN IF NOT EXISTS konsument TEXT NOT NULL DEFAULT 'heim-agent';

-- Versuchszaehler fuer liegengebliebene Aufgaben (ab 2026-10-09, #66): jede
-- Rueckholung nach STALE_RUNNING_MINUTES zaehlt; nach MAX_CLAIM_ATTEMPTS wird
-- die Aufgabe failed statt erneut vergeben. Ohne das kreist eine Aufgabe, die
-- ihren Bearbeiter jedes Mal abstuerzen laesst, endlos durch die Queue.
ALTER TABLE tasks ADD COLUMN IF NOT EXISTS claim_attempts INT NOT NULL DEFAULT 0;
