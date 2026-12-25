-- Copied from docs/contracts.md (v1). tests/test_pipeline.py fails when the two differ.
CREATE TABLE IF NOT EXISTS meta (key TEXT PRIMARY KEY, value TEXT);
-- keys: schema_version ('1'), exported_at, child_birthday (ISO date, set later), qumagie_face_count

CREATE TABLE IF NOT EXISTS media (
  id INTEGER PRIMARY KEY,
  path TEXT NOT NULL UNIQUE,            -- relative to NAS_ROOT
  kind TEXT NOT NULL CHECK (kind IN ('photo','video','live')),  -- 'live' = still with a paired motion clip
  live_video_path TEXT,                 -- kind='live': the paired .mov, relative to NAS_ROOT
  taken_at TEXT NOT NULL,               -- ISO 8601 local time
  taken_src TEXT NOT NULL CHECK (taken_src IN ('filename','exif','qumagie','mtime')),
  width INTEGER, height INTEGER, duration_s REAL, bytes INTEGER,
  place TEXT,                           -- city or region label, may be NULL
  qumagie_id INTEGER,                   -- QuMagie row id, NULL when QuMagie never indexed the file
  dup_group INTEGER,                    -- similar/burst group id, NULL when alone
  proxy_path TEXT                       -- relative to GF_DATA, NULL until generated
);

CREATE TABLE IF NOT EXISTS face_groups (
  id INTEGER PRIMARY KEY,               -- QuMagie group id; ids >= 1000000 are local gap-fill groups
  name TEXT,                            -- name given in QuMagie, may be NULL
  face_count INTEGER NOT NULL,
  media_count INTEGER NOT NULL,
  first_taken_at TEXT, last_taken_at TEXT,
  cover_face_id INTEGER
);

CREATE TABLE IF NOT EXISTS faces (
  id INTEGER PRIMARY KEY,
  media_id INTEGER NOT NULL REFERENCES media(id),
  group_id INTEGER REFERENCES face_groups(id),   -- NULL when ungrouped
  x REAL, y REAL, w REAL, h REAL,       -- bbox, normalized 0..1 of the image; NULL when unknown
  thumb_path TEXT,                      -- relative to GF_DATA, e.g. qumagie/facedata/FaceThumb_123.jpg
  t_s REAL,                             -- video faces: time offset in seconds
  source TEXT NOT NULL CHECK (source IN ('qumagie','local'))
);

CREATE TABLE IF NOT EXISTS tags (
  media_id INTEGER NOT NULL REFERENCES media(id),
  tag TEXT NOT NULL, score REAL,
  source TEXT NOT NULL,                 -- 'qumagie' | 'local'
  PRIMARY KEY (media_id, tag, source)
);

CREATE TABLE IF NOT EXISTS scores (
  media_id INTEGER PRIMARY KEY REFERENCES media(id),
  sharpness REAL, face_quality REAL, smile REAL, child_face_area REAL, total REAL
);

CREATE TABLE IF NOT EXISTS clips (
  id INTEGER PRIMARY KEY,
  media_id INTEGER NOT NULL REFERENCES media(id),
  start_s REAL NOT NULL, end_s REAL NOT NULL,
  has_child INTEGER, audio_kind TEXT,   -- audio_kind: 'speech' | 'laugh' | 'ambient' | 'silent'
  speech_text TEXT, score REAL,
  clip_path TEXT                        -- relative to GF_DATA
);

CREATE TABLE IF NOT EXISTS candidates (
  media_id INTEGER REFERENCES media(id),
  clip_id INTEGER REFERENCES clips(id),
  age_month INTEGER NOT NULL,           -- months since child_birthday
  rank INTEGER NOT NULL,                -- 1 = best in its month
  sheet TEXT, sheet_cell TEXT           -- contact sheet file and cell label once laid out
);

-- Owner decisions. Written only by the review page.
CREATE TABLE IF NOT EXISTS group_decisions (
  group_id INTEGER PRIMARY KEY REFERENCES face_groups(id),
  role TEXT NOT NULL CHECK (role IN ('child','mom','dad','grandparent','family','other')),
  decided_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS media_decisions (
  media_id INTEGER NOT NULL REFERENCES media(id),
  decision TEXT NOT NULL CHECK (decision IN ('ban','no_ai','star','ok')),
  note TEXT, decided_at TEXT NOT NULL,
  PRIMARY KEY (media_id, decision)
);
-- ban   = never use
-- no_ai = may be used in the film, never placed on a sheet for cloud AI
-- star  = must use
-- ok    = the owner looked and it is fine; clears an automatic flag, does not force the still in
