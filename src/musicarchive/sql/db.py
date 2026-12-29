import json
import sqlite3
from dataclasses import asdict
from datetime import UTC, datetime, timedelta
from pathlib import Path

from ..models import Resolution, Scored

UPSERT_TRACK = """
INSERT INTO spotify_track (
  spotify_id, title, artists_json, album_id, album_name, album_artists_json,
  album_release_date, disc_number, track_number, duration_ms, isrc, explicit,
  image_url, raw_json, first_seen_at, last_seen_at)
VALUES (
  :spotify_id, :title, :artists_json, :album_id, :album_name, :album_artists_json,
  :album_release_date, :disc_number, :track_number, :duration_ms, :isrc, :explicit,
  :image_url, :raw_json, :now, :now)
ON CONFLICT(spotify_id) DO UPDATE SET
  title = excluded.title,
  artists_json = excluded.artists_json,
  album_id = excluded.album_id,
  album_name = excluded.album_name,
  album_artists_json = excluded.album_artists_json,
  album_release_date = excluded.album_release_date,
  disc_number = excluded.disc_number,
  track_number = excluded.track_number,
  duration_ms = excluded.duration_ms,
  isrc = excluded.isrc,
  explicit = excluded.explicit,
  image_url = excluded.image_url,
  raw_json = excluded.raw_json,
  last_seen_at = excluded.last_seen_at
"""  # first_seen_at deliberately not updated

UPSERT_LIKE = """
INSERT INTO spotify_like (spotify_id, added_at, first_snapshot_id, last_snapshot_id)
VALUES (?, ?, ?, ?)
ON CONFLICT(spotify_id) DO UPDATE SET last_snapshot_id = excluded.last_snapshot_id
"""

# A second sighting of an MBID only fills gaps. RETURNING gives the id for new and existing rows.
UPSERT_RECORDING = """
INSERT INTO recording
  (mb_recording_id, title, artist_credit, length_ms, mb_artist_ids_json, created_at)
VALUES
  (:mb_recording_id, :title, :artist_credit, :length_ms, :mb_artist_ids_json, :created_at)
ON CONFLICT(mb_recording_id) DO UPDATE SET
  length_ms = COALESCE(recording.length_ms, excluded.length_ms),
  mb_artist_ids_json = COALESCE(recording.mb_artist_ids_json, excluded.mb_artist_ids_json)
RETURNING id
"""

UPSERT_RESOLUTION = """
INSERT INTO spotify_resolution
  (spotify_id, recording_id, mb_release_id, mb_release_group_id, release_date,
   disc_number, track_number, method, confidence, resolved_at)
VALUES
  (:spotify_id, :recording_id, :mb_release_id, :mb_release_group_id, :release_date,
   :disc_number, :track_number, :method, :confidence, :resolved_at)
ON CONFLICT(spotify_id) DO UPDATE SET
  recording_id  = excluded.recording_id,
  mb_release_id = excluded.mb_release_id,
  mb_release_group_id = excluded.mb_release_group_id,
  release_date  = excluded.release_date,
  disc_number   = excluded.disc_number,
  track_number  = excluded.track_number,
  method        = excluded.method,
  confidence    = excluded.confidence,
  resolved_at   = excluded.resolved_at
"""

# Unresolved tracks sharing an ISRC and duration are one recording.
FIND_UNRESOLVED_BY_ISRC = """
SELECT rec.id FROM spotify_resolution r
JOIN spotify_track t ON t.spotify_id = r.spotify_id
JOIN recording rec ON rec.id = r.recording_id
WHERE t.isrc = :isrc AND rec.mb_recording_id IS NULL
  AND ABS(rec.length_ms - :length_ms) <= :tolerance
LIMIT 1
"""

# priority is the like time (unix seconds), so the newest likes are acquired first.
UPSERT_JOB = """
INSERT INTO job (recording_id, state, priority, created_at, updated_at)
VALUES (:recording_id, 'WANTED', :priority, :now, :now)
ON CONFLICT(recording_id) DO UPDATE SET priority = MAX(job.priority, excluded.priority)
"""

UNRESOLVED_TRACKS = """
SELECT t.spotify_id, t.title, t.artists_json, t.album_name, t.isrc, t.duration_ms, l.added_at
FROM spotify_track t
JOIN spotify_like l ON l.spotify_id = t.spotify_id
LEFT JOIN spotify_resolution r ON r.spotify_id = t.spotify_id
WHERE r.spotify_id IS NULL
ORDER BY l.added_at DESC
"""

# Jobs waiting for a search, including those whose backoff has run out. Those go first.
ACQUIRE_QUEUE = """
SELECT id FROM job
WHERE state = 'WANTED' OR (state = 'NO_MATCH' AND next_attempt_at <= :now)
ORDER BY state = 'NO_MATCH' DESC, priority DESC
"""

# A recording can have several Spotify tracks; the newest like describes it.
JOB_TARGET = """
SELECT rec.id AS recording_id, rec.mb_recording_id, rec.length_ms,
  t.title, t.artists_json, t.album_name, t.isrc, t.duration_ms
FROM job j
JOIN recording rec ON rec.id = j.recording_id
JOIN spotify_resolution r ON r.recording_id = rec.id
JOIN spotify_track t ON t.spotify_id = r.spotify_id
JOIN spotify_like l ON l.spotify_id = t.spotify_id
WHERE j.id = ?
ORDER BY l.added_at DESC
LIMIT 1
"""

# The best untried candidate of the most wanted job that is ready to download.
NEXT_CANDIDATE = """
SELECT c.id, c.job_id, c.provider_ref FROM candidate c
JOIN job j ON j.id = c.job_id
WHERE j.state = 'CANDIDATES_READY' AND c.status = 'pending' AND c.provider = :provider
ORDER BY j.priority DESC, c.score DESC, c.id
LIMIT 1
"""

DOWNLOADING = """
SELECT id, job_id, provider_ref FROM candidate
WHERE status = 'downloading' AND provider = :provider
"""

INSERT_CANDIDATE = """
INSERT INTO candidate
  (job_id, provider, query, provider_ref, ext, bitrate, sample_rate, bit_depth, length_s,
   score, score_json, status, created_at)
VALUES
  (:job_id, :provider, :query, :provider_ref, :ext, :bitrate, :sample_rate, :bit_depth,
   :length_s, :score, :score_json, 'pending', :now)
"""


# Downloads whose file we have not found on disk yet.
UNLOCATED = """
SELECT id, provider_ref FROM candidate
WHERE status = 'downloaded' AND local_path IS NULL AND provider = :provider
"""

# Read by the search results page.
JOB_STATES = "SELECT state, COUNT(*) FROM job GROUP BY state"
CANDIDATE_STATUSES = "SELECT status, COUNT(*) FROM candidate GROUP BY status"
FAILURE_REASONS = """
SELECT REPLACE(reject_reason, json_extract(provider_ref, '$.username'), '<peer>') AS reason,
  COUNT(*)
FROM candidate WHERE status = 'failed' GROUP BY reason
"""

# A job with a failed download did have matches: its "no match" means they all failed.
NO_MATCH_AFTER_FAILURE = """
SELECT COUNT(*) FROM job j WHERE j.state = 'NO_MATCH'
AND EXISTS (SELECT 1 FROM candidate c WHERE c.job_id = j.id AND c.status = 'failed')
"""

# Jobs with at least one failed file, and how many of those got another file instead.
FAILED_DOWNLOAD_JOBS = """
SELECT COUNT(*), COALESCE(SUM(EXISTS(
  SELECT 1 FROM candidate d WHERE d.job_id = f.job_id AND d.status = 'downloaded')), 0)
FROM (SELECT DISTINCT job_id FROM candidate WHERE status = 'failed') f
"""

# Columns added after the first release of schema.sql, for databases that predate them.
ADDED_COLUMNS = (
    ("recording", "mb_artist_ids_json", "TEXT"),
    ("spotify_resolution", "mb_release_group_id", "TEXT"),
    ("spotify_resolution", "release_date", "TEXT"),
    ("spotify_resolution", "disc_number", "INTEGER"),
    ("spotify_resolution", "track_number", "TEXT"),
    ("candidate", "local_path", "TEXT"),
)


def utcnow() -> str:
    return datetime.now(UTC).isoformat(timespec="seconds")


def connect(path: str) -> sqlite3.Connection:
    conn = sqlite3.connect(path)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    conn.execute("PRAGMA journal_mode = WAL")
    conn.executescript(Path(__file__).with_name("schema.sql").read_text())
    add_missing_columns(conn)
    return conn


def add_missing_columns(conn: sqlite3.Connection) -> None:
    for table, column, kind in ADDED_COLUMNS:
        existing = {row["name"] for row in conn.execute(f"PRAGMA table_info({table})")}
        if column not in existing:
            conn.execute(f"ALTER TABLE {table} ADD COLUMN {column} {kind}")


def cache_get(conn: sqlite3.Connection, key: str) -> list[dict] | None:
    row = conn.execute("SELECT body FROM mb_cache WHERE key = ?", (key,)).fetchone()
    return json.loads(row[0]) if row else None


def cache_put(conn: sqlite3.Connection, key: str, recordings: list[dict]) -> None:
    """Does not commit; wrap in `with conn:`."""
    conn.execute(
        "INSERT OR REPLACE INTO mb_cache (key, body, fetched_at) VALUES (?, ?, ?)",
        (key, json.dumps(recordings), utcnow()),
    )


def save_resolution(conn: sqlite3.Connection, track, match: Resolution, tolerance_ms: int) -> None:
    """Write recording, resolution and job for one track in a single transaction."""
    now = utcnow()
    with conn:
        existing = None
        if match.mb_recording_id is None and track["isrc"]:
            existing = conn.execute(
                FIND_UNRESOLVED_BY_ISRC,
                {
                    "isrc": track["isrc"],
                    "length_ms": track["duration_ms"],
                    "tolerance": tolerance_ms,
                },
            ).fetchone()
        if existing is None:
            # fetchall() finishes the RETURNING statement before the commit.
            params = {**asdict(match), "created_at": now}
            existing = conn.execute(UPSERT_RECORDING, params).fetchall()[0]
        recording_id = existing[0]

        conn.execute(
            UPSERT_RESOLUTION,
            {
                **asdict(match),
                "spotify_id": track["spotify_id"],
                "recording_id": recording_id,
                "resolved_at": now,
            },
        )
        liked = datetime.fromisoformat(track["added_at"].replace("Z", "+00:00"))
        conn.execute(
            UPSERT_JOB,
            {"recording_id": recording_id, "priority": int(liked.timestamp()), "now": now},
        )


# ---------- Acquisition ----------


def move_job(
    conn: sqlite3.Connection, job_id: int, to_state: str, detail: dict | None = None
) -> None:
    """Change a job's state and log it. Does not commit; wrap in `with conn:`."""
    now = utcnow()
    from_state = conn.execute("SELECT state FROM job WHERE id = ?", (job_id,)).fetchone()[0]
    conn.execute("UPDATE job SET state = ?, updated_at = ? WHERE id = ?", (to_state, now, job_id))
    conn.execute(
        "INSERT INTO job_event (job_id, at, from_state, to_state, detail_json)"
        " VALUES (?, ?, ?, ?, ?)",
        (job_id, now, from_state, to_state, json.dumps(detail) if detail else None),
    )


def requeue_interrupted(conn: sqlite3.Connection, stale_after: timedelta) -> None:
    """Search again for interrupted searches and for results too old to trust."""
    cutoff = (datetime.now(UTC) - stale_after).isoformat(timespec="seconds")
    with conn:
        rows = conn.execute(
            "SELECT id FROM job WHERE state = 'SEARCHING'"
            " OR (state = 'CANDIDATES_READY' AND updated_at < ?)",
            (cutoff,),
        ).fetchall()
        for row in rows:
            move_job(conn, row["id"], "WANTED", {"reason": "requeued"})


def count_jobs(conn: sqlite3.Connection, state: str) -> int:
    return conn.execute("SELECT COUNT(*) FROM job WHERE state = ?", (state,)).fetchone()[0]


def save_candidates(
    conn: sqlite3.Connection, job_id: int, query: str, ranked: tuple[Scored, ...]
) -> None:
    """Replace a job's untried candidates and mark it ready, in one transaction."""
    now = utcnow()
    rows = [
        {
            "job_id": job_id,
            "provider": s.candidate.provider,
            "query": query,
            "provider_ref": json.dumps(
                {
                    "username": s.candidate.username,
                    "filename": s.candidate.filename,
                    "size": s.candidate.size,
                }
            ),
            "ext": s.candidate.ext,
            "bitrate": s.candidate.bitrate,
            "sample_rate": s.candidate.sample_rate,
            "bit_depth": s.candidate.bit_depth,
            "length_s": s.candidate.length_s,
            "score": s.score,
            "score_json": json.dumps(dict(s.breakdown)),
            "now": now,
        }
        for s in ranked
    ]
    with conn:
        conn.execute("DELETE FROM candidate WHERE job_id = ? AND status = 'pending'", (job_id,))
        conn.executemany(INSERT_CANDIDATE, rows)
        move_job(conn, job_id, "CANDIDATES_READY", {"query": query, "count": len(rows)})


def record_no_match(conn: sqlite3.Connection, job_id: int, backoff_days: tuple[int, ...]) -> None:
    """Back off before the next search round, or give up once the delays are used up."""
    with conn:
        attempts = conn.execute("SELECT attempts FROM job WHERE id = ?", (job_id,)).fetchone()[0]
        delay = backoff_days[attempts] if attempts < len(backoff_days) else None
        due = None
        if delay is not None:
            due = (datetime.now(UTC) + timedelta(days=delay)).isoformat(timespec="seconds")
        conn.execute(
            "UPDATE job SET attempts = attempts + 1, next_attempt_at = ? WHERE id = ?",
            (due, job_id),
        )
        move_job(conn, job_id, "NEEDS_MANUAL" if delay is None else "NO_MATCH")


def start_download(conn: sqlite3.Connection, candidate_id: int, job_id: int) -> None:
    """Record the intent before asking the provider, so a crash leaves a trace."""
    with conn:
        conn.execute("UPDATE candidate SET status = 'downloading' WHERE id = ?", (candidate_id,))
        move_job(conn, job_id, "DOWNLOADING", {"candidate_id": candidate_id})


def finish_download(conn: sqlite3.Connection, candidate_id: int, job_id: int, path: str) -> None:
    with conn:
        conn.execute(
            "UPDATE candidate SET status = 'downloaded', local_path = ? WHERE id = ?",
            (path, candidate_id),
        )
        move_job(conn, job_id, "VALIDATING", {"candidate_id": candidate_id})


def fail_download(
    conn: sqlite3.Connection,
    candidate_id: int,
    job_id: int,
    reason: str,
    backoff_days: tuple[int, ...],
) -> None:
    """Fall back to the next candidate, or back off if none is left."""
    with conn:
        conn.execute(
            "UPDATE candidate SET status = 'failed', reject_reason = ? WHERE id = ?",
            (reason, candidate_id),
        )
        conn.execute("UPDATE job SET last_error = ? WHERE id = ?", (reason, job_id))
        remaining = conn.execute(
            "SELECT 1 FROM candidate WHERE job_id = ? AND status = 'pending'", (job_id,)
        ).fetchone()
        if remaining:
            move_job(conn, job_id, "CANDIDATES_READY", {"failed": candidate_id})
    if not remaining:
        record_no_match(conn, job_id, backoff_days)


def save_local_paths(conn: sqlite3.Connection, paths: dict[int, str]) -> None:
    """Candidate id to the file's path on disk."""
    with conn:
        conn.executemany(
            "UPDATE candidate SET local_path = ? WHERE id = ?",
            [(path, candidate_id) for candidate_id, path in paths.items()],
        )
