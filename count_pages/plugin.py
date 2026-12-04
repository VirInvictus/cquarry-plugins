"""CLI adapter for the pinned upstream Count Pages calculation engine."""

import argparse
import contextlib
import json
import os
import re
import shutil
import subprocess
import sys
from pathlib import Path
from tempfile import TemporaryDirectory
from urllib.parse import quote

ALGORITHMS = ("paragraphs", "viewer", "ade", "chars")
METRICS = ("pages", "words", "ease", "grade", "fog")
SOURCES = {
    "goodreads": (
        "goodreads",
        "https://www.goodreads.com/book/show/{}.xml",
        r'"numPages"\s*:\s*(\d+)',
    ),
    "lubimyczytac.pl": (
        "lubimyczytac",
        "https://lubimyczytac.pl/ksiazka/{}/ksiazka",
        r'<span[^>]*class=["\'][^"\']*book-pages[^"\']*["\'][^>]*>\s*(\d+)',
    ),
    "skoob": ("skoob", "https://www.skoob.com.br/livro/{}", r"ginas:\s*(\d+)"),
    "databazeknih.cz": (
        "databazeknih",
        "https://www.databazeknih.cz/book-detail-more-info/{}",
        r'<span[^>]*itemprop=["\']numberOfPages["\'][^>]*>\s*(\d+)',
    ),
    "cbdb.cz": (
        "cbdb",
        "https://www.cbdb.cz/kniha-{}",
        r'<span[^>]*itemprop=["\']numberOfPages["\'][^>]*>\s*(\d+)',
    ),
    "babelio.com": (
        "babelio_id",
        "https://www.babelio.com/livres/{}",
        r"livre_refs[^>]*>[^<]*?\b(\d+)\s+pages",
    ),
}
FORMATS = (
    "EPUB",
    "AZW3",
    "MOBI",
    "LIT",
    "PRC",
    "FB2",
    "HTML",
    "HTM",
    "XHTM",
    "SHTML",
    "XHTML",
    "ZIP",
    "DOCX",
    "ODT",
    "RTF",
    "PDF",
    "TXT",
    "DJVU",
    "LRF",
    "OPF",
    "HTMLZ",
    "FBZ",
    "KEPUB",
    "UPDB",
    "CBC",
    "PML",
    "SNB",
    "RAR",
    "PMLZ",
    "DJV",
    "POBI",
    "RB",
    "MD",
    "TXTZ",
    "DOCM",
    "SHTM",
    "TCR",
    "TEXTILE",
    "TEXT",
    "CB7",
    "DOWNLOADED_RECIPE",
    "CHM",
    "CBZ",
    "AZW",
    "CBR",
    "AZW4",
    "MARKDOWN",
    "PDB",
    "RECIPE",
)


def _parser(verb):
    parser = argparse.ArgumentParser(
        prog=f"cquarry plugin run count_pages {verb}", allow_abbrev=False
    )
    selection = parser.add_mutually_exclusive_group()
    selection.add_argument("--ids", help="comma-separated book IDs")
    selection.add_argument("--search", help="Calibre search expression")
    parser.add_argument("--format", choices=("text", "json"), default="text")
    parser.add_argument("--column", action="append", default=[], metavar="METRIC=LABEL")
    parser.add_argument("--native-pages", action="store_true")
    return parser


def _selection(context, args):
    if args.ids is not None:
        try:
            ids = {int(item.strip()) for item in args.ids.split(",")}
        except ValueError as exc:
            raise ValueError("--ids needs a comma-separated list of integers") from exc
    elif args.search is not None:
        if not args.search.strip():
            raise ValueError("--search may not be blank")
        ids = context.db.search(args.search)
    else:
        ids = context.db.all_ids()
    return sorted(ids)


def _columns(raw):
    columns = {}
    for pair in raw:
        metric, equals, label = pair.partition("=")
        metric, label = metric.strip(), label.strip().lstrip("#")
        if not equals or metric not in METRICS or not label or metric in columns:
            raise ValueError(f"invalid or repeated --column {pair!r}")
        if label in columns.values():
            raise ValueError(f"column #{label} is mapped more than once")
        columns[metric] = label
    return columns


def _local_statistics(format_code, path, args, metrics):
    executable = shutil.which("calibre-debug")
    if executable is None:
        raise OSError("calibre-debug is required to estimate these statistics")
    worker = Path(__file__).with_name("calibre_worker.py")
    with TemporaryDirectory(prefix="cquarry-count-pages-") as tmp:
        request_path = Path(tmp) / "request.json"
        result_path = Path(tmp) / "result.json"
        request_path.write_text(
            json.dumps(
                {
                    "path": str(path),
                    "format": format_code,
                    "metrics": metrics,
                    "algorithm": ALGORITHMS.index(args.algorithm),
                    "chars": args.chars_per_page,
                    "icu": args.icu_words,
                    "model": str(args.readability_model)
                    if args.readability_model
                    else None,
                }
            ),
            encoding="utf-8",
        )
        result = subprocess.run(
            [executable, "-e", str(worker), "--", str(request_path), str(result_path)],
            capture_output=True,
            text=True,
            errors="replace",
            timeout=600,
            check=False,
            env={
                **os.environ,
                "CALIBRE_CONFIG_DIRECTORY": str(Path(tmp) / "config"),
                "PYTHONDONTWRITEBYTECODE": "1",
            },
        )
        if result.returncode or not result_path.is_file():
            details = (result.stderr or result.stdout).splitlines()
            raise ValueError(
                details[-1] if details else "calibre-debug returned no statistics"
            )
        return json.loads(result_path.read_text(encoding="utf-8"))


def _download_pages(context, book, sources):
    for source in sources:
        key, template, pattern = SOURCES[source]
        identity = book["identifiers"].get(key)
        if not identity:
            continue
        if source == "databazeknih.cz":
            suffix = re.search(r"\d+$", identity)
            if not suffix:
                continue
            identity = suffix[0]
        try:
            payload = context.network.fetch_bytes(
                template.format(quote(identity, safe="")),
                timeout=20,
                max_bytes=12_000_000,
            )
        except OSError, ValueError:
            continue
        match = re.search(pattern, payload.decode("utf-8", errors="replace"), re.I)
        if match and int(match[1]) > 0:
            return int(match[1]), source
    return None, None


def _report(args, rows, count):
    if args.format == "json":
        print(json.dumps({"books": rows, "planned_actions": count}, ensure_ascii=False))
    else:
        for row in rows:
            print(
                f"#{row['id']} {row.get('title', '')}: {row.get('error') or row.get('metrics', '')}"
            )
        print(f"{len(rows)} book(s), {count} planned write(s)")


def _measure(context, argv, *, download):
    parser = _parser("download" if download else "estimate")
    parser.add_argument(
        "--metrics", default="pages", help="comma-separated pages,words,ease,grade,fog"
    )
    parser.add_argument("--algorithm", choices=ALGORITHMS, default="paragraphs")
    parser.add_argument("--chars-per-page", type=int, default=1500)
    parser.add_argument("--preferred-format", type=str.upper, choices=FORMATS)
    parser.add_argument("--input-order", help="comma-separated format priority")
    parser.add_argument(
        "--icu-words", action=argparse.BooleanOptionalAction, default=True
    )
    parser.add_argument("--readability-model", type=Path)
    parser.add_argument(
        "--overwrite", action=argparse.BooleanOptionalAction, default=True
    )
    parser.add_argument("--update-if-unchanged", action="store_true")
    if download:
        parser.add_argument("--source", action="append", choices=SOURCES)
        parser.add_argument("--all-sources", action="store_true")
    args = parser.parse_args(argv)

    metrics = list(dict.fromkeys(part.strip() for part in args.metrics.split(",")))
    if set(metrics) - set(METRICS) or args.chars_per_page < 1:
        parser.error("select known metrics and a positive chars-per-page value")
    if set(metrics) & {"ease", "grade", "fog"}:
        if args.readability_model is None:
            parser.error(
                "readability needs --readability-model from upstream Count Pages 1.15.3"
            )
        args.readability_model = args.readability_model.expanduser().resolve()
    columns = _columns(args.column)
    if not context.dry_run and (args.ids is None and args.search is None):
        parser.error("apply requires an explicit --ids or --search selection")

    rows = []
    actions = []
    priority = FORMATS
    if args.input_order is not None:
        priority = [name.strip().upper() for name in args.input_order.split(",")]
        if set(priority) - set(FORMATS):
            parser.error("--input-order contains an unsupported format")
    preferred = [args.preferred_format] if args.preferred_format else []
    formats_order = tuple(dict.fromkeys([*preferred, *priority, *FORMATS]))
    page_meta = context.db.get_page_metadata() if args.native_pages else {}
    books = {book["id"]: book for book in context.db.get_all_books()}
    for book_id in _selection(context, args):
        book = books.get(book_id)
        if book is None:
            rows.append({"id": book_id, "error": "unknown book"})
            continue
        row = {"id": book_id, "title": book["title"]}
        rows.append(row)
        paths = context.format_paths(book_id)
        fmt = next(
            (kind for kind in formats_order if kind in paths and paths[kind].is_file()),
            None,
        )
        values = {}
        local_metrics = metrics
        if download and "pages" in metrics:
            sources = args.source or (
                list(SOURCES) if args.all_sources else ["goodreads"]
            )
            value, source = _download_pages(context, book, sources)
            if value is not None:
                values["pages"] = value
                row["source"] = source
            else:
                row["error"] = "no page count found in the selected sources"
            local_metrics = [metric for metric in metrics if metric != "pages"]

        try:
            if not download and args.algorithm == "ade" and "pages" in local_metrics:
                if "EPUB" not in paths or not paths["EPUB"].is_file():
                    row["error"] = "the Adobe Digital Editions page count requires EPUB"
                    local_metrics = [
                        metric for metric in local_metrics if metric != "pages"
                    ]
                else:
                    fmt = "EPUB"
            if local_metrics:
                if not fmt:
                    raise ValueError("no supported format available")
                values.update(_local_statistics(fmt, paths[fmt], args, local_metrics))
                row["format"] = fmt
            row["metrics"] = values
        except (OSError, ValueError, subprocess.SubprocessError) as exc:
            row["error"] = str(exc)

        for metric, value in values.items():
            if value is None or value == 0:
                continue
            label = columns.get(metric)
            if label:
                current = context.db.field(book_id, f"#{label}")
                if (args.overwrite or current in (None, 0)) and (
                    args.update_if_unchanged or current != value
                ):
                    actions.append(context.plan.plan_set_column(book_id, label, value))
            if metric == "pages" and args.native_pages:
                current = page_meta.get(book_id, {}).get("pages")
                if (args.overwrite or current in (None, 0)) and (
                    args.update_if_unchanged or current != value
                ):
                    local_format = fmt if not download else ""
                    actions.append(
                        context.plan.plan_set_pages(
                            book_id,
                            int(value),
                            algorithm=ALGORITHMS.index(args.algorithm),
                            format=local_format or "",
                            format_size=paths[local_format].stat().st_size
                            if local_format
                            else 0,
                        )
                    )

    _report(args, rows, len(actions))
    if actions and not context.dry_run:
        output = (
            contextlib.redirect_stdout(sys.stderr)
            if args.format == "json"
            else contextlib.nullcontext()
        )
        with output:
            rc = context.write.apply(
                context.db_path,
                actions,
                backup_dir=context.backup_dir,
                quiet=args.format == "json",
            )
        if rc:
            return rc
    return int(any("error" in row for row in rows))


def estimate(context, argv):
    return _measure(context, argv, download=False)


def download(context, argv):
    return _measure(context, argv, download=True)


def totals(context, argv):
    args = _parser("totals").parse_args(argv)
    columns = _columns(args.column)
    ids = _selection(context, args)
    page_meta = context.db.get_page_metadata() if args.native_pages else {}
    result = {"selected": len(ids), "metrics": {}}
    for metric in METRICS:
        if metric in columns:
            values = [
                context.db.field(book_id, f"#{columns[metric]}") for book_id in ids
            ]
        elif metric == "pages" and args.native_pages:
            values = [page_meta.get(book_id, {}).get("pages") for book_id in ids]
        else:
            continue
        values = [value for value in values if isinstance(value, (int, float))]
        result["metrics"][metric] = {
            "count": len(values),
            "total": sum(values) if metric in ("pages", "words") else None,
            "average": sum(values) / len(values) if values else None,
            "min": min(values, default=None),
            "max": max(values, default=None),
        }
    if args.format == "json":
        print(json.dumps(result, indent=2))
    else:
        print(f"Selected: {len(ids)}")
        for metric, summary in result["metrics"].items():
            print(
                f"{metric}: {summary['count']} recorded, average {summary['average']}"
            )
            if summary["total"] is not None:
                print(f"  total: {summary['total']}")
    return 0


def register(context):
    return {"estimate": estimate, "download": download, "totals": totals}
