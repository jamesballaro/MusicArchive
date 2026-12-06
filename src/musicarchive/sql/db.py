from __future__ import annotations

import sqlite3
from pathlib import Path

SCHEMA_PATH = Path(__file__).with_name("schema.sql")
SCHEMA = SCHEMA_PATH.read_text()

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

UPSERT_RECORDING = """
INSERT INTO recording(
 id, mb_recording_id, title, artist_credit, length_ms, created_at)
VALUES (
:mb_recording_id, :title, :artist_credit, :length_ms, :created_at)
ON CONFLICT(mb_recording_id) DO UPDATE SET
title = excluded.title,
artist_credit = excluded.artist_credit,
length_ms = excluded.length_ms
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


def connect(path: str) -> sqlite3.Connection:
    conn = sqlite3.connect(path)
    conn.execute("PRAGMA foreign_keys = ON")
    conn.execute("PRAGMA journal_mode = WAL")
    conn.executescript(SCHEMA)
    return conn
