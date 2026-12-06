import json
import sqlite3
import time
from datetime import UTC, datetime

from tqdm import tqdm

from src.musicarchive.resolver.musicbrainz import (
    create_resolution_upsert,
    resolve_track,
    unidentified_recording,
)
from src.musicarchive.spotify.ingest import iter_saved_tracks, retrieve_sp_client
from src.musicarchive.sql.db import (
    UPSERT_LIKE,
    UPSERT_RECORDING,
    UPSERT_RESOLUTION,
    UPSERT_TRACK,
    connect,
)


def utcnow() -> str:
    return datetime.now(UTC).isoformat(timespec="seconds")


def _track_row(t: dict, now: str) -> dict:
    album = t.get("album") or {}
    images = album.get("images") or []
    return {
        "spotify_id": t["id"],
        "title": t["name"],
        "artists_json": json.dumps(
            [{"id": a.get("id"), "name": a.get("name")} for a in t.get("artists", [])]
        ),
        "album_id": album.get("id"),
        "album_name": album.get("name"),
        "album_artists_json": json.dumps(
            [{"id": a.get("id"), "name": a.get("name")} for a in album.get("artists", [])]
        ),
        "album_release_date": album.get("release_date"),
        "disc_number": t.get("disc_number"),
        "track_number": t.get("track_number"),
        "duration_ms": t.get("duration_ms"),
        "isrc": (t.get("external_ids") or {}).get("isrc"),
        "explicit": int(bool(t.get("explicit"))),
        "image_url": images[0]["url"] if images else None,
        "raw_json": json.dumps(t),
        "now": now,
    }


def sync_liked(conn: sqlite3.Connection, sp, full: bool = False, on_page=None) -> dict:
    """Ingest liked songs. Returns a small stats dict.

    Incremental mode (default once a complete snapshot exists): walk newest
    first and stop after the first page made up entirely of already-known
    tracks. Only allowed when a previous snapshot finished (ok=1); otherwise
    a crashed backfill would be mistaken for "up to date". Pass full=True to
    force a complete walk.
    """
    has_complete = (
        conn.execute(
            "SELECT 1 FROM spotify_snapshot WHERE kind='liked' AND ok=1 LIMIT 1"
        ).fetchone()
        is not None
    )
    incremental = has_complete and not full

    # Committed immediately: the snapshot exists (ok=0) even if we crash.
    with conn:
        snap_id = conn.execute(
            "INSERT INTO spotify_snapshot (taken_at, kind, ok) VALUES (?, 'liked', 0)",
            (utcnow(),),
        ).lastrowid

    stats = {
        "snapshot_id": snap_id,
        "incremental": incremental,
        "pages": 0,
        "seen": 0,
        "new": 0,
        "skipped_local": 0,
        "api_total": None,
    }

    for page in iter_saved_tracks(sp):
        stats["api_total"] = page.get("total")
        now = utcnow()
        known_in_page = 0

        with conn:  # one transaction per page: commits on success, rolls back on error
            for item in page["items"]:
                t = item.get("track")
                if not t or not t.get("id"):  # local files have no Spotify ID
                    stats["skipped_local"] += 1
                    known_in_page += 1  # don't let these block the early stop
                    continue

                already = (
                    conn.execute(
                        "SELECT 1 FROM spotify_like WHERE spotify_id = ?", (t["id"],)
                    ).fetchone()
                    is not None
                )
                known_in_page += already
                stats["new"] += not already
                stats["seen"] += 1

                conn.execute(UPSERT_TRACK, _track_row(t, now))
                conn.execute(UPSERT_LIKE, (t["id"], item["added_at"], snap_id, snap_id))

        stats["pages"] += 1
        if on_page:
            on_page(stats, len(page["items"]))
        if incremental and known_in_page == len(page["items"]):
            break

    with conn:
        conn.execute(
            "UPDATE spotify_snapshot SET ok = 1, item_count = ? WHERE id = ?",
            (stats["seen"], snap_id),
        )
    return stats


def sync(db):
    sp = retrieve_sp_client()

    with tqdm(unit="track", desc="Liked songs") as bar:

        def progress(stats, n_items):
            if bar.total is None and stats["api_total"]:
                bar.total = stats["api_total"]
            bar.set_postfix(new=stats["new"])
            bar.update(n_items)

        result = sync_liked(db, sp, on_page=progress)

    print(result)


def resolve(conn):
    """ "
    Resolve:
    - We need to record the information of the matched track from musicbrainz acoustid
    - Record the resolution with spotify -> MB id and any other identifiers
    """
    conn.row_factory = sqlite3.Row
    cursor = conn.cursor()

    QUERY = "SELECT t.spotify_id, t.title, t.artists_json, t.album_name, t.isrc , t.duration_ms FROM spotify_track t LEFT JOIN spotify_resolution r ON t.spotify_id = r.spotify_id WHERE r.resolved_at IS NULL;"

    tracks = cursor.execute(QUERY)
    for track in tracks:
        mb_rec = resolve_track(track)

        rec = mb_rec if mb_rec is not None else unidentified_recording(track)

        res_params = create_resolution_upsert(track, rec)

        cursor.execute(UPSERT_RECORDING, rec)
        cursor.execute(UPSERT_RESOLUTION, res_params)

        time.sleep(1)


if __name__ == "__main__":
    db = connect("archive.db")
    # sync(db)
    # resolve(db)
    track = {
        "title": "Thinking Woman's Lament",
        "artist": "Hysterical Love project",
        "album": "February's Album",
        "isrc": "USYBL2601718",
    }
    resolve_track(track)
