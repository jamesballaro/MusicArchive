"""Turn the search log into one web page for judging the scoring.

Uses the current scoring code, so run it again after a change.

    python -m musicarchive.pipeline.searchview [--log PATH] [--out PATH] [--db PATH]
"""

import argparse
import json
import re
import sqlite3
from collections import Counter, defaultdict
from contextlib import closing
from html import escape
from pathlib import Path

from ..models import Candidate, RecordingTarget, Scored
from ..sql.db import (
    CANDIDATE_STATUSES,
    FAILED_DOWNLOAD_JOBS,
    FAILURE_REASONS,
    JOB_STATES,
    NO_MATCH_AFTER_FAILURE,
    utcnow,
)
from .acquire import MAX_CANDIDATES, SEARCH_INTERVAL_S
from .scoring import VERSION_WORDS, rejection, score, search_title, words
from .searchlog import LOG_PATH

OUT_PATH = "searches.html"
DB_PATH = "archive.db"
SHOWN = 10  # accepted files per query
EXAMPLES = 3  # rejected files per reason
COLUMNS = ("#", "score", "format", "album", "free", "queue", "speed", "quality", "length", "MB",
           "peer", "file")  # fmt: skip
# Rows saved before slskd's message was kept carry a label that blamed the peer.
OLD_LABELS = {"refused by peer": "slskd error (message not saved)"}
# Job states in the order they are drawn: (state, label, colour)
STATES = (
    ("ARCHIVED", "archived", "#1d6b37"),
    ("VALIDATING", "downloaded, unvalidated", "#2a8f4a"),
    ("DOWNLOADING", "downloading", "#3b7dd8"),
    ("CANDIDATES_READY", "ready to download", "#7aa9e8"),
    ("SEARCHING", "searching", "#9b6fd0"),
    ("NO_MATCH", "no match, will retry", "#d99a2b"),
    ("NEEDS_MANUAL", "needs manual", "#d0453a"),
    ("WANTED", "waiting", "#8886"),
)

STYLE = """
:root {
  color-scheme: light dark;
  --line: #8884;
  --dim: #888;
  --good: #2a8f4a;
  --bad: #d0453a;
  --bad-bg: #d0453a14;
  --bad-line: #d0453a66;
}
* { box-sizing: border-box; }
body { font: 14px system-ui, sans-serif; margin: 1rem 1.5rem; }
.layout { display: flex; align-items: flex-start; gap: 1.25rem; }
main { flex: 1; min-width: 0; }
header { position: sticky; top: 0; z-index: 10; background: Canvas; padding: .5rem 0;
         border-bottom: 1px solid var(--line); display: flex; flex-wrap: wrap;
         align-items: center; gap: .6rem; margin-bottom: .5rem; }
header input[type="text"], #text { min-width: 18rem; flex: 1; max-width: 28rem;
                                   padding: .3rem .5rem; font: inherit; }
header label { white-space: nowrap; cursor: pointer; }
aside { position: sticky; top: 1rem; width: 22rem; flex: none;
        max-height: calc(100vh - 2rem); overflow-y: auto;
        border: 1px solid var(--line); border-radius: 6px;
        padding: .75rem .85rem; font-size: 12px; line-height: 1.45; }
aside section { border-top: 1px solid var(--line); margin-top: .65rem; padding-top: .65rem; }
aside section:first-child { border-top: 0; margin-top: 0; padding-top: 0; }
aside h2 { display: flex; justify-content: space-between; gap: 8px; font-size: 12px;
           margin: 0 0 .3rem; text-transform: uppercase; letter-spacing: .04em;
           color: var(--dim); }
aside table th, aside table td { padding: 1px 0 1px 8px; border: 0; white-space: normal;
                                 word-break: normal; text-align: right; }
aside table th { font-weight: normal; color: inherit; text-align: left; padding-left: 0; }
aside table td:nth-child(n) { text-align: right; }
aside td:last-child { width: 3.5rem; }
aside tr.sub th { padding-left: 14px; color: var(--dim); }
aside tr.sub td { color: var(--dim); }
aside table.tracks { margin-top: .5rem; }
aside th i { display: inline-block; width: 8px; height: 8px; margin-right: 6px; }
.bar { display: flex; height: 8px; margin: .35rem 0 .45rem; background: var(--line);
       border-radius: 2px; overflow: hidden; }
.bar i { min-width: 2px; }
.legend { color: var(--dim); margin: .65rem 0 0; }

/* Hierarchical groups: Artist -> Album -> Track */
details.group {
  border: 1px solid var(--line);
  border-radius: 6px;
  margin: .45rem 0;
}
details.group > summary {
  cursor: pointer;
  list-style: none;
  display: flex;
  align-items: center;
  gap: .5rem;
  padding: .45rem .7rem;
}
details.group > summary::-webkit-details-marker { display: none; }
details.group > summary::before {
  content: "▸";
  display: inline-block;
  width: 1rem;
  color: var(--dim);
  transition: transform .12s ease;
}
details.group[open] > summary::before { transform: rotate(90deg); }
details.group[open] > summary { border-bottom: 1px solid var(--line); }
details.artist > summary { font-size: 14px; font-weight: 600; }
details.album { margin: .35rem .55rem; }
details.album > summary { font-size: 13px; font-weight: 600; }
.group-body { padding: .2rem 0; }
.group-meta { margin-left: auto; display: flex; align-items: center; gap: .45rem;
              font-weight: normal; font-size: 12px; color: var(--dim); }

/* Highlight entire hierarchy when it contains flagged songs */
details.has-flags { border-color: var(--bad-line); }
details.has-flags > summary { background: var(--bad-bg); }
details.has-flags[open] > summary { border-bottom-color: var(--bad-line); }
.flag-count {
  border: 1px solid var(--bad);
  color: var(--bad);
  border-radius: 9px;
  padding: 0 7px;
  font-size: 11px;
  font-weight: 600;
  white-space: nowrap;
}

/* Track list structured as a scannable table inside each album group */
.track-head, .track > summary {
  display: grid;
  grid-template-columns: minmax(14rem, 2.5fr) 4.2rem 8.5rem 3.5rem minmax(9rem, 1.5fr);
  gap: .5rem .75rem;
  align-items: center;
}
.track-head {
  font-size: 11px; text-transform: uppercase; letter-spacing: .04em; color: var(--dim);
  padding: .25rem .65rem .25rem 1.85rem; border-bottom: 1px solid var(--line);
}
details.track { border: 1px solid var(--line); border-radius: 5px; margin: .3rem .45rem; }
details.track.flagged { border-color: var(--bad-line); }
details.track.flagged > summary { background: var(--bad-bg); }
details.track[open] > summary { border-bottom: 1px solid var(--line); }
details.track.flagged[open] > summary { border-bottom-color: var(--bad-line); }
details.track > summary {
  cursor: pointer; list-style: none; padding: .4rem .65rem; font-size: 13px;
}
details.track > summary::-webkit-details-marker { display: none; }
details.track > summary .col-track::before {
  content: "▸"; display: inline-block; width: 1.2rem; color: var(--dim);
  transition: transform .12s ease;
}
details.track[open] > summary .col-track::before { transform: rotate(90deg); }
.col-track, .col-isrc { overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
.col-len { text-align: right; font-variant-numeric: tabular-nums; white-space: nowrap; }
.col-isrc { font-family: ui-monospace, monospace; font-size: 11.5px; color: var(--dim); }
.col-mb { text-align: center; font-size: 12px; }
.col-flags { display: flex; flex-wrap: wrap; gap: 3px; justify-content: flex-end; }
.track-body { padding: .2rem .75rem .75rem; overflow-x: auto; }

h3 { font: 600 13px ui-monospace, monospace; margin: .9rem 0 .35rem; }
table { border-collapse: collapse; width: 100%; font-size: 12px; font-variant-numeric: tabular-nums; }
th, td { border-bottom: 1px solid var(--line); padding: 3px 8px; text-align: right;
         white-space: nowrap; vertical-align: top; }
th { font-weight: 600; color: var(--dim); border-bottom-width: 2px; }
th:nth-last-child(-n+2), td:nth-last-child(-n+2) { text-align: left; }
td:last-child { white-space: normal; word-break: break-all; }
.dim { color: var(--dim); font-weight: normal; }
.tried { background: #2a8f4a18; }
.flag { border: 1px solid var(--bad); color: var(--bad); border-radius: 9px; padding: 0 6px;
        font-size: 11px; white-space: nowrap; }
.ok { color: var(--good); }
.no { color: var(--bad); }
b.title { color: var(--good); }
b.artist { color: #3b7dd8; }
b.version { color: var(--bad); text-decoration: underline; }

@media (max-width: 980px) {
  .layout { flex-direction: column-reverse; }
  aside { position: static; width: 100%; }
  .track-head { display: none; }
  .track > summary {
    grid-template-columns: 1fr auto;
    gap: .2rem .6rem;
  }
  .col-isrc, .col-mb { grid-column: 1 / -1; font-size: 12px; }
  .col-flags { justify-content: flex-start; grid-column: 1 / -1; }
}
"""

SCRIPT = """
const box = document.querySelector("#text"), only = document.querySelector("#flagged");
const flag = document.querySelector("#flag"), shown = document.querySelector("#shown");
const apply = () => {
  const q = box.value.toLowerCase();
  const flaggedOnly = only.checked;
  let count = 0;
  document.querySelectorAll("details.artist").forEach(artist => {
    let artistVisible = false;
    artist.querySelectorAll("details.album").forEach(album => {
      let albumVisible = false;
      album.querySelectorAll("details.track").forEach(track => {
        const text = (track.dataset.search || "").toLowerCase();
        const flags = track.dataset.flags;
        const show = text.includes(q) && (!flaggedOnly || !!flags) && flags.includes(flag.value);
        if (show) count++;
        track.hidden = !show;
        if (show) albumVisible = true;
      });
      album.hidden = !albumVisible;
      if (albumVisible) artistVisible = true;
    });
    artist.hidden = !artistVisible;
    if (flag.value && artistVisible) artist.open = true;
  });
  shown.textContent = `${count} shown`;
};
box.oninput = only.onchange = flag.onchange = apply;
"""


# ---------- Data ----------


def to_target(saved: dict) -> RecordingTarget:
    artists, queries = tuple(saved["artists"]), tuple(saved["queries"])
    return RecordingTarget(**{**saved, "artists": artists, "queries": queries})


def by_job(records: list[dict]) -> dict[int, tuple[dict, ...]]:
    """Each job's latest round of queries: a first query starts a new round."""
    jobs = {}
    for r in records:
        earlier = () if r["attempt"] == 0 else jobs.get(r["job_id"], ())
        kept = tuple(e for e in earlier if e["attempt"] != r["attempt"])
        jobs[r["job_id"]] = (*kept, r)
    return jobs


def judge(target: RecordingTarget, record: dict) -> tuple[tuple[Scored, ...], dict]:
    """The accepted files in rank order, and the rejected ones by reason, best first."""
    found = [Candidate(**c) for c in record["found"]]
    scored = sorted((score(target, c) for c in found), key=lambda s: -s.score)
    accepted, rejected = [], {}
    for s in scored:
        reason = rejection(target, s.candidate)
        if reason is None:
            accepted.append(s)
        else:
            rejected.setdefault(reason, []).append(s)
    return tuple(accepted), rejected


def copies(ranked: tuple[Scored, ...]) -> list[list[tuple[int, Scored]]]:
    """Group files of the same size and type, which are almost certainly the same file."""
    groups = {}
    for place, s in enumerate(ranked, 1):
        groups.setdefault((s.candidate.size, s.candidate.ext), []).append((place, s))
    return list(groups.values())


def flags(target: RecordingTarget, judged: list) -> tuple[str, ...]:
    """Why a track deserves a closer look."""
    winner = next((i for i, (_, accepted, _) in enumerate(judged) if accepted), None)
    if winner is None:
        return ("nothing accepted",)
    top = judged[winner][1][0]
    c = top.candidate
    off = c.length_s is not None and target.duration_ms is not None
    checks = (
        ("fallback query", winner > 0),
        ("top pick is lossy", dict(top.breakdown)["format"] < 95),
        ("top pick not from album folder", not dict(top.breakdown)["album"]),
        ("top pick length off", off and abs(c.length_s - target.duration_ms / 1000) > 1),
    )
    return tuple(name for name, hit in checks if hit)


# ---------- HTML. Peers choose the filenames, so everything from the log is escaped ----------


def clock(seconds: float | None) -> str:
    if seconds is None:
        return "?:??"
    minutes, rest = divmod(round(seconds), 60)
    return f"{minutes}:{rest:02}"


def mark(target: RecordingTarget, filename: str) -> str:
    """The path, with the words the filter looks at picked out."""
    groups = (
        ("version", VERSION_WORDS),
        ("title", set(words(search_title(target.title)))),
        ("artist", set(words(target.artists[0])) if target.artists else set()),
    )

    def paint(piece: str) -> str:
        found = set(words(piece))
        kind = next((name for name, group in groups if found & group), None)
        return f'<b class="{kind}">{escape(piece)}</b>' if kind else escape(piece)

    folder, _, name = filename.replace("/", "\\").rpartition("\\")
    painted = ["".join(map(paint, re.split(r"([\W_]+)", part))) for part in (folder, name)]
    return f'<span class="dim">{painted[0]}\\</span><br>{painted[1]}'


def row(target: RecordingTarget, label: str, s: Scored, tried: bool = False) -> str:
    c = s.candidate
    parts = dict(s.breakdown)
    quality = f"{c.bit_depth}bit" if c.bit_depth else f"{c.bitrate}k" if c.bitrate else "?"
    length = clock(c.length_s)
    if c.length_s is not None and target.duration_ms is not None:
        delta = c.length_s - target.duration_ms / 1000
        length += f' <span class="{"no" if abs(delta) > 1 else "dim"}">{delta:+.0f}s</span>'
    points = [f"{parts[k]:+.0f}" if round(parts[k]) else "" for k in
              ("format", "album", "free_slot", "queue", "speed")]  # fmt: skip
    cells = (label, f"<strong>{s.score:.0f}</strong>", *points, f"{c.ext} {quality}", length,
             f"{c.size / 1e6:.1f}", escape(c.username), mark(target, c.filename))  # fmt: skip
    return f'<tr class="{"tried" if tried else ""}">' + "".join(f"<td>{x}</td>" for x in cells)


def table(rows: list[str]) -> str:
    head = "".join(f"<th>{name}</th>" for name in COLUMNS)
    return f"<table><tr>{head}</tr>{''.join(rows)}</table>" if rows else ""


def query_block(target: RecordingTarget, record: dict, accepted: tuple, rejected: dict) -> str:
    groups = copies(accepted)
    best = []
    for group in groups[:SHOWN]:
        place, s = group[0]
        more = f' <span class="dim">×{len(group)}</span>' if len(group) > 1 else ""
        best.append(row(target, f"{place}{more}", s, place <= MAX_CANDIDATES))
    # Wrong file types are noise, so they are only counted.
    examples = [
        row(target, f'<span class="no">{reason}</span>', group[0][1])
        for reason, files in rejected.items()
        if reason != "extension"
        for group in copies(tuple(files))[:EXAMPLES]
    ]
    tally = ", ".join(f"{reason} {len(files)}" for reason, files in rejected.items())
    hidden = f", {len(groups) - SHOWN} more not shown" if len(groups) > SHOWN else ""
    out = (
        f"<h3>Query {record['attempt'] + 1}: “{escape(record['query'])}” "
        f'<span class="dim">{len(record["found"])} files, '
        f"{len(accepted)} accepted{hidden}. Rejected: {tally or 'none'}</span></h3>"
    )
    out += table(best)
    if examples:
        out += f"<details><summary>rejected examples</summary>{table(examples)}</details>"
    return out


def profile(target: RecordingTarget, badges: str) -> str:
    seconds = target.duration_ms / 1000 if target.duration_ms else None
    mbid = target.mb_recording_id
    link = (
        f'<a href="https://musicbrainz.org/recording/{escape(mbid)}">MB</a>'
        if mbid
        else '<span class="dim">no MBID</span>'
    )
    title = escape(target.title)
    isrc = escape(target.isrc or "none")
    return (
        f'<span class="col-track" title="{title}"><strong>{title}</strong></span>'
        f'<span class="col-len dim">{clock(seconds)}</span>'
        f'<span class="col-isrc" title="ISRC {isrc}">{isrc}</span>'
        f'<span class="col-mb">{link}</span>'
        f'<span class="col-flags">{badges}</span>'
    )


def track_entry(records: tuple[dict, ...]) -> tuple[str, str, tuple[str, ...], str]:
    """Return (artist, album, flags, html) for one track."""
    target = to_target(records[-1]["target"])
    artist = ", ".join(target.artists).strip() or "(no artist)"
    album = (target.album or "").strip() or "(no album)"
    judged = [(r, *judge(target, r)) for r in records]
    raised = flags(target, judged)
    badges = "".join(f'<span class="flag">{name}</span>' for name in raised)
    body = "".join(query_block(target, *j) for j in judged)
    search_blob = escape(f"{artist} {album} {target.title} {target.isrc or ''}")
    flagged_cls = " flagged" if raised else ""
    html = (
        f'<details class="track{flagged_cls}" data-flags="{" ".join(raised)}" '
        f'data-search="{search_blob}">'
        f"<summary>{profile(target, badges)}</summary>"
        f'<div class="track-body">{body}</div></details>'
    )
    return artist, album, raised, html


def grouped_tracks(entries: list[tuple[str, str, tuple[str, ...], str]]) -> str:
    """Organise tracks first by artist, then by album, highlighting flagged branches."""
    tree: dict[str, dict[str, list[tuple[tuple[str, ...], str]]]] = defaultdict(
        lambda: defaultdict(list)
    )
    for artist, album, raised, html in entries:
        tree[artist][album].append((raised, html))

    table_head = (
        '<div class="track-head">'
        "<span>Track</span>"
        '<span style="text-align:right">Length</span>'
        "<span>ISRC</span>"
        '<span style="text-align:center">MB</span>'
        '<span style="text-align:right">Flags</span>'
        "</div>"
    )

    def sort_key(name: str) -> tuple[bool, str]:
        return (name.startswith("("), name.lower())

    out = []
    for artist in sorted(tree, key=sort_key):
        albums_map = tree[artist]
        artist_total = 0
        artist_flagged = 0
        album_blocks = []

        for album in sorted(albums_map, key=sort_key):
            tracks = albums_map[album]
            album_total = len(tracks)
            album_flagged = sum(1 for raised, _ in tracks if raised)
            artist_total += album_total
            artist_flagged += album_flagged

            album_cls = " has-flags" if album_flagged else ""
            album_badge = (
                f'<span class="flag-count">{album_flagged} flagged</span>' if album_flagged else ""
            )
            tracks_html = "".join(html for _, html in tracks)
            album_blocks.append(
                f'<details class="group album{album_cls}" open>'
                f"<summary><span>{escape(album)}</span>"
                f'<span class="group-meta">{album_badge}'
                f"<span>{album_total} track{'s' if album_total != 1 else ''}</span>"
                f"</span></summary>"
                f'<div class="group-body">{table_head}{tracks_html}</div></details>'
            )

        artist_cls = " has-flags" if artist_flagged else ""
        artist_badge = (
            f'<span class="flag-count">{artist_flagged} flagged</span>' if artist_flagged else ""
        )
        out.append(
            f'<details class="group artist{artist_cls}">'
            f"<summary><span>{escape(artist)}</span>"
            f'<span class="group-meta">{artist_badge}'
            f"<span>{len(albums_map)} album{'s' if len(albums_map) != 1 else ''} · "
            f"{artist_total} track{'s' if artist_total != 1 else ''}</span>"
            f"</span></summary>"
            f'<div class="group-body">{"".join(album_blocks)}</div></details>'
        )

    return "".join(out)


def line(label: str, n: int, of: int | None = None, sub: bool = False) -> str:
    """A dashboard row: label, count, and its share of `of`."""
    share = "" if of is None else f"{n / max(of, 1):.0%}"
    kind = ' class="sub"' if sub else ""
    return f"<tr{kind}><th>{label}</th><td>{n:,}</td><td>{share}</td></tr>"


def section(title: str, note: str, rows: list[str], above: str = "", below: str = "") -> str:
    head = f"<h2><span>{title}</span><span>{note}</span></h2>"
    return f"<section>{head}{above}<table>{''.join(rows)}</table>{below}</section>"


def search_section(total: int, counts: Counter) -> str:
    """How the logged searches went. Review flags only apply to tracks with a match."""
    missed = counts["nothing accepted"]
    matched = total - missed
    rows = [line("Matched", matched, total)]
    # A track can have several flags, so these don't add up.
    rows += [
        line(escape(name), n, matched, sub=True)
        for name, n in counts.most_common()
        if name != "nothing accepted"
    ]
    rows.append(line("Nothing accepted", missed, total))
    return section("Search", f"{total:,} logged", rows)


def jobs_section(stats: dict, queries_per_job: float) -> str:
    jobs = stats["jobs"]
    total, waiting = sum(jobs.values()), jobs.get("WANTED", 0)
    present = [(state, label, colour) for state, label, colour in STATES if jobs.get(state)]
    bar = "".join(f'<i style="flex:{jobs[s]};background:{c}"></i>' for s, _, c in present)
    rows = []
    for state, label, colour in present:
        rows.append(line(f'<i style="background:{colour}"></i>{label}', jobs[state]))
        if state == "NO_MATCH":
            failed = stats["no_match_after_failure"]
            rows.append(line("every download failed", failed, sub=True))
            rows.append(line("search found nothing", jobs[state] - failed, sub=True))
    hours = waiting * queries_per_job * SEARCH_INTERVAL_S / 3600
    note = f"{total - waiting:,} of {total:,} · {(total - waiting) / max(total, 1):.1%}"
    bar = f'<div class="bar">{bar}</div>'
    return section("Jobs processed", note, rows, bar, f"Search time left: ≥ {hours:.0f} h")


def top_reasons(failures: list, limit: int = 3) -> list[tuple[str, int]]:
    """The commonest failures, counting messages that differ only by address as one."""
    totals = Counter()
    for why, n in failures:
        why = OLD_LABELS.get(why, why)
        totals[re.sub(r" *\([\d.]+:\d+\)", "", why or "?")] += n
    return totals.most_common(limit)


def downloads_section(stats: dict) -> str:
    done = stats["candidates"].get("downloaded", 0)
    failed = stats["candidates"].get("failed", 0)
    tried = done + failed
    rows = [line("Succeeded", done, tried), line("Failed", failed, tried)]
    rows += [
        line(escape(why.removeprefix("Completed, ")), n, failed, sub=True)
        for why, n in top_reasons(stats["failures"])
    ]
    affected, recovered = stats["failed_download_jobs"]
    tracks = [
        line("Tracks with a failed file", affected),
        line("another file downloaded", recovered, affected, sub=True),
        line("nothing downloaded yet", affected - recovered, affected, sub=True),
    ]
    below = f'<table class="tracks">{"".join(tracks)}</table>'
    return section("Downloads", f"{tried:,} file attempts", rows, below=below)


def dashboard(total: int, counts: Counter, stats: dict | None, queries_per_job: float) -> str:
    """The one overview: the whole run from the database, then the logged searches."""
    parts = []
    if stats:
        parts += [jobs_section(stats, queries_per_job), downloads_section(stats)]
    parts.append(search_section(total, counts))
    legend = f"Green rows: top {MAX_CANDIDATES} downloader candidates. ×N: copies of the same file."
    if stats:
        legend += f"<br>As of {stats['at'][:16].replace('T', ' ')} UTC"
    return f'<aside>{"".join(parts)}<p class="legend">{legend}</p></aside>'


def page(records: list[dict], stats: dict | None = None) -> str:
    rounds = by_job(records)
    entries = [track_entry(r) for r in rounds.values()]
    counts = Counter(name for _, _, raised, _ in entries for name in raised)
    queries = sum(map(len, rounds.values())) / max(len(rounds), 1)
    panel = dashboard(len(entries), counts, stats, queries)
    options = "".join(
        f'<option value="{escape(name)}">{escape(name)} ({n:,})</option>'
        for name, n in counts.most_common()
    )
    return (
        '<!doctype html><html lang="en"><meta charset="utf-8"><title>Search results</title>'
        f"<style>{STYLE}</style>"
        '<div class="layout"><main>'
        "<header>"
        '<input id="text" type="text" placeholder="filter by artist, title, album, ISRC"> '
        '<label><input type="checkbox" id="flagged"> flagged only</label>'
        f'<select id="flag"><option value="">any flag</option>{options}</select>'
        '<span id="shown" class="dim"></span>'
        "</header>"
        f"{grouped_tracks(entries)}"
        f"</main>{panel}</div>"
        f"<script>{SCRIPT}</script></html>"
    )


# ---------- Files ----------


def read_log(path: str) -> list[dict]:
    with open(path, encoding="utf-8") as log:
        return [json.loads(line) for line in log if line.strip()]


def read_stats(path: str) -> dict | None:
    """Job and download counts, read without touching the database. None if there is none."""
    if not Path(path).exists():
        return None
    uri = f"{Path(path).resolve().as_uri()}?mode=ro"
    with closing(sqlite3.connect(uri, uri=True)) as conn:
        return {
            "at": utcnow(),
            "jobs": dict(conn.execute(JOB_STATES).fetchall()),
            "candidates": dict(conn.execute(CANDIDATE_STATUSES).fetchall()),
            "failures": conn.execute(FAILURE_REASONS).fetchall(),
            "failed_download_jobs": conn.execute(FAILED_DOWNLOAD_JOBS).fetchone(),
            "no_match_after_failure": conn.execute(NO_MATCH_AFTER_FAILURE).fetchone()[0],
        }


def main() -> None:
    parser = argparse.ArgumentParser(description="Write the search log as a web page")
    parser.add_argument("--log", default=LOG_PATH)
    parser.add_argument("--out", default=OUT_PATH)
    parser.add_argument("--db", default=DB_PATH, help="for the dashboard")
    args = parser.parse_args()
    Path(args.out).write_text(page(read_log(args.log), read_stats(args.db)), encoding="utf-8")
    print(f"Wrote {args.out}")


if __name__ == "__main__":
    main()
