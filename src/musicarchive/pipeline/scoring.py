"""Build search queries, then filter and rank candidates. Pure functions only."""

import re
import unicodedata

from ..models import Candidate, RecordingTarget, Scored
from ..resolver.musicbrainz import DURATION_TOLERANCE_MS, clean_title, spotify_artists

EXTENSIONS = {"flac", "mp3", "m4a", "ogg", "opus"}
# A path containing one of these is another version, unless Spotify's title or album has it too.
VERSION_WORDS = {
    "karaoke",
    "instrumental",
    "cover",
    "8bit",
    "tribute",
    "live",
    "remix",
    "edit",
    "mix",
}
MIN_BYTES_PER_SECOND = 8000  # size check for files that report no length
MAX_POSITION = 50  # further back than this in a peer's queue isn't worth waiting for
LONG_QUEUE_PENALTY = 20

_RADIO_EDIT = re.compile(r"\s+-\s+radio edit\s*$|\s*[(\[]radio edit[)\]]", re.IGNORECASE)


def _unaccent(char: str) -> str:
    base = unicodedata.normalize("NFKD", char)[0]
    return base if base.isascii() else char  # leave non-Latin characters intact


def words(text: str) -> tuple[str, ...]:
    """Lower-case words without accents. Punctuation separates words."""
    plain = "".join(map(_unaccent, unicodedata.normalize("NFC", text or "")))
    return tuple(re.sub(r"[\W_]+", " ", plain.casefold().replace("8-bit", "8bit")).split())


def search_title(title: str) -> str:
    return _RADIO_EDIT.sub("", clean_title(title)).strip() or title


def build_queries(title: str, artist: str, album: str) -> tuple[str, ...]:
    combos = ((artist, title), (artist, album, title), (title, album))
    queries = (" ".join(w for part in combo for w in words(part)) for combo in combos)
    return tuple(dict.fromkeys(q for q in queries if any(len(w) > 1 for w in q.split())))


def build_target(row) -> RecordingTarget:
    """From a row of the recording joined to its newest liked Spotify track."""
    artists = tuple(spotify_artists(row))
    title = search_title(row["title"])
    return RecordingTarget(
        recording_id=row["recording_id"],
        mb_recording_id=row["mb_recording_id"],
        title=row["title"],
        artists=artists,
        album=row["album_name"],
        duration_ms=row["length_ms"] or row["duration_ms"],
        isrc=row["isrc"],
        queries=build_queries(title, artists[0] if artists else "", row["album_name"] or ""),
    )


def rejection(target: RecordingTarget, c: Candidate) -> str | None:
    """The first check the file fails, or None if it is acceptable."""
    parts = re.split(r"[\\/]", c.filename)
    stem = set(words(parts[-1].rpartition(".")[0]))
    path = set(words(" ".join(parts)))
    title = set(words(search_title(target.title)))
    artist = set(words(target.artists[0])) if target.artists else set()
    allowed = set(words(f"{target.title} {target.album or ''}"))
    version = set(words(" ".join(parts[-2:]))) & VERSION_WORDS

    if c.ext not in EXTENSIONS:
        return "extension"
    if not title or not title <= stem:
        return "title"
    if not artist <= path:
        return "artist"
    if version - allowed:
        return "version"
    if target.duration_ms is None:
        return None
    if c.length_s is None:
        big_enough = c.size >= MIN_BYTES_PER_SECOND * target.duration_ms / 1000
        return None if big_enough else "size"
    close = abs(c.length_s * 1000 - target.duration_ms) <= DURATION_TOLERANCE_MS
    return None if close else "duration"


def format_score(c: Candidate) -> float:
    bitrate = c.bitrate or 0
    if c.ext == "flac":
        return 100 if (c.bit_depth or 0) >= 24 else 95
    if c.ext == "m4a" and c.bit_depth:  # ALAC: lossy files report no bit depth
        return 95
    if c.ext == "mp3" and bitrate >= 220:
        return 60 if bitrate >= 320 else 55
    return 50 if bitrate >= 256 else 30


def score(target: RecordingTarget, c: Candidate) -> Scored:
    parent = " ".join(re.split(r"[\\/]", c.filename)[:-1])
    album = set(words(target.album or ""))
    breakdown = (
        ("format", format_score(c)),
        ("album", 15.0 if album and album <= set(words(parent)) else 0.0),
        ("free_slot", 5.0 if c.free_slot else 0.0),
        ("queue", -min(c.queue_length, MAX_POSITION) / 5),
        ("long_queue", -LONG_QUEUE_PENALTY if c.queue_length > MAX_POSITION else 0.0),
        ("speed", 5 * min(c.upload_speed / 1_000_000, 1)),
    )
    return Scored(c, sum(value for _, value in breakdown), breakdown)


def rank(target: RecordingTarget, found: tuple[Candidate, ...], limit: int) -> tuple[Scored, ...]:
    """The best acceptable candidates, highest score first."""
    accepted = (score(target, c) for c in found if rejection(target, c) is None)
    return tuple(sorted(accepted, key=lambda s: -s.score)[:limit])
