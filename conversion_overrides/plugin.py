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


try:
    from vir_tui import core as ui
except ImportError:  # standalone fallback without vir-tui

    class _FallbackUI:
        BOLD = YELLOW = ""

        @staticmethod
        def color(text: str, _code: str = "") -> str:
            return text

    ui = _FallbackUI()


def _paint(text: str, code: str) -> str:
    return ui.color(text, code)


def scan(context, argv: list[str]) -> int:
    parser = argparse.ArgumentParser(
        prog="cquarry plugin run conversion_overrides scan",
        allow_abbrev=False,
        description="List books carrying manual conversion overrides.",
    )
    from cquarry.search import ParseException

    scope = parser.add_mutually_exclusive_group()
    scope.add_argument("--ids", help="comma-separated book IDs")
    scope.add_argument("--search", help="Calibre search expression")
    parser.add_argument("--format", choices=("text", "json"), default="text")
    parser.add_argument("--quiet", action="store_true", help="print only the book ids")
    args = parser.parse_args(argv)

    db = context.db
    try:
        if args.search is not None:
            selected = db.search(args.search)
        elif args.ids is not None:
            selected = {
                int(book_id) for book_id in args.ids.split(",") if book_id.strip()
            }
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
    if args.format == "json":
        overrides = [
            {key: row[key] for key in ("book", "format", "data_size")}
            for row in profiles
        ]
        print(
            json.dumps({"book_count": len(book_ids), "overrides": overrides}, indent=2)
        )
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
        _paint(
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
