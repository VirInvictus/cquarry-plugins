"""audit_cover_aspect: flag covers whose width/height ratio is unusual.

Book covers are overwhelmingly portrait, near 2:3 (a w/h ratio around
0.66). This audit sizes every catalogued cover through cquarry's
header-only image readers (no image library, no full decode) and
reports two advisory bands:

    cover_aspect_narrow  w/h below --low (default 0.55): a spine scan,
                         a badly cropped strip, or a rotated image
    cover_aspect_wide    w/h above --high (default 0.80): landscape or
                         square art

False-positive note, on purpose: legitimate landscape and square art
exists (art books, comics omnibuses, board-game boxes, manga wide
editions). Both classes are advisory; the audit surfaces the
distribution, the operator judges. Covers the DB records but the disk
lacks, and covers whose file is unreadable, are other audits' classes
(find_missing_cover_files) and are skipped here, not double-reported.

Read-only: metadata.db opens mode=ro through cquarry, cover files are
read header-only, nothing is written. Exit codes:
    0 = no covers outside the bands
    1 = findings (advisory)
    2 = setup error

Usage:
    cquarry plugin run --library METADATA_DB audit_cover_aspect scan
        [--search EXPR | --ids ID[,ID...]] [--low 0.55] [--high 0.80]
        [--quiet] [--format {text,json}]
"""

import argparse
import json
import math
import sys
from pathlib import Path

LOW_BAND = 0.55
HIGH_BAND = 0.80


def scan(context, argv: list[str]) -> int:
    parser = argparse.ArgumentParser(
        prog="cquarry plugin run audit_cover_aspect scan",
        allow_abbrev=False,
        description="Flag covers with unusual width/height ratios.",
    )
    scope = parser.add_mutually_exclusive_group()
    scope.add_argument(
        "--search",
        default=None,
        metavar="EXPR",
        help="check only the books matching a Calibre search expression",
    )
    scope.add_argument(
        "--ids",
        "--id",
        action="append",
        default=None,
        metavar="ID[,ID...]",
        help="check only these ids",
    )
    parser.add_argument(
        "--low",
        type=float,
        default=LOW_BAND,
        help=f"narrow-band threshold (default: {LOW_BAND})",
    )
    parser.add_argument(
        "--high",
        type=float,
        default=HIGH_BAND,
        help=f"wide-band threshold (default: {HIGH_BAND})",
    )
    parser.add_argument("--quiet", action="store_true", help="print only the book ids")
    parser.add_argument(
        "--format", choices=("text", "json"), default="text", dest="fmt"
    )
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
    if not (
        math.isfinite(args.low)
        and math.isfinite(args.high)
        and 0 <= args.low <= args.high
    ):
        print(
            "ERROR: --low and --high must be finite nonnegative ratios with --low <= --high",
            file=sys.stderr,
        )
        return 2

    id_filter: set[int] | None = None
    if args.ids is not None:
        id_filter = set()
        for part in args.ids.split(","):
            part = part.strip()
            if part:
                try:
                    id_filter.add(int(part))
                except ValueError:
                    print(f"ERROR: invalid id {part!r}.", file=sys.stderr)
                    return 2
        if not id_filter:
            # An explicitly blank selector refuses (#217); omitting the flag
            # still means the whole library.
            print("ERROR: --ids must not be blank.", file=sys.stderr)
            return 2

    from cquarry.helpers import get_image_size

    findings: list[dict] = []
    checked = 0
    skipped = 0
    db = context.db
    if args.search is not None:
        try:
            if not args.search.strip():
                raise ValueError("--search must not be blank")
            id_filter = set(db.search(args.search))
        except Exception as e:
            print(
                f"ERROR: could not parse the search expression: {e}",
                file=sys.stderr,
            )
            return 2
    for b in db.get_all_books():
        bid = b["id"]
        if id_filter is not None and bid not in id_filter:
            continue
        if not b["has_cover"]:
            continue
        try:
            cover = db.get_cover_path(bid)
        except ValueError:
            # The engine rejects invalid catalogue paths before opening a cover.
            skipped += 1
            continue
        if not cover:
            skipped += 1
            continue
        size = get_image_size(cover)
        if not size or min(size) <= 0:
            skipped += 1
            continue
        width, height = size
        checked += 1
        ratio = width / height
        if ratio < args.low:
            cls = "cover_aspect_narrow"
        elif ratio > args.high:
            cls = "cover_aspect_wide"
        else:
            continue
        findings.append(
            {
                "book": bid,
                "class": cls,
                "width": width,
                "height": height,
                "ratio": round(ratio, 3),
                "title": b["title"] or "",
            }
        )

    if args.fmt == "json" or args.json:
        report = json.dumps(
            {"findings": findings, "checked": checked, "skipped": skipped}, indent=2
        )
        if args.json:
            try:
                with context.open_output(args.json) as (stream, _):
                    print(report, file=stream)
            except (OSError, ValueError) as exc:
                print(f"ERROR: {exc}", file=sys.stderr)
                return 2
        if args.fmt == "json":
            print(report)
            return 1 if findings else 0

    if args.quiet:
        for book_id in sorted({row["book"] for row in findings}):
            print(book_id)
        return int(bool(findings))

    if not findings:
        print(
            f"All {checked} catalogued cover(s) sit inside the "
            f"{args.low}-{args.high} ratio bands ({skipped} skipped: "
            "missing or unreadable files)."
        )
        return 0

    print(
        f"{len(findings)} cover(s) outside the ratio bands "
        f"({checked} checked, {skipped} skipped):\n"
    )
    for f in findings:
        print(
            f"  #{f['book']} {f['title']}  {f['width']}x{f['height']}  "
            f"ratio {f['ratio']}  [{f['class']}]"
        )
    print(
        "\nAdvisory: legitimate landscape and square art exists; "
        "narrow hits are usually spine scans or bad crops."
    )
    return 1


def register(context):
    return {"scan": scan}
