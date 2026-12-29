"""Command line entry point: ingest liked songs, resolve them, then acquire them."""

import argparse
import os
import socket

from ..ingesters.spotify import retrieve_sp_client
from ..providers import soulseek
from ..resolver.musicbrainz import configure
from ..sql.db import connect
from .acquire import acquire
from .display import summary
from .ingest import sync_liked
from .resolve import resolve


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Ingest, resolve and acquire liked songs")
    commands = ["all", "ingest", "resolve", "acquire"]  # "all" never downloads
    parser.add_argument("command", nargs="?", choices=commands, default="all")
    parser.add_argument("--db", default="archive.db")
    parser.add_argument("--full", action="store_true", help="ingest: re-read every liked song")
    parser.add_argument("--limit", type=int, help="resolve/acquire: only the newest N")
    parser.add_argument(
        "--search-only", action="store_true", help="acquire: rank candidates, download nothing"
    )
    parser.add_argument(
        "--dry-run", action="store_true", help="skip ingest; resolve without saving"
    )
    args = parser.parse_args()
    if args.command in ("ingest", "acquire") and args.dry_run:
        parser.error(f"{args.command} has no dry run")
    return args


def main() -> None:
    args = parse_args()
    resolving = args.command in ("all", "resolve")
    if resolving:
        contact = os.environ.get("MB_CONTACT")
        if not contact:
            raise RuntimeError("set MB_CONTACT to a contact address for the MusicBrainz User-Agent")
        configure(contact)
        socket.setdefaulttimeout(30)
    if args.command == "acquire" and not os.environ.get("SLSKD_API_KEY"):
        raise RuntimeError("set SLSKD_API_KEY to an slskd API key")

    conn = connect(args.db)
    if args.command == "acquire":
        host = os.environ.get("SLSKD_HOST", "http://localhost:5030")
        client = soulseek.connect(host, os.environ["SLSKD_API_KEY"])
        try:
            print(summary(acquire(conn, client, args.limit, args.search_only)))
        except KeyboardInterrupt:
            raise SystemExit("\nStopped. Run acquire again to carry on.") from None
    if args.command in ("all", "ingest") and not args.dry_run:
        print(sync_liked(conn, retrieve_sp_client(), full=args.full))
    if resolving:
        print(resolve(conn, args.limit, args.dry_run))


if __name__ == "__main__":
    main()
