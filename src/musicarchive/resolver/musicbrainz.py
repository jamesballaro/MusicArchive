"""Everything specific to MusicBrainz: requests, retries, caching and matching.

musicbrainzngs limits itself to 1 request/s. Network and service errors propagate:
"could not ask" must never be stored (or cached) as "no match".
"""

import functools
import json
import re
import time
import unicodedata
from datetime import UTC, datetime

import musicbrainzngs as mb
from musicbrainzngs import musicbrainz as _mbz
from tqdm import tqdm

from ..models import Resolution

# Seconds to wait after each failed try: 10 tries over about 5 minutes per request.
RETRY_DELAYS = (2, 4, 8, 16, 30, 45, 60, 60, 60)
LOOKUP_DELAYS = (2, 4, 8)  # shorter: the lookup is only a fallback
PAGE_SIZE = 100
VARIOUS_ARTISTS_ID = "89ad4ac3-39f7-470e-963a-56509c546377"
DURATION_TOLERANCE_MS = 3000
MIN_SEARCH_SCORE = 90

_PUNCT = str.maketrans({"\u2018": "'", "\u2019": "'", "\u2010": "-", "\u2013": "-", "\u2014": "-"})
_REMASTER = re.compile(
    r"\s+-\s+(?:\d{4}\s+)?(?:digital(?:ly)?\s+)?remaster(?:ed)?(?:\s+(?:version|\d{4}))?\s*$"
    r"|\s*[(\[](?:\d{4}\s+)?(?:digital(?:ly)?\s+)?remaster(?:ed)?(?:\s+(?:version|\d{4}))?[)\]]",
    re.IGNORECASE,
)
_FEAT = re.compile(r"\s*[(\[](?:feat|ft)\.?\s[^)\]]*[)\]]", re.IGNORECASE)

_mbz._safe_read = functools.partial(_mbz._safe_read, max_retries=1)


ServiceError = mb.WebServiceError  # so callers need not import musicbrainzngs


def configure(contact: str) -> None:
    """Set the User-Agent MusicBrainz requires. Call once before resolving."""
    mb.set_useragent(app="musicarchive", version="0.1", contact=contact)


# ---------- Requests ----------


def clean_isrc(isrc: str) -> str:
    return re.sub(r"[^A-Z0-9]", "", (isrc or "").upper())


def _request(call, delays):
    """Run a MusicBrainz call, waiting longer after each network or service failure."""
    for attempt, delay in enumerate((*delays, None), start=1):
        try:
            return call()
        except mb.NetworkError as exc:
            if delay is None:
                raise
            tqdm.write(
                f"MusicBrainz request failed ({exc.cause}); "
                f"try {attempt} of {len(delays) + 1}, waiting {delay}s"
            )
            time.sleep(delay)


def _search(**params) -> list[dict]:
    return _request(lambda: mb.search_recordings(**params)["recording-list"], RETRY_DELAYS)


def _cached(conn, key: str) -> list[dict] | None:
    row = conn.execute("SELECT body FROM mb_cache WHERE key = ?", (key,)).fetchone()
    return json.loads(row[0]) if row else None


def _save(conn, key: str, recordings: list[dict]) -> None:
    conn.execute(
        "INSERT OR REPLACE INTO mb_cache (key, body, fetched_at) VALUES (?, ?, ?)",
        (key, json.dumps(recordings), datetime.now(UTC).isoformat(timespec="seconds")),
    )


def isrc_recordings(conn, isrcs: list[str]) -> dict[str, list[dict]]:
    """Recordings for each ISRC, asking for all the uncached ones in one query."""
    found = {isrc: _cached(conn, f"isrc:{isrc}") for isrc in set(isrcs)}
    missing = sorted(isrc for isrc, recordings in found.items() if recordings is None)
    if not missing:
        return found

    query = f"isrc:({' OR '.join(missing)})"
    results, offset = [], 0
    while True:
        page = _search(query=query, limit=PAGE_SIZE, offset=offset)
        results += page
        if len(page) < PAGE_SIZE:
            break
        offset += PAGE_SIZE

    # Without ISRC lists results can't be matched back, and caching "nothing" would be wrong.
    if any(not r.get("isrc-list") for r in results):
        raise RuntimeError("search results lack isrc-list; batched lookup cannot be used")

    with conn:
        for isrc in missing:
            found[isrc] = [r for r in results if isrc in r["isrc-list"]]
            _save(conn, f"isrc:{isrc}", found[isrc])
    return found


def lookup_recordings(conn, isrc: str) -> list[dict]:
    """Direct ISRC lookup: one per request, and releases come without their release group."""
    key = f"lookup:{isrc}"
    recordings = _cached(conn, key)
    if recordings is None:
        try:
            recordings = _request(
                lambda: mb.get_recordings_by_isrc(isrc, includes=["artists", "releases"]),
                LOOKUP_DELAYS,
            )["isrc"]["recording-list"]
        except mb.ResponseError as exc:
            if getattr(exc.cause, "code", None) != 404:  # 404: ISRC unknown to MusicBrainz
                raise
            recordings = []
        with conn:
            _save(conn, key, recordings)
    return recordings


def text_recordings(conn, title: str, artist: str) -> list[dict]:
    """Title and artist search, one query per track."""
    key = "text:" + json.dumps([title, artist])
    recordings = _cached(conn, key)
    if recordings is None:
        recordings = _search(recording=title, artist=artist, strict=True, limit=25)
        with conn:
            _save(conn, key, recordings)
    return recordings


# ---------- Matching (no network, no database) ----------


def normalise(text: str) -> str:
    """Comparison form: ignores case, accents, punctuation and curly quotes."""
    text = unicodedata.normalize("NFKD", (text or "").translate(_PUNCT)).casefold()
    text = text.replace("&", " and ")
    kept = "".join(c for c in text if c.isalnum() or c.isspace())
    # Titles that are pure punctuation ("!!!") must not all compare equal.
    return " ".join(kept.split()) or text.strip()


def clean_title(title: str) -> str:
    """Drop remaster and feat. decorations that MusicBrainz titles don't carry."""
    return _FEAT.sub("", _REMASTER.sub("", title)).strip() or title


def spotify_artists(track) -> list[str]:
    return [a["name"] for a in json.loads(track["artists_json"]) if a.get("name")]


def _credit_phrase(recording: dict) -> str:
    return recording.get("artist-credit-phrase") or "".join(
        part if isinstance(part, str) else part.get("name") or part["artist"]["name"]
        for part in recording.get("artist-credit", [])
    )


def artist_ids_json(recording: dict) -> str | None:
    """MusicBrainz artist IDs in credit order."""
    credit = recording.get("artist-credit", [])
    ids = [part["artist"]["id"] for part in credit if isinstance(part, dict)]
    return json.dumps(ids) if ids else None


def release_details(release: dict) -> dict:
    """What we keep about a release. Direct lookups lack the release group and position."""
    medium: dict = next(iter(release.get("medium-list", [])), {})
    track: dict = next(iter(medium.get("track-list", [])), {})
    return {
        "mb_release_group_id": release.get("release-group", {}).get("id"),
        "release_date": release.get("date"),
        "disc_number": int(medium["position"]) if medium.get("position") else None,
        "track_number": track.get("number"),
    }


def _artist_matches(track, recording: dict) -> bool:
    """True if any Spotify artist equals a credited name or alias."""
    names = {_credit_phrase(recording)}
    for part in recording.get("artist-credit", []):
        if isinstance(part, dict):
            artist = part.get("artist", {})
            names.update([part.get("name"), artist.get("name")])
            names.update(alias.get("alias") for alias in artist.get("alias-list", []))
    credited = {normalise(n) for n in names if n}
    return any(normalise(name) in credited for name in spotify_artists(track))


def _other_album(track, release: dict) -> bool:
    return normalise(release.get("title")) != normalise(track["album_name"])


def _release_rank(track, release: dict) -> tuple:
    """Lower is better, compared left to right."""
    group = release.get("release-group", {})
    return (
        _other_album(track, release),
        release.get("status") != "Official",
        bool(group.get("secondary-type-list")),  # compilation, live, remix...
        any(
            isinstance(p, dict) and p.get("artist", {}).get("id") == VARIOUS_ARTISTS_ID
            for p in release.get("artist-credit", [])
        ),
        group.get("primary-type") != "Album",
        release.get("date") or "9999",  # undated sorts last
        release.get("id", ""),  # stable tie-break
    )


def _evaluate(track, rec: dict, method: str) -> tuple | None:
    """(rank, result) for an acceptable recording, else None. Lower rank is better."""
    # Scores in a batched ISRC query are relative across ISRCs, so they mean nothing there.
    score = 100 if method == "isrc" else int(rec.get("ext:score", 0))
    length = int(rec["length"]) if rec.get("length") else None
    duration = track["duration_ms"]
    diff = abs(length - duration) if length and duration else None

    if diff is not None and diff > DURATION_TOLERANCE_MS:
        return None
    if method == "search" and (
        score < MIN_SEARCH_SCORE
        or diff is None
        or normalise(clean_title(rec.get("title", ""))) != normalise(clean_title(track["title"]))
    ):
        return None

    release = min(rec.get("release-list", []), key=lambda r: _release_rank(track, r), default=None)
    other_album = release is None or _other_album(track, release)
    other_artist = not _artist_matches(track, rec)
    # Names differ between services ("Kimyan" / "Kimyan Law"). With the ISRC, the length
    # and the album all agreeing, that difference alone is not a reason to reject.
    if other_artist and (method != "isrc" or diff is None or other_album):
        return None

    rank = (other_album, other_artist, diff is None, diff or 0, -score, rec["id"])
    return rank, Resolution(
        mb_recording_id=rec["id"],
        title=rec["title"],
        artist_credit=_credit_phrase(rec),
        length_ms=length,
        mb_release_id=release["id"] if release else None,
        method=method,
        confidence=score / 100,
        mb_artist_ids_json=artist_ids_json(rec),
        **release_details(release or {}),
    )


def pick_recording(track, recordings: list[dict], method: str) -> Resolution | None:
    """Return a flat result for the best acceptable recording, or None.

    method 'isrc': the ISRC is already strong evidence, so a missing length is tolerated.
    method 'search': score, title and length must all agree as well.
    """
    accepted = filter(None, (_evaluate(track, rec, method) for rec in recordings))
    best = min(accepted, key=lambda pair: pair[0], default=None)
    return best[1] if best else None


def unmatched(track) -> Resolution:
    """The result stored when MusicBrainz answered but nothing was acceptable."""
    return Resolution(
        mb_recording_id=None,
        title=track["title"],
        artist_credit=", ".join(spotify_artists(track)),
        length_ms=track["duration_ms"],
        mb_release_id=None,
        method="none",
        confidence=None,
    )
