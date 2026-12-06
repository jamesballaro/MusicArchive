# This file is responsible for ingesting metadata (namely catalogue of liked songs from the SpotifyAPI )
import json
from collections.abc import Iterator

import spotipy
from spotipy.oauth2 import SpotifyOAuth

SCOPE = "user-library-read playlist-read-private playlist-read-collaborative"
PAGE_SIZE = 50


def retrieve_sp_client():
    sp = spotipy.Spotify(auth_manager=SpotifyOAuth(scope=SCOPE), retries=5)
    return sp


def iter_saved_tracks(sp, limit: int = PAGE_SIZE) -> Iterator[dict]:
    """Yield one /me/tracks page at a time, newest like first.

    Stops when the API reports no `next` page, so a partial final page is
    included and no total/offset arithmetic is needed.
    """
    offset = 0
    while True:
        page = sp.current_user_saved_tracks(limit=limit, offset=offset)
        if page["items"]:
            yield page
        if not page.get("next"):
            return
        offset += limit
