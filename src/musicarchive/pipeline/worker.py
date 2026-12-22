"""Command line entry point: ingest liked songs, then resolve them."""

import argparse
import os
import socket

from ..ingesters.spotify import retrieve_sp_client
from ..resolver.musicbrainz import configure
from ..sql.db import connect
from .ingest import sync_liked
from .resolve import resolve


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Ingest liked songs and resolve them")
    parser.add_argument("command", nargs="?", choices=["all", "ingest", "resolve"], default="all")
    parser.add_argument("--db", default="archive.db")
    parser.add_argument("--full", action="store_true", help="ingest: re-read every liked song")
    parser.add_argument("--limit", type=int, help="resolve: only the newest N unresolved tracks")
    parser.add_argument(
        "--dry-run", action="store_true", help="skip ingest; resolve without saving"
    )
    args = parser.parse_args()
    if args.command == "ingest" and args.dry_run:
        parser.error("ingest has no dry run")
    return args


def main() -> None:
    args = parse_args()
    resolving = args.command != "ingest"
    if resolving:
        contact = os.environ.get("MB_CONTACT")
        if not contact:
            raise RuntimeError("set MB_CONTACT to a contact address for the MusicBrainz User-Agent")
        configure(contact)
        socket.setdefaulttimeout(30)

    conn = connect(args.db)
    if args.command != "resolve" and not args.dry_run:
        print(sync_liked(conn, retrieve_sp_client(), full=args.full))
    if resolving:
        print(resolve(conn, args.limit, args.dry_run))


if __name__ == "__main__":
    main()
