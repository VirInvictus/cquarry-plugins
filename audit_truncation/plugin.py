"""audit_truncation: cross-check Count Pages data against the real PDFs.

The Count Pages plugin records a page count per book in
``books_pages_link`` (cquarry's ``get_page_metadata``), and nothing
ever re-checks it. This audit reads the actual page count of every
PDF the plugin measured (poppler's ``pdfinfo``) and reports two
classes:

    page_count_mismatch  the real count disagrees with the plugin's by
                         more than --tolerance (default 20%): the file
                         was truncated, or replaced by a different
                         edition, after the scan
    stale_plugin_data    the row no longer describes the file: the
                         catalogued format_size drifted from the file's
                         actual size, the plugin itself flagged
                         needs_scan, or the file's mtime is newer than
                         the row's timestamp

False-positive note, on purpose: only PDF rows are cross-checked. The
plugin's EPUB "pages" are word-count ESTIMATES by design (its own
algorithms), so a disagreement there is the plugin working as built,
not a finding. A re-download legitimately changes both the real count
and the file: it still surfaces here, because a page-count change
without a re-scan is exactly the drift this tool exists to catch.

Read-only: metadata.db opens mode=ro through cquarry, pdfinfo reads
the files in place, nothing is written. Runtime: one pdfinfo call per
PDF row (thousands of rows = minutes); scope with --search/--ids for
interactive use. The EPUB truncated-tail half of this check belongs to
bindery's analyzers (recorded routing). Exit codes:
    0 = clean, 1 = findings, 2 = setup error

Usage:
    cquarry plugin run --library METADATA_DB audit_truncation scan
        [--search EXPR | --ids ID[,ID...]] [--tolerance 0.20] [--quiet]
        [--format {text,json}]
"""

import argparse
import json
import math
import subprocess
import shutil
import sys
from datetime import datetime, timezone
from pathlib import Path

TOLERANCE = 0.20


def real_pdf_pages(path: Path) -> int | None:
    try:
        out = subprocess.run(
            ["pdfinfo", str(path)],
            capture_output=True,
            text=True,
            errors="replace",
            timeout=60,
            check=True,
        )
    except OSError, subprocess.SubprocessError:
        return None
    for line in out.stdout.splitlines():
        if line.startswith("Pages:"):
            try:
                return int(line.split(":", 1)[1].strip())
            except ValueError:
                return None
    return None


def _parse_ts(value: str) -> datetime | None:
    if not value:
        return None
    text = value.strip().replace(" ", "T", 1)
    if text.endswith("Z"):
        text = text[:-1] + "+00:00"
    try:
        parsed = datetime.fromisoformat(text)
    except ValueError:
        return None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return parsed


def stale_reasons(meta: dict, fpath: Path) -> list[str]:
    """Why the row no longer describes the file (no mtime lies told)."""
    reasons = []
    if meta.get("needs_scan"):
        reasons.append("needs_scan flagged by the plugin")
    try:
        stat = fpath.stat()
    except OSError:
        return reasons
    actual_size = stat.st_size
    claimed_size = meta.get("format_size")
    if claimed_size is not None and actual_size != claimed_size:
        reasons.append(f"format_size {claimed_size} != file {actual_size}")
    ts = _parse_ts(meta.get("timestamp") or "")
    if ts is not None:
        mtime = datetime.fromtimestamp(stat.st_mtime, tz=timezone.utc)
        if mtime > ts:
            reasons.append("file modified after the scan")
    return reasons


def scan(context, argv: list[str]) -> int:
    parser = argparse.ArgumentParser(
        prog="cquarry plugin run audit_truncation scan",
        allow_abbrev=False,
        description="Cross-check Count Pages data against the real PDFs.",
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
        "--tolerance",
        type=float,
        default=TOLERANCE,
        help=f"max relative page-count disagreement (default: {TOLERANCE})",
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
    if not math.isfinite(args.tolerance) or args.tolerance < 0:
        print("ERROR: --tolerance must be a finite nonnegative number", file=sys.stderr)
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
    page_meta = db.get_page_metadata()
    titles = {
        b["id"]: (b["title"] or "", b["author_sort"] or "") for b in db.get_all_books()
    }
    # The page row carries no file path; resolve each PDF's path through
    # the bulk format read while the connection is open.
    formats_bulk = db.get_formats_bulk()
    pdf_paths: dict[int, Path] = {}
    for bid, meta in page_meta.items():
        if id_filter is not None and bid not in id_filter:
            continue
        if (meta.get("format") or "").upper() != "PDF":
            continue
        detail = formats_bulk.get(bid, {}).get("PDF")
        if detail and detail.get("path"):
            pdf_paths[bid] = Path(detail["path"])

    findings: list[dict] = []
    checked = 0
    skipped = 0
    if pdf_paths and shutil.which("pdfinfo") is None:
        # A missing Poppler tool is a setup refusal (#167), not a silent
        # "everything matches" with checked: 0 — compare compress_pdf,
        # modify_epub and manage_series, which fail cleanly with exit 2
        # when their required external tool is missing.
        print(
            "ERROR: pdfinfo is required to audit truncation (install Poppler)",
            file=sys.stderr,
        )
        return 2
    for bid, meta in sorted(page_meta.items()):
        if id_filter is not None and bid not in id_filter:
            continue
        if bid not in pdf_paths:
            if (meta.get("format") or "").upper() == "PDF":
                # A PDF catalog row the bulk read could not resolve
                # (empty name, unsafe directory) counts as a skip,
                # like a file missing on disk.
                skipped += 1
            continue
        pages_claimed = meta.get("pages")
        fpath = pdf_paths[bid]
        if not fpath.exists():
            skipped += 1
            continue
        real = real_pdf_pages(fpath)
        if real is None:
            skipped += 1
            continue
        checked += 1
        drift = (
            abs(real - pages_claimed) / max(real, 1) if pages_claimed is not None else 0
        )
        if drift > args.tolerance:
            findings.append(
                {
                    "book": bid,
                    "class": "page_count_mismatch",
                    "detail": f"claimed {pages_claimed}, real {real} "
                    f"({drift * 100:.0f}% off)",
                }
            )
        for reason in stale_reasons(meta, fpath):
            findings.append(
                {
                    "book": bid,
                    "class": "stale_plugin_data",
                    "detail": reason,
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
            f"Count Pages data matches the real PDFs ({checked} checked, "
            f"{skipped} skipped: missing files or unreadable PDFs)."
        )
        return 0

    print(
        f"{len(findings)} finding(s) across {checked} PDF page rows "
        f"({skipped} skipped):\n"
    )
    last_book = None
    for f in findings:
        if f["book"] != last_book:
            title, author = titles.get(f["book"], ("?", ""))
            print(f"  #{f['book']} {title} | {author}")
            last_book = f["book"]
        print(f"    [{f['class']}] {f['detail']}")
    print(
        "\nA mismatch means the file changed after the Count Pages "
        "scan: re-run the plugin, or treat the book as truncated."
    )
    return 1


def register(context):
    return {"scan": scan}
