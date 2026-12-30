"""Work the job queue: search, rank, download. Ends each successful job at VALIDATING.

The database is the memory, so it is safe to interrupt and re-run. Run one copy at a time.
Each step takes the run's state and returns a new one, and never waits for a job.
"""

import json
import sqlite3
import time
from collections import Counter
from contextlib import contextmanager
from dataclasses import replace
from datetime import timedelta

from slskd_api import SlskdClient
from tqdm import tqdm

from ..models import FetchStatus, RecordingTarget, Run, Search, Watch
from ..providers import soulseek
from ..sql.db import (
    ACQUIRE_QUEUE,
    DOWNLOADING,
    JOB_TARGET,
    NEXT_CANDIDATE,
    UNLOCATED,
    count_jobs,
    fail_download,
    finish_download,
    move_job,
    record_no_match,
    requeue_interrupted,
    save_candidates,
    save_local_paths,
    start_download,
    utcnow,
)
from .display import event_line, file_name, status_lines
from .resolve import COOLDOWN_SECONDS, MAX_CONSECUTIVE_FAILURES
from .scoring import MAX_POSITION, build_target, rank
from .searchlog import append_record, search_record

# The Soulseek server bans accounts that search too often.
SEARCH_INTERVAL_S = 7
DOWNLOAD_INTERVAL_S = 5
MAX_SEARCHES = 2
# A query can get nothing one minute and dozens of files the next.
EMPTY_RETRIES = 2
RETRY_DELAY_S = 60
MAX_DOWNLOADS = 5
MAX_READY = 10  # don't search far ahead: results go stale
MAX_CANDIDATES = 4
BACKOFF_DAYS = (1, 7, 30, 90)
STALE_AFTER = timedelta(hours=12)
QUEUE_LIMIT_S = 30 * 60
STALL_LIMIT_S = 5 * 60
POSITION_INTERVAL_S = 60  # each position check contacts the peer
MISSING_LIMIT_S = 60
TICK_S = 1


# ---------- Decisions (no network, no database) ----------


def advance(watch: Watch | None, candidate_id: int, status: FetchStatus, now: float) -> Watch:
    """Restart the clock whenever the transfer changes phase or receives bytes."""
    if watch and (watch.status.phase, watch.status.bytes_done) == (status.phase, status.bytes_done):
        return watch
    return Watch(candidate_id, status, now)


def timed_out(watch: Watch, now: float) -> bool:
    limits = {
        "queued": QUEUE_LIMIT_S,
        "active": STALL_LIMIT_S,
        "missing": MISSING_LIMIT_S,
        "done": MISSING_LIMIT_S,  # finished, but slskd has not logged the path
    }
    limit = limits.get(watch.status.phase)
    return limit is not None and now - watch.since > limit


def describe(target: RecordingTarget) -> str:
    return f"{', '.join(target.artists)} – {target.title}"


def replace_at(items: tuple, index: int, *new) -> tuple:
    return items[:index] + new + items[index + 1 :]


# ---------- Output ----------


def report(kind: str, subject: str, detail: str = "") -> None:
    """Print one log line above the status block."""
    tqdm.write(event_line(time.strftime("%H:%M:%S"), kind, subject, detail))


@contextmanager
def status_bars(height: int):
    """Lines pinned to the bottom of the terminal. Off when output is not a terminal."""
    bars = [
        tqdm(bar_format="{desc}", position=i, leave=False, disable=None, dynamic_ncols=True)
        for i in range(height)
    ]
    try:
        yield bars
    finally:
        for bar in bars:
            bar.close()


def current_status(conn: sqlite3.Connection, run: Run) -> tuple[str, ...]:
    return status_lines(
        run,
        count_jobs(conn, "DOWNLOADING"),
        count_jobs(conn, "CANDIDATES_READY"),
        MAX_DOWNLOADS,
        MAX_READY,
        time.monotonic(),
    )


# ---------- Steps ----------


def admit(conn: sqlite3.Connection, client: SlskdClient, run: Run) -> Run:
    """Start work on the next queued job if there is room."""
    now = time.monotonic()
    # A search waiting to retry doesn't hold a slot, so other jobs carry on.
    full = sum(s.search_id is not None or s.not_before <= now for s in run.searches) >= MAX_SEARCHES
    backlog = not run.search_only and count_jobs(conn, "CANDIDATES_READY") >= MAX_READY
    if not run.queue or full or backlog:
        return run
    job_id, rest = run.queue[0], run.queue[1:]
    row = conn.execute(JOB_TARGET, (job_id,)).fetchone()
    target = build_target(row) if row else None
    with conn:
        move_job(conn, job_id, "SEARCHING")
    if target is None or not target.queries:
        record_no_match(conn, job_id, BACKOFF_DAYS)
        return replace(run, queue=rest, outcomes=(*run.outcomes, "no_match"))
    return replace(run, queue=rest, searches=(*run.searches, Search(job_id, target)))


def next_query(conn: sqlite3.Connection, run: Run, index: int) -> Run:
    """Move a search on to its next query, or give up on the job if that was the last."""
    search = run.searches[index]
    if search.attempt + 1 < len(search.target.queries):
        retry = replace(search, attempt=search.attempt + 1, search_id=None, retries=0)
        return replace(run, searches=replace_at(run.searches, index, retry))
    record_no_match(conn, search.job_id, BACKOFF_DAYS)
    report("no_match", describe(search.target))
    return replace(
        run, searches=replace_at(run.searches, index), outcomes=(*run.outcomes, "no_match")
    )


def submit(conn: sqlite3.Connection, client: SlskdClient, run: Run) -> Run:
    """Send one waiting search, no faster than the rate limit."""
    now = time.monotonic()
    in_flight = sum(s.search_id is not None for s in run.searches)
    if now - run.last_search < SEARCH_INTERVAL_S or in_flight >= MAX_SEARCHES:
        return run
    for index, search in enumerate(run.searches):
        if search.search_id is None and now >= search.not_before:
            search_id, error = soulseek.start_search(client, search.target.queries[search.attempt])
            run = replace(run, last_search=now)  # a refused query counts towards the limit
            if error is not None:
                report("warning", f"Query refused: {search.target.queries[search.attempt]}", error)
                return next_query(conn, run, index)
            searches = replace_at(run.searches, index, replace(search, search_id=search_id))
            return replace(run, searches=searches)
    return run


def collect(conn: sqlite3.Connection, client: SlskdClient, run: Run) -> Run:
    """Handle one finished search: keep its best candidates, or try the next query."""
    for index, search in enumerate(run.searches):
        if search.search_id is None:
            continue
        found = soulseek.poll_search(client, search.search_id)
        if found is None:
            continue
        append_record(search_record(search, found))
        if not found and search.retries < EMPTY_RETRIES:
            later = time.monotonic() + RETRY_DELAY_S
            retry = replace(search, search_id=None, retries=search.retries + 1, not_before=later)
            return replace(run, searches=replace_at(run.searches, index, retry))
        ranked = rank(search.target, found, MAX_CANDIDATES)
        if ranked:
            save_candidates(conn, search.job_id, search.target.queries[search.attempt], ranked)
            best = ranked[0]
            noun = "candidate" if len(ranked) == 1 else "candidates"
            detail = f"{len(ranked)} {noun}, best {best.candidate.ext} ({best.score:.0f})"
            report("found", describe(search.target), detail)
            return replace(
                run, searches=replace_at(run.searches, index), outcomes=(*run.outcomes, "found")
            )
        last = search.attempt + 1 == len(search.target.queries)
        if last and not soulseek.is_online(client):  # empty after a dropped login means nothing
            raise soulseek.ServiceError("slskd lost its Soulseek login")
        return next_query(conn, run, index)
    return run


def check_downloads(conn: sqlite3.Connection, client: SlskdClient, run: Run) -> Run:
    """Finish, fail or keep waiting on every active download."""
    if run.search_only:
        return run
    previous = {w.candidate_id: w for w in run.watches}
    watches, outcomes = [], []
    check_positions = time.monotonic() - run.last_position_check >= POSITION_INTERVAL_S
    if check_positions:
        run = replace(run, last_position_check=time.monotonic())
    for row in conn.execute(DOWNLOADING, {"provider": soulseek.NAME}).fetchall():
        ref = json.loads(row["provider_ref"])
        now = time.monotonic()
        status = soulseek.poll_fetch(client, ref)
        watch = advance(previous.get(row["id"]), row["id"], status, now)
        position = soulseek.queue_position(client, ref) if check_positions else None
        too_far = position is not None and position > MAX_POSITION
        path = None
        if status.phase == "done":  # not finished until we know where the file is
            path = soulseek.local_paths(client, {row["id"]: ref}).get(row["id"])
        if path:
            finish_download(conn, row["id"], row["job_id"], path)
            report("downloaded", file_name(ref["filename"]), f"from {ref['username']}")
            outcomes.append("downloaded")
        elif status.phase == "failed" or too_far or timed_out(watch, now):
            soulseek.cancel_fetch(client, ref)
            reason = status.detail or f"{status.phase} for too long"
            if status.phase == "done":
                reason = "downloaded, but slskd logged no file path"
            if too_far:
                reason = f"queue position {position}"
            fail_download(conn, row["id"], row["job_id"], reason, BACKOFF_DAYS)
            report("failed_download", file_name(ref["filename"]), reason)
            outcomes.append("failed_download")
        else:
            watches.append(watch)
    return replace(run, watches=tuple(watches), outcomes=(*run.outcomes, *outcomes))


def fill_downloads(conn: sqlite3.Connection, client: SlskdClient, run: Run) -> Run:
    """Start one more download if a slot is free."""
    now = time.monotonic()
    too_soon = now - run.last_download < DOWNLOAD_INTERVAL_S
    if run.search_only or too_soon or count_jobs(conn, "DOWNLOADING") >= MAX_DOWNLOADS:
        return run
    row = conn.execute(NEXT_CANDIDATE, {"provider": soulseek.NAME}).fetchone()
    if row is None:
        return run
    start_download(conn, row["id"], row["job_id"])
    run = replace(run, last_download=now)
    ref = json.loads(row["provider_ref"])
    error = soulseek.start_fetch(client, ref)
    if error is None:
        report("requested", file_name(ref["filename"]), f"from {ref['username']}")
        return run
    fail_download(conn, row["id"], row["job_id"], error, BACKOFF_DAYS)
    report("failed_download", file_name(ref["filename"]), error)
    return replace(run, outcomes=(*run.outcomes, "failed_download"))


STEPS = (check_downloads, fill_downloads, collect, admit, submit)


def locate_files(conn: sqlite3.Connection, client: SlskdClient) -> None:
    """Record where downloads landed. Anything missed is picked up by a later run."""
    rows = conn.execute(UNLOCATED, {"provider": soulseek.NAME}).fetchall()
    refs = {row["id"]: json.loads(row["provider_ref"]) for row in rows}
    try:
        save_local_paths(conn, soulseek.local_paths(client, refs))
    except soulseek.ServiceError as exc:
        report("warning", "Could not look up file paths", repr(exc))


def finished(conn: sqlite3.Connection, run: Run) -> bool:
    if run.queue or run.searches:
        return False
    return run.search_only or not (
        count_jobs(conn, "CANDIDATES_READY") or count_jobs(conn, "DOWNLOADING")
    )


def acquire(
    conn: sqlite3.Connection,
    client: SlskdClient,
    limit: int | None = None,
    search_only: bool = False,
) -> dict:
    """Run until there is nothing left to do. Jobs already part-way are always continued."""
    requeue_interrupted(conn, STALE_AFTER)
    locate_files(conn, client)
    jobs = conn.execute(ACQUIRE_QUEUE, {"now": utcnow()}).fetchall()[:limit]
    run = Run(queue=tuple(row["id"] for row in jobs), search_only=search_only)
    failures = 0

    with status_bars(len(current_status(conn, run))) as bars:
        while not finished(conn, run):
            try:
                if not soulseek.is_online(client):
                    raise soulseek.ServiceError("slskd is not logged in to Soulseek")
                for step in STEPS:
                    run = step(conn, client, run)
                failures = 0
            except soulseek.ServiceError as exc:
                failures += 1
                if failures >= MAX_CONSECUTIVE_FAILURES:
                    report("warning", f"Stopping after {failures} failed requests", repr(exc))
                    break
                report("warning", f"Pausing {COOLDOWN_SECONDS}s", repr(exc))
                time.sleep(COOLDOWN_SECONDS)
                # slskd may have restarted and forgotten our searches, so send them again.
                run = replace(run, searches=tuple(replace(s, search_id=None) for s in run.searches))
            for bar, line in zip(bars, current_status(conn, run)):
                bar.set_description_str(line)
            time.sleep(TICK_S)

    locate_files(conn, client)
    counts = Counter(found=0, no_match=0, downloaded=0, failed_download=0)
    counts.update(run.outcomes)
    return dict(counts)
