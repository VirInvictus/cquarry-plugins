"""Plan and apply upstream-style series renumbering without a GUI."""

import argparse
import contextlib
import json
import math
import os
import shutil
import subprocess
import sys
from datetime import datetime
from pathlib import Path
from tempfile import TemporaryDirectory

_SORT_TITLES = """
import json
import os
import sys
from calibre.utils.icu import sort_key
titles = json.load(sys.stdin)
keys = list(map(sort_key, titles))
with open(os.path.join(os.environ["CALIBRE_CONFIG_DIRECTORY"], "order.json"), "w", encoding="utf-8") as output:
    json.dump(sorted(range(len(titles)), key=keys.__getitem__), output)
"""


def _ordered(rows, order):
    if order == "input":
        return rows
    if order == "title":
        executable = shutil.which("calibre-debug")
        if not executable:
            raise ValueError("calibre-debug is required for Calibre title collation")
        with TemporaryDirectory(prefix="cquarry-icu-") as config:
            result = subprocess.run(
                [executable, "-c", _SORT_TITLES],
                input=json.dumps([row["title"] for row in rows]),
                capture_output=True,
                text=True,
                errors="replace",
                timeout=60,
                check=False,
                env={**os.environ, "CALIBRE_CONFIG_DIRECTORY": config},
            )
            if result.returncode:
                # calibre-debug can write the real error to stdout; take
                # the last nonblank line from either stream (count_pages'
                # pattern) so the diagnostic is never masked.
                details = [
                    lines[-1]
                    for stream in (result.stderr, result.stdout)
                    if (lines := (stream or "").strip().splitlines())
                ]
                raise ValueError("\n".join(details) or "Calibre title sort failed")
            order_path = Path(config) / "order.json"
            return [
                rows[index]
                for index in json.loads(order_path.read_text(encoding="utf-8"))
            ]
    if order == "pubdate":
        return sorted(rows, key=lambda row: (row.get("pubdate") or "")[:10])
    if order == "series":
        return sorted(
            rows,
            key=lambda row: (row["original_series"] or "", row["original_index"] or 0),
        )
    return sorted(
        rows, key=lambda row: (row["original_index"] or 0, row["original_series"] or "")
    )


def _input_rows(context, args):
    if args.plan:
        raw = json.loads(args.plan.expanduser().read_text(encoding="utf-8"))
        if not isinstance(raw, list):
            raise ValueError("the plan must contain an ordered JSON list")
        return raw
    if args.ids is not None:
        try:
            ids = dict.fromkeys(
                int(value)
                for token in args.ids
                for value in token.split(",")
                if value.strip()
            )
            return [{"id": book_id} for book_id in ids]
        except ValueError as exc:
            raise ValueError("--ids needs comma-separated book IDs") from exc
    if not args.search.strip():
        raise ValueError("--search must not be blank")
    from cquarry.search import ParseException

    try:
        return [{"id": book_id} for book_id in sorted(context.db.search(args.search))]
    except ParseException as exc:
        raise ValueError(f"invalid --search: {exc}") from exc


def _index_indent(index):
    return len(f"{index:.2f}".rstrip("0").split(".")[1])


def _prepare(context, options):
    raw = _input_rows(context, options)
    if not raw:
        raise ValueError("the selection contains no books")
    books = {row["id"]: row for row in context.db.get_all_books()}
    seen = set()
    rows = []
    label = options.column.lstrip("#") if options.column else None
    if options.column and not label:
        raise ValueError("--column needs a custom series label")
    if label:
        column = context.db.find_custom_column(f"#{label}")
        if column is None or column["datatype"] != "series" or not column["editable"]:
            raise ValueError(f"#{label} is not an editable custom series column")
        label = column["label"]
    for selection in raw:
        if not isinstance(selection, dict) or set(selection) - {
            "id",
            "title",
            "authors",
            "pubdate",
            "indent",
            "lock",
        }:
            raise ValueError(f"invalid plan row: {selection!r}")
        book_id = selection.get("id")
        book = None
        if book_id is not None:
            if type(book_id) is not int or book_id not in books or book_id in seen:
                raise ValueError(f"unknown or repeated book ID: {book_id!r}")
            book = books[book_id]
            seen.add(book_id)
        title = selection.get("title", (book or {}).get("title"))
        if not isinstance(title, str) or not title.strip():
            raise ValueError("each planned title must be a nonblank string")

        authors = selection.get("authors", [])
        if not isinstance(authors, list) or not all(
            isinstance(author, str) for author in authors
        ):
            raise ValueError("authors must be a list of strings")
        if book is not None and "authors" in selection:
            raise ValueError("the authors field is only for new books")

        date = selection.get("pubdate", (book or {}).get("pubdate"))
        if "pubdate" in selection and date is not None:
            if not isinstance(date, str):
                raise ValueError("publication dates must be ISO strings or null")
            datetime.fromisoformat(date)

        if book_id is None:
            original_series = original_index = None
        elif label:
            original_series = context.db.field(book_id, f"#{label}")
            original_index = context.db.field(book_id, f"#{label}_index")
        else:
            original_series, original_index = book["series"], book["series_index"]

        original_index = (
            float(original_index)
            if original_series and original_index is not None
            else None
        )
        if original_index is not None and not math.isfinite(original_index):
            raise ValueError(f"book {book_id} has a non-finite original index")
        inferred_indent = 0 if original_index is None else _index_indent(original_index)
        indent = selection.get("indent", inferred_indent)
        if type(indent) is not int or indent not in (0, 1, 2):
            raise ValueError("indent must be 0, 1, or 2")
        fixed = selection.get(
            "lock",
            "original"
            if options.lock_original and original_index is not None
            else None,
        )
        if fixed == "original":
            if original_index is None:
                raise ValueError(
                    "a row without a series index cannot lock its original index"
                )
            fixed = original_index
        if fixed is not None and (
            type(fixed) not in (int, float) or not math.isfinite(fixed)
        ):
            raise ValueError("lock must be a finite series index, original, or null")

        rows.append(
            {
                "id": book_id,
                "title": title,
                "authors": authors,
                "pubdate": date,
                "original_series": original_series,
                "original_index": original_index,
                "indent": indent,
                "lock": fixed,
                "set_title": book is not None and title != book["title"],
                "set_pubdate": "pubdate" in selection,
            }
        )
    return _ordered(rows, options.order), label


def _assign(rows, start, *, keep_first=False):
    index = start
    last_indent = 0
    for number, row in enumerate(rows):
        indent = row["indent"]
        if row["lock"] is not None:
            index = row["lock"]
        elif not number and keep_first:
            index = row["original_index"]
        elif indent >= last_indent:
            if indent or number:
                index += (1.0, 0.1, 0.01)[indent]
        else:
            # Advance from the displayed hundredths to the next coarser boundary.
            step = (100, 10)[indent]
            index = (round(rows[number - 1]["index"] * 100) // step + 1) * step / 100
        row["index"] = round(index, 2)
        row["valid"] = not number or row["index"] > rows[number - 1]["index"]
        last_indent = indent


def renumber(context, argv):
    parser = argparse.ArgumentParser(
        prog="cquarry plugin run manage_series renumber", allow_abbrev=False
    )
    targets = parser.add_mutually_exclusive_group(required=True)
    targets.add_argument(
        "--ids", "--id", action="append", help="comma-separated book IDs (repeatable)"
    )
    targets.add_argument("--search")
    targets.add_argument("--plan", type=Path)
    parser.add_argument("--series")
    parser.add_argument("--column", help="custom series column label")
    parser.add_argument("--start", type=float)
    parser.add_argument(
        "--order",
        choices=("input", "title", "pubdate", "series", "index"),
        default="input",
    )
    parser.add_argument("--lock-original", action="store_true")
    parser.add_argument("--allow-conflicts", action="store_true")
    parser.add_argument("--format", choices=("text", "json"), default="text")
    parser.add_argument(
        "--json", type=Path, metavar="FILE", help="also write the JSON report"
    )
    parser.add_argument(
        "--quiet", action="store_true", help="suppress progress and per-book detail"
    )
    args = parser.parse_args(argv)

    try:
        if args.json:
            path = args.json.expanduser()
            library = context.library_dir.resolve()
            if any(
                target.is_relative_to(library)
                for target in (path.resolve(), path.parent.resolve() / path.name)
            ):
                raise ValueError("report destination is inside the library")
            if args.plan and path.resolve() == args.plan.expanduser().resolve():
                raise ValueError("--json and --plan need different paths")
            resolved = path.resolve()
            if resolved.is_dir():
                raise ValueError(f"report destination is a directory: {resolved}")
            parent = path.parent.resolve()
            if parent.exists() and not parent.is_dir():
                raise ValueError(f"report parent is not a directory: {parent}")
        rows, label = _prepare(context, args)
        series = (
            args.series if args.series is not None else rows[0]["original_series"] or ""
        ).strip()
        if not series:
            raise ValueError("specify --series for books without an existing series")
        original = rows[0]["original_index"]
        start = args.start
        if start is None:
            start = int(original) if original is not None else 1
        if not math.isfinite(start):
            raise ValueError("--start must be finite")
        keep_first = (
            args.start is None
            and original is not None
            and rows[0]["indent"] == _index_indent(original)
        )
        _assign(rows, start, keep_first=keep_first)
    except (OSError, ValueError, subprocess.SubprocessError) as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return 2

    payload = {"series": series, "column": label, "books": rows}

    def _write_json_file() -> int:
        if not args.json:
            return 0
        try:
            with context.open_output(args.json) as (stream, _):
                json.dump(payload, stream, ensure_ascii=False)
                stream.write("\n")
            return 0
        except (OSError, ValueError) as exc:
            print(f"ERROR: {exc}", file=sys.stderr)
            return 2

    def _print_stdout_json() -> None:
        if args.format == "json":
            print(json.dumps(payload, ensure_ascii=False))

    if args.format != "json":
        # The human report is a plan display: it prints before any write,
        # like repair's preview. The JSON surfaces wait until they are
        # truthful (nothing applied, or the apply already succeeded).
        if args.quiet:
            n_conflicts = sum(not row["valid"] for row in rows)
            print(f"{len(rows)} book(s) in {series}, {n_conflicts} index conflict(s)")
        else:
            for row in rows:
                suffix = "" if row["valid"] else " [index conflict]"
                print(
                    f"{row['id'] or 'new'}  {series} #{row['index']:g}  {row['title']}{suffix}"
                )
    conflicts = not args.allow_conflicts and any(not row["valid"] for row in rows)
    if conflicts or context.dry_run:
        rc = _write_json_file()
        if rc:
            return rc
        _print_stdout_json()
        return 1 if conflicts else 0

    actions = []
    for row in rows:
        book_id = row["id"]
        if book_id is None:
            actions.append(
                context.plan.plan_create_series_book(
                    row["title"],
                    row["authors"],
                    series,
                    row["index"],
                    label=label,
                    pubdate=row["pubdate"],
                )
            )
            continue
        if row["set_title"]:
            actions.append(context.plan.plan_set_title(book_id, row["title"]))
        if row["set_pubdate"]:
            actions.append(
                context.plan.plan_set_pubdate(book_id, row["pubdate"])
                if row["pubdate"]
                else context.plan.plan_clear_pubdate(book_id)
            )
        same_series = row.get("original_series") == series
        if same_series and row["original_index"] == row["index"]:
            continue
        if label:
            actions.append(
                context.plan.plan_set_custom_series(
                    book_id, label, series, row["index"]
                )
            )
        elif same_series and row["original_index"] is not None:
            # The series is unchanged; only the index moves.
            actions.append(context.plan.plan_set_series_index(book_id, row["index"]))
        else:
            actions.append(context.plan.plan_set_series(book_id, series, row["index"]))

    if not actions:
        rc = _write_json_file()
        if rc:
            return rc
        _print_stdout_json()
        return 0
    output = (
        contextlib.redirect_stdout(sys.stderr)
        if args.format == "json"
        else contextlib.nullcontext()
    )
    with output:
        code = context.write.apply(
            context.db_path,
            actions,
            backup_dir=context.backup_dir,
            quiet=args.quiet or args.format == "json",
        )
    if code != 0:
        # The write gate failed: publishing the plan now would read as a
        # success report, so nothing is written or printed (#165).
        return code
    rc = _write_json_file()
    if rc:
        return rc
    _print_stdout_json()
    return 0


def register(context):
    return {"renumber": renumber}
