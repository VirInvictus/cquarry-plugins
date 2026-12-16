"""Shared selectors, report output and progress for Quality Check."""

from __future__ import annotations

import argparse
import sys


def _parse_args(parser: argparse.ArgumentParser, argv: list[str]):
    """Strict argparse wrapper: exits 2 on bad flags/typos, 0 on --help."""
    try:
        return parser.parse_args(argv), None
    except SystemExit as exc:
        code = int(exc.code) if isinstance(exc.code, int) else 2
        return None, code


def _add_report_options(parser):
    destination = parser.add_mutually_exclusive_group()
    destination.add_argument(
        "--output", metavar="PATH", help="write the report to a file"
    )
    destination.add_argument(
        "--page", action="store_true", help="page the interactive text report"
    )


def _emit_report(context, args, report: str, *, title: str) -> int:
    if args.page:
        context.page(title, report)
        return 0
    try:
        with context.open_output(args.output) as (stream, _path):
            print(report, file=stream)
    except (ValueError, OSError) as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return 2
    return 0


def _progress_books(context, book_ids, title: str, *, quiet: bool):
    with context.progress(len(book_ids), title, quiet=quiet) as bar:
        for book_id in book_ids:
            yield book_id
            bar.update(1)


def _scope(context, args, db, books_by_id=None):
    if getattr(args, "ids", None):
        return set(_parse_ids(args.ids))
    if getattr(args, "search", None):
        return set(db.search(args.search))
    if books_by_id is not None:
        return set(books_by_id)
    return set(db.all_ids())


def _parse_ids(raw):
    return [int(p.strip()) for p in raw.split(",") if p.strip()]
