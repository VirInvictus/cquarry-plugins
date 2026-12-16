"""Argument and report helpers shared by the duplicate verbs."""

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


def _emit_search_report(context, args, report: str) -> int:
    if args.page:
        context.page("find_duplicates search", report)
        return 0
    try:
        with context.open_output(args.output) as (stream, _path):
            print(report, file=stream)
    except (ValueError, OSError) as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return 2
    return 0


def _parse_ids(raw: str) -> list[int]:
    return [int(p.strip()) for p in raw.split(",") if p.strip()]


def _targets(context, args, db):
    if args.ids:
        return set(_parse_ids(args.ids))
    if args.search:
        return set(db.search(args.search))
    return set(db.all_ids())
