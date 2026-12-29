"""Match a book list against the library, and update or add books from it."""

import argparse
import contextlib
import csv
import json
import os
import sys
from pathlib import Path

from . import lists
from .matching import Matcher, same_book_key
from .updates import Updater, ValueProblem

STATUSES = ("matched", "ambiguous", "missing")


def _check_report_path(context, path, source):
    library = context.library_dir.resolve()
    path = path.expanduser()
    if any(
        target.is_relative_to(library)
        for target in (path.resolve(), path.parent.resolve() / path.name)
    ):
        raise ValueError("report destination is inside the library")
    if path.resolve() == source.expanduser().resolve():
        raise ValueError("--json and --input need different paths")
    resolved = path.resolve()
    if resolved.is_dir():
        raise ValueError(f"report destination is a directory: {resolved}")
    if resolved.exists() and not resolved.is_file():
        return  # a device is written through directly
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


def _parser(verb, description):
    parser = argparse.ArgumentParser(
        prog=f"cquarry plugin run import_list {verb}",
        allow_abbrev=False,
        description=description,
    )
    source = parser.add_argument_group("the list")
    source.add_argument("--input", type=Path, required=True, metavar="FILE")
    source.add_argument(
        "--input-format",
        choices=("csv", "tsv", "json", "text"),
        help="default: from the file name",
    )
    source.add_argument(
        "--map",
        action="append",
        metavar="FIELD=COLUMN",
        help="take a field from this column name or number (repeatable)",
    )
    source.add_argument("--delimiter", metavar="CHAR", help='one character, or "tab"')
    source.add_argument("--encoding", default="utf-8", help="default: utf-8")
    source.add_argument(
        "--no-header", action="store_true", help="the first row is already a book"
    )
    source.add_argument(
        "--no-quotes", action="store_true", help="treat quote marks as plain text"
    )
    source.add_argument(
        "--text-layout",
        choices=tuple(lists.LAYOUTS),
        default="title",
        help="how each line of a text list is written",
    )
    source.add_argument(
        "--text-pattern",
        metavar="REGEX",
        help="named groups for each line of a text list, such as (?P<title>.*)",
    )
    source.add_argument(
        "--no-tidy", action="store_true", help="keep titles and authors as written"
    )
    source.add_argument(
        "--reverse", action="store_true", help="process the list from its end"
    )
    matching = parser.add_argument_group("matching")
    matching.add_argument(
        "--match-mode",
        choices=("isbn-then-title", "isbn", "titleauthor", "identifier"),
        default="isbn-then-title",
    )
    matching.add_argument(
        "--id-type", metavar="TYPE", help="for --match-mode identifier; uuid also works"
    )
    matching.add_argument(
        "--choose",
        action="append",
        metavar="ROW=BOOKID",
        help='settle one row yourself; "ROW=none" marks it missing (repeatable)',
    )
    parser.add_argument(
        "--json", type=Path, metavar="FILE", help="also write the JSON report"
    )
    parser.add_argument("--quiet", action="store_true", help="print only the totals")
    return parser


def _prepare(context, args):
    """Read the list and settle every row: (books by id, results)."""
    if args.json:
        _check_report_path(context, args.json, args.input)
    path = args.input.expanduser()
    args.kind = args.input_format or lists.FORMATS.get(path.suffix.lower())
    if args.kind is None:
        raise ValueError(f"cannot tell the format of {path.name}; use --input-format")
    if args.delimiter is not None:
        args.delimiter = {"tab": "\t", "\\t": "\t"}.get(args.delimiter, args.delimiter)
        if len(args.delimiter) != 1 or args.delimiter in '\r\n"':
            raise ValueError('--delimiter needs one character, or "tab"')
    if args.no_header and not args.map:
        raise ValueError("--no-header needs --map with column numbers")
    if (args.match_mode == "identifier") != (args.id_type is not None):
        raise ValueError("--match-mode identifier and --id-type need each other")
    if args.id_type is not None and not args.id_type.strip():
        raise ValueError("--id-type may not be blank")
    if args.text_pattern is not None and not args.text_pattern.strip():
        raise ValueError("--text-pattern may not be blank")
    args.mapping = lists.parse_map(args.map)
    id_type = (args.id_type or "isbn").strip().lower()
    rows = lists.read(path, args)
    if args.match_mode in ("isbn", "identifier") and not any(
        f"identifier:{id_type}" in row.values for row in rows
    ):
        raise ValueError(f"the list has no {id_type} column; name it with --map")
    if args.match_mode == "titleauthor" and not any(row.title for row in rows):
        raise ValueError("the list has no title column; name it with --map")

    books = {book["id"]: book for book in context.db.get_all_books()}
    chosen = _choices(args.choose, rows, books)
    matcher = Matcher(books.values(), args.match_mode, id_type)
    results = []
    for row in rows:
        if row.number in chosen:
            book_id = chosen[row.number]
            found, basis = ([] if book_id is None else [book_id]), "chosen"
        else:
            found, basis = matcher.match(row)
        status = "matched" if len(found) == 1 else "ambiguous" if found else "missing"
        results.append(
            {
                "row": row.number,
                "status": status,
                "id": found[0] if status == "matched" else None,
                "basis": basis if found else None,
                "candidates": found if status == "ambiguous" else [],
                "source": row,
            }
        )
    return books, results


def _choices(entries, rows, books):
    numbers = {row.number for row in rows}
    chosen = {}
    for entry in entries or ():
        row, _, book = entry.partition("=")
        try:
            row = int(row)
            book = None if book.strip().lower() == "none" else int(book)
        except ValueError as exc:
            raise ValueError(f"--choose needs ROW=BOOKID, not {entry!r}") from exc
        if row not in numbers:
            raise ValueError(f"--choose: the list has no row {row}")
        if book is not None and book not in books:
            raise ValueError(f"--choose: unknown book ID {book}")
        chosen[row] = book
    return chosen


def _label(row):
    title = row.title or row.values.get("identifier:isbn") or "(no title)"
    return f"{title} / {' & '.join(row.authors)}" if row.authors else title


def _counts(results):
    return {
        "rows": len(results),
        **{
            status: sum(result["status"] == status for result in results)
            for status in STATUSES
        },
    }


def _write_report(context, args, payload):
    if args.json:
        with context.open_output(args.json) as (stream, _):
            json.dump(payload, stream, ensure_ascii=False)
            stream.write("\n")


def _fail(exc):
    print(f"ERROR: {exc}", file=sys.stderr)
    return 2


def match(context, argv):
    parser = _parser("match", "Report which books of a list the library has.")
    parser.add_argument(
        "--status",
        action="append",
        choices=STATUSES,
        help="report only these rows (repeatable)",
    )
    parser.add_argument("--format", choices=("text", "tsv", "json"), default="text")
    args = parser.parse_args(argv)
    try:
        books, results = _prepare(context, args)
        shown = [
            result
            for result in results
            if not args.status or result["status"] in args.status
        ]
        payload = {
            "counts": _counts(results),
            "rows": [
                {key: value for key, value in result.items() if key != "source"}
                | {
                    "title": result["source"].title,
                    "authors": result["source"].authors,
                    "values": result["source"].values,
                }
                for result in shown
            ],
        }
        _write_report(context, args, payload)
    except (OSError, ValueError) as exc:
        return _fail(exc)
    if args.format == "json":
        print(json.dumps(payload, ensure_ascii=False))
        return 0
    if args.format == "tsv":
        writer = csv.writer(sys.stdout, delimiter="\t", lineterminator="\n")
        extra = ("series", "series_index", "identifier:isbn")
        writer.writerow(["row", "status", "id", "basis", "title", "authors", *extra])
        for result in shown:
            row = result["source"]
            ids = result["id"] or ",".join(map(str, result["candidates"]))
            writer.writerow(
                [result["row"], result["status"], ids, result["basis"] or ""]
                + [row.title, " & ".join(row.authors)]
                + [row.values.get(name, "") for name in extra]
            )
        return 0
    if not args.quiet:
        for result in shown:
            line = f"row {result['row']}: {_label(result['source'])}: "
            if result["status"] == "matched":
                title = books[result["id"]]["title"]
                line += f"#{result['id']} {title} ({result['basis']})"
            elif result["status"] == "ambiguous":
                ids = ", ".join(f"#{book_id}" for book_id in result["candidates"])
                line += f"ambiguous, {ids} ({result['basis']})"
            else:
                line += "missing"
            print(line)
    counts = payload["counts"]
    print(
        f"{counts['rows']} row(s): {counts['matched']} matched, "
        f"{counts['ambiguous']} ambiguous, {counts['missing']} missing"
    )
    return 0


def _fields(args, results):
    fields = []
    for value in args.update or ():
        for name in value.split(","):
            name = name.strip().lower()
            name = {"author": "authors", "isbn": "identifier:isbn"}.get(name, name)
            if not name or name in fields:
                continue
            if name == "series_index" or not lists.valid_field(name):
                raise ValueError(f"--update: unknown field {name!r}")
            if not any(name in result["source"].values for result in results):
                raise ValueError(f"--update: the list has no {name}; use --map")
            fields.append(name)
    return fields


def _plan(args, books, results, updater):
    """Sort every row into planned books, skipped rows, and problems."""
    planned, skipped, problems, actions = [], [], [], []
    seen = {}
    for result in results:
        row, status = result["source"], result["status"]

        def skip(reason, row=row):
            skipped.append({"row": row.number, "title": row.title, "reason": reason})

        if status == "ambiguous":
            ids = ", ".join(f"#{book_id}" for book_id in result["candidates"])
            skip(f"ambiguous, {ids}; settle it with --choose")
            continue
        if status == "missing":
            if not args.create_missing:
                skip("missing")
                continue
            if not row.title:
                skip("missing, and the list gives no title")
                continue
            if not row.values.get("series"):
                skip("missing, and only a book in a series can be added")
                continue
        key = result["id"] if status == "matched" else same_book_key(row)
        if key in seen:
            skip(f"the same book as row {seen[key]}")
            continue
        seen[key] = row.number
        try:
            if status == "missing":
                after, action = updater.create(row)
                changes = [
                    {"field": name, "before": None, "after": value}
                    for name, value in after.items()
                ]
                actions.append(action)
            else:
                found = updater.update(books[result["id"]], row)
                changes = [
                    {"field": name, "before": before, "after": after}
                    for name, before, after, _ in found
                ]
                actions.extend(action for *_, action in found)
        except ValueProblem as exc:
            problems.append({"row": row.number, "title": row.title, "reason": str(exc)})
            continue
        planned.append(
            {
                "row": row.number,
                "id": result["id"],
                "title": row.title or books[result["id"]]["title"],
                "action": "create"
                if status == "missing"
                else "update"
                if changes
                else "unchanged",
                "changes": changes,
            }
        )
    return planned, skipped, problems, actions


def _show(value):
    if isinstance(value, list):
        return ", ".join(map(str, value)) or "nothing"
    text = "nothing" if value in (None, "") else " ".join(str(value).split())
    return text if len(text) <= 80 else text[:77] + "..."


def sync(context, argv):
    parser = _parser("sync", "Update matched books and add missing ones from a list.")
    parser.add_argument(
        "--update",
        action="append",
        metavar="FIELD[,FIELD...]",
        help="copy these fields from the list to matched books",
    )
    parser.add_argument(
        "--add-tag",
        action="append",
        metavar="TAG",
        help="add this tag to matched books (repeatable)",
    )
    parser.add_argument(
        "--replace-tags",
        action="store_true",
        help="with --update tags, drop tags the list does not have",
    )
    parser.add_argument(
        "--create-missing",
        action="store_true",
        help="add an empty book for each missing row that names a series",
    )
    parser.add_argument(
        "--series-column",
        metavar="LABEL",
        help="store the series in this custom column instead",
    )
    parser.add_argument("--format", choices=("text", "json"), default="text")
    args = parser.parse_args(argv)
    try:
        add_tags = [tag.strip() for tag in args.add_tag or ()]
        if any(not tag or "," in tag for tag in add_tags):
            raise ValueError("--add-tag needs one tag without a comma")
        books, results = _prepare(context, args)
        fields = _fields(args, results)
        if not (fields or add_tags or args.create_missing):
            raise ValueError(
                "nothing to do; use --update, --add-tag, or --create-missing"
            )
        if args.replace_tags and "tags" not in fields:
            raise ValueError("--replace-tags needs --update tags")
        updater = Updater(
            context,
            fields,
            replace_tags=args.replace_tags,
            add_tags=add_tags,
            series_column=args.series_column,
        )
        planned, skipped, problems, actions = _plan(args, books, results, updater)
    except (OSError, ValueError) as exc:
        return _fail(exc)

    applied = False
    if actions and not problems and not context.dry_run:
        output = (
            contextlib.redirect_stdout(sys.stderr)
            if args.format == "json"
            else contextlib.nullcontext()
        )
        try:
            with output:
                code = context.write.apply(
                    context.db_path,
                    actions,
                    backup_dir=context.backup_dir,
                    quiet=args.quiet or args.format == "json",
                )
        except (OSError, ValueError) as exc:
            return _fail(exc)
        if code:
            print(f"ERROR: the catalog write failed (exit {code})", file=sys.stderr)
            return code
        applied = True

    done = {
        action: sum(entry["action"] == action for entry in planned)
        for action in ("update", "create", "unchanged")
    }
    payload = {
        "applied": applied,
        "counts": _counts(results) | done | {"skipped": len(skipped)},
        "books": planned,
        "skipped": skipped,
        "problems": problems,
    }
    try:
        _write_report(context, args, payload)
    except (OSError, ValueError) as exc:
        return _fail(exc)
    if args.format == "json":
        print(json.dumps(payload, ensure_ascii=False))
        return 1 if problems else 0
    if not args.quiet:
        for entry in planned:
            if entry["action"] == "unchanged":
                continue
            name = "new" if entry["id"] is None else f"#{entry['id']}"
            changes = "; ".join(
                f"{change['field']}: {_show(change['after'])}"
                if entry["action"] == "create"
                else f"{change['field']}: {_show(change['before'])} -> "
                f"{_show(change['after'])}"
                for change in entry["changes"]
            )
            print(f"row {entry['row']}: {name} {entry['title']}: {changes}")
        for entry in skipped:
            print(f"row {entry['row']}: {entry['title']}: skipped, {entry['reason']}")
    for entry in problems:
        print(f"row {entry['row']}: {entry['title']}: PROBLEM, {entry['reason']}")
    print(
        f"{done['update']} book(s) {'updated' if applied else 'to update'}, "
        f"{done['create']} {'added' if applied else 'to add'}, "
        f"{done['unchanged']} unchanged, {len(skipped)} skipped, "
        f"{len(problems)} problem(s)"
    )
    if problems and not context.dry_run:
        print("Nothing was written because one or more rows have a problem.")
    return 1 if problems else 0


def register(context):
    return {"match": match, "sync": sync}
