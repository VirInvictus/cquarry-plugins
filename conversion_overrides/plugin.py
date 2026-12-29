"""audit_conversion_overrides: list books with manual Calibre conversion recipes.

Calibre stores per-book conversion overrides in the `conversion_options` table
as pickled recipe blobs. This audit reads them through cquarry's extractor,
which deliberately never unpickles: a blob's presence and size are enough to
know a book has drifted from default conversion, which is the question this
tool answers.

Read-only. Exit codes:
    0 = no overrides (or none after filtering)
    1 = overrides found (ids listed; pipe into your repair workflow)
    2 = setup error

Usage:
    cquarry plugin run --library METADATA_DB conversion_overrides scan [--quiet]
"""

import argparse
import json
import sys
from pathlib import Path

from vir_tui import core as ui


def scan(context, argv: list[str]) -> int:
    parser = argparse.ArgumentParser(
        prog="cquarry plugin run conversion_overrides scan",
        allow_abbrev=False,
        description="List books carrying manual conversion overrides.",
    )
    from cquarry.search import ParseException

    scope = parser.add_mutually_exclusive_group()
    scope.add_argument(
        "--ids", "--id", action="append", help="comma-separated book IDs"
    )
    scope.add_argument("--search", help="Calibre search expression")
    parser.add_argument("--format", choices=("text", "json"), default="text")
    parser.add_argument("--quiet", action="store_true", help="print only the book ids")
    parser.add_argument(
        "--json", type=Path, metavar="FILE", help="also write the JSON report"
    )
    args = parser.parse_args(argv)
    if args.ids is not None:
        args.ids = ",".join(args.ids)
    if args.json:
        try:
            path = args.json.expanduser()
            library = context.library_dir.resolve()
            if any(
                target.is_relative_to(library)
                for target in (path.resolve(), path.parent.resolve() / path.name)
            ):
                raise ValueError("report destination is inside the library")
            # The host's usability check: directory targets, the nearest existing
            # ancestor, writability, /dev/null (#227).
            from cquarry_cli.output import validate_output_file

            validate_output_file(str(path), context.db_path, create_parent=False)
        except (OSError, ValueError) as exc:
            print(f"ERROR: {exc}", file=sys.stderr)
            return 2

    db = context.db
    try:
        if args.search is not None:
            if not args.search.strip():
                raise ValueError("--search must not be blank")
            selected = db.search(args.search)
        elif args.ids is not None:
            selected = {
                int(book_id) for book_id in args.ids.split(",") if book_id.strip()
            }
            if not selected:
                # An explicitly blank selector refuses (#217); omitting the
                # flag still means the whole library.
                raise ValueError("--ids must not be blank")
        else:
            selected = None
    except (ValueError, ParseException) as exc:
        selector = "--search" if args.search is not None else "--ids"
        print(f"ERROR: invalid {selector}: {exc}", file=sys.stderr)
        return 2
    profiles = [
        row
        for row in db.get_conversion_profiles()
        if selected is None or row["book"] in selected
    ]
    book_ids = sorted({row["book"] for row in profiles})
    if args.format == "json" or args.json:
        overrides = [
            {key: row[key] for key in ("book", "format", "data_size")}
            for row in profiles
        ]
        report = json.dumps(
            {"book_count": len(book_ids), "overrides": overrides}, indent=2
        )
        if args.json:
            try:
                with context.open_output(args.json) as (stream, _):
                    print(report, file=stream)
            except (OSError, ValueError) as exc:
                print(f"ERROR: {exc}", file=sys.stderr)
                return 2
        if args.format == "json":
            print(report)
            return int(bool(profiles))

    if not profiles:
        if not args.quiet:
            print("No manual conversion overrides found.")
        return 0

    if args.quiet:
        for book_id in book_ids:
            print(book_id)
        return 1

    titles = {book["id"]: book["title"] for book in context.db.get_all_books()}

    print(
        ui.color(
            f"Manual conversion overrides ({len(book_ids)} book(s), {len(profiles)} override row(s))",
            ui.BOLD + ui.YELLOW,
        )
        + "\n"
    )
    for row in profiles:
        title = titles.get(row["book"], "?")
        print(
            f"  #{row['book']} [{row['format']}] {title}"
            f" | recipe blob {row['data_size']} bytes"
        )
    print(
        "\nThe recipe blobs are Calibre pickles; open the book's conversion"
        " dialog in Calibre to inspect or clear them."
    )
    return 1


def register(context):
    return {"scan": scan}
