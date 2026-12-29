"""Plan and apply duplicate merges, removals and entity renames."""

from __future__ import annotations

import argparse
import contextlib
import io
import sys
from collections import Counter, defaultdict
from datetime import datetime
from pathlib import Path

from .algorithms import _book_entry, _books_by_id, _sha_of
from .cli import _emit_json, _parse_args, _parse_ids, _targets


def _apply_actions(context, actions, *, json_mode: bool) -> int:
    """Execute actions via WriteGate, keeping stdout clean in JSON mode."""
    if json_mode:
        with contextlib.redirect_stdout(io.StringIO()):
            return context.write.apply(
                context.db_path,
                actions,
                backup_dir=context.backup_dir,
                quiet=True,
            )
    return context.write.apply(
        context.db_path,
        actions,
        backup_dir=context.backup_dir,
    )


MERGEABLE_FIELDS = (
    "authors",
    "tags",
    "languages",
    "identifiers",
    "rating",
    "pubdate",
    "publisher",
    "comments",
)
#: calibre's merge keeps the keeper's title and series by default; the
#: ported default field set is everything else, fill-blanks plus unions.


def _book_row(db, book_id):
    return db.get_book(book_id, include_comments=True)


def _readable_format(path: Path) -> bool:
    try:
        if path.is_file():
            with path.open("rb") as stream:
                return bool(stream.read(1))
    except OSError:
        pass
    return False


def _has_scalar_value(field, value) -> bool:
    if field == "pubdate" and str(value).startswith(("0100-01-01", "0101-01-01")):
        return False
    return bool(value)


def _plan_merge(context, keeper, sources, fields, *, trash=False, quiet=False):
    """Return the actions, report lines, format installs, and found source count.

    Format installs come first so added formats can follow a later keeper
    path change; the engine copies each file atomically inside the guarded
    batch. Return no actions plan when the keeper is missing.
    """
    from cquarry.helpers import normalize_rating

    db = context.db
    keeper_row = _book_row(db, keeper)
    if keeper_row is None:
        return None, [], [], 0
    registered_formats = db.get_formats(keeper)
    keeper_formats = set(registered_formats)
    format_actions: list = []
    scalar_actions: list = []
    remove_actions: list = []
    lines: list[str] = [
        f"merge: keeper #{keeper} {keeper_row['title']!r}; "
        f"sources: {', '.join('#' + str(s) for s in sources)}"
    ]
    copies: list[tuple[str, Path]] = []
    orig_lists = {
        f: list(keeper_row.get(f) or []) for f in ("authors", "tags", "languages")
    }
    cur_lists = {f: list(vals) for f, vals in orig_lists.items()}
    keep_ids = dict(db.get_identifiers(keeper))
    cur_scalars = {
        f: keeper_row.get(f) for f in ("rating", "pubdate", "publisher", "comments")
    }

    for source in sources:
        source_row = _book_row(db, source)
        if source_row is None:
            lines.append(f"  #{source}: MISSING BOOK, skipped")
            continue
        lines.append(f"  source #{source} {source_row['title']!r}:")
        source_formats = db.get_formats(source)
        for fmt, detail in source_formats.items():
            src_rel = detail.get("path")
            if not src_rel:
                lines.append(f"    {fmt}: no catalogued path, skipped")
                continue
            src_path = Path(src_rel)
            if fmt in keeper_formats:
                registered = registered_formats.get(fmt)
                registered_rel = (registered or {}).get("path")
                if (
                    registered is not None
                    and registered_rel
                    and not _readable_format(Path(registered_rel))
                    and _readable_format(src_path)
                ):
                    raise ValueError(
                        f"keeper #{keeper} has no readable {fmt} file; "
                        f"source #{source} has a usable copy. Repair the keeper's "
                        "format entry before merging."
                    )
                lines.append(f"    {fmt}: keeper already carries it, format stays")
                continue
            if not src_path.exists():
                lines.append(f"    {fmt}: FILE MISSING ({src_path}), skipped")
                continue
            copies.append((fmt, src_path))
            # replace=False keeps any residual data-row collision a loud
            # refusal instead of an overwrite; the engine's journalled
            # copy aborts the whole batch on one refused install.
            format_actions.append(
                context.plan.plan_add_format_file(
                    keeper, fmt, src_path, replace=False, quiet=quiet
                )
            )
            lines.append(
                f"    {fmt}: install {src_path.name} on keeper"
                " through the engine's journalled copy"
            )
            keeper_formats.add(fmt)
        for field in fields:
            source_value = source_row.get(field)
            if field in ("authors", "tags", "languages"):
                if field == "authors":
                    # Calibre's authors table resolves pipe and comma
                    # spellings of one name to a single row, so a keeper
                    # "Smith| Jane" plus a source "Smith, Jane" is ONE
                    # author: dedupe by normalized display form, keeper
                    # spelling first (#157). The raw union used to plan a
                    # duplicate that set_authors refused at apply, rolling
                    # the whole merge batch back.
                    from cquarry.helpers import unpipe_author

                    merged = []
                    seen_spellings = set()
                    for author in dict.fromkeys(
                        cur_lists[field] + (source_value or [])
                    ):
                        key = unpipe_author(author).casefold()
                        if key not in seen_spellings:
                            seen_spellings.add(key)
                            merged.append(author)
                else:
                    merged = list(
                        dict.fromkeys(cur_lists[field] + (source_value or []))
                    )
                if merged != cur_lists[field]:
                    cur_lists[field] = merged
                    lines.append(f"    {field}: union -> {merged}")
            elif field == "identifiers":
                src_ids = db.get_identifiers(source)
                for id_type, value in src_ids.items():
                    if id_type not in keep_ids:
                        scalar_actions.append(
                            context.plan.plan_identifier(keeper, id_type, value)
                        )
                        keep_ids[id_type] = value
                        lines.append(f"    identifier {id_type}: adopt {value}")
                    elif keep_ids[id_type] != value:
                        lines.append(
                            f"    identifier {id_type}: CONFLICT "
                            f"({keep_ids[id_type]} vs {value}), keeper wins"
                        )
            elif field == "rating":
                if not cur_scalars["rating"] and source_value:
                    stars = normalize_rating(source_value)
                    if stars is not None:
                        scalar_actions.append(
                            _field_action(context, keeper, "rating", stars)
                        )
                        cur_scalars["rating"] = source_value
                        lines.append(f"    rating: fill from source -> {stars:g} stars")
            elif field in cur_scalars:
                if not _has_scalar_value(
                    field, cur_scalars[field]
                ) and _has_scalar_value(field, source_value):
                    scalar_actions.append(
                        _field_action(context, keeper, field, source_value)
                    )
                    cur_scalars[field] = source_value
                    lines.append(f"    {field}: fill from source -> {source_value!r}")
            else:
                _field_action(context, keeper, field, source_value)
        remove_actions.append(
            context.plan.plan_remove_book(
                source, delete_files="trash" if trash else None
            )
        )
        action = " (move files to trash)" if trash else " (the merge absorbs it)"
        lines.append(f"    row: remove #{source}{action}")

    list_actions: list = []
    if cur_lists["authors"] != orig_lists["authors"]:
        list_actions.append(
            _field_action(context, keeper, "authors", cur_lists["authors"])
        )
    if cur_lists["tags"] != orig_lists["tags"]:
        added_tags = [t for t in cur_lists["tags"] if t not in orig_lists["tags"]]
        list_actions.append(_field_action(context, keeper, "tags", added_tags))
    if cur_lists["languages"] != orig_lists["languages"]:
        list_actions.append(
            _field_action(context, keeper, "languages", cur_lists["languages"])
        )
    # Register copied formats before set_authors (which may re-lay the book dir).
    actions = format_actions + scalar_actions + list_actions + remove_actions
    return actions, lines, copies, len(remove_actions)


def _field_action(context, book_id, field, value):
    """The writeops action for one mergeable field (the fill/union shape)."""
    w = context.plan
    if field == "authors":
        return w.plan_set_authors(book_id, value)
    if field == "tags":
        return w.plan_add_tags(book_id, value)
    if field == "languages":
        return w.plan_set_languages(book_id, value)
    if field == "rating":
        return w.plan_set_rating(book_id, value)
    if field == "pubdate":
        return w.plan_set_pubdate(book_id, value)
    if field == "publisher":
        return w.plan_set_publisher(book_id, value)
    if field == "comments":
        return w.plan_set_comments(book_id, value)
    raise ValueError(f"field {field!r} is not mergeable")


def merge(context, argv: list[str]) -> int:
    """Calibre's merge behind the gates: formats move (files copied),
    chosen fields fill/union into the keeper, absorbed rows are removed.
    One transaction for the row mutations; the dry run is the prompt."""
    parser = argparse.ArgumentParser(prog="find_duplicates merge")
    parser.add_argument("--keeper", type=int, required=True)
    parser.add_argument(
        "--ids", "--id", action="append", required=True, help="the absorbed book id(s)"
    )
    parser.add_argument("--fields", default=",".join(MERGEABLE_FIELDS))
    parser.add_argument(
        "--trash",
        action="store_true",
        help="move removed book files to .caltrash with --apply",
    )
    # The legacy --dry-run shadow of the host's own dry-run rail is
    # deprecated (#228): hidden from help, a warning on use, still honored
    # until a removal release.
    parser.add_argument("--dry-run", action="store_true", help=argparse.SUPPRESS)
    parser.add_argument("--format", default="text", choices=("text", "json"))
    args, parse_code = _parse_args(context, parser, argv)
    if parse_code is not None:
        return parse_code
    fields = [f.strip() for f in args.fields.split(",") if f.strip()]
    unknown_fields = [f for f in fields if f not in MERGEABLE_FIELDS]
    if unknown_fields:
        print(
            f"ERROR: field(s) not mergeable: {', '.join(unknown_fields)}",
            file=sys.stderr,
        )
        return 2
    try:
        parsed_ids = _parse_ids(args.ids)
    except ValueError as exc:
        print(f"ERROR: invalid --ids: {exc}", file=sys.stderr)
        return 2
    sources = list(dict.fromkeys(s for s in parsed_ids if s != args.keeper))
    if not sources:
        print(
            "ERROR: merge needs at least one source id (different from --keeper)",
            file=sys.stderr,
        )
        return 2
    json_mode = args.quiet or args.format == "json"
    try:
        actions, lines, copies, found_sources = _plan_merge(
            context, args.keeper, sources, fields, trash=args.trash, quiet=json_mode
        )
    except ValueError as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return 1
    if actions is None:
        print(f"ERROR: keeper book #{args.keeper} not found", file=sys.stderr)
        return 1
    effective_write = context.can_write and not args.dry_run
    if args.format == "text":
        print(
            "DRY RUN: merge plan (--apply executes)"
            if not effective_write
            else "merge plan:"
        )
        if not args.quiet:
            for line in lines:
                print(line)
    if not effective_write:
        if _emit_json(
            context,
            args,
            {
                "action_count": len(actions),
                "actions": [label for label, _act in actions],
                "applied": False,
                "dry_run": True,
                "exit_code": 0,
                "file_copies": len(copies),
                "keeper": args.keeper,
                "plan_lines": lines,
                "sources": sources,
            },
        ):
            return 2
        if args.format != "json":
            print(f"plan: {len(actions)} action(s) in one transaction")
        return 0
    code = _apply_actions(context, actions, json_mode=json_mode) if actions else 0
    if _emit_json(
        context,
        args,
        {
            "action_count": len(actions),
            "actions": [label for label, _act in actions],
            "applied": bool(actions) and code == 0,
            "dry_run": False,
            "exit_code": code,
            "file_copies": len(copies) if code == 0 else 0,
            "keeper": args.keeper,
            "plan_lines": lines,
            "sources": sources,
        },
    ):
        return 2
    if args.format == "json":
        return code
    if not actions:
        print("nothing to merge")
    elif code == 0:
        print(
            f"merged {found_sources} source book(s) into #{args.keeper}: "
            f"{len(actions)} action(s), {len(copies)} file copy(ies)"
        )
    return code


def remove_duplicate_formats(context, argv: list[str]) -> int:
    """Upstream's binary auto-removal: within the id set, keep the
    earliest-mtime copy of each byte-identical format, remove the rest."""
    from cquarry.search import ParseException

    parser = argparse.ArgumentParser(prog="find_duplicates remove-duplicate-formats")
    scope = parser.add_mutually_exclusive_group()
    scope.add_argument("--ids", "--id", action="append", default=None)
    scope.add_argument("--search", default=None)
    parser.add_argument(
        "--format", default=None, help="restrict to one ebook format (e.g. EPUB)"
    )
    parser.add_argument(
        "--trash",
        action="store_true",
        help="move removed format files to .caltrash with --apply; without it "
        "only the catalogue entry is removed and the file stays in place",
    )
    # The legacy --dry-run shadow of the host's own dry-run rail is
    # deprecated (#228): hidden from help, a warning on use, still honored
    # until a removal release.
    parser.add_argument("--dry-run", action="store_true", help=argparse.SUPPRESS)
    parser.add_argument("--output-format", default="text", choices=("text", "json"))
    args, parse_code = _parse_args(context, parser, argv)
    if parse_code is not None:
        return parse_code
    if not args.ids and args.search is None:
        print(
            "ERROR: remove-duplicate-formats needs --ids or --search", file=sys.stderr
        )
        return 2
    try:
        if args.search is not None and not args.search.strip():
            raise ValueError("--search may not be blank")
        if args.ids:
            ids = list(dict.fromkeys(_parse_ids(args.ids)))
            if not ids:
                # A whitespace-only selector from a wrapper's empty variable
                # refuses (#217); an empty search match is legitimate.
                raise ValueError("--ids must not be blank")
        else:
            ids = sorted(set(context.db.search(args.search)))
    except (ValueError, ParseException) as exc:
        selector = "--search" if args.search is not None else "--ids"
        print(f"ERROR: invalid {selector}: {exc}", file=sys.stderr)
        return 2
    entries: list[tuple[int, str, Path, float, int]] = []
    formats = context.db.get_formats_bulk(ids)
    for book_id in ids:
        for fmt, detail in formats.get(book_id, {}).items():
            if args.format and fmt.upper() != args.format.upper():
                continue
            if not detail.get("path"):
                continue
            path = Path(detail["path"])
            try:
                stat = path.stat()
            except OSError:
                continue
            entries.append((book_id, fmt, path, stat.st_mtime, stat.st_size))
    counts = Counter(entry[-1] for entry in entries)
    by_sha: dict = defaultdict(list)
    for book_id, fmt, path, mtime, size in entries:
        if counts[size] < 2:
            continue
        try:
            digest = _sha_of(path)
        except OSError:
            continue
        by_sha[digest].append((mtime, book_id, fmt, path))
    actions: list = []
    lines: list[str] = []
    removals: list[dict] = []
    # Two catalogue rows can name one file. Trashing it for the removed row
    # would take it from the row that stays, in or out of the selection.
    owners = (
        Counter(
            Path(detail["path"])
            for rows in context.db.get_formats_bulk().values()
            for detail in rows.values()
            if detail.get("path")
        )
        if args.trash
        else Counter()
    )
    for sha, group in by_sha.items():
        if len(group) < 2:
            continue
        group.sort()
        _keep_mtime, keep_book, _keep_fmt, _keep_path = group[0]
        for mtime, book_id, fmt, path in group[1:]:
            removal = {
                "book_id": book_id,
                "format": fmt,
                "kept_book_id": keep_book,
                "sha256": sha,
            }
            action = "remove"
            trash = None
            if owners[path] > 1:
                removal["shared_file"] = True
                action = "remove the entry, keep the file (another entry uses it)"
            elif args.trash:
                trash = removal["delete_files"] = "trash"
                action = "remove and move the file to trash"
            actions.append(
                context.plan.plan_remove_format(book_id, fmt, delete_files=trash)
            )
            removals.append(removal)
            lines.append(
                f"  {fmt} of #{book_id} ({path.name}, {datetime.fromtimestamp(mtime).date()})"
                f" duplicates #{keep_book}'s ({sha[:12]}); {action}"
            )
    effective_write = context.can_write and not args.dry_run
    if not actions:
        if _emit_json(
            context,
            args,
            {
                "applied": False,
                "dry_run": not effective_write,
                "exit_code": 0,
                "removals": [],
            },
        ):
            return 2
        if args.output_format != "json":
            print("no byte-identical format duplicates in the id set")
        return 0
    if not effective_write:
        if _emit_json(
            context,
            args,
            {
                "applied": False,
                "dry_run": True,
                "exit_code": 0,
                "removals": removals,
            },
        ):
            return 2
        if args.output_format != "json":
            print("DRY RUN: duplicate-format removal plan (--apply executes)")
            if not args.quiet:
                for line in lines:
                    print(line)
            print(f"plan: {len(actions)} format removal(s)")
        return 0
    code = _apply_actions(
        context, actions, json_mode=args.quiet or args.output_format == "json"
    )
    if _emit_json(
        context,
        args,
        {
            "applied": code == 0,
            "dry_run": False,
            "exit_code": code,
            "removals": removals,
        },
    ):
        return 2
    if args.output_format != "json":
        if code == 0:
            print(f"removed {len(actions)} duplicate format(s)")
    return code


def delete_books(context, argv: list[str]) -> int:
    """Upstream's Delete key behind the gates: remove the named rows."""
    from cquarry.search import ParseException

    parser = argparse.ArgumentParser(prog="find_duplicates delete")
    scope = parser.add_mutually_exclusive_group()
    scope.add_argument("--ids", "--id", action="append", default=None)
    scope.add_argument("--search", default=None)
    parser.add_argument(
        "--trash",
        action="store_true",
        help="move removed book files to .caltrash with --apply",
    )
    # The legacy --dry-run shadow of the host's own dry-run rail is
    # deprecated (#228): hidden from help, a warning on use, still honored
    # until a removal release.
    parser.add_argument("--dry-run", action="store_true", help=argparse.SUPPRESS)
    parser.add_argument("--format", default="text", choices=("text", "json"))
    args, parse_code = _parse_args(context, parser, argv)
    if parse_code is not None:
        return parse_code
    if not args.ids and args.search is None:
        print("ERROR: delete needs --ids or --search", file=sys.stderr)
        return 2
    db = context.db
    try:
        if args.search is not None and not args.search.strip():
            raise ValueError("--search may not be blank")
        ids = (
            list(dict.fromkeys(_parse_ids(args.ids)))
            if args.ids
            else sorted(set(db.search(args.search)))
        )
    except (ValueError, ParseException) as exc:
        selector = "--search" if args.search is not None else "--ids"
        print(f"ERROR: invalid {selector}: {exc}", file=sys.stderr)
        return 2
    if not ids:
        print("ERROR: delete needs at least one target book id", file=sys.stderr)
        return 2
    books_by_id = _books_by_id(db)
    actions = []
    lines = []
    targets_payload = []
    for book_id in ids:
        book = _book_entry(db, book_id, books_by_id)
        if book is None:
            # A nonexistent id used to plan plan_remove_book and fail at
            # apply; it is a reported skip like the merge verb's (#157).
            lines.append(f"  #{book_id}: MISSING BOOK, skipped")
            continue
        title = book["title"]
        actions.append(
            context.plan.plan_remove_book(
                book_id, delete_files="trash" if args.trash else None
            )
        )
        target = {"book_id": book_id, "title": title}
        action = "remove"
        if args.trash:
            target["delete_files"] = "trash"
            action = "remove and move files to trash"
        targets_payload.append(target)
        lines.append(f"  #{book_id} {title!r}: {action}")
    effective_write = context.can_write and not args.dry_run
    if not effective_write:
        if _emit_json(
            context,
            args,
            {
                "applied": False,
                "dry_run": True,
                "exit_code": 0,
                "targets": targets_payload,
            },
        ):
            return 2
        if args.format != "json":
            print("DRY RUN: deletion plan (--apply executes)")
            if not args.quiet:
                for line in lines:
                    print(line)
            print(f"plan: {len(actions)} book removal(s)")
        return 0
    # Zero real actions (every id was missing) skips the write gate: no
    # backup, no transaction, and the skip lines still show (#219).
    if not actions:
        if _emit_json(
            context,
            args,
            {
                "applied": False,
                "dry_run": False,
                "exit_code": 0,
                "targets": [],
            },
        ):
            return 2
        if args.format != "json" and not args.quiet:
            for line in lines:
                print(line)
        return 0
    code = _apply_actions(
        context, actions, json_mode=args.quiet or args.format == "json"
    )
    if _emit_json(
        context,
        args,
        {
            "applied": code == 0,
            "dry_run": False,
            "exit_code": code,
            "targets": targets_payload,
        },
    ):
        return 2
    if args.format != "json":
        if not args.quiet:
            for line in lines:
                print(line)
        if code == 0:
            print(f"removed {len(actions)} book(s)")
    return code


def rename(context, argv: list[str]) -> int:
    """The entity rename behind the gate (the variations report's action),
    across the library or only on the selected books."""
    from cquarry.search import ParseException

    parser = argparse.ArgumentParser(prog="find_duplicates rename")
    scope = parser.add_mutually_exclusive_group()
    scope.add_argument(
        "--ids", "--id", action="append", help="rename only on these books"
    )
    scope.add_argument("--search", help="rename only on the books this matches")

    def _kind(value: str) -> str:
        builtins = ("authors", "series", "publishers", "tags")
        if value in builtins or (value.startswith("#") and len(value) > 1):
            # A #label names an editable normalized custom column; the
            # engine refuses the rest at apply. A bare "#" names nothing
            # (#157).
            return value
        raise argparse.ArgumentTypeError(
            "--kind must be one of "
            + ", ".join(builtins)
            + " or a #label custom column"
        )

    parser.add_argument(
        "--kind",
        default="authors",
        type=_kind,
        help="authors, series, publishers, tags, or a #label custom column",
    )
    parser.add_argument("--from", dest="from_name", required=True)
    parser.add_argument("--to", dest="to_name", required=True)
    # The legacy --dry-run shadow of the host's own dry-run rail is
    # deprecated (#228): hidden from help, a warning on use, still honored
    # until a removal release.
    parser.add_argument("--dry-run", action="store_true", help=argparse.SUPPRESS)
    parser.add_argument("--format", default="text", choices=("text", "json"))
    args, parse_code = _parse_args(context, parser, argv)
    if parse_code is not None:
        return parse_code
    selected = None
    if args.ids is not None or args.search is not None:
        selector = "--search" if args.search is not None else "--ids"
        try:
            selected = sorted(_targets(context, args, context.db))
        except (ValueError, ParseException) as exc:
            print(f"ERROR: invalid {selector}: {exc}", file=sys.stderr)
            return 2
        if not selected:
            # Never fall through to a whole-library rename.
            print(f"ERROR: {selector} selects no books", file=sys.stderr)
            return 2
    scoped = {} if selected is None else {"book_ids": selected}
    action = context.plan.plan_rename_entity(
        args.kind, args.from_name, args.to_name, restrict_to_book_ids=selected
    )
    effective_write = context.can_write and not args.dry_run
    if not effective_write:
        if _emit_json(
            context,
            args,
            {
                "action": action[0],
                "applied": False,
                "dry_run": True,
                "exit_code": 0,
                "from": args.from_name,
                "kind": args.kind,
                "to": args.to_name,
                **scoped,
            },
        ):
            return 2
        if args.format != "json":
            print("DRY RUN:", action[0])
        return 0
    code = _apply_actions(
        context, [action], json_mode=args.quiet or args.format == "json"
    )
    if _emit_json(
        context,
        args,
        {
            "action": action[0],
            "applied": code == 0,
            "dry_run": False,
            "exit_code": code,
            "from": args.from_name,
            "kind": args.kind,
            "to": args.to_name,
            **scoped,
        },
    ):
        return 2
    if args.format != "json":
        if code == 0:
            print(f"renamed {args.kind} {args.from_name!r} -> {args.to_name!r}")
    return code
