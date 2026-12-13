# Ported from kiwidude68/calibre_plugins quality_check (GPL-3), copyright
# kiwidude/Grant Drake, for the CalibreQuarry plugin host. The verb
# surface is the recorded CLI twin of upstream's GUI menus (the crosswalk
# rows name every mapping): the check runner replaces the marked-ids
# display, the fix verbs ride the host's WriteGate, the saved-regex
# content search carries upstream's scopes and options, and the
# exclusion lists persist in the plugin's contract-2 config per library
# (upstream's library-database prefs is the recorded storage
# substitution). Provenance: README.md and spec.md.

"""The quality_check plugin: the check battery, the gated fixes, and the
saved-regex ePub content search.

Verbs (all dry-run safe; fixes demand --apply):

  check [--family all|metadata|missing|covers|mobi|epub] [--ids/--search]
        [--max-tags N] [--initials-mode A.B.] [--cover-mode ...]
        [--format text|json]
  fix --key KEY [--ids ID,... | --search QUERY] [--initials-mode A.B.]
        [--dry-run] [--format text|json]
  search-epub --pattern P [--scope html,plaintext,css,opf,ncx,zip]
        [--ignore-case|--case-sensitive] [--all-matches] [--exclude-matches]
        [--ids ID,... | --search QUERY] [--format text|json]
  exclude --check KEY --add ID | --list [--check KEY] | --remove ID --check KEY
        [--format text|json]
"""

from __future__ import annotations

import argparse
import hashlib
import json
import math
import re
import shutil
import sys
import tempfile
import unicodedata
import zipfile
from collections import defaultdict
from pathlib import Path

from . import checks_db, checks_epub, mobi_exth
from .checks_db import DEFAULT_MAX_TAGS, MISSING_SEARCHES, MOBI_FORMATS

#: The ePub battery: check_key -> evaluate(epub_book) -> bool|None.
EPUB_CHECKS = {
    "check_epub_jacket": checks_epub.check_epub_jacket,
    "check_epub_no_jacket": checks_epub.check_epub_no_jacket,
    "check_epub_legacy_jacket": checks_epub.check_epub_legacy_jacket,
    "check_epub_multiple_jackets": checks_epub.check_epub_multiple_jackets,
    "check_epub_no_container": checks_epub.check_no_container,
    "check_epub_namespaces": checks_epub.check_namespaces,
    "check_epub_non_dc_metadata": checks_epub.check_non_dc_metadata,
    "check_epub_files_missing": checks_epub.check_opf_files_missing,
    "check_epub_unmanifested_files": checks_epub.check_unmanifested_files,
    "check_epub_unused_css": checks_epub.check_unused_css,
    "check_epub_unused_images": checks_epub.check_unused_images,
    "check_epub_broken_images": checks_epub.check_broken_image_links,
    "check_epub_itunes": checks_epub.check_itunes_files,
    "check_epub_bookmark": checks_epub.check_bookmark_file,
    "check_epub_os_artifacts": checks_epub.check_os_artifacts,
    "check_epub_inside_epub": checks_epub.check_inside_epub,
    "check_epub_corrupt_zip": checks_epub.check_corrupt_zip_entry,
    "check_epub_toc_hierarchy": checks_epub.check_toc_hierarchical,
    "check_epub_toc_size": checks_epub.check_toc_size,
    "check_epub_toc_broken": checks_epub.check_toc_broken_links,
    "check_epub_guide_broken": checks_epub.check_guide_broken_links,
    "check_epub_repl_cover": checks_epub.check_replaceable_cover,
    "check_epub_no_repl_cover": checks_epub.check_no_replaceable_cover,
    "check_epub_svg_cover": checks_epub.check_calibre_svg_cover,
    "check_epub_no_svg_cover": checks_epub.check_no_calibre_svg_cover,
    "check_epub_converted": checks_epub.check_conversion,
    "check_epub_not_converted": checks_epub.check_not_converted,
    "check_epub_html_oversize": checks_epub.check_html_size,
    "check_epub_drm": checks_epub.check_drm,
    "check_epub_adobe_meta_tags": checks_epub.check_drm_meta,
    "check_epub_address_tags": checks_epub.check_address_tags,
    "check_epub_embedded_fonts": checks_epub.check_embedded_fonts,
    "check_epub_font_face": checks_epub.check_font_faces,
    "check_epub_xpgt_margins": checks_epub.check_xpgt_margins,
    "check_epub_inline_xpgt": checks_epub.check_inline_xpgt_links,
    "check_epub_css_justify": checks_epub.check_css_justify,
    "check_epub_css_margins": checks_epub.check_css_margins,
    "check_epub_css_no_margins": checks_epub.check_css_no_margins,
    "check_epub_inline_margins": checks_epub.check_inline_margins,
    "check_epub_javascript": checks_epub.check_javascript,
    "check_epub_smarten_punctuation": checks_epub.check_smarten_punctuation,
}

#: The metadata-quality family: check_key -> (fn(db, book_id, **kw)).
METADATA_CHECKS = {
    "check_title_sort": lambda db, bid, **kw: checks_db.check_title_sort(
        db,
        bid,
        book=kw.get("book"),
        ts_order=kw.get("ts_order"),
        ts_articles=kw.get("ts_articles"),
    ),
    "check_author_sort": lambda db, bid, **kw: checks_db.check_author_sort(
        db, bid, book=kw.get("book")
    ),
    "check_isbn": lambda db, bid, **kw: checks_db.check_isbn_checksum(
        db, bid, book=kw.get("book")
    ),
    "check_pubdate": lambda db, bid, **kw: checks_db.check_pubdate_unchanged(
        db, bid, book=kw.get("book")
    ),
    "check_excess_tags": lambda db, bid, **kw: checks_db.check_excess_tags(
        db, bid, kw.get("max_tags", DEFAULT_MAX_TAGS), book=kw.get("book")
    ),
    "check_html_comments": lambda db, bid, **kw: checks_db.check_html_in_comments(
        db, bid, comments_map=kw.get("comments_map")
    ),
    "check_no_html_comments": lambda db, bid, **kw: checks_db.check_no_html_in_comments(
        db, bid, comments_map=kw.get("comments_map")
    ),
    "check_authors_commas": lambda db, bid, **kw: checks_db.check_authors_commas(
        db, bid, book=kw.get("book")
    ),
    "check_authors_no_commas": lambda db, bid, **kw: checks_db.check_authors_no_commas(
        db, bid, book=kw.get("book")
    ),
    "check_authors_case": lambda db, bid, **kw: checks_db.check_authors_case(
        db, bid, book=kw.get("book")
    ),
    "check_authors_non_alphabetic": lambda db, bid, **kw: (
        checks_db.check_authors_non_alpha(db, bid, book=kw.get("book"))
    ),
    "check_authors_non_ascii": lambda db, bid, **kw: checks_db.check_authors_non_ascii(
        db, bid, book=kw.get("book")
    ),
    "check_authors_initials": lambda db, bid, **kw: checks_db.check_authors_initials(
        db, bid, kw.get("initials_mode", "A.B."), book=kw.get("book")
    ),
    "check_titles_series": lambda db, bid, **kw: (
        checks_db.check_titles_with_series_info(db, bid, book=kw.get("book"))
    ),
    "check_title_case": lambda db, bid, **kw: checks_db.check_title_case(
        db, bid, book=kw.get("book")
    ),
    "check_dup_isbn": lambda db, bid, **kw: False,
    "check_duplicate_series": lambda db, bid, **kw: False,
    "check_series_gaps": lambda db, bid, **kw: False,
    "check_series_pubdate": lambda db, bid, **kw: False,
}

MOBI_CHECKS = {
    "check_mobi_missing_ebok": lambda db, bid, **kw: checks_db.check_mobi_missing_ebok(
        db, bid, exth_by_fmt=kw.get("exth_by_fmt")
    ),
    "check_mobi_missing_asin": lambda db, bid, **kw: checks_db.check_mobi_missing_asin(
        db, bid, exth_by_fmt=kw.get("exth_by_fmt")
    ),
    "check_mobi_share_disabled": lambda db, bid, **kw: (
        checks_db.check_mobi_share_disabled(db, bid, exth_by_fmt=kw.get("exth_by_fmt"))
    ),
    "check_mobi_clipping_limit": lambda db, bid, **kw: (
        checks_db.check_mobi_clipping_limit(db, bid, exth_by_fmt=kw.get("exth_by_fmt"))
    ),
}

FAMILIES = {
    "metadata": METADATA_CHECKS,
    "missing": {},  # the saved-search family runs separately
    "covers": {},  # the cover checks run with their mode flags
    "mobi": MOBI_CHECKS,
    "epub": EPUB_CHECKS,
}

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
SEARCH_HISTORY_LIMIT = 10
SEARCH_EPUB_SCOPES = frozenset({"html", "plaintext", "css", "opf", "ncx", "zip"})


def _parse_args(parser: argparse.ArgumentParser, argv: list[str]):
    """Strict argparse wrapper: exits 2 on bad flags/typos, 0 on --help."""
    try:
        return parser.parse_args(argv), None
    except SystemExit as exc:
        code = int(exc.code) if isinstance(exc.code, int) else 2
        return None, code


def _add_report_options(parser):
    destination = parser.add_mutually_exclusive_group()
    destination.add_argument(
        "--output", metavar="PATH", help="write the report to a file"
    )
    destination.add_argument(
        "--page", action="store_true", help="page the interactive text report"
    )


def _emit_report(context, args, report: str, *, title: str) -> int:
    if args.page:
        context.page(title, report)
        return 0
    try:
        with context.open_output(args.output) as (stream, _path):
            print(report, file=stream)
    except (ValueError, OSError) as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return 2
    return 0


def _progress_books(context, book_ids, title: str, *, quiet: bool):
    with context.progress(len(book_ids), title, quiet=quiet) as bar:
        for book_id in book_ids:
            yield book_id
            bar.update(1)


def _apply_actions(context, actions, *, json_mode: bool) -> int:
    """Execute actions via WriteGate, keeping stdout clean in JSON mode."""
    return context.write.apply(
        context.db_path,
        actions,
        backup_dir=context.backup_dir,
        quiet=json_mode,
    )


def _scope(context, args, db, books_by_id=None):
    if getattr(args, "ids", None):
        return set(_parse_ids(args.ids))
    if getattr(args, "search", None):
        return set(db.search(args.search))
    if books_by_id is not None:
        return set(books_by_id)
    return set(db.all_ids())


def _parse_ids(raw):
    return [int(p.strip()) for p in raw.split(",") if p.strip()]


def _exclusions_config(context):
    config = context.load_config()
    libraries = config.setdefault("libraries", {})
    key = context.library_key()
    if key not in libraries:
        legacy = str(Path(context.db_path).resolve())
        libraries[key] = libraries.pop(legacy, {})
    return config, libraries[key].setdefault("exclusionsByCheck", {})


def _exclusions_map(context) -> dict[str, set[int]]:
    """Per-library exclusions loaded once per run: {check_key: {book_ids}}."""
    _config, raw = _exclusions_config(context)
    return {k: set(v) for k, v in raw.items()}


def check(context, argv: list[str]) -> int:
    """The battery: run the families, report flagged ids per check."""
    from cquarry.search import ParseException

    parser = argparse.ArgumentParser(prog="quality_check check")
    parser.add_argument(
        "--family",
        default="all",
        choices=("all", "metadata", "missing", "covers", "mobi", "epub"),
    )
    scope = parser.add_mutually_exclusive_group()
    scope.add_argument("--ids", default=None)
    scope.add_argument("--search", default=None)
    parser.add_argument("--max-tags", type=int, default=DEFAULT_MAX_TAGS)
    parser.add_argument(
        "--initials-mode", default="A.B.", choices=("A.B.", "A. B.", "A B", "AB")
    )
    parser.add_argument(
        "--cover-mode",
        default=None,
        choices=("no-cover", "size", "dimensions", "aspect"),
    )
    parser.add_argument("--cover-op", default="lt", choices=("lt", "gt", "eq", "neq"))
    parser.add_argument("--cover-size", type=float, default=None)
    parser.add_argument("--cover-width", type=int, default=0)
    parser.add_argument("--cover-height", type=int, default=0)
    parser.add_argument("--cover-aspect", type=float, default=None)
    parser.add_argument("--cover-tolerance", type=float, default=10.0)
    parser.add_argument("--format", default="text", choices=("text", "json"))
    _add_report_options(parser)
    args, parse_code = _parse_args(parser, argv)
    if parse_code is not None:
        return parse_code
    if args.page and args.format != "text":
        print("ERROR: --page requires text output", file=sys.stderr)
        return 2
    db = context.db
    books_by_id = {b["id"]: b for b in db.get_all_books()}
    try:
        targets = _scope(context, args, db, books_by_id=books_by_id)
    except (ValueError, ParseException) as exc:
        selector = "--search" if args.search is not None else "--ids"
        print(f"ERROR: invalid {selector}: {exc}", file=sys.stderr)
        return 2
    exclusions_by_check = _exclusions_map(context)
    results: dict[str, list[int]] = defaultdict(list)
    errors: list[str] = []
    sorted_targets = sorted(targets)

    # -- missing family: saved-search expressions carried verbatim --
    if args.family in ("all", "missing"):
        for key, expr in MISSING_SEARCHES:
            try:
                found = db.search(expr) & targets
            except Exception as exc:
                errors.append(f"{key}: {exc!r}")
                continue
            if found:
                excluded = exclusions_by_check.get(key, set())
                kept = sorted(found - excluded)
                if kept:
                    results[key] = kept

    # -- metadata family (bulk-prefetched rows & comments, zero N+1 queries) --
    if args.family in ("all", "metadata"):
        ts_order, ts_articles = checks_db.title_sort_prefs(db)
        comments_map = db.get_comments()
        isbn_groups: dict[str, set[int]] = defaultdict(set)
        series_groups: dict[tuple[str, float], set[int]] = defaultdict(set)
        series_ints: dict[str, set[int]] = defaultdict(set)
        for book_id in sorted_targets:
            book = books_by_id.get(book_id)
            if not book:
                continue
            isbn = (book.get("identifiers") or {}).get("isbn", "")
            if isbn:
                isbn_groups[isbn].add(book_id)
            series = book.get("series")
            if series:
                idx = float(book.get("series_index") or 0)
                series_groups[(series, round(idx, 4))].add(book_id)
                if idx > 0 and idx == int(idx):
                    series_ints[series].add(int(idx))
        series_disordered = checks_db.find_disordered_series_books(
            db, sorted_targets, books_by_id=books_by_id
        )
        base_kw = {
            "max_tags": args.max_tags,
            "initials_mode": args.initials_mode,
            "comments_map": comments_map,
            "ts_order": ts_order,
            "ts_articles": ts_articles,
        }
        for key, fn in METADATA_CHECKS.items():
            excluded = exclusions_by_check.get(key, set())
            flagged = []
            for book_id in sorted_targets:
                book = books_by_id.get(book_id)
                try:
                    if key in ("check_dup_isbn", "check_duplicate_isbn"):
                        hit = checks_db.check_duplicate_isbn(
                            db, book_id, isbn_groups, book=book
                        )
                    elif key == "check_duplicate_series":
                        hit = checks_db.check_duplicate_series(
                            db, book_id, series_groups, book=book
                        )
                    elif key == "check_series_gaps":
                        hit = checks_db.check_series_gaps(
                            db, book_id, series_ints, book=book
                        )
                    elif key == "check_series_pubdate":
                        hit = checks_db.check_series_pubdate_order(
                            db, book_id, series_disordered
                        )
                    else:
                        hit = fn(db, book_id, book=book, **base_kw)
                except Exception as exc:
                    errors.append(f"{key} #{book_id}: {exc!r}")
                    continue
                if hit and book_id not in excluded:
                    flagged.append(book_id)
            if flagged:
                results[key] = flagged

    # -- covers family --
    cover_mode = args.cover_mode
    if cover_mode is None:
        if args.cover_size is not None:
            cover_mode = "size"
        elif args.cover_width or args.cover_height:
            cover_mode = "dimensions"
        elif args.cover_aspect is not None:
            cover_mode = "aspect"
        elif args.family == "covers":
            cover_mode = "no-cover"
    if args.family in ("all", "covers") and cover_mode is not None:
        cover_key = f"check_cover_{cover_mode.replace('-', '_')}"
        excluded = exclusions_by_check.get(cover_key, set())
        flagged = []
        for book_id in sorted_targets:
            try:
                if cover_mode == "no-cover":
                    hit = checks_db.check_cover_size(db, book_id, None, 0)
                elif cover_mode == "size":
                    kb = args.cover_size if args.cover_size is not None else 0.0
                    hit = checks_db.check_cover_size(
                        db, book_id, args.cover_op == "lt", kb
                    )
                elif cover_mode == "dimensions":
                    hit = checks_db.check_cover_dimensions(
                        db, book_id, args.cover_op, args.cover_width, args.cover_height
                    )
                elif cover_mode == "aspect":
                    ratio = args.cover_aspect if args.cover_aspect is not None else 0.66
                    hit = checks_db.check_cover_aspect(
                        db, book_id, args.cover_op, ratio, args.cover_tolerance
                    )
                else:
                    hit = False
            except Exception as exc:
                errors.append(f"{cover_key} #{book_id}: {exc!r}")
                continue
            if hit and book_id not in excluded:
                flagged.append(book_id)
        if flagged:
            results[cover_key] = flagged

    # -- mobi family (read each MOBI header at most once per book) --
    if args.family in ("all", "mobi"):
        mobi_upper = {f.upper() for f in MOBI_FORMATS}
        exth_cache: dict[int, dict[str, dict[int, bytes]]] = {}
        for book_id in sorted_targets:
            book = books_by_id.get(book_id)
            fmts = {f.upper() for f in (book.get("formats") or ())} if book else None
            if fmts is not None and not (fmts & mobi_upper):
                exth_cache[book_id] = {}
            else:
                exth_cache[book_id] = checks_db.read_book_mobi_exth(db, book_id)
        for key, fn in MOBI_CHECKS.items():
            excluded = exclusions_by_check.get(key, set())
            flagged = [
                b
                for b in sorted_targets
                if b not in excluded and fn(db, b, exth_by_fmt=exth_cache[b])
            ]
            if flagged:
                results[key] = flagged

    # -- epub family (cached member reads per EpubBook) --
    if args.family in ("all", "epub"):
        for book_id in _progress_books(
            context, sorted_targets, "Checking EPUBs", quiet=args.format == "json"
        ):
            book_row = books_by_id.get(book_id)
            if book_row is not None and "EPUB" not in {
                f.upper() for f in (book_row.get("formats") or ())
            }:
                continue
            formats = context.format_paths(book_id)
            epub = next((p for f, p in formats.items() if f.upper() == "EPUB"), None)
            if epub is None or not Path(epub).exists():
                continue
            try:
                book = checks_epub.EpubBook(Path(epub))
            except (*checks_epub.ARCHIVE_READ_ERRORS, KeyError):
                if book_id not in exclusions_by_check.get(
                    "check_epub_corrupt_zip", set()
                ):
                    results["check_epub_corrupt_zip"].append(book_id)
                continue
            with book:
                for key, fn in EPUB_CHECKS.items():
                    if book_id in exclusions_by_check.get(key, set()):
                        continue
                    try:
                        hit = fn(book)
                    except Exception as exc:
                        errors.append(f"{key} #{book_id}: {exc!r}")
                        continue
                    if hit is True:
                        results[key].append(book_id)

    if args.format == "json":
        payload = {
            "checks_run": len(results),
            "errors": errors,
            "results": {k: v for k, v in sorted(results.items())},
            "scope": len(targets),
        }
        report = json.dumps(payload, indent=1, sort_keys=True)
    else:
        total = sum(len(v) for v in results.values())
        lines = [
            f"check: scope {len(targets)} book(s), {len(results)} check(s) with findings"
        ]
        for key in sorted(results):
            ids = ", ".join(f"#{b}" for b in results[key])
            lines.append(f"  {key}: {len(results[key])} book(s) [{ids}]")
        lines.append(f"summary: {total} finding(s)")
        if errors:
            lines.append(
                f"check errors ({len(errors)}): the checks named below raised "
                "and are NOT counted as findings:"
            )
            lines.extend(f"  {line}" for line in errors)
        report = "\n".join(lines)
    code = _emit_report(context, args, report, title="quality_check check")
    return code or int(bool(results))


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
    scope.add_argument("--ids", default=None)
    scope.add_argument("--search", default=None)
    parser.add_argument(
        "--initials-mode", default="A.B.", choices=("A.B.", "A. B.", "A B", "AB")
    )
    parser.add_argument("--dry-run", action="store_true")
    parser.add_argument("--format", default="text", choices=("text", "json"))
    args, parse_code = _parse_args(parser, argv)
    if parse_code is not None:
        return parse_code

    db = context.db
    books_by_id = {b["id"]: b for b in db.get_all_books()}
    if args.key in SELECTION_ONLY_FIXES and not args.ids and not args.search:
        print(
            "ERROR: fix needs --ids or --search (upstream's selection-only scope)",
            file=sys.stderr,
        )
        return 2
    try:
        if args.ids is not None:
            ids = _parse_ids(args.ids)
            if not ids:
                print("ERROR: --ids must name at least one book id", file=sys.stderr)
                return 2
        elif args.search is not None:
            ids = sorted(set(db.search(args.search)))
        else:
            ids = sorted(books_by_id)
    except (ValueError, ParseException) as exc:
        selector = "--search" if args.search is not None else "--ids"
        print(f"ERROR: invalid {selector}: {exc}", file=sys.stderr)
        return 2

    effective_write = context.can_write and not args.dry_run
    if args.key == "fix_mobi_asin":
        return _run_fix_mobi_asin(
            context, args, ids, db, books_by_id, effective_write=effective_write
        )

    actions, lines, deferred = _plan_fix(context, args, ids, db, books_by_id)

    if not effective_write:
        if args.format == "json":
            print(
                json.dumps(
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
                    indent=1,
                    sort_keys=True,
                )
            )
            return 0
        print("DRY RUN: fix plan (--apply executes)")
        for line in lines:
            print(line)
        for note in deferred:
            print(f"  DEFERRED: {note}")
        print(f"plan: {len(actions)} action(s)")
        return 0

    if args.format == "text":
        for line in lines:
            print(line)
        for note in deferred:
            print(f"  DEFERRED: {note}")
    if not actions:
        if args.format == "json":
            print(
                json.dumps(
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
                    indent=1,
                    sort_keys=True,
                )
            )
        else:
            print("nothing to apply")
        return 0

    code = _apply_actions(context, actions, json_mode=(args.format == "json"))
    if args.format == "json":
        print(
            json.dumps(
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
                indent=1,
                sort_keys=True,
            )
        )
    elif code == 0:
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
    for book_id in ids:
        book = books_by_id.get(book_id)
        if not book:
            lines.append(f"  #{book_id}: MISSING BOOK, skipped")
            continue
        formats = db.get_formats(book_id)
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
            if not mobi_exth.is_bookmobi(path):
                lines.append(f"  #{book_id} {fmt}: skipped (not a BOOKMOBI file)")
                continue
            try:
                exth = mobi_exth.read_exth(path)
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
        if args.format == "json":
            print(
                json.dumps(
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
                    indent=1,
                    sort_keys=True,
                )
            )
            return 0
        print("DRY RUN: fix plan (--apply executes)")
        for line in lines:
            print(line)
        print(f"plan: {len(updates)} MOBI EXTH update(s)")
        return 0

    if not updates:
        if args.format == "json":
            print(
                json.dumps(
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
                    indent=1,
                    sort_keys=True,
                )
            )
        else:
            for line in lines:
                print(line)
            print("nothing to apply")
        return 0

    quiet = args.format == "json"
    actions = []
    with tempfile.TemporaryDirectory(prefix="quality-check-mobi-") as scratch:
        for index, (book_id, fmt, path, asin) in enumerate(updates):
            staged = Path(scratch) / f"{index}.{fmt.lower()}"
            shutil.copyfile(path, staged)
            with staged.open("rb") as original:
                digest = hashlib.file_digest(original, "sha256").hexdigest()
            mobi_exth.update_exth_asin(staged, asin, b"EBOK")
            actions.append(
                context.plan.plan_replace_format(
                    book_id, fmt, staged, expected_digest=digest
                )
            )
        code = _apply_actions(context, actions, json_mode=quiet)

    if args.format == "json":
        print(
            json.dumps(
                {
                    "action_count": len(actions),
                    "actions": [label for label, _act in actions],
                    "applied": code == 0,
                    "deferred": [],
                    "dry_run": False,
                    "exit_code": code,
                    "key": args.key,
                    "plan_lines": lines,
                },
                indent=1,
                sort_keys=True,
            )
        )
        return code
    for line in lines:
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
    quiet = args.format == "json"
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
            new_authors = [checks_db._decode_ascii(a) for a in authors]
            if new_authors != authors:
                actions.append(
                    context.plan.plan_set_authors(book_id, new_authors, quiet=quiet)
                )
                lines.append(f"  #{book_id}: ascii -> {new_authors}")
            else:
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
            formats = db.get_formats(book_id)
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

            for tag in book.get("tags") or []:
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
                        lines.append(f"  tag {tag!r}: NFC normalized -> {norm_tag!r}")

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
                if col["datatype"].lower() == "series":
                    index = db.field(book_id, f"{label}_index")
                    if index is None or not math.isfinite(index):
                        deferred.append(
                            f"#{book_id} {label} non-NFC (series index is unavailable)"
                        )
                        continue
                    action = context.plan.plan_set_custom_series(
                        book_id, col["label"], norm_val, index, quiet=quiet
                    )
                else:
                    action = context.plan.plan_set_column(
                        book_id, label, norm_val, quiet=quiet
                    )
                actions.append(action)
                lines.append(f"  #{book_id} {label}: NFC normalized")

    return actions, lines, deferred


def _match_context(text: str, match: re.Match[str], chars: int = 25) -> str:
    start = match.start()
    end = match.end()
    prefix = re.sub(r"\s+", " ", text[max(0, start - chars) : start])
    suffix = re.sub(r"\s+", " ", text[end : min(len(text), end + chars)])
    return f"...{prefix}[{match.group(0)}]{suffix}..."


def _read_search_history(path: Path) -> list[str]:
    try:
        patterns = json.loads(path.read_text(encoding="utf-8"))
    except OSError, ValueError:
        return []
    if not isinstance(patterns, list):
        return []
    return list(dict.fromkeys(p for p in patterns if isinstance(p, str)))[
        :SEARCH_HISTORY_LIMIT
    ]


def _search_history(context, pattern: str | None = None) -> list[str]:
    try:
        path = context.cache_dir() / "search_history.json"
        history = _read_search_history(path)
        if pattern is not None:
            history = [pattern, *(p for p in history if p != pattern)][
                :SEARCH_HISTORY_LIMIT
            ]
            with tempfile.NamedTemporaryFile(
                mode="w", encoding="utf-8", dir=path.parent, delete=False
            ) as stream:
                tmp = Path(stream.name)
                try:
                    json.dump(history, stream, indent=1)
                    stream.close()
                    tmp.replace(path)
                finally:
                    tmp.unlink(missing_ok=True)
        return history
    except OSError:
        return []


def search_epub(context, argv: list[str]) -> int:
    """Upstream's saved-regex content search: scopes, ignore-case,
    all-matches with 25-char context, and the does-not-contain flag (a book
    flags when the expression matched NOTHING)."""
    from cquarry.search import ParseException

    parser = argparse.ArgumentParser(prog="quality_check search-epub")
    operation = parser.add_mutually_exclusive_group(required=True)
    operation.add_argument("--pattern", help="regular expression to search for")
    operation.add_argument(
        "--history", action="store_true", help="list recent patterns"
    )
    parser.add_argument(
        "--scope", default="html", help="comma list from html,plaintext,css,opf,ncx,zip"
    )
    parser.add_argument("--ignore-case", action="store_true", default=True)
    parser.add_argument("--case-sensitive", action="store_true")
    parser.add_argument("--all-matches", action="store_true")
    parser.add_argument(
        "--exclude-matches",
        action="store_true",
        help="flag books where the expression matched NOTHING",
    )
    scope = parser.add_mutually_exclusive_group()
    scope.add_argument("--ids", default=None)
    scope.add_argument("--search", default=None)
    parser.add_argument("--format", default="text", choices=("text", "json"))
    _add_report_options(parser)
    args, parse_code = _parse_args(parser, argv)
    if parse_code is not None:
        return parse_code
    if args.page and args.format != "text":
        print("ERROR: --page requires text output", file=sys.stderr)
        return 2
    if args.history:
        history = _search_history(context)
        report = (
            json.dumps({"history": history}, indent=1)
            if args.format == "json"
            else "\n".join(history) or "(no search history)"
        )
        return _emit_report(context, args, report, title="quality_check search history")
    db = context.db
    books_by_id = {b["id"]: b for b in db.get_all_books()}
    try:
        targets = _scope(context, args, db, books_by_id=books_by_id)
    except (ValueError, ParseException) as exc:
        selector = "--search" if args.search is not None else "--ids"
        print(f"ERROR: invalid {selector}: {exc}", file=sys.stderr)
        return 2
    flags = 0 if args.case_sensitive else re.IGNORECASE
    try:
        pattern = re.compile(args.pattern, flags)
    except re.error as exc:
        print(f"ERROR: invalid regex pattern {args.pattern!r}: {exc}", file=sys.stderr)
        return 2
    scopes = {s.strip().lower() for s in args.scope.split(",") if s.strip()}
    unknown_scopes = sorted(scopes - SEARCH_EPUB_SCOPES)
    if not scopes or unknown_scopes:
        print(
            f"ERROR: invalid --scope {args.scope!r} "
            f"(allowed: {', '.join(sorted(SEARCH_EPUB_SCOPES))})",
            file=sys.stderr,
        )
        return 2
    show_all = args.all_matches and not args.exclude_matches
    flagged: list[int] = []
    match_records: list[dict] = []
    lines: list[str] = []
    for book_id in _progress_books(
        context, sorted(targets), "Searching EPUBs", quiet=args.format == "json"
    ):
        book_row = books_by_id.get(book_id)
        if book_row is not None and "EPUB" not in {
            f.upper() for f in (book_row.get("formats") or ())
        }:
            continue
        formats = context.format_paths(book_id)
        epub = next((p for f, p in formats.items() if f.upper() == "EPUB"), None)
        if epub is None or not Path(epub).exists():
            continue
        try:
            archive = zipfile.ZipFile(epub)
        except checks_epub.ARCHIVE_READ_ERRORS as exc:
            print(f"ERROR: EPUB for #{book_id}: {exc}", file=sys.stderr)
            continue
        with archive:
            matched = False
            stop_book = False
            unreadable = False
            for name in archive.namelist():
                if stop_book:
                    break
                lower = name.lower()
                if lower.endswith((".htm", ".html", ".xhtml")):
                    wanted = scopes & {"html", "plaintext"}
                elif lower.endswith((".css", ".xpgt")):
                    wanted = scopes & {"css"}
                elif lower.endswith(".opf"):
                    wanted = scopes & {"opf"}
                elif lower.endswith(".ncx"):
                    wanted = scopes & {"ncx"}
                else:
                    wanted = set()
                views = []
                if wanted:
                    try:
                        raw = archive.read(name).decode("utf-8", "replace")
                    except checks_epub.ARCHIVE_READ_ERRORS as exc:
                        print(
                            f"ERROR: EPUB for #{book_id}, {name}: {exc}",
                            file=sys.stderr,
                        )
                        unreadable = True
                    else:
                        if wanted - {"plaintext"}:
                            views.append(raw)
                        if "plaintext" in wanted:
                            plaintext = re.sub(r"<[^>]+>", "", raw)
                            if plaintext not in views:
                                views.append(plaintext)
                earlier_contexts = set()
                for text in views:
                    contexts = set()
                    for m in pattern.finditer(text):
                        matched = True
                        if not args.exclude_matches:
                            ctx = _match_context(text, m)
                            if ctx not in earlier_contexts:
                                match_records.append(
                                    {
                                        "book_id": book_id,
                                        "context": ctx,
                                        "member": name,
                                        "scope": "content",
                                    }
                                )
                                lines.append(f"  #{book_id} {name}: {ctx}")
                            contexts.add(ctx)
                        if not show_all:
                            stop_book = True
                            break
                    if stop_book:
                        break
                    earlier_contexts.update(contexts)
                if not stop_book and "zip" in scopes:
                    for m in pattern.finditer(name):
                        matched = True
                        if not args.exclude_matches:
                            ctx = _match_context(name, m)
                            match_records.append(
                                {
                                    "book_id": book_id,
                                    "context": ctx,
                                    "member": name,
                                    "scope": "zip",
                                }
                            )
                            lines.append(f"  #{book_id} [zip] {name}: {ctx}")
                        if not show_all:
                            stop_book = True
                            break
            hit = matched if not args.exclude_matches else not (matched or unreadable)
            if hit:
                flagged.append(book_id)
                lines.append(
                    f"  #{book_id}: flagged ({'matched' if matched else 'no match'})"
                )
    if args.format == "json":
        report = json.dumps(
            {
                "exclude_matches": args.exclude_matches,
                "flagged": flagged,
                "matches": match_records,
                "pattern": args.pattern,
                "scopes": sorted(scopes),
            },
            indent=1,
            sort_keys=True,
        )
    else:
        lines.insert(
            0,
            f"search-epub: {args.pattern!r} scopes {sorted(scopes)}; "
            f"{len(flagged)} book(s) flagged",
        )
        lines.append(
            "changed ids: " + ",".join(str(b) for b in flagged) if flagged else ""
        )
        report = "\n".join(lines)
    code = _emit_report(context, args, report, title="quality_check search-epub")
    if code == 0:
        _search_history(context, args.pattern)
    return code


def exclusions(context, argv: list[str]) -> int:
    """The per-check exclusion lists (the missing-data checks are NOT
    excludable, upstream's rule)."""
    parser = argparse.ArgumentParser(prog="quality_check exclude")
    parser.add_argument("--list", action="store_true")
    parser.add_argument("--check", default=None)
    parser.add_argument("--add", type=int, default=None)
    parser.add_argument("--remove", type=int, default=None, metavar="BOOK_ID")
    parser.add_argument("--format", default="text", choices=("text", "json"))
    args, parse_code = _parse_args(parser, argv)
    if parse_code is not None:
        return parse_code
    config, by_check = _exclusions_config(context)
    if args.list or (args.add is None and args.remove is None):
        items = (
            {args.check: by_check.get(args.check, [])}
            if args.check is not None
            else by_check
        )
        if args.format == "json":
            print(
                json.dumps(
                    {"action": "list", "exclusions": items},
                    indent=1,
                    sort_keys=True,
                )
            )
            return 0
        for check_key, ids in sorted(items.items()):
            print(f"  {check_key}: {', '.join('#' + str(i) for i in ids)}")
        if not items:
            print("(no exclusions recorded for this library)")
        return 0
    if args.check is None:
        print("ERROR: --add/--remove need --check KEY", file=sys.stderr)
        return 2
    if args.check.startswith("check_missing_"):
        print(
            "ERROR: missing-data checks are not excludable (upstream's rule)",
            file=sys.stderr,
        )
        return 2
    entries = by_check.setdefault(args.check, [])
    if args.add is not None:
        added = args.add not in entries
        if added:
            entries.append(args.add)
        context.save_config(config)
        if args.format == "json":
            print(
                json.dumps(
                    {
                        "action": "add",
                        "added": added,
                        "book_id": args.add,
                        "check": args.check,
                    },
                    indent=1,
                    sort_keys=True,
                )
            )
        elif added:
            print(f"excluded #{args.add} from {args.check}")
        else:
            print(f"#{args.add} already excluded under {args.check}")
        return 0
    if args.remove is not None:
        removed = args.remove in entries
        if removed:
            entries.remove(args.remove)
        context.save_config(config)
        if args.format == "json":
            print(
                json.dumps(
                    {
                        "action": "remove",
                        "book_id": args.remove,
                        "check": args.check,
                        "removed": removed,
                    },
                    indent=1,
                    sort_keys=True,
                )
            )
        elif removed:
            print(f"removed #{args.remove} from {args.check}")
        else:
            print(f"#{args.remove} not excluded under {args.check}")
        return 0
    return 0


def register(context):
    return {
        "check": check,
        "fix": fix,
        "search-epub": search_epub,
        "exclude": exclusions,
    }
