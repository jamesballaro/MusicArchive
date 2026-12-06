from dataclasses import dataclass


@dataclass(frozen=True)
class RecordingTarget:
    recording_id: int
    mb_recording_id: str | None
    title: str
    artists: list[str]
    album: str | None  # Spotify album (exact-release hint)
    duration_ms: int | None
    isrc: str | None
    queries: list[str]  # pre-built, ordered


@dataclass
class Candidate:
    provider: str
    ref: dict  # opaque to pipeline
    ext: str
    bitrate: int | None
    sample_rate: int | None
    bit_depth: int | None
    length_s: float | None
    score: float
    score_breakdown: dict


class Provider(Protocol):
    name: str

    def search(self, t: RecordingTarget) -> list[Candidate]: ...
    def start_fetch(self, c: Candidate) -> str: ...  # returns handle
    def poll(self, handle: str) -> FetchStatus: ...  # QUEUED/ACTIVE/DONE(path)/FAILED(reason)
    def cancel(self, handle: str) -> None: ...


# ### 5.1 Query building
# Normalise Spotify title/artist: drop `(feat. …)`, `- Remastered 20xx`, `- Radio Edit` (keep as a scoring hint), brackets, punctuation, accents (keep originals for scoring). Generate queries in order and stop at the first that yields acceptable candidates:
# 1. `{primary artist} {title}`
# 2. `{primary artist} {album} {title}` (narrower; finds the exact release)
# 3. `{title} {album}`. Some artist names are filtered server-side by Soulseek and return nothing, so this is the fallback.

# ### 5.2 slskd calls (python `slskd-api`)
# - `searches.search_text(searchText, searchTimeout=15000, responseLimit=100, fileLimit=10000, filterResponses=True, minimumPeerUploadSpeed=…, maximumPeerQueueLength=…)` → poll `searches.state(id)` until complete → `searches.search_responses(id)` → `searches.delete(id)`.
# - `transfers.enqueue(username, files=[{filename, size}])` → poll `transfers.get_downloads(username)` for state.
# - Concurrency limits (config): ≤2 searches in flight, ≥5 s between searches, ≤5 active downloads. Flooding searches risks a server ban on the Soulseek account. At ~1 search / 10 s, 15k searches ≈ 2 days. That's acceptable.
