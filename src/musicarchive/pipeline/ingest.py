"""Sync Spotify liked songs into the database."""

import sqlite3

from tqdm import tqdm

from ..ingesters.spotify import iter_saved_tracks, page_rows
from ..sql.db import UPSERT_LIKE, UPSERT_TRACK, utcnow


def _store_page(conn: sqlite3.Connection, items: list[dict], snap_id: int) -> tuple[int, int, int]:
    """Store one page in one transaction. Returns (new, seen, skipped_local)."""
    rows, new = page_rows(items, utcnow()), 0
    with conn:
        for row, added_at in rows:
            spotify_id = row["spotify_id"]
            known = conn.execute("SELECT 1 FROM spotify_like WHERE spotify_id = ?", (spotify_id,))
            new += known.fetchone() is None
            conn.execute(UPSERT_TRACK, row)
            conn.execute(UPSERT_LIKE, (spotify_id, added_at, snap_id, snap_id))
    return new, len(rows), len(items) - len(rows)


def sync_liked(conn: sqlite3.Connection, sp, full: bool = False) -> dict:
    """Ingest liked songs and return a small stats dict.

    Once a complete snapshot exists, stop at the first page with nothing new.
    A crashed backfill has ok=0, so it is never mistaken for "up to date".
    Pass full=True to force a complete walk.
    """
    complete = "SELECT 1 FROM spotify_snapshot WHERE kind='liked' AND ok=1 LIMIT 1"
    incremental = not full and conn.execute(complete).fetchone() is not None

    with conn:  # committed immediately, so the snapshot exists even if we crash
        snap_id = conn.execute(
            "INSERT INTO spotify_snapshot (taken_at, kind, ok) VALUES (?, 'liked', 0)",
            (utcnow(),),
        ).lastrowid

    stats = {"snapshot_id": snap_id, "incremental": incremental}
    stats.update(pages=0, seen=0, new=0, skipped_local=0, api_total=None)

    with tqdm(unit="track", desc="Liked songs") as bar:
        for page in iter_saved_tracks(sp):
            stats["api_total"] = bar.total = page.get("total")
            new, seen, skipped = _store_page(conn, page["items"], snap_id)
            stats["pages"] += 1
            stats["new"] += new
            stats["seen"] += seen
            stats["skipped_local"] += skipped
            bar.set_postfix(new=stats["new"])
            bar.update(len(page["items"]))
            if incremental and new == 0:
                break

    with conn:
        conn.execute(
            "UPDATE spotify_snapshot SET ok = 1, item_count = ? WHERE id = ?",
            (stats["seen"], snap_id),
        )
    return stats
