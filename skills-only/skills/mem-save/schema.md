# Absolute-Memory database schema

Used by the mem-save skill only when `~/.absolute-memory/memory.db` does not exist yet.
Same schema the full plugin creates, so both can share one database.

```sql
CREATE TABLE IF NOT EXISTS sessions(
  id INTEGER PRIMARY KEY, agent TEXT NOT NULL, session_id TEXT NOT NULL, project TEXT NOT NULL,
  cwd TEXT, started_at INTEGER NOT NULL, ended_at INTEGER, status TEXT DEFAULT 'active',
  prompt_count INTEGER DEFAULT 0, source TEXT DEFAULT 'live', UNIQUE(agent, session_id));
CREATE TABLE IF NOT EXISTS prompts(
  id INTEGER PRIMARY KEY, agent TEXT, session_id TEXT, project TEXT, cwd TEXT, prompt_number INTEGER,
  prompt TEXT, created_at INTEGER NOT NULL, source TEXT DEFAULT 'live', source_id TEXT, UNIQUE(source, source_id));
CREATE TABLE IF NOT EXISTS events(
  id INTEGER PRIMARY KEY, agent TEXT, session_id TEXT, project TEXT, cwd TEXT, prompt_number INTEGER,
  kind TEXT, tool TEXT, target TEXT, detail TEXT, ok INTEGER DEFAULT 1, created_at INTEGER NOT NULL);
CREATE TABLE IF NOT EXISTS observations(
  id INTEGER PRIMARY KEY, agent TEXT, session_id TEXT, project TEXT NOT NULL, cwd TEXT, prompt_number INTEGER,
  type TEXT NOT NULL, title TEXT, subtitle TEXT, facts TEXT, narrative TEXT, concepts TEXT,
  files_read TEXT, files_modified TEXT, created_at INTEGER NOT NULL, updated_at INTEGER,
  source TEXT DEFAULT 'live', source_id TEXT, UNIQUE(source, source_id));
CREATE TABLE IF NOT EXISTS summaries(
  id INTEGER PRIMARY KEY, agent TEXT, session_id TEXT, project TEXT NOT NULL, cwd TEXT, prompt_number INTEGER,
  request TEXT, investigated TEXT, learned TEXT, completed TEXT, next_steps TEXT, notes TEXT,
  files_read TEXT, files_edited TEXT, created_at INTEGER NOT NULL,
  source TEXT DEFAULT 'live', source_id TEXT, UNIQUE(source, source_id));
CREATE TABLE IF NOT EXISTS work_state(
  id INTEGER PRIMARY KEY, project TEXT NOT NULL, list_name TEXT NOT NULL, fields TEXT NOT NULL, agent TEXT,
  created_at INTEGER NOT NULL, source TEXT DEFAULT 'live', source_id TEXT, UNIQUE(source, source_id));
CREATE TABLE IF NOT EXISTS meta(key TEXT PRIMARY KEY, value TEXT);

CREATE INDEX IF NOT EXISTS ix_obs_project ON observations(project COLLATE NOCASE, created_at DESC);
CREATE INDEX IF NOT EXISTS ix_obs_session ON observations(agent, session_id);
CREATE INDEX IF NOT EXISTS ix_sum_project ON summaries(project COLLATE NOCASE, created_at DESC);
CREATE INDEX IF NOT EXISTS ix_prompts_session ON prompts(agent, session_id, prompt_number);
CREATE INDEX IF NOT EXISTS ix_events_session ON events(agent, session_id, prompt_number);
CREATE INDEX IF NOT EXISTS ix_sessions_project ON sessions(project COLLATE NOCASE);
CREATE INDEX IF NOT EXISTS ix_ws_project ON work_state(project COLLATE NOCASE, list_name, id);

CREATE VIRTUAL TABLE IF NOT EXISTS obs_fts USING fts5(title, subtitle, narrative, facts, concepts,
  content='observations', content_rowid='id');
CREATE TRIGGER IF NOT EXISTS obs_ai AFTER INSERT ON observations BEGIN
  INSERT INTO obs_fts(rowid, title, subtitle, narrative, facts, concepts)
  VALUES (new.id, new.title, new.subtitle, new.narrative, new.facts, new.concepts); END;
CREATE TRIGGER IF NOT EXISTS obs_ad AFTER DELETE ON observations BEGIN
  INSERT INTO obs_fts(obs_fts, rowid, title, subtitle, narrative, facts, concepts)
  VALUES ('delete', old.id, old.title, old.subtitle, old.narrative, old.facts, old.concepts); END;
CREATE TRIGGER IF NOT EXISTS obs_au AFTER UPDATE ON observations BEGIN
  INSERT INTO obs_fts(obs_fts, rowid, title, subtitle, narrative, facts, concepts)
  VALUES ('delete', old.id, old.title, old.subtitle, old.narrative, old.facts, old.concepts);
  INSERT INTO obs_fts(rowid, title, subtitle, narrative, facts, concepts)
  VALUES (new.id, new.title, new.subtitle, new.narrative, new.facts, new.concepts); END;

CREATE VIRTUAL TABLE IF NOT EXISTS sum_fts USING fts5(request, investigated, learned, completed, next_steps, notes,
  content='summaries', content_rowid='id');
CREATE TRIGGER IF NOT EXISTS sum_ai AFTER INSERT ON summaries BEGIN
  INSERT INTO sum_fts(rowid, request, investigated, learned, completed, next_steps, notes)
  VALUES (new.id, new.request, new.investigated, new.learned, new.completed, new.next_steps, new.notes); END;
CREATE TRIGGER IF NOT EXISTS sum_ad AFTER DELETE ON summaries BEGIN
  INSERT INTO sum_fts(sum_fts, rowid, request, investigated, learned, completed, next_steps, notes)
  VALUES ('delete', old.id, old.request, old.investigated, old.learned, old.completed, old.next_steps, old.notes); END;
CREATE TRIGGER IF NOT EXISTS sum_au AFTER UPDATE ON summaries BEGIN
  INSERT INTO sum_fts(sum_fts, rowid, request, investigated, learned, completed, next_steps, notes)
  VALUES ('delete', old.id, old.request, old.investigated, old.learned, old.completed, old.next_steps, old.notes);
  INSERT INTO sum_fts(rowid, request, investigated, learned, completed, next_steps, notes)
  VALUES (new.id, new.request, new.investigated, new.learned, new.completed, new.next_steps, new.notes); END;

CREATE VIRTUAL TABLE IF NOT EXISTS prompt_fts USING fts5(prompt, content='prompts', content_rowid='id');
CREATE TRIGGER IF NOT EXISTS prompt_ai AFTER INSERT ON prompts BEGIN
  INSERT INTO prompt_fts(rowid, prompt) VALUES (new.id, new.prompt); END;
CREATE TRIGGER IF NOT EXISTS prompt_ad AFTER DELETE ON prompts BEGIN
  INSERT INTO prompt_fts(prompt_fts, rowid, prompt) VALUES ('delete', old.id, old.prompt); END;
CREATE TRIGGER IF NOT EXISTS prompt_au AFTER UPDATE ON prompts BEGIN
  INSERT INTO prompt_fts(prompt_fts, rowid, prompt) VALUES ('delete', old.id, old.prompt);
  INSERT INTO prompt_fts(rowid, prompt) VALUES (new.id, new.prompt); END;

-- schema versions 2 and 3 (what amem.py adds on first run)
ALTER TABLE events ADD COLUMN input TEXT;
ALTER TABLE events ADD COLUMN tool_use_id TEXT;
ALTER TABLE observations ADD COLUMN title_norm TEXT;
ALTER TABLE observations ADD COLUMN occurrence_count INTEGER DEFAULT 1;
ALTER TABLE observations ADD COLUMN last_reinforced INTEGER;
CREATE INDEX IF NOT EXISTS ix_obs_title_norm ON observations(project COLLATE NOCASE, title_norm);
PRAGMA user_version=3;
```
