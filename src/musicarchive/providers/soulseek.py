"""Everything specific to Soulseek: slskd requests and turning its JSON into our types.

Requests raise ServiceError when slskd could not be asked, which is never "no match".
"""

import json
from collections.abc import Mapping
from contextlib import suppress

import requests
import slskd_api

from ..models import Candidate, FetchStatus

NAME = "soulseek"  # stored with each candidate
SEARCH_TIMEOUT_MS = 15000
REQUEST_TIMEOUT_S = 30
EVENT_PAGE = 100
ERROR_CHARS = 300  # enough for the message without a whole stack trace

ServiceError = requests.RequestException  # so callers need not import requests


def connect(host: str, api_key: str) -> slskd_api.SlskdClient:
    return slskd_api.SlskdClient(host, api_key, timeout=REQUEST_TIMEOUT_S)


def is_online(client: slskd_api.SlskdClient) -> bool:
    return bool(client.server.state().get("isLoggedIn"))


def error_detail(exc: requests.HTTPError, expected: int) -> str:
    """slskd's message for the expected status. Anything else is re-raised."""
    if exc.response is None or exc.response.status_code != expected:
        raise exc
    return exc.response.text.strip().strip('"')[:ERROR_CHARS]


def start_search(client: slskd_api.SlskdClient, query: str) -> tuple[str | None, str | None]:
    """Returns the search id."""
    try:
        return client.searches.search_text(query, searchTimeout=SEARCH_TIMEOUT_MS)["id"], None
    except requests.HTTPError as exc:
        return None, error_detail(exc, 400)


def poll_search(client: slskd_api.SlskdClient, search_id: str) -> tuple[Candidate, ...] | None:
    """The unlocked files found, or None while the search is still running."""
    state = client.searches.state(search_id)
    # isComplete turns true before slskd saves the responses. endedAt is saved with them.
    if not (state["isComplete"] and state.get("endedAt")):
        return None
    return tuple(
        Candidate(
            provider=NAME,
            username=response["username"],
            filename=file["filename"],
            size=file["size"],
            ext=file["filename"].rpartition(".")[2].lower(),
            bitrate=file.get("bitRate"),
            sample_rate=file.get("sampleRate"),
            bit_depth=file.get("bitDepth"),
            length_s=file.get("length"),
            free_slot=bool(response.get("hasFreeUploadSlot")),
            queue_length=response.get("queueLength", 0),
            upload_speed=response.get("uploadSpeed", 0),
        )
        for response in client.searches.search_responses(search_id)
        for file in response.get("files", [])
        if not file.get("isLocked")
    )


def start_fetch(client: slskd_api.SlskdClient, ref: Mapping) -> str | None:
    """None once queued, otherwise the error slskd gave, in its own words."""
    file = {"filename": ref["filename"], "size": ref["size"]}
    try:
        queued = client.transfers.enqueue(ref["username"], [file])
    except requests.HTTPError as exc:
        # slskd answers 500 when the peer is the problem.
        return f"slskd error: {error_detail(exc, 500) or 'no message'}"
    return None if queued else "slskd error: the file was not queued"


def find_transfer(client: slskd_api.SlskdClient, ref: Mapping) -> dict | None:
    """The newest transfer for this user and file, if slskd has one."""
    matches = (
        file
        for user in client.transfers.get_all_downloads()
        if user["username"] == ref["username"]
        for directory in user.get("directories", [])
        for file in directory.get("files", [])
        if file["filename"] == ref["filename"]
    )
    return max(matches, key=lambda f: f.get("requestedAt", ""), default=None)


def poll_fetch(client: slskd_api.SlskdClient, ref: Mapping) -> FetchStatus:
    transfer = find_transfer(client, ref)
    if transfer is None:
        return FetchStatus("missing")
    state, done = transfer["state"], transfer.get("bytesTransferred", 0)
    if "Succeeded" in state:
        return FetchStatus("done", done, state)
    if "Completed" in state:
        reason = ": ".join(filter(None, (state, transfer.get("exception"))))
        return FetchStatus("failed", done, reason)
    return FetchStatus("active" if "InProgress" in state else "queued", done, state)


def queue_position(client: slskd_api.SlskdClient, ref: Mapping) -> int | None:
    """Place in the peer's upload queue. None if not queued there, or unknown."""
    transfer = find_transfer(client, ref)
    if transfer is None or transfer["state"] != "Queued, Remotely":
        return None
    try:
        position = client.transfers.get_queue_position(ref["username"], transfer["id"])
    except requests.RequestException:  # the peer may not answer: keep waiting
        return None
    return position if isinstance(position, int) else None


def local_paths(client: slskd_api.SlskdClient, refs: Mapping[int, Mapping]) -> dict[int, str]:
    """Where each download ended up, from slskd's event log (newest first)."""
    wanted = {(ref["username"], ref["filename"]): key for key, ref in refs.items()}
    found, offset = {}, 0
    while wanted:
        # slskd-api's events.get ignores its paging arguments, so ask directly.
        response = client.events.session.get(
            f"{client.events.api_url}/events", params={"offset": offset, "limit": EVENT_PAGE}
        )
        response.raise_for_status()
        events = response.json()
        for event in events:
            if event["type"] != "DownloadFileComplete":
                continue
            data = json.loads(event["data"])
            key = wanted.pop((data["transfer"]["username"], data["remoteFilename"]), None)
            if key is not None:
                found[key] = data["localFilename"]
        if len(events) < EVENT_PAGE:
            break
        offset += EVENT_PAGE
    return found


def cancel_fetch(client: slskd_api.SlskdClient, ref: Mapping) -> None:
    """Stop a running transfer, or clear a failed one. Partial files are left to slskd."""
    transfer = find_transfer(client, ref)
    if transfer is None:
        return
    finished = "Completed" in transfer["state"]
    with suppress(requests.HTTPError):  # tidying up only
        client.transfers.cancel_download(ref["username"], transfer["id"], remove=finished)
