"""Everything specific to Spotify: login, paging and turning its JSON into rows."""

import json
from collections.abc import Iterator

import spotipy
from spotipy.oauth2 import SpotifyOAuth

SCOPE = "user-library-read playlist-read-private playlist-read-collaborative"
PAGE_SIZE = 50


def retrieve_sp_client():
    return spotipy.Spotify(auth_manager=SpotifyOAuth(scope=SCOPE), retries=5)


def iter_saved_tracks(sp) -> Iterator[dict]:
    """Yield one /me/tracks page at a time, newest like first."""
    offset = 0
    while True:
        page = sp.current_user_saved_tracks(limit=PAGE_SIZE, offset=offset)
        if page["items"]:
            yield page
        if not page.get("next"):
            return
        offset += PAGE_SIZE


def _artists_json(source: dict) -> str:
    return json.dumps([{"id": a.get("id"), "name": a.get("name")} for a in source.get("artists", [])])


def _track_row(t: dict, now: str) -> dict:
    album = t.get("album") or {}
    images = album.get("images") or []
    return {
        "spotify_id": t["id"],
        "title": t["name"],
        "artists_json": _artists_json(t),
        "album_id": album.get("id"),
        "album_name": album.get("name"),
        "album_artists_json": _artists_json(album),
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


def page_rows(items: list[dict], now: str) -> list[tuple[dict, str]]:
    """(track row, liked-at time) pairs. Local files have no Spotify ID and are left out."""
    return [
        (_track_row(item["track"], now), item["added_at"])
        for item in items
        if item.get("track") and item["track"].get("id")
    ]
