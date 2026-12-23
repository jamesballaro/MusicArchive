CREATE TABLE IF NOT EXISTS spotify_snapshot (
  id          INTEGER PRIMARY KEY,
  taken_at    TEXT NOT NULL,
  kind        TEXT NOT NULL CHECK (kind IN ('liked','playlists','full')),
  item_count  INTEGER,
  ok          INTEGER NOT NULL DEFAULT 0
);

CREATE TABLE IF NOT EXISTS spotify_track (
  spotify_id         TEXT PRIMARY KEY,
  title              TEXT NOT NULL,
  artists_json       TEXT NOT NULL,
  album_id           TEXT,
  album_name         TEXT,
  album_artists_json TEXT,
  album_release_date TEXT,
  disc_number        INTEGER,
  track_number       INTEGER,
  duration_ms        INTEGER,
  isrc               TEXT,
  explicit           INTEGER,
  image_url          TEXT,
  raw_json           TEXT NOT NULL,
  first_seen_at      TEXT NOT NULL,
  last_seen_at       TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS ix_spotify_track_isrc ON spotify_track(isrc);

CREATE TABLE IF NOT EXISTS spotify_like (
  spotify_id        TEXT PRIMARY KEY REFERENCES spotify_track(spotify_id),
  added_at          TEXT NOT NULL,
  first_snapshot_id INTEGER NOT NULL REFERENCES spotify_snapshot(id),
  last_snapshot_id  INTEGER NOT NULL REFERENCES spotify_snapshot(id)
);

-- ---------- Identity ----------
CREATE TABLE IF NOT EXISTS recording (
  id               INTEGER PRIMARY KEY,
  mb_recording_id  TEXT UNIQUE,               -- NULL if unresolved
  title            TEXT NOT NULL,
  artist_credit    TEXT NOT NULL,
  length_ms        INTEGER,
  created_at       TEXT NOT NULL,
  mb_artist_ids_json TEXT                     -- JSON list, in credit order
);

CREATE TABLE IF NOT EXISTS spotify_resolution (
  spotify_id     TEXT PRIMARY KEY REFERENCES spotify_track(spotify_id),
  recording_id   INTEGER NOT NULL REFERENCES recording(id),
  mb_release_id  TEXT,
  method         TEXT NOT NULL CHECK (method IN ('isrc','search','manual','none')),
  confidence     REAL,
  resolved_at    TEXT NOT NULL,
  mb_release_group_id TEXT,                   -- these four describe mb_release_id
  release_date   TEXT,
  disc_number    INTEGER,
  track_number   TEXT
);
CREATE INDEX IF NOT EXISTS ix_resolution_recording ON spotify_resolution(recording_id);

-- ---------- Acquisition ----------
CREATE TABLE IF NOT EXISTS job (
  id               INTEGER PRIMARY KEY,
  recording_id     INTEGER NOT NULL UNIQUE REFERENCES recording(id),
  state            TEXT NOT NULL CHECK (state IN (
                     'WANTED','SEARCHING','CANDIDATES_READY','DOWNLOADING',
                     'VALIDATING','ARCHIVED','NO_MATCH','NEEDS_MANUAL')),
  upgrade_wanted   INTEGER NOT NULL DEFAULT 0,
  priority         INTEGER NOT NULL DEFAULT 0, -- e.g. newest likes first
  attempts         INTEGER NOT NULL DEFAULT 0,
  next_attempt_at  TEXT,                       -- backoff: 1d, 7d, 30d, 90d
  last_error       TEXT,
  created_at       TEXT NOT NULL,
  updated_at       TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS ix_job_ready ON job(state, next_attempt_at, priority);
CREATE TABLE IF NOT EXISTS job_event (
  id          INTEGER PRIMARY KEY,
  job_id      INTEGER NOT NULL REFERENCES job(id),
  at          TEXT NOT NULL,
  from_state  TEXT,
  to_state    TEXT NOT NULL,
  detail_json TEXT
);
CREATE TABLE IF NOT EXISTS candidate (
  id              INTEGER PRIMARY KEY,
  job_id          INTEGER NOT NULL REFERENCES job(id),
  provider        TEXT NOT NULL,              -- 'soulseek','manual','bandcamp',...
  query           TEXT,
  provider_ref    TEXT NOT NULL,              -- JSON: {username, filename, size} for soulseek
  ext             TEXT,
  bitrate         INTEGER,
  sample_rate     INTEGER,
  bit_depth       INTEGER,
  length_s        REAL,
  score           REAL NOT NULL,
  score_json      TEXT,
  status          TEXT NOT NULL CHECK (status IN (
                    'pending','downloading','downloaded','rejected','failed','accepted')),
  reject_reason   TEXT,
  created_at      TEXT NOT NULL,
  local_path      TEXT                        -- where the provider put the download
);
CREATE TABLE IF NOT EXISTS audio_file (
  id                 INTEGER PRIMARY KEY,
  recording_id       INTEGER NOT NULL REFERENCES recording(id),
  candidate_id       INTEGER REFERENCES candidate(id),
  path               TEXT NOT NULL UNIQUE,     -- relative to archive root
  is_current         INTEGER NOT NULL DEFAULT 1,
  codec              TEXT NOT NULL,
  container          TEXT NOT NULL,
  bitrate            INTEGER,
  sample_rate        INTEGER,
  bit_depth          INTEGER,
  channels           INTEGER,
  duration_ms        INTEGER,
  size_bytes         INTEGER NOT NULL,
  sha256             TEXT NOT NULL,
  flac_md5           TEXT,
  quality_tier       TEXT NOT NULL CHECK (quality_tier IN (
                       'LOSSLESS_VERIFIED','LOSSLESS_UNVERIFIED','LOSSY_HIGH',
                       'TRANSCODE_SUSPECT','LOSSY_LOW')),
  verified           INTEGER NOT NULL DEFAULT 0, -- AcoustID confirmed identity
  acoustid_score     REAL,
  spectral_cutoff_hz INTEGER,
  release_match      TEXT NOT NULL CHECK (release_match IN ('exact','other_release','unknown')),
  source_release     TEXT,                     -- source album/folder as found
  provider           TEXT NOT NULL,
  acquired_at        TEXT NOT NULL
);
CREATE UNIQUE INDEX IF NOT EXISTS ux_audio_current ON audio_file(recording_id) WHERE is_current = 1;
CREATE INDEX IF NOT EXISTS ix_audio_sha ON audio_file(sha256);

CREATE TABLE IF NOT EXISTS integrity_check (
  audio_file_id  INTEGER NOT NULL REFERENCES audio_file(id),
  checked_at     TEXT NOT NULL,
  ok             INTEGER NOT NULL,
  detail         TEXT,
  PRIMARY KEY (audio_file_id, checked_at)
);

-- ---------- Resolver ----------
CREATE TABLE IF NOT EXISTS mb_cache (
  key         TEXT PRIMARY KEY,   -- 'isrc:XXXX' or 'text:["title","artist"]'
  body        TEXT NOT NULL,      -- JSON list of recordings
  fetched_at  TEXT NOT NULL
);
