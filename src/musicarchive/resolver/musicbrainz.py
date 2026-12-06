import json

import musicbrainzngs as mb


def unidentified_recording(track: dict):
    return {
        "mb_recording_id": None,
        "title": track.get("title", None),
        "artist_credit": "",
        "length_ms": 0,
        "created_at": "",
    }


def create_resolution_upsert(track, res):
    resolution = {
        "spotify_id": track["spotify_id"],
        "recording_id": res["recording_id"],
        "mb_recording_id": res["mb_recording_id"],
        "method": res["method"],
        "confidence": res["score"],
        "resolved_at": res["resolved_at"],
    }
    return resolution


# Order of methods, recorded in `spotify_resolution.method`:
# 1. **ISRC** — `GET https://musicbrainz.org/ws/2/isrc/{isrc}?inc=releases+artist-credits&fmt=json`. Several recordings may share an ISRC: pick the one whose length is within ±3 s of Spotify's `duration_ms` and whose artist credit matches.
# 2. **Search** — `recording?query=recording:"…" AND artist:"…" AND dur:[a TO b]`; accept only above a score threshold plus duration agreement.
# 3. **Unresolved** — still creates a `recording` row with `mb_recording_id = NULL`, so acquisition still proceeds on text metadata. Verification is then fingerprint-against-nothing, so files are tagged `verified = 0`.

# MusicBrainz rules: descriptive User-Agent (`musicarchive/0.1 ( you@example )`), ≤1 request/s. 15k lookups ≈ 4–5 h one-off; cache every response JSON in `mb_cache`.

# Deduplication: one `recording` per MB recording ID. Spotify tracks resolving to the same MBID point to the same recording.


def resolve_track(track: dict):
    mb.set_useragent(
        app="LocalSpotifyRecordingIdentifierApp",
        version="0.1",
        contact="jamesalexballaro@gmail.com",
    )

    # Available search fields: alias, arid, artist, artistname, comment, country, creditname, date, dur, format, isrc, number, position, primarytype, qdur, recording, recordingaccent, reid, release, rgid, rid, secondarytype, status, tag, tid, tnum, tracks, tracksrelease, type, video

    result = mb.search_recordings(query="isrc:GBF086900044")
    print(json.dumps(result, indent=4))
    # Return validated JSON
    return result
