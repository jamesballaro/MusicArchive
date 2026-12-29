"""Append what each search returned to a JSONL file. searchview.py displays it."""

import json
from dataclasses import asdict

from ..models import Candidate, Search
from ..sql.db import utcnow

LOG_PATH = "searches.jsonl"  # one JSON object per query attempt


def search_record(search: Search, found: tuple[Candidate, ...]) -> dict:
    return {
        "at": utcnow(),
        "job_id": search.job_id,
        "attempt": search.attempt,
        "query": search.target.queries[search.attempt],
        "target": asdict(search.target),
        "found": [asdict(c) for c in found],
    }


def append_record(record: dict, path: str = LOG_PATH) -> None:
    with open(path, "a", encoding="utf-8") as log:
        log.write(json.dumps(record) + "\n")
