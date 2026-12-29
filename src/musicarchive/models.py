"""Data passed between pipeline stages."""

from dataclasses import dataclass
from typing import Literal


@dataclass(frozen=True, slots=True)
class Resolution:
    """What one Spotify track resolved to. The MusicBrainz IDs are None if unmatched."""

    mb_recording_id: str | None
    title: str
    artist_credit: str
    length_ms: int | None
    mb_release_id: str | None
    method: str  # 'isrc', 'search', 'manual' or 'none'
    confidence: float | None
    mb_artist_ids_json: str | None = None
    mb_release_group_id: str | None = None
    release_date: str | None = None
    disc_number: int | None = None
    track_number: str | None = None  # text: vinyl numbers look like "A1"


@dataclass(frozen=True, slots=True)
class RecordingTarget:
    """What a provider is asked to find."""

    recording_id: int
    mb_recording_id: str | None
    title: str
    artists: tuple[str, ...]
    album: str | None  # Spotify album (exact-release hint)
    duration_ms: int | None
    isrc: str | None
    queries: tuple[str, ...]  # pre-built, ordered


@dataclass(frozen=True, slots=True)
class Candidate:
    """One file a provider offers, as reported by the source."""

    provider: str
    username: str
    filename: str  # full remote path
    size: int
    ext: str
    bitrate: int | None
    sample_rate: int | None
    bit_depth: int | None
    length_s: float | None
    free_slot: bool
    queue_length: int
    upload_speed: int  # bytes/s


@dataclass(frozen=True, slots=True)
class Scored:
    candidate: Candidate
    score: float
    breakdown: tuple[tuple[str, float], ...]


@dataclass(frozen=True, slots=True)
class FetchStatus:
    phase: Literal["queued", "active", "done", "failed", "missing"]
    bytes_done: int = 0
    detail: str = ""


@dataclass(frozen=True, slots=True)
class Search:
    job_id: int
    target: RecordingTarget
    attempt: int = 0  # index into target.queries
    search_id: str | None = None  # None: waiting to be sent
    retries: int = 0  # times this query has come back empty
    not_before: float = float("-inf")  # don't send until then


@dataclass(frozen=True, slots=True)
class Watch:
    candidate_id: int
    status: FetchStatus
    since: float  # when the status last made progress


@dataclass(frozen=True, slots=True)
class Run:
    queue: tuple[int, ...]  # job ids not yet started
    search_only: bool = False
    searches: tuple[Search, ...] = ()
    watches: tuple[Watch, ...] = ()
    last_search: float = float("-inf")
    last_download: float = float("-inf")
    last_position_check: float = float("-inf")
    outcomes: tuple[str, ...] = ()
