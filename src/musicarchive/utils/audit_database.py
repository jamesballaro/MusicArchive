"""Print statistics for the main tables. Read-only.

uv run python -m src.musicarchive.utils.audit_database [--db archive.db]
"""

import argparse
import sqlite3
from pathlib import Path

BAR_WIDTH = 24

# Column name -> label, shown as "how many rows have a value".
FILLED = {
    "spotify_track": {"isrc": "ISRC"},
    "recording": {"mb_recording_id": "MusicBrainz ID", "mb_artist_ids_json": "artist IDs"},
    "spotify_resolution": {
        "mb_release_id": "release ID",
        "mb_release_group_id": "release group ID",
        "release_date": "release date",
        "track_number": "track number",
    },
    "job": {"last_error": "last error"},
    "candidate": {"local_path": "local path"},
    "audio_file": {},
}

# Table -> column whose values are counted.
GROUPED = {
    "spotify_resolution": "method",
    "job": "state",
    "candidate": "status",
    "audio_file": "quality_tier",
}


def line(label: str, count: int, total: int) -> str:
    share = count / total if total else 0
    bar = "█" * round(share * BAR_WIDTH)
    return f"  {label:<20} {count:>7,}  {share:>6.1%}  {bar}"


def section(conn: sqlite3.Connection, table: str) -> str:
    total = conn.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0]
    columns = {row[1] for row in conn.execute(f"PRAGMA table_info({table})")}
    lines = [f"\n\033[1m{table}\033[0m  {total:,} rows"]

    group = GROUPED.get(table)
    if group and total:
        sql = f"SELECT {group}, COUNT(*) FROM {table} GROUP BY 1 ORDER BY 2 DESC"
        lines += [f" by {group}", *(line(k, n, total) for k, n in conn.execute(sql))]

    filled = {c: label for c, label in FILLED[table].items() if c in columns}
    if filled and total:
        counts = ", ".join(f"COUNT({c})" for c in filled)
        values = conn.execute(f"SELECT {counts} FROM {table}").fetchone()
        lines += [" filled in", *(line(k, n, total) for k, n in zip(filled.values(), values))]

    return "\n".join(lines)


def main() -> None:
    parser = argparse.ArgumentParser(description="Report database statistics")
    parser.add_argument("--db", default="archive.db")
    path = Path(parser.parse_args().db).resolve()
    if not path.is_file():
        parser.error(f"no database at {path}")

    conn = sqlite3.connect(f"{path.as_uri()}?mode=ro", uri=True)
    print("\n".join(section(conn, table) for table in FILLED))


if __name__ == "__main__":
    main()
