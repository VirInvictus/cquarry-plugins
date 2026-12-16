"""Plan and apply duplicate merges, removals and entity renames."""

from __future__ import annotations

import argparse
import contextlib
import io
import json
import shutil
import sys
from collections import defaultdict
from datetime import datetime
from pathlib import Path

from .algorithms import _book_entry, _books_by_id, _formats_of, _sha_of
from .cli import _parse_args, _parse_ids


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


def _plan_merge(context, keeper, sources, fields, *, trash=False):
    """Return the actions, report lines, format copies, and found source count.

    Format registrations come first so copied formats can follow a later
    keeper path change. Return no actions plan when the keeper is missing.
    """
    from cquarry.helpers import calibre_rating_to_stars

    db = context.db
    keeper_row = _book_row(db, keeper)
    if keeper_row is None:
        return None, [], [], 0
    keeper_formats = set(db.get_formats(keeper).keys())
    root = Path(context.db_path).parent
    keeper_dir = root / keeper_row["path"]
    format_actions: list = []
    scalar_actions: list = []
    remove_actions: list = []
    lines: list[str] = [
        f"merge: keeper #{keeper} {keeper_row['title']!r}; "
        f"sources: {', '.join('#' + str(s) for s in sources)}"
    ]
    copies: list[tuple[str, Path, Path, int]] = []
    planned_dests: set[Path] = set()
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
            if fmt in keeper_formats:
                lines.append(f"    {fmt}: keeper already carries it, format stays")
                continue
            src_path = Path(detail["path"])
            if not src_path.exists():
                lines.append(f"    {fmt}: FILE MISSING ({src_path}), skipped")
                continue
            stem = f"merge{source}"
            size = src_path.stat().st_size
            dest = keeper_dir / f"{stem}.{fmt.lower()}"
            counter = 2
            while dest.exists() or dest.is_symlink() or dest in planned_dests:
                dest = keeper_dir / f"{stem}-{counter}.{fmt.lower()}"
                counter += 1
            planned_dests.add(dest)
            copies.append((fmt, src_path, dest, size))
            format_actions.append(
                context.plan.plan_add_format(keeper, fmt, dest.stem, size)
            )
            lines.append(
                f"    {fmt}: copy {src_path.name} -> {dest.name} "
                f"({size} bytes), register on keeper"
            )
            keeper_formats.add(fmt)
        for field in fields:
            source_value = source_row.get(field)
            if field in ("authors", "tags", "languages"):
                merged = list(dict.fromkeys(cur_lists[field] + (source_value or [])))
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
                    stars = calibre_rating_to_stars(source_value)
                    if stars is not None:
                        scalar_actions.append(
                            _field_action(context, keeper, "rating", stars)
                        )
                        cur_scalars["rating"] = source_value
                        lines.append(f"    rating: fill from source -> {stars:g} stars")
            elif field in cur_scalars:
                if not cur_scalars[field] and source_value:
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


def _apply_merge(context, keeper, actions, copies, *, json_mode):
    """Run file copies with their registrations inside the guarded batch."""
    installed: list[tuple[str, Path]] = []
    created_dirs: list[Path] = []
    library = context.library_dir.resolve()

    def copy_action(copy, register):
        fmt, src, dest, size = copy

        def apply(writer):
            parent = dest.parent.resolve()
            if not parent.is_relative_to(library) or parent == library:
                raise ValueError(
                    "merge destination must be in the keeper's library folder"
                )
            dest_path = parent / dest.name
            missing = []
            while not parent.exists():
                missing.append(parent)
                parent = parent.parent
            for directory in reversed(missing):
                directory.mkdir()
                created_dirs.append(directory)

            with src.open("rb") as source, dest_path.open("xb") as output:
                installed.append((fmt, dest_path))
                shutil.copyfileobj(source, output)
            if dest_path.stat().st_size != size:
                raise ValueError(f"source format changed size during merge: {src}")
            shutil.copymode(src, dest_path)
            return register(writer)

        return apply

    guarded = [
        (label, copy_action(copy, register))
        for copy, (label, register) in zip(copies, actions[: len(copies)], strict=True)
    ]
    code = 1
    try:
        code = _apply_actions(
            context, guarded + actions[len(copies) :], json_mode=json_mode
        )
        return code
    finally:
        if code and (installed or created_dirs):
            # An error during post-commit work can leave registered formats.
            # Keep those files even if WriteGate reports a failed operation.
            context.close()
            registered = context.db.get_formats(keeper)
            for fmt, path in reversed(installed):
                if fmt not in registered:
                    path.unlink(missing_ok=True)
            for directory in reversed(created_dirs):
                with contextlib.suppress(OSError):
                    directory.rmdir()


def merge(context, argv: list[str]) -> int:
    """Calibre's merge behind the gates: formats move (files copied),
    chosen fields fill/union into the keeper, absorbed rows are removed.
    One transaction for the row mutations; the dry run is the prompt."""
    parser = argparse.ArgumentParser(prog="find_duplicates merge")
    parser.add_argument("--keeper", type=int, required=True)
    parser.add_argument("--ids", required=True, help="the absorbed book id(s)")
    parser.add_argument("--fields", default=",".join(MERGEABLE_FIELDS))
    parser.add_argument(
        "--trash",
        action="store_true",
        help="move removed book files to .caltrash with --apply",
    )
    parser.add_argument("--dry-run", action="store_true")
    parser.add_argument("--format", default="text", choices=("text", "json"))
    args, parse_code = _parse_args(parser, argv)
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
    actions, lines, copies, found_sources = _plan_merge(
        context, args.keeper, sources, fields, trash=args.trash
    )
    if actions is None:
        print(f"ERROR: keeper book #{args.keeper} not found", file=sys.stderr)
        return 1
    effective_write = context.can_write and not args.dry_run
    if args.format == "text":
        lines.insert(
            0,
            "DRY RUN: merge plan (--apply executes)"
            if not effective_write
            else "merge plan:",
        )
        for line in lines:
            print(line)
    if not effective_write:
        if args.format == "json":
            print(
                json.dumps(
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
                    indent=1,
                    sort_keys=True,
                )
            )
        else:
            print(f"plan: {len(actions)} action(s) in one transaction")
        return 0
    code = (
        _apply_merge(
            context, args.keeper, actions, copies, json_mode=args.format == "json"
        )
        if actions
        else 0
    )
    if args.format == "json":
        print(
            json.dumps(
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
                indent=1,
                sort_keys=True,
            )
        )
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
    scope.add_argument("--ids", default=None)
    scope.add_argument("--search", default=None)
    parser.add_argument(
        "--format", default=None, help="restrict to one ebook format (e.g. EPUB)"
    )
    parser.add_argument("--dry-run", action="store_true")
    parser.add_argument("--output-format", default="text", choices=("text", "json"))
    args, parse_code = _parse_args(parser, argv)
    if parse_code is not None:
        return parse_code
    if not args.ids and not args.search:
        print(
            "ERROR: remove-duplicate-formats needs --ids or --search", file=sys.stderr
        )
        return 2
    try:
        ids = (
            _parse_ids(args.ids)
            if args.ids
            else sorted(set(context.db.search(args.search)))
        )
    except (ValueError, ParseException) as exc:
        selector = "--search" if args.search is not None else "--ids"
        print(f"ERROR: invalid {selector}: {exc}", file=sys.stderr)
        return 2
    entries: list[tuple[int, str, Path, float]] = []
    for book_id in ids:
        for fmt, path in _formats_of(context, book_id).items():
            if args.format and fmt.upper() != args.format.upper():
                continue
            try:
                entries.append((book_id, fmt, path, path.stat().st_mtime))
            except OSError:
                continue
    by_sha: dict = defaultdict(list)
    for book_id, fmt, path, mtime in entries:
        by_sha[_sha_of(path)].append((mtime, book_id, fmt, path))
    actions: list = []
    lines: list[str] = []
    removals: list[dict] = []
    for sha, group in by_sha.items():
        if len(group) < 2:
            continue
        group.sort()
        _keep_mtime, keep_book, _keep_fmt, _keep_path = group[0]
        for mtime, book_id, fmt, path in group[1:]:
            actions.append(context.plan.plan_remove_format(book_id, fmt))
            removals.append(
                {
                    "book_id": book_id,
                    "format": fmt,
                    "kept_book_id": keep_book,
                    "sha256": sha,
                }
            )
            lines.append(
                f"  {fmt} of #{book_id} ({path.name}, {datetime.fromtimestamp(mtime).date()})"
                f" duplicates #{keep_book}'s ({sha[:12]}); remove"
            )
    effective_write = context.can_write and not args.dry_run
    if not actions:
        if args.output_format == "json":
            print(
                json.dumps(
                    {
                        "applied": False,
                        "dry_run": not effective_write,
                        "exit_code": 0,
                        "removals": [],
                    },
                    indent=1,
                    sort_keys=True,
                )
            )
        else:
            print("no byte-identical format duplicates in the id set")
        return 0
    if not effective_write:
        if args.output_format == "json":
            print(
                json.dumps(
                    {
                        "applied": False,
                        "dry_run": True,
                        "exit_code": 0,
                        "removals": removals,
                    },
                    indent=1,
                    sort_keys=True,
                )
            )
        else:
            print("DRY RUN: duplicate-format removal plan (--apply executes)")
            for line in lines:
                print(line)
            print(f"plan: {len(actions)} format removal(s)")
        return 0
    code = _apply_actions(context, actions, json_mode=(args.output_format == "json"))
    if args.output_format == "json":
        print(
            json.dumps(
                {
                    "applied": code == 0,
                    "dry_run": False,
                    "exit_code": code,
                    "removals": removals,
                },
                indent=1,
                sort_keys=True,
            )
        )
    elif code == 0:
        print(f"removed {len(actions)} duplicate format(s)")
    return code


def delete_books(context, argv: list[str]) -> int:
    """Upstream's Delete key behind the gates: remove the named rows."""
    from cquarry.search import ParseException

    parser = argparse.ArgumentParser(prog="find_duplicates delete")
    scope = parser.add_mutually_exclusive_group()
    scope.add_argument("--ids", default=None)
    scope.add_argument("--search", default=None)
    parser.add_argument(
        "--trash",
        action="store_true",
        help="move removed book files to .caltrash with --apply",
    )
    parser.add_argument("--dry-run", action="store_true")
    parser.add_argument("--format", default="text", choices=("text", "json"))
    args, parse_code = _parse_args(parser, argv)
    if parse_code is not None:
        return parse_code
    if not args.ids and not args.search:
        print("ERROR: delete needs --ids or --search", file=sys.stderr)
        return 2
    db = context.db
    try:
        ids = _parse_ids(args.ids) if args.ids else sorted(set(db.search(args.search)))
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
        title = book["title"] if book else "<unknown>"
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
        if args.format == "json":
            print(
                json.dumps(
                    {
                        "applied": False,
                        "dry_run": True,
                        "exit_code": 0,
                        "targets": targets_payload,
                    },
                    indent=1,
                    sort_keys=True,
                )
            )
        else:
            print("DRY RUN: deletion plan (--apply executes)")
            for line in lines:
                print(line)
            print(f"plan: {len(actions)} book removal(s)")
        return 0
    code = _apply_actions(context, actions, json_mode=(args.format == "json"))
    if args.format == "json":
        print(
            json.dumps(
                {
                    "applied": code == 0,
                    "dry_run": False,
                    "exit_code": code,
                    "targets": targets_payload,
                },
                indent=1,
                sort_keys=True,
            )
        )
    elif code == 0:
        print(f"removed {len(ids)} book(s)")
    return code


def rename(context, argv: list[str]) -> int:
    """The entity rename behind the gate (the variations report's action)."""
    parser = argparse.ArgumentParser(prog="find_duplicates rename")
    parser.add_argument(
        "--kind", default="authors", choices=("authors", "series", "publishers", "tags")
    )
    parser.add_argument("--from", dest="from_name", required=True)
    parser.add_argument("--to", dest="to_name", required=True)
    parser.add_argument("--dry-run", action="store_true")
    parser.add_argument("--format", default="text", choices=("text", "json"))
    args, parse_code = _parse_args(parser, argv)
    if parse_code is not None:
        return parse_code
    action = context.plan.plan_rename_entity(args.kind, args.from_name, args.to_name)
    effective_write = context.can_write and not args.dry_run
    if not effective_write:
        if args.format == "json":
            print(
                json.dumps(
                    {
                        "action": action[0],
                        "applied": False,
                        "dry_run": True,
                        "exit_code": 0,
                        "from": args.from_name,
                        "kind": args.kind,
                        "to": args.to_name,
                    },
                    indent=1,
                    sort_keys=True,
                )
            )
        else:
            print("DRY RUN:", action[0])
        return 0
    code = _apply_actions(context, [action], json_mode=(args.format == "json"))
    if args.format == "json":
        print(
            json.dumps(
                {
                    "action": action[0],
                    "applied": code == 0,
                    "dry_run": False,
                    "exit_code": code,
                    "from": args.from_name,
                    "kind": args.kind,
                    "to": args.to_name,
                },
                indent=1,
                sort_keys=True,
            )
        )
    elif code == 0:
        print(f"renamed {args.kind} {args.from_name!r} -> {args.to_name!r}")
    return code
