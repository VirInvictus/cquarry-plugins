"""Plan and apply Quality Check metadata, format and path repairs."""

from __future__ import annotations

import argparse
import hashlib
import shutil
import sys
import tempfile
import unicodedata
from pathlib import Path

from . import checks_db, mobi_exth
from .checks_db import MOBI_FORMATS
from .cli import _emit_json, _parse_args, _parse_ids

FIX_KEYS = (
    "fix_swap_author_names",
    "fix_reformat_initials",
    "fix_author_initials",
    "fix_ascii_authors",
    "fix_author_ascii",
    "fix_author_sort",
    "fix_title_sort",
    "check_fix_book_size",
    "check_fix_book_paths",
    "fix_mobi_asin",
    "fix_normalize_fields",
    "fix_normalize_notes",
)
SELECTION_ONLY_FIXES = frozenset(
    {
        "fix_swap_author_names",
        "fix_reformat_initials",
        "fix_author_initials",
        "fix_ascii_authors",
        "fix_author_ascii",
        "fix_mobi_asin",
    }
)


def _apply_actions(context, actions, *, json_mode: bool) -> int:
    """Execute actions via WriteGate, keeping stdout clean in JSON mode."""
    return context.write.apply(
        context.db_path,
        actions,
        backup_dir=context.backup_dir,
        quiet=json_mode,
    )


def _resolve_asin(book: dict) -> tuple[str, str]:
    """Upstream check_fix.py ASIN priority: asin/mobi-asin -> amazon ->
    amazon_* -> book uuid."""
    identifiers = book.get("identifiers") or {}
    for key, val in identifiers.items():
        if key.lower() in ("asin", "mobi-asin") and val:
            return f"ASIN identifier ({key})", val
    for key, val in identifiers.items():
        if key.lower() == "amazon" and val:
            return "Amazon.com identifier", val
    for key in sorted(identifiers):
        if key.lower().startswith("amazon_") and identifiers[key]:
            return f"{key} identifier", identifiers[key]
    return "book uuid", book.get("uuid") or ""


def _swap_author_name(author: str, target_with_comma: bool) -> str:
    if not target_with_comma and "," in author:
        parts = author.split(",")
        if len(parts) <= 1:
            return author
        surname = parts[0].strip()
        given = " ".join(p.strip() for p in parts[1:] if p.strip())
        return f"{given} {surname}".strip()
    if target_with_comma and "," not in author:
        parts = author.split()
        if len(parts) <= 1:
            return author
        return f"{parts[-1]}, {' '.join(parts[:-1])}"
    return author


def _normalize_nfc(value):
    if isinstance(value, str):
        return unicodedata.normalize("NFC", value)
    if isinstance(value, list):
        return [
            unicodedata.normalize("NFC", v) if isinstance(v, str) else v for v in value
        ]
    if isinstance(value, tuple):
        return tuple(
            unicodedata.normalize("NFC", v) if isinstance(v, str) else v for v in value
        )
    return value


def fix(context, argv: list[str]) -> int:
    """The gated fixes (upstream's fix menus, CLI-mapped)."""
    from cquarry.search import ParseException

    parser = argparse.ArgumentParser(prog="quality_check fix")
    parser.add_argument("--key", required=True, choices=FIX_KEYS)
    scope = parser.add_mutually_exclusive_group()
    scope.add_argument("--ids", "--id", action="append", default=None)
    scope.add_argument("--search", default=None)
    parser.add_argument(
        "--initials-mode", default="A.B.", choices=("A.B.", "A. B.", "A B", "AB")
    )
    # The legacy --dry-run shadow of the host's own dry-run rail is
    # deprecated (#228): hidden from help, a warning on use, still honored
    # until a removal release.
    parser.add_argument("--dry-run", action="store_true", help=argparse.SUPPRESS)
    parser.add_argument("--format", default="text", choices=("text", "json"))
    args, parse_code = _parse_args(context, parser, argv)
    if parse_code is not None:
        return parse_code
    if getattr(args, "dry_run", False):
        # The legacy --dry-run shadow is deprecated (#228); the host's own
        # dry-run rail (no --apply) is the supported spelling.
        print(
            "WARNING: --dry-run is deprecated; omit --apply for a dry run",
            file=sys.stderr,
        )

    db = context.db
    if args.key in SELECTION_ONLY_FIXES and not args.ids and args.search is None:
        print(
            "ERROR: fix needs --ids or --search (upstream's selection-only scope)",
            file=sys.stderr,
        )
        return 2
    try:
        if args.ids is not None:
            ids = list(dict.fromkeys(_parse_ids(args.ids)))
            if not ids:
                print("ERROR: --ids must name at least one book id", file=sys.stderr)
                return 2
        elif args.search is not None:
            if not args.search.strip():
                raise ValueError("--search may not be blank")
            ids = sorted(set(db.search(args.search)))
        else:
            ids = None
    except (ValueError, ParseException) as exc:
        selector = "--search" if args.search is not None else "--ids"
        print(f"ERROR: invalid {selector}: {exc}", file=sys.stderr)
        return 2

    books_by_id = {b["id"]: b for b in db.get_all_books()}
    if ids is None:
        ids = sorted(books_by_id)
    effective_write = context.can_write and not args.dry_run
    if args.key == "fix_mobi_asin":
        return _run_fix_mobi_asin(
            context, args, ids, db, books_by_id, effective_write=effective_write
        )
    if args.key == "fix_normalize_notes":
        return _run_fix_normalize_notes(context, args, effective_write=effective_write)

    actions, lines, deferred = _plan_fix(context, args, ids, db, books_by_id)

    if not effective_write:
        if _emit_json(
            context,
            args,
            {
                "action_count": len(actions),
                "actions": [label for label, _act in actions],
                "applied": False,
                "deferred": deferred,
                "dry_run": True,
                "exit_code": 0,
                "key": args.key,
                "plan_lines": lines,
            },
        ):
            return 2
        if args.format == "json":
            return 0
        print("DRY RUN: fix plan (--apply executes)")
        if not args.quiet:
            for line in lines:
                print(line)
        for note in deferred:
            print(f"  DEFERRED: {note}")
        print(f"plan: {len(actions)} action(s)")
        return 0

    if args.format == "text":
        if not args.quiet:
            for line in lines:
                print(line)
        for note in deferred:
            print(f"  DEFERRED: {note}")
    if not actions:
        if _emit_json(
            context,
            args,
            {
                "action_count": 0,
                "actions": [],
                "applied": False,
                "deferred": deferred,
                "dry_run": False,
                "exit_code": 0,
                "key": args.key,
                "plan_lines": lines,
            },
        ):
            return 2
        if args.format != "json":
            print("nothing to apply")
        return 0

    code = _apply_actions(
        context, actions, json_mode=args.quiet or args.format == "json"
    )
    if _emit_json(
        context,
        args,
        {
            "action_count": len(actions),
            "actions": [label for label, _act in actions],
            "applied": code == 0,
            "deferred": deferred,
            "dry_run": False,
            "exit_code": code,
            "key": args.key,
            "plan_lines": lines,
        },
    ):
        return 2
    if args.format != "json":
        if code == 0:
            print(f"applied {len(actions)} fix action(s)")
    return code


def _preview_notes(reader, op) -> list[dict]:
    """Rail-free preview rows through the engine's NotesWriter read seam.

    WriteGate.dry_run_notes is apply-time only (the dry-run context
    refuses context.write), so the verb previews over its own read
    connection like the host's preview_notes_write does."""
    from cquarry.writenotes import NotesWriter

    writer = NotesWriter(reader)
    plan = writer.plan_notes(
        normalize_colnames=op.normalize_colnames,
        nfc_normalize_docs=op.nfc_normalize_docs,
        set_notes=list(op.set_notes) or None,
        repoints=list(op.repoints) or None,
        gc_resources=op.gc_resources,
    )
    return writer.dry_run(plan)


def _run_fix_normalize_notes(context, args, *, effective_write: bool) -> int:
    """NFC-normalize every stored note doc through the host's notes seam.

    Upstream's fix is a whole-library pass over the notes sidecar, so
    --ids and --search do not narrow it. An absent or already-normalized
    sidecar is an honest no-op; the apply-time snapshot, closed-Calibre
    guard, and verification reporting belong to WriteGate.apply_notes."""
    json_mode = args.quiet or args.format == "json"
    op = context.plan.plan_notes(nfc_normalize_docs=True)
    try:
        from cquarry.writenotes import NotesWriteError
    except ImportError:
        print(
            "ERROR: the notes write seam needs cquarry >= 2.15.0 (the"
            " opt-in cquarry.writenotes tier); the installed engine is older",
            file=sys.stderr,
        )
        return 2
    try:
        rows = _preview_notes(context.db, op)
    except (NotesWriteError, ValueError) as exc:
        # A linked sidecar or a planning I/O failure is a typed refusal (#239).
        print(f"ERROR: {exc}", file=sys.stderr)
        return 2
    actions = [f"{row['target']}: {row['effect']}" for row in rows]
    lines = [f"  note {action}" for action in actions]
    if not effective_write:
        if _emit_json(
            context,
            args,
            {
                "action_count": len(actions),
                "actions": actions,
                "applied": False,
                "deferred": [],
                "dry_run": True,
                "exit_code": 0,
                "key": args.key,
                "plan_lines": lines,
            },
        ):
            return 2
        if args.format == "json":
            return 0
        print("DRY RUN: fix plan (--apply executes)")
        if not args.quiet:
            for line in lines:
                print(line)
        print(f"plan: {len(actions)} action(s)")
        return 0

    if args.format == "text" and not args.quiet:
        for line in lines:
            print(line)
    if not actions:
        if _emit_json(
            context,
            args,
            {
                "action_count": 0,
                "actions": [],
                "applied": False,
                "deferred": [],
                "dry_run": False,
                "exit_code": 0,
                "key": args.key,
                "plan_lines": lines,
            },
        ):
            return 2
        if args.format != "json":
            print("nothing to apply")
        return 0

    code = context.write.apply_notes(
        context.db_path, op, backup_dir=context.backup_dir, quiet=json_mode
    )
    if _emit_json(
        context,
        args,
        {
            "action_count": len(actions),
            "actions": actions,
            "applied": code == 0,
            "deferred": [],
            "dry_run": False,
            "exit_code": code,
            "key": args.key,
            "plan_lines": lines,
        },
    ):
        return 2
    if args.format != "json":
        if code == 0:
            print(f"applied {len(actions)} fix action(s)")
    return code


def _run_fix_mobi_asin(
    context,
    args,
    ids: list[int],
    db,
    books_by_id: dict[int, dict],
    *,
    effective_write: bool,
) -> int:
    """Stage EXTH repairs and replace the formats through WriteGate."""
    updates: list[tuple[int, str, Path, str]] = []
    lines: list[str] = []
    formats_bulk = db.get_formats_bulk(ids)
    for book_id in ids:
        book = books_by_id.get(book_id)
        if not book:
            lines.append(f"  #{book_id}: MISSING BOOK, skipped")
            continue
        formats = formats_bulk.get(book_id, {})
        found_any = False
        asin_source, asin = _resolve_asin(book)
        if not asin:
            lines.append(f"  #{book_id}: no ASIN or uuid available, skipped")
            continue
        for fmt in MOBI_FORMATS:
            detail = formats.get(fmt)
            if detail is None:
                continue
            path = Path(detail["path"])
            if not path.is_file():
                lines.append(f"  #{book_id} {fmt}: FILE MISSING ({path.name}), skipped")
                continue
            found_any = True
            try:
                exth = mobi_exth.read_exth(path, for_update=True)
            except (mobi_exth.NotMobiError, OSError) as exc:
                lines.append(f"  #{book_id} {fmt}: skipped ({exc})")
                continue
            asin_bytes = asin.encode("utf-8", "replace")
            if (
                exth.get(113) == asin_bytes
                and exth.get(504) == asin_bytes
                and exth.get(501) == b"EBOK"
            ):
                lines.append(
                    f"  #{book_id} {fmt}: EXTH ASIN/EBOK already matches {asin!r}"
                )
                continue
            updates.append((book_id, fmt, path, asin))
            lines.append(
                f"  #{book_id} {fmt}: set EXTH 113/504={asin!r} ({asin_source}), 501=EBOK"
            )
        if not found_any:
            lines.append(f"  #{book_id}: no MOBI/AZW/AZW3 format on disk, skipped")

    if not effective_write:
        if _emit_json(
            context,
            args,
            {
                "action_count": len(updates),
                "actions": [
                    f"update EXTH ASIN={asin} (EBOK) on book {bid} {fmt}"
                    for bid, fmt, _path, asin in updates
                ],
                "applied": False,
                "deferred": [],
                "dry_run": True,
                "exit_code": 0,
                "key": args.key,
                "plan_lines": lines,
            },
        ):
            return 2
        if args.format == "json":
            return 0
        print("DRY RUN: fix plan (--apply executes)")
        if not args.quiet:
            for line in lines:
                print(line)
        print(f"plan: {len(updates)} MOBI EXTH update(s)")
        return 0

    if not updates:
        if _emit_json(
            context,
            args,
            {
                "action_count": 0,
                "actions": [],
                "applied": False,
                "deferred": [],
                "dry_run": False,
                "exit_code": 0,
                "key": args.key,
                "plan_lines": lines,
            },
        ):
            return 2
        if args.format != "json":
            if not args.quiet:
                for line in lines:
                    print(line)
            print("nothing to apply")
        return 0

    quiet = args.quiet or args.format == "json"
    actions = []
    applied_keys: list[tuple[int, str, str]] = []
    skipped: list[str] = []
    with tempfile.TemporaryDirectory(prefix="quality-check-mobi-") as scratch:
        for index, (book_id, fmt, path, asin) in enumerate(updates):
            staged = Path(scratch) / f"{index}.{fmt.lower()}"
            shutil.copyfile(path, staged)
            with staged.open("rb") as original:
                digest = hashlib.file_digest(original, "sha256").hexdigest()
            try:
                mobi_exth.update_exth_asin(staged, asin, b"EBOK")
            except mobi_exth.NotMobiError as exc:
                # The staging probe validated this file moments ago; a
                # divergence at apply time (a race, a copy divergence) is
                # a per-book skip, never a whole-run abort (#158).
                skipped.append(f"  #{book_id} {fmt}: apply refused ({exc})")
                continue
            actions.append(
                context.plan.plan_replace_format(
                    book_id, fmt, staged, expected_digest=digest
                )
            )
            applied_keys.append((book_id, fmt, asin))
        code = _apply_actions(context, actions, json_mode=quiet)

    if _emit_json(
        context,
        args,
        {
            "action_count": len(actions),
            "actions": [
                f"update EXTH ASIN={asin} (EBOK) on book {bid} {fmt}"
                for bid, fmt, asin in applied_keys
            ],
            "applied": code == 0,
            "deferred": [],
            "dry_run": False,
            "exit_code": code,
            "key": args.key,
            "plan_lines": lines,
            "skipped": skipped,
        },
    ):
        return 2
    if args.format == "json":
        return code
    if not args.quiet:
        for line in lines:
            print(line)
        for line in skipped:
            print(line)
    if code == 0:
        print(f"applied {len(actions)} MOBI EXTH update(s)")
    return code


def _plan_fix(context, args, ids, db, books_by_id):
    from cquarry.helpers import unpipe_author

    actions = []
    lines = []
    deferred: list[str] = []
    key = args.key
    quiet = args.quiet or args.format == "json"
    rename_scope = ids if args.ids is not None or args.search is not None else None
    if key == "fix_author_initials":
        key = "fix_reformat_initials"
    elif key == "fix_author_ascii":
        key = "fix_ascii_authors"

    ts_order, ts_articles = (
        checks_db.title_sort_prefs(db) if key == "fix_title_sort" else (None, None)
    )
    comments_map = db.get_comments() if key == "fix_normalize_fields" else None
    custom_text_cols = (
        [
            col
            for col in db.get_custom_columns().values()
            if (col.get("datatype") or "").lower() in ("text", "comments", "series")
        ]
        if key == "fix_normalize_fields"
        else []
    )
    seen_entity_renames: set[tuple[str, str, str]] = set()
    formats_bulk = db.get_formats_bulk(ids) if key == "check_fix_book_size" else None

    for book_id in ids:
        book = books_by_id.get(book_id)
        if not book:
            lines.append(f"  #{book_id}: MISSING BOOK, skipped")
            continue
        authors = [unpipe_author(a) for a in (book.get("authors") or [])]

        if key == "fix_swap_author_names":
            if not authors:
                lines.append(f"  #{book_id}: no authors, skipped")
                continue
            target_with_comma = "," not in authors[0]
            swapped = [_swap_author_name(a, target_with_comma) for a in authors]
            if swapped != authors:
                actions.append(
                    context.plan.plan_set_authors(book_id, swapped, quiet=quiet)
                )
                lines.append(f"  #{book_id}: authors swap -> {swapped}")
            else:
                lines.append(f"  #{book_id}: authors unchanged")

        elif key == "fix_reformat_initials":
            new_authors = [
                checks_db.formatted_author_initials(a, args.initials_mode)
                for a in authors
            ]
            if new_authors != authors:
                actions.append(
                    context.plan.plan_set_authors(book_id, new_authors, quiet=quiet)
                )
                lines.append(f"  #{book_id}: initials -> {new_authors}")
            else:
                lines.append(
                    f"  #{book_id}: initials already match {args.initials_mode}"
                )

        elif key == "fix_ascii_authors":
            new_authors = []
            for author in authors:
                # .strip() drops the boundary space a dropped non-Latin
                # glyph leaves behind ("René 王" decoded to "Rene ");
                # an all-non-Latin name still defers (#158).
                decoded = checks_db._decode_ascii(author).strip()
                if not decoded and decoded != author:
                    deferred.append(f"#{book_id} {author!r} has no ASCII form")
                    decoded = author
                new_authors.append(decoded)
            if new_authors != authors:
                actions.append(
                    context.plan.plan_set_authors(book_id, new_authors, quiet=quiet)
                )
                lines.append(f"  #{book_id}: ascii -> {new_authors}")
            elif all(author.isascii() for author in authors):
                lines.append(f"  #{book_id}: authors already ASCII")

        elif key == "fix_author_sort":
            computed = checks_db.compute_author_sort(db, book_id, book)
            stored = book.get("author_sort") or ""
            if computed and computed != stored:
                actions.append(
                    context.plan.plan_set_author_sort(book_id, computed, quiet=quiet)
                )
                lines.append(f"  #{book_id}: author sort -> {computed!r}")
            else:
                lines.append(f"  #{book_id}: author sort already current")

        elif key == "fix_title_sort":
            computed = checks_db.compute_title_sort(
                book, ts_order=ts_order, ts_articles=ts_articles
            )
            stored = book.get("title_sort") or ""
            if computed != stored:
                actions.append(
                    context.plan.plan_set_title_sort(book_id, computed, quiet=quiet)
                )
                lines.append(f"  #{book_id}: title sort -> {computed!r}")
            else:
                lines.append(f"  #{book_id}: title sort already current")

        elif key == "check_fix_book_size":
            formats = formats_bulk.get(book_id, {})
            if not formats:
                continue
            for fmt, detail in sorted(formats.items()):
                path = Path(detail["path"])
                if not path.is_file():
                    lines.append(
                        f"  #{book_id} {fmt}: FILE MISSING ({path.name}), skipped"
                    )
                    continue
                actual = path.stat().st_size
                stored_size = detail.get("size_bytes")
                if actual != stored_size:
                    actions.append(
                        context.plan.plan_refresh_format_size(
                            book_id, fmt, detail["name"], actual, quiet=quiet
                        )
                    )
                    lines.append(
                        f"  #{book_id} {fmt}: size {stored_size} -> {actual} bytes"
                    )

        elif key == "check_fix_book_paths":
            existing = (book.get("path") or "").replace("\\", "/")
            expected = checks_db.construct_expected_book_path(
                book_id, book.get("title") or "", book.get("authors") or []
            )
            if existing == expected:
                continue
            lines.append(f"  #{book_id}: path {existing!r} -> {expected!r}")
            actions.append(context.plan.plan_update_path(book_id, quiet=quiet))

        elif key == "fix_normalize_fields":
            title = book.get("title") or ""
            norm_title = _normalize_nfc(title)
            if title != norm_title:
                actions.append(
                    context.plan.plan_set_title(book_id, norm_title, quiet=quiet)
                )
                lines.append(f"  #{book_id}: title NFC normalized")

            raw_authors = list(book.get("authors") or [])
            norm_authors = _normalize_nfc(raw_authors)
            if raw_authors != norm_authors:
                actions.append(
                    context.plan.plan_set_authors(
                        book_id, [unpipe_author(a) for a in norm_authors], quiet=quiet
                    )
                )
                lines.append(f"  #{book_id}: authors NFC normalized -> {norm_authors}")

            asort = book.get("author_sort") or ""
            norm_asort = _normalize_nfc(asort)
            if asort != norm_asort:
                actions.append(
                    context.plan.plan_set_author_sort(book_id, norm_asort, quiet=quiet)
                )
                lines.append(f"  #{book_id}: author_sort NFC normalized")

            tsort = book.get("title_sort") or ""
            norm_tsort = _normalize_nfc(tsort)
            if tsort != norm_tsort:
                actions.append(
                    context.plan.plan_set_title_sort(book_id, norm_tsort, quiet=quiet)
                )
                lines.append(f"  #{book_id}: title_sort NFC normalized")

            publisher = book.get("publisher") or ""
            norm_pub = _normalize_nfc(publisher)
            if publisher != norm_pub:
                actions.append(
                    context.plan.plan_set_publisher(book_id, norm_pub, quiet=quiet)
                )
                lines.append(f"  #{book_id}: publisher NFC normalized -> {norm_pub!r}")

            comments = comments_map.get(book_id) if comments_map is not None else None
            if comments:
                norm_comments = _normalize_nfc(comments)
                if comments != norm_comments:
                    actions.append(
                        context.plan.plan_set_comments(
                            book_id, norm_comments, quiet=quiet
                        )
                    )
                    lines.append(f"  #{book_id}: comments NFC normalized")

            series = book.get("series") or ""
            norm_series = _normalize_nfc(series)
            if series and series != norm_series:
                if series.strip() != series or "  " in series:
                    # The engine strips `old` before row resolution, so a
                    # padded spelling can never match its own row and the
                    # scoped rename would roll the batch back at apply
                    # (#158). The per-book gated write fixes the value as
                    # stored, preserving the series index.
                    index = book.get("series_index")
                    index_f = float(index) if isinstance(index, (int, float)) else None
                    actions.append(
                        context.plan.plan_set_series(
                            book_id, norm_series.strip(), index_f, quiet=quiet
                        )
                    )
                    lines.append(
                        f"  series {series!r}: NFC normalized -> {norm_series.strip()!r}"
                    )
                else:
                    rkey = ("series", series, norm_series)
                    if rkey not in seen_entity_renames:
                        seen_entity_renames.add(rkey)
                        actions.append(
                            context.plan.plan_rename_entity(
                                "series",
                                series,
                                norm_series,
                                restrict_to_book_ids=rename_scope,
                                quiet=quiet,
                            )
                        )
                        lines.append(
                            f"  series {series!r}: NFC normalized -> {norm_series!r}"
                        )

            raw_tags = book.get("tags") or []
            padded_tags = [
                t
                for t in raw_tags
                if isinstance(t, str)
                and (t != _normalize_nfc(t))
                and (t.strip() != t or "  " in t)
            ]
            if padded_tags:
                # Same rename_entity refusal shape as the series arm
                # (#158): one per-book write normalizes the whole list,
                # stripping the boundary whitespace a scoped rename could
                # never match.
                norm_tags = [_normalize_nfc(t).strip() for t in raw_tags]
                actions.append(
                    context.plan.plan_set_tags(book_id, norm_tags, quiet=quiet)
                )
                lines.append(f"  #{book_id}: tags NFC normalized -> {norm_tags}")
            else:
                for tag in raw_tags:
                    norm_tag = _normalize_nfc(tag)
                    if tag != norm_tag:
                        rkey = ("tags", tag, norm_tag)
                        if rkey not in seen_entity_renames:
                            seen_entity_renames.add(rkey)
                            actions.append(
                                context.plan.plan_rename_entity(
                                    "tags",
                                    tag,
                                    norm_tag,
                                    restrict_to_book_ids=rename_scope,
                                    quiet=quiet,
                                )
                            )
                            lines.append(
                                f"  tag {tag!r}: NFC normalized -> {norm_tag!r}"
                            )

            for col in custom_text_cols:
                label = "#" + col["label"]
                val = db.field(book_id, label)
                if not val:
                    continue
                norm_val = _normalize_nfc(val)
                if val == norm_val:
                    continue
                if not col["editable"]:
                    deferred.append(f"#{book_id} {label} non-NFC (column is read-only)")
                    continue
                datatype = col["datatype"].lower()
                renamable = datatype == "series" or (
                    datatype == "text" and col.get("normalized")
                )
                if not renamable:
                    # Comments and non-normalized storage have no entity
                    # row to rename; the per-book gated write normalizes
                    # the value as stored.
                    actions.append(
                        context.plan.plan_set_column(
                            book_id, label, norm_val, quiet=quiet
                        )
                    )
                    lines.append(f"  #{book_id} {label}: NFC normalized")
                    continue
                if isinstance(val, list):
                    # Multi-valued link-table text: one scoped rename per
                    # distinct non-NFC item.
                    items = [item for item in val if isinstance(item, str) and item]
                elif isinstance(val, str):
                    items = [val]
                else:
                    items = []
                for item in items:
                    norm_item = _normalize_nfc(item)
                    if item == norm_item:
                        continue
                    if item.strip() != item or "  " in item:
                        # The engine collapses whitespace before row
                        # resolution, so such spellings cannot resolve;
                        # the per-book write normalizes them anyway and
                        # one write covers the whole value.
                        actions.append(
                            context.plan.plan_set_column(
                                book_id, label, norm_val, quiet=quiet
                            )
                        )
                        lines.append(f"  #{book_id} {label}: NFC normalized")
                        break
                    rkey = (label, item, norm_item)
                    if rkey in seen_entity_renames:
                        continue
                    seen_entity_renames.add(rkey)
                    actions.append(
                        context.plan.plan_rename_entity(
                            label,
                            item,
                            norm_item,
                            restrict_to_book_ids=rename_scope,
                            quiet=quiet,
                        )
                    )
                    lines.append(f"  {label} {item!r}: NFC normalized -> {norm_item!r}")

    return actions, lines, deferred
