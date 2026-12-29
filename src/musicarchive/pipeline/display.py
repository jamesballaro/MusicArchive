"""Terminal text for acquire. These functions build strings; acquire prints them."""

import os
import sys
from collections import Counter
from collections.abc import Mapping

from ..models import Run

COLOUR = sys.stdout.isatty() and "NO_COLOR" not in os.environ
BOLD, DIM, RED, GREEN, YELLOW, CYAN = "1", "2", "31", "32", "33", "36"
EVENTS = {  # kind: (symbol, label, colour)
    "found": ("◆", "found", CYAN),
    "no_match": ("∅", "no match", YELLOW),
    "requested": ("→", "requested", DIM),
    "downloaded": ("✓", "downloaded", GREEN),
    "failed_download": ("✗", "failed", RED),
    "warning": ("!", "warning", YELLOW),
}


def paint(text: str, code: str) -> str:
    return f"\033[{code}m{text}\033[0m" if COLOUR else text


def file_name(remote_path: str) -> str:
    """The last part of a Soulseek path, which may use either kind of slash."""
    return remote_path.replace("\\", "/").rpartition("/")[2]


def duration(seconds: float) -> str:
    minutes, seconds = divmod(int(seconds), 60)
    hours, minutes = divmod(minutes, 60)
    if hours:
        return f"{hours}h{minutes:02}m"
    return f"{minutes}m{seconds:02}s" if minutes else f"{seconds}s"


def event_line(at: str, kind: str, subject: str, detail: str = "") -> str:
    symbol, label, colour = EVENTS[kind]
    head = f"{paint(at, DIM)}  {paint(f'{symbol} {label:<10}', colour)}  {subject}"
    return f"{head}  {paint(detail, DIM)}" if detail else head


def tally(outcomes: Mapping[str, int]) -> str:
    return "   ".join(
        paint(f"{symbol} {outcomes.get(kind, 0)} {label}", colour)
        for kind, (symbol, label, colour) in EVENTS.items()
        if kind in ("found", "downloaded", "failed_download", "no_match")
    )


def status_lines(
    run: Run, downloading: int, ready: int, max_downloads: int, max_ready: int, now: float
) -> tuple[str, ...]:
    """The live block under the log. Its height stays the same for a whole run."""
    search = f"{len(run.searches)} in progress · {len(run.queue)} to go"
    totals = f"{paint('Session  ', BOLD)}  {tally(Counter(run.outcomes))}"
    if run.search_only:
        return (f"{paint('Search   ', BOLD)}  {search}", totals)

    phases = Counter(w.status.phase for w in run.watches)
    waits = [now - w.since for w in run.watches if w.status.phase == "queued"]
    downloads = (
        f"{paint('Downloads', BOLD)}  {downloading}/{max_downloads} slots · "
        f"{phases['active']} active · {phases['queued']} queued"
    )
    if waits:
        downloads += f" · longest wait {duration(max(waits))}"
    paused = paint(" (full, searching paused)", YELLOW) if ready >= max_ready else ""
    searching = f"{paint('Search   ', BOLD)}  ready {ready}/{max_ready}{paused} · {search}"
    return (downloads, searching, totals)


def summary(counts: Mapping[str, int]) -> str:
    return f"\n{paint('Acquire finished', BOLD)}\n  {tally(counts)}"
