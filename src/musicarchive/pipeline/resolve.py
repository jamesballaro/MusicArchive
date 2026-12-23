"""Resolve unresolved tracks: batched ISRC search, direct ISRC lookup, then text search.

Safe to interrupt and re-run. A dry run writes only to mb_cache.
"""

import sqlite3
import time
from collections import Counter

from tqdm import tqdm

from ..models import Resolution
from ..resolver.musicbrainz import (
    DURATION_TOLERANCE_MS,
    ServiceError,
    clean_isrc,
    clean_title,
    isrc_recordings,
    lookup_recordings,
    pick_recording,
    spotify_artists,
    text_recordings,
    unmatched,
)
from ..sql.db import UNRESOLVED_TRACKS, save_resolution

BATCH_SIZE = 25
MAX_CONSECUTIVE_FAILURES = 5
COOLDOWN_SECONDS = 60


def back_off(failures: int, exc: Exception) -> int | None:
    """New count of failed requests in a row, after pausing. None means stop the run."""
    if not isinstance(exc, ServiceError):
        return failures
    failures += 1
    if failures >= MAX_CONSECUTIVE_FAILURES:
        tqdm.write(f"Stopping after {failures} failed requests in a row.")
        return None
    tqdm.write(f"Pausing {COOLDOWN_SECONDS}s")
    time.sleep(COOLDOWN_SECONDS)
    return failures


def search_batch(conn: sqlite3.Connection, batch: list) -> dict | None:
    """Recordings by ISRC, or None if the search failed."""
    try:
        return isrc_recordings(conn, [clean_isrc(t["isrc"]) for t in batch])
    except RuntimeError:
        raise  # batched results are unusable; every other batch would fail the same way
    except Exception as exc:
        tqdm.write(f"Batch search failed ({exc!r}); trying direct lookups")
        return None


def match_by_text(conn: sqlite3.Connection, track) -> Resolution | None:
    artists = spotify_artists(track)
    if not artists or not track["title"]:
        return None
    recordings = text_recordings(conn, clean_title(track["title"]), artists[0])
    return pick_recording(track, recordings, "search")


def isrc_pass(conn: sqlite3.Connection, tracks: list):
    """Yield ISRC results. Returns (unmatched, unchecked, failures), or None to stop the run."""
    fallback = [t for t in tracks if not clean_isrc(t["isrc"])]
    with_isrc = [t for t in tracks if clean_isrc(t["isrc"])]
    unchecked = set()  # lookup failed, so these must not be saved as "none"
    failures = 0

    for start in range(0, len(with_isrc), BATCH_SIZE):
        batch = with_isrc[start : start + BATCH_SIZE]
        found = search_batch(conn, batch)
        if found is not None:
            failures = 0
        for position, track in enumerate(batch):
            isrc = clean_isrc(track["isrc"])
            match = pick_recording(track, found[isrc], "isrc") if found is not None else None
            if match is None:
                try:
                    match = pick_recording(track, lookup_recordings(conn, isrc), "isrc")
                    failures = 0
                except Exception as exc:
                    if found is None:  # both routes failed: give up on this batch
                        yield batch[position:], exc
                        failures = back_off(failures, exc)
                        if failures is None:
                            return None
                        break
                    tqdm.write(f"Lookup failed for {track['title']!r}: {exc!r}")
                    unchecked.add(track["spotify_id"])
            if match:
                yield [track], match
            else:
                fallback.append(track)

    return fallback, unchecked, failures


def text_pass(conn: sqlite3.Connection, tracks: list, unchecked: set, failures: int):
    """Yield one title/artist search result per track."""
    tqdm.write(f"{len(tracks)} track(s) need a text search")
    for track in tracks:
        try:
            match = match_by_text(conn, track)
        except Exception as exc:
            yield [track], exc
            failures = back_off(failures, exc)
            if failures is None:
                return
            continue
        failures = 0
        if match is None and track["spotify_id"] in unchecked:
            yield [track], RuntimeError("direct lookup failed; left unresolved")
        else:
            yield [track], match or unmatched(track)


def resolutions(conn: sqlite3.Connection, tracks: list):
    """Yield (tracks, match or exception). Only the lookup cache is written here."""
    remaining = yield from isrc_pass(conn, tracks)
    if remaining is not None:
        yield from text_pass(conn, *remaining)


def record(conn: sqlite3.Connection, tracks: list, outcome, dry_run: bool) -> str:
    """Save or report one outcome and return the statistic it counts towards."""
    if not isinstance(outcome, Exception):
        track = tracks[0]  # a match always belongs to exactly one track
        try:
            if dry_run:
                release = outcome.mb_release_id
                tqdm.write(f"{track['title']}: {outcome.method} release={release}")
            else:
                save_resolution(conn, track, outcome, DURATION_TOLERANCE_MS)
            return outcome.method
        except Exception as exc:  # one bad track must not end the run
            outcome = exc
    tqdm.write(f"FAILED {len(tracks)} track(s), first {tracks[0]['title']!r}: {outcome!r}")
    return "errors"


def resolve(conn: sqlite3.Connection, limit: int | None = None, dry_run: bool = False) -> dict:
    tracks = conn.execute(UNRESOLVED_TRACKS).fetchall()[:limit]
    counts = Counter(isrc=0, search=0, none=0, errors=0)
    with tqdm(total=len(tracks), unit="track", desc="Resolving") as bar:
        for group, outcome in resolutions(conn, tracks):
            counts[record(conn, group, outcome, dry_run)] += len(group)
            bar.update(len(group))
    return dict(counts)
