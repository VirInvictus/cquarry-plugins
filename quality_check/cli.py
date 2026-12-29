"""Shared selectors, report output and progress for Quality Check."""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path


def _parse_args(context, parser: argparse.ArgumentParser, argv: list[str]):
    """Parse shared report options and reject invalid destinations up front."""
    parser.add_argument(
        "--json", type=Path, metavar="FILE", help="also write the JSON report"
    )
    parser.add_argument(
        "--quiet", action="store_true", help="suppress progress and detailed output"
    )
    try:
        args = parser.parse_args(argv)
    except SystemExit as exc:
        code = int(exc.code) if isinstance(exc.code, int) else 2
        return None, code
    if getattr(args, "ids", None) is not None:
        args.ids = ",".join(args.ids)
    if args.json:
        try:
            path = args.json.expanduser()
            resolved = path.resolve()
            library = context.library_dir.resolve()
            if resolved.is_relative_to(library) or (
                path.parent.resolve() / path.name
            ).is_relative_to(library):
                raise ValueError("report destination is inside the library")
            # The host's usability check: directory targets, the nearest
            # existing ancestor, writability, /dev/null (#227).
            from cquarry_cli.output import validate_output_file

            validate_output_file(str(path), context.db_path, create_parent=False)
            output = getattr(args, "output", None)
            if output and Path(output).expanduser().resolve() == resolved:
                raise ValueError("--json and --output need different paths")
        except (ValueError, OSError) as exc:
            print(f"ERROR: {exc}", file=sys.stderr)
            return None, 2
    return args, None


def _write_json_file(context, args, report: str) -> int:
    if not args.json:
        return 0
    try:
        with context.open_output(args.json) as (stream, _):
            print(report, file=stream)
    except (OSError, ValueError) as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return 2
    return 0


def _emit_json(context, args, payload, *, sort_keys=True) -> int:
    stdout = args.format == "json"
    if not args.json and not stdout:
        return 0
    report = json.dumps(payload, indent=1, sort_keys=sort_keys)
    code = _write_json_file(context, args, report)
    if not code and stdout:
        print(report)
    return code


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


def _scope(args, db) -> set[int] | None:
    if args.ids is not None:
        ids = set(_parse_ids(args.ids))
        if not ids:
            raise ValueError("name at least one book ID")
        return ids
    if args.search is not None:
        if not args.search.strip():
            raise ValueError("search may not be blank")
        return set(db.search(args.search))
    return None


def _parse_ids(raw):
    return [int(p.strip()) for p in raw.split(",") if p.strip()]
