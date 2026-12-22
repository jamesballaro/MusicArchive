import json
import sqlite3
from datetime import UTC, datetime
from pathlib import Path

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
INSERT INTO recording (mb_recording_id, title, artist_credit, length_ms, created_at)
VALUES (:mb_recording_id, :title, :artist_credit, :length_ms, :created_at)
ON CONFLICT(mb_recording_id) DO UPDATE SET
  length_ms = COALESCE(recording.length_ms, excluded.length_ms)
RETURNING id
"""

UPSERT_RESOLUTION = """
INSERT INTO spotify_resolution
  (spotify_id, recording_id, mb_release_id, method, confidence, resolved_at)
VALUES
  (:spotify_id, :recording_id, :mb_release_id, :method, :confidence, :resolved_at)
ON CONFLICT(spotify_id) DO UPDATE SET
  recording_id  = excluded.recording_id,
  mb_release_id = excluded.mb_release_id,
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


def utcnow() -> str:
    return datetime.now(UTC).isoformat(timespec="seconds")


def connect(path: str) -> sqlite3.Connection:
    conn = sqlite3.connect(path)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    conn.execute("PRAGMA journal_mode = WAL")
    conn.executescript(Path(__file__).with_name("schema.sql").read_text())
    return conn


def cache_get(conn: sqlite3.Connection, key: str) -> list[dict] | None:
    row = conn.execute("SELECT body FROM mb_cache WHERE key = ?", (key,)).fetchone()
    return json.loads(row[0]) if row else None


def cache_put(conn: sqlite3.Connection, key: str, recordings: list[dict]) -> None:
    """Does not commit; wrap in `with conn:`."""
    conn.execute(
        "INSERT OR REPLACE INTO mb_cache (key, body, fetched_at) VALUES (?, ?, ?)",
        (key, json.dumps(recordings), utcnow()),
    )


def save_resolution(conn: sqlite3.Connection, track, match: dict, tolerance_ms: int) -> None:
    """Write recording, resolution and job for one track in a single transaction."""
    now = utcnow()
    with conn:
        existing = None
        if match["mb_recording_id"] is None and track["isrc"]:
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
            existing = conn.execute(UPSERT_RECORDING, {**match, "created_at": now}).fetchall()[0]
        recording_id = existing[0]

        conn.execute(
            UPSERT_RESOLUTION,
            {
                **match,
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
