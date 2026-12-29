"""CLI adapter for the pinned upstream Count Pages calculation engine."""

import argparse
import contextlib
import http.client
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
DOWNLOADED_ALGORITHM = -1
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
    selection.add_argument(
        "--ids", "--id", action="append", help="comma-separated book IDs (repeatable)"
    )
    selection.add_argument("--search", help="Calibre search expression")
    parser.add_argument("--format", choices=("text", "json"), default="text")
    parser.add_argument(
        "--json", type=Path, metavar="FILE", help="also write the JSON report"
    )
    parser.add_argument(
        "--quiet", action="store_true", help="suppress progress and per-book detail"
    )
    parser.add_argument("--column", action="append", default=[], metavar="METRIC=LABEL")
    parser.add_argument("--native-pages", action="store_true")
    return parser


def _selection(context, args):
    if args.ids is not None:
        try:
            ids = {
                int(item)
                for token in args.ids
                for item in token.split(",")
                if item.strip()
            }
            if not ids:
                raise ValueError("empty selection")
        except ValueError as exc:
            raise ValueError("--ids needs a comma-separated list of integers") from exc
    elif args.search is not None:
        if not args.search.strip():
            raise ValueError("--search may not be blank")
        from cquarry.search import ParseException

        try:
            ids = context.db.search(args.search)
        except ParseException as exc:
            raise ValueError(f"invalid --search: {exc}") from exc
    else:
        ids = context.db.all_ids()
    return sorted(ids)


def _columns(context, raw, *, writable=False):
    columns = {}
    labels = set()
    for pair in raw:
        metric, equals, label = pair.partition("=")
        metric, label = metric.strip(), label.strip().lstrip("#")
        if not equals or metric not in METRICS or not label or metric in columns:
            raise ValueError(f"invalid or repeated --column {pair!r}")
        column = context.db.find_custom_column(f"#{label}")
        if column is None:
            raise ValueError(f"unknown custom column #{label}")
        if writable:
            if not column["editable"] or column["datatype"] == "composite":
                raise ValueError(f"custom column #{label} is not editable")
            if column["datatype"] not in ("int", "float"):
                raise ValueError(f"custom column #{label} must be integer or float")
        if column["label"] in labels:
            raise ValueError(f"column #{label} is mapped more than once")
        labels.add(column["label"])
        columns[metric] = column
    return columns


def _local_statistics(jobs, args):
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
                    "jobs": jobs,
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
            timeout=600 * len(jobs),
            check=False,
            env={
                **os.environ,
                "CALIBRE_CONFIG_DIRECTORY": str(Path(tmp) / "config"),
                "PYTHONDONTWRITEBYTECODE": "1",
            },
        )
        if result.returncode or not result_path.is_file():
            details = [
                lines[-1]
                for stream in (result.stderr, result.stdout)
                if (lines := (stream or "").strip().splitlines())
            ]
            raise ValueError(
                "\n".join(details) or "calibre-debug returned no statistics"
            )
        results = json.loads(result_path.read_text(encoding="utf-8"))
        if not isinstance(results, list) or len(results) != len(jobs):
            raise ValueError("Calibre returned an incomplete statistics batch")
        return results


def _download_pages(context, book, sources):
    failures = []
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
        safe = "/" if source == "babelio.com" else ""
        try:
            payload = context.network.fetch_bytes(
                template.format(quote(identity, safe=safe)),
                timeout=20,
                max_bytes=12_000_000,
            )
            match = re.search(pattern, payload.decode("utf-8", errors="replace"), re.I)
            if match and (pages := int(match[1])) > 0:
                return pages, source, failures
        except PermissionError:
            # The host capability refusal (no "network" capability) is a
            # setup condition (#163): surface it immediately instead of
            # recording one failure string per provider per book.
            raise
        except (OSError, ValueError, http.client.HTTPException) as exc:
            failures.append(f"{source}: {exc}")
    return None, None, failures


def _check_report_destination(context, path) -> None:
    """Refuse an unusable report destination before any fetch, worker, or
    write runs (#207): a directory, a non-directory parent, and an
    unwritable parent are setup errors, and a destination inside the
    library is refused with it."""
    path = path.expanduser()
    resolved = path.resolve()
    library = context.library_dir.resolve()
    if any(
        target.is_relative_to(library)
        for target in (resolved, path.parent.resolve() / path.name)
    ):
        raise ValueError("report destination is inside the library")
    if resolved.is_dir():
        raise ValueError(f"report destination is a directory: {path}")
    if resolved.exists() and not resolved.is_file():
        # An existing non-regular destination (a device such as /dev/null)
        # accepts the report without a staged write into its parent.
        return
    ancestor = resolved.parent
    while not ancestor.exists():
        ancestor = ancestor.parent
    if not ancestor.is_dir():
        raise ValueError(
            f"the report destination sits under a non-directory: {ancestor}"
        )
    if not os.access(ancestor, os.W_OK):
        raise ValueError(
            f"the report destination's directory is not writable: {ancestor}"
        )


def _report(context, args, rows, count, *, applied, exit_code):
    payload = {
        "books": rows,
        "planned_actions": count,
        "applied": applied,
        "exit_code": exit_code,
    }
    if args.json:
        try:
            with context.open_output(args.json) as (stream, _):
                json.dump(payload, stream, ensure_ascii=False)
                stream.write("\n")
        except (OSError, ValueError) as exc:
            print(f"ERROR: {exc}", file=sys.stderr)
            return 2
    if args.format == "json":
        print(json.dumps(payload, ensure_ascii=False))
    else:
        for row in rows:
            if not args.quiet:
                print(
                    f"#{row['id']} {row.get('title', '')}: {row.get('error') or row.get('metrics', '')}"
                )
            elif "error" in row:
                print(f"ERROR: #{row['id']} {row['error']}", file=sys.stderr)
            for error in row.get("source_errors", ()):
                print(f"WARNING: #{row['id']} {error}", file=sys.stderr)
        print(f"{len(rows)} book(s), {count} planned write(s)")
    return 0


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
    if not context.dry_run and (args.ids is None and args.search is None):
        parser.error("apply requires an explicit --ids or --search selection")
    try:
        if args.json:
            _check_report_destination(context, args.json)
            if (
                args.readability_model
                and args.json.expanduser().resolve()
                == args.readability_model.expanduser().resolve()
            ):
                raise ValueError("--json and --readability-model need different paths")
        columns = _columns(context, args.column, writable=True)
        ids = _selection(context, args)
        if set(metrics) & {"ease", "grade", "fog"}:
            model = args.readability_model
            if model is None or not model.expanduser().is_file():
                raise ValueError(
                    "readability needs --readability-model pointing to a file "
                    "from upstream Count Pages 1.15.3"
                )
            args.readability_model = model.expanduser().resolve()
    except (OSError, ValueError) as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return 2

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
    jobs = []
    measurements = []
    download_count = download and "pages" in metrics
    requested_local = [m for m in metrics if not (download_count and m == "pages")]
    if requested_local and ids and shutil.which("calibre-debug") is None:
        # One clean refusal before the network fetches run (#163, #207):
        # never download for statistics the local worker cannot compute.
        print(
            "ERROR: calibre-debug is required to estimate these statistics",
            file=sys.stderr,
        )
        return 2
    for book_id in ids:
        book = books.get(book_id)
        if book is None:
            rows.append({"id": book_id, "error": "unknown book"})
            continue
        row = {"id": book_id, "title": book["title"]}
        rows.append(row)
        values = {}
        if download_count:
            sources = args.source or (
                list(SOURCES) if args.all_sources else ["goodreads"]
            )
            value, source, failures = _download_pages(context, book, sources)
            if failures:
                row["source_errors"] = failures
            if value is not None:
                values["pages"] = value
                row["metrics"] = values
                row["source"] = source
            else:
                row["error"] = "no page count found in the selected sources"
                if failures:
                    row["error"] += f" ({', '.join(failures)})"

        job_index = None
        fmt = None
        path = None
        local_metrics = requested_local
        if local_metrics:
            try:
                paths = context.format_paths(book_id)
            except ValueError as exc:
                # A malformed or symlinked format row is that book's
                # error, not a whole-sweep crash (#160): the row carries
                # it the same way an unknown book does.
                row["error"] = f"invalid catalogued format path ({exc})"
                continue
            fmt = next(
                (
                    kind
                    for kind in formats_order
                    if kind in paths and paths[kind].is_file()
                ),
                None,
            )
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
                    message = "no supported format available"
                    row["error"] = (
                        f"{row['error']}. {message}" if "error" in row else message
                    )
                    continue
                path = paths[fmt]
                job_index = len(jobs)
                jobs.append(
                    {"path": str(path), "format": fmt, "metrics": local_metrics}
                )
        measurements.append((row, values, fmt, path, job_index))

    statistics = []
    if jobs:
        try:
            statistics = _local_statistics(jobs, args)
        except OSError as exc:
            # A missing worker refuses the whole verb up front (#163):
            # one clean exit before any rows are reported, never a
            # per-row error string after all the fetches already ran.
            print(f"ERROR: {exc}", file=sys.stderr)
            return 2
        except (ValueError, subprocess.SubprocessError) as exc:
            statistics = [{"error": str(exc)}] * len(jobs)

    for row, values, fmt, path, job_index in measurements:
        book_id = row["id"]
        if job_index is not None:
            result = statistics[job_index]
            if "error" in result:
                message = result["error"]
                row["error"] = (
                    f"{row['error']}. {message}" if "error" in row else message
                )
                continue
            values.update(result["metrics"])
            row["format"] = fmt
            missing = [
                metric
                for metric in jobs[job_index]["metrics"]
                if values.get(metric) is None
            ]
            if missing:
                message = (
                    f"{fmt} did not provide requested metrics: {', '.join(missing)}"
                )
                row["error"] = (
                    f"{row['error']}. {message}" if "error" in row else message
                )
        row["metrics"] = values
        if "error" in row:
            continue
        local_format = (fmt or "") if not download else ""
        format_size = 0
        if args.native_pages and local_format and values.get("pages"):
            try:
                format_size = path.stat().st_size
            except OSError as exc:
                row["error"] = str(exc)
                continue

        for metric, value in values.items():
            is_count = metric in ("pages", "words")
            if value is None or (is_count and value <= 0):
                continue
            label = columns.get(metric, {}).get("label")
            if label:
                current = context.db.field(book_id, f"#{label}")
                missing = current is None or (is_count and current == 0)
                if (args.overwrite or missing) and (
                    args.update_if_unchanged or current != value
                ):
                    actions.append(context.plan.plan_set_column(book_id, label, value))
            if metric == "pages" and args.native_pages:
                metadata = page_meta.get(book_id, {})
                algorithm = (
                    DOWNLOADED_ALGORITHM
                    if download
                    else ALGORITHMS.index(args.algorithm)
                )
                new = (int(value), algorithm, local_format, format_size)
                old = tuple(
                    metadata.get(key)
                    for key in ("pages", "algorithm", "format", "format_size")
                )
                # A needs_scan flag survives a same-size format swap
                # (#163): the tuple comparison alone would see old == new
                # and leave the flag stuck for audit_truncation. The flag
                # counts as staleness whenever an update is otherwise
                # allowed, so --overwrite clears it.
                stale_flag = bool(metadata.get("needs_scan"))
                if (args.overwrite or old[0] in (None, 0)) and (
                    args.update_if_unchanged or old != new or stale_flag
                ):
                    actions.append(
                        context.plan.plan_set_pages(
                            book_id,
                            int(value),
                            algorithm=algorithm,
                            format=local_format,
                            format_size=format_size,
                        )
                    )

    failed = any("error" in row for row in rows)
    if failed:
        report_code = _report(context, args, rows, 0, applied=False, exit_code=1)
        return report_code or 1
    # The WriteGate apply runs BEFORE the report is emitted (#163): a
    # failed catalog write is reflected in the saved --json file and the
    # stdout payload, never reported as success after the fact.
    apply_code = 0
    if actions and not context.dry_run:
        output = (
            contextlib.redirect_stdout(sys.stderr)
            if args.format == "json"
            else contextlib.nullcontext()
        )
        with output:
            apply_code = context.write.apply(
                context.db_path,
                actions,
                backup_dir=context.backup_dir,
                quiet=args.quiet or args.format == "json",
            )
        if apply_code:
            # The count stays the plan's size; the exit code names the
            # failure, and applied stays false (#207).
            report_code = _report(
                context, args, rows, len(actions), applied=False, exit_code=apply_code
            )
            return report_code or apply_code
    applied = bool(actions) and not context.dry_run and apply_code == 0
    report_code = _report(
        context, args, rows, len(actions), applied=applied, exit_code=apply_code
    )
    return report_code or apply_code


def estimate(context, argv):
    return _measure(context, argv, download=False)


def download(context, argv):
    return _measure(context, argv, download=True)


def totals(context, argv):
    args = _parser("totals").parse_args(argv)
    try:
        if args.json:
            _check_report_destination(context, args.json)
        columns = _columns(context, args.column)
        ids = _selection(context, args)
    except (OSError, ValueError) as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return 2
    page_meta = context.db.get_page_metadata() if args.native_pages else {}
    result = {"selected": len(ids), "metrics": {}}
    for metric in METRICS:
        if metric in columns:
            column = columns[metric]
            values = (
                []
                if column["datatype"] == "bool"
                else [
                    context.db.field(book_id, f"#{column['label']}") for book_id in ids
                ]
            )
        elif metric == "pages" and args.native_pages:
            values = [page_meta.get(book_id, {}).get("pages") for book_id in ids]
        else:
            continue
        values = [
            value
            for value in values
            if isinstance(value, (int, float)) and not isinstance(value, bool)
        ]
        result["metrics"][metric] = {
            "count": len(values),
            "total": sum(values) if metric in ("pages", "words") else None,
            "average": sum(values) / len(values) if values else None,
            "min": min(values, default=None),
            "max": max(values, default=None),
        }
    if args.json:
        try:
            with context.open_output(args.json) as (stream, _):
                json.dump(result, stream, indent=2)
                stream.write("\n")
        except (OSError, ValueError) as exc:
            print(f"ERROR: {exc}", file=sys.stderr)
            return 2
    if args.format == "json":
        print(json.dumps(result, indent=2))
    elif args.quiet:
        summaries = [f"Selected: {len(ids)}"]
        for metric, summary in result["metrics"].items():
            detail = (
                f"{metric}: {summary['count']} recorded, average {summary['average']}"
            )
            if summary["total"] is not None:
                detail += f", total {summary['total']}"
            summaries.append(detail)
        print(" | ".join(summaries))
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
