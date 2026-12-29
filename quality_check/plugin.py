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
        [--case-sensitive] [--all-matches] [--exclude-matches]
        [--ids ID,... | --search QUERY] [--format text|json]
  exclude --check KEY --add ID | --list [--check KEY] | --remove ID --check KEY
        [--format text|json]
"""

from __future__ import annotations

import argparse
import json
import math
import sys
from collections import defaultdict
from pathlib import Path

from . import checks_db, checks_epub
from .checks_db import DEFAULT_MAX_TAGS, MISSING_SEARCHES, MOBI_FORMATS
from .cli import (
    _add_report_options,
    _emit_json,
    _emit_report,
    _parse_args,
    _progress_books,
    _scope,
    _write_json_file,
)
from .fixes import fix
from .search_epub import search_epub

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
    "check_dup_isbn": lambda db, bid, **kw: checks_db.check_duplicate_isbn(
        db, bid, kw["isbn_groups"], book=kw.get("book")
    ),
    "check_duplicate_series": lambda db, bid, **kw: checks_db.check_duplicate_series(
        db, bid, kw["series_groups"], book=kw.get("book")
    ),
    "check_series_gaps": lambda db, bid, **kw: checks_db.check_series_gaps(
        db, bid, kw["series_ints"], book=kw.get("book")
    ),
    "check_series_pubdate": lambda db, bid, **kw: checks_db.check_series_pubdate_order(
        db, bid, kw["series_disordered"]
    ),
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

EXCLUDABLE_CHECKS = (
    EPUB_CHECKS.keys()
    | METADATA_CHECKS.keys()
    | MOBI_CHECKS.keys()
    | {
        "check_cover_no_cover",
        "check_cover_size",
        "check_cover_dimensions",
        "check_cover_aspect",
    }
)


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
    scope.add_argument("--ids", "--id", action="append", default=None)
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
    args, parse_code = _parse_args(context, parser, argv)
    if parse_code is not None:
        return parse_code
    if args.page and args.format != "text":
        print("ERROR: --page requires text output", file=sys.stderr)
        return 2
    for flag, value in (
        ("--cover-size", args.cover_size),
        ("--cover-aspect", args.cover_aspect),
        ("--cover-tolerance", args.cover_tolerance),
        ("--max-tags", args.max_tags),
    ):
        if value is None:
            continue
        if isinstance(value, float) and not math.isfinite(value):
            # nan slips past every ordering comparison, and inf is a limit
            # no cover has (#222).
            print(f"ERROR: {flag} needs a finite value", file=sys.stderr)
            return 2
        if value < 0:
            print(f"ERROR: {flag} needs a non-negative value", file=sys.stderr)
            return 2
    if args.cover_width < 0 or args.cover_height < 0:
        print(
            "ERROR: --cover-width/--cover-height need non-negative values",
            file=sys.stderr,
        )
        return 2
    if getattr(args, "output", None):
        # The report target must be usable before any report (and any
        # --json file) is written, or a failed --output leaves a stray
        # --json file behind (#159). Probed without creating anything:
        # the shared parse guard already owns --json's usability.
        out_target = Path(args.output).expanduser()
        try:
            # The host's usability check covers directory targets and
            # parent writability (#227).
            from cquarry_cli.output import validate_output_file

            validate_output_file(str(out_target), context.db_path, create_parent=False)
        except ValueError as exc:
            print(f"ERROR: {exc}", file=sys.stderr)
            return 2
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
    if (
        args.family in ("all", "covers")
        and cover_mode == "size"
        and args.cover_op not in ("lt", "gt")
    ):
        print("ERROR: cover size accepts --cover-op lt or gt", file=sys.stderr)
        return 2
    if args.family in ("all", "covers") and cover_mode == "dimensions":
        # 0 stays a wildcard for one OMITTED axis when the other is
        # supplied, but with neither axis supplied every covered book
        # trivially matched (#159): require one positive axis.
        if args.cover_width <= 0 and args.cover_height <= 0:
            print(
                "ERROR: --cover-mode dimensions needs --cover-width or --cover-height",
                file=sys.stderr,
            )
            return 2
    if args.family in ("all", "covers") and cover_mode == "size":
        if args.cover_size is None or args.cover_size <= 0:
            print(
                "ERROR: --cover-mode size needs a positive --cover-size",
                file=sys.stderr,
            )
            return 2
    if args.family in ("all", "covers") and cover_mode == "aspect":
        if args.cover_aspect is not None and args.cover_aspect <= 0:
            print("ERROR: --cover-aspect needs a positive value", file=sys.stderr)
            return 2
    db = context.db
    try:
        selected = _scope(args, db)
    except (ValueError, ParseException) as exc:
        selector = "--search" if args.search is not None else "--ids"
        print(f"ERROR: invalid {selector}: {exc}", file=sys.stderr)
        return 2
    books_by_id = {b["id"]: b for b in db.get_all_books()}
    targets = (
        set(books_by_id) if selected is None else selected.intersection(books_by_id)
    )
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
            "isbn_groups": isbn_groups,
            "series_groups": series_groups,
            "series_ints": series_ints,
            "series_disordered": series_disordered,
        }
        for key, fn in METADATA_CHECKS.items():
            excluded = exclusions_by_check.get(key, set())
            flagged = []
            for book_id in sorted_targets:
                book = books_by_id.get(book_id)
                try:
                    hit = fn(db, book_id, book=book, **base_kw)
                except Exception as exc:
                    errors.append(f"{key} #{book_id}: {exc!r}")
                    continue
                if hit and book_id not in excluded:
                    flagged.append(book_id)
            if flagged:
                results[key] = flagged

    # -- covers family --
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
    if args.family in ("all", "mobi", "epub"):
        formats_bulk = db.get_formats_bulk(sorted_targets)
    if args.family in ("all", "mobi"):
        mobi_upper = {f.upper() for f in MOBI_FORMATS}
        exth_cache: dict[int, dict[str, dict[int, bytes]]] = {}
        for book_id in sorted_targets:
            book = books_by_id.get(book_id)
            fmts = {f.upper() for f in (book.get("formats") or ())} if book else None
            if fmts is not None and not (fmts & mobi_upper):
                exth_cache[book_id] = {}
            else:
                exth_cache[book_id] = checks_db.read_book_mobi_exth(
                    db, book_id, bulk=formats_bulk
                )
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
            context,
            sorted_targets,
            "Checking EPUBs",
            quiet=args.quiet or args.format == "json",
        ):
            book_row = books_by_id.get(book_id)
            if book_row is not None and "EPUB" not in {
                f.upper() for f in (book_row.get("formats") or ())
            }:
                continue
            epub = formats_bulk.get(book_id, {}).get("EPUB", {}).get("path")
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
            except checks_epub.OversizedMember as exc:
                errors.append(f"epub checks #{book_id}: {exc!r}")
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

    if args.format == "json" or args.json:
        payload = {
            "checks_run": len(results),
            "errors": errors,
            "results": {k: v for k, v in sorted(results.items())},
            "scope": len(targets),
        }
        report = json.dumps(payload, indent=1, sort_keys=True)
        if _write_json_file(context, args, report):
            return 2
    if args.format != "json":
        total = sum(len(v) for v in results.values())
        lines = [
            f"check: scope {len(targets)} book(s), {len(results)} check(s) with findings"
        ]
        if not args.quiet:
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


def exclusions(context, argv: list[str]) -> int:
    """The per-check exclusion lists (the missing-data checks are NOT
    excludable, upstream's rule)."""
    parser = argparse.ArgumentParser(prog="quality_check exclude")
    action = parser.add_mutually_exclusive_group()
    action.add_argument("--list", action="store_true")
    parser.add_argument("--check", default=None)
    action.add_argument("--add", type=int, default=None)
    action.add_argument("--remove", type=int, default=None, metavar="BOOK_ID")
    parser.add_argument("--format", default="text", choices=("text", "json"))
    args, parse_code = _parse_args(context, parser, argv)
    if parse_code is not None:
        return parse_code
    if args.check is not None and args.check not in EXCLUDABLE_CHECKS:
        reason = (
            "missing-data checks are not excludable"
            if args.check.startswith("check_missing_")
            else f"unknown check key {args.check!r}"
        )
        print(f"ERROR: {reason}", file=sys.stderr)
        return 2
    config, by_check = _exclusions_config(context)
    if args.list or (args.add is None and args.remove is None):
        items = (
            {args.check: by_check.get(args.check, [])}
            if args.check is not None
            else by_check
        )
        if _emit_json(context, args, {"action": "list", "exclusions": items}):
            return 2
        if args.format == "json":
            return 0
        if args.quiet and items:
            print(
                f"{sum(map(len, items.values()))} exclusion(s) across {len(items)} check(s)"
            )
        else:
            for check_key, ids in sorted(items.items()):
                print(f"  {check_key}: {', '.join('#' + str(i) for i in ids)}")
        if not items:
            print("(no exclusions recorded for this library)")
        return 0
    if args.check is None:
        print("ERROR: --add/--remove need --check KEY", file=sys.stderr)
        return 2
    for label, value in (("--add", args.add), ("--remove", args.remove)):
        if value is not None and value <= 0:
            print(f"ERROR: {label} needs a positive book id", file=sys.stderr)
            return 2
    if getattr(args, "json", None):
        try:
            with open(args.json, "a"):
                pass
        except OSError as exc:
            print(f"ERROR: --json unusable: {exc}", file=sys.stderr)
            return 2
    entries = by_check.setdefault(args.check, [])
    if args.add is not None:
        added = args.add not in entries
        if added:
            entries.append(args.add)
            # A no-op exclusion leaves config.json untouched (#159), the
            # same contract find_duplicates' exempt verb already has.
            context.save_config(config)
        if _emit_json(
            context,
            args,
            {
                "action": "add",
                "added": added,
                "book_id": args.add,
                "check": args.check,
            },
        ):
            return 2
        if args.format != "json":
            if added:
                print(f"excluded #{args.add} from {args.check}")
            else:
                print(f"#{args.add} already excluded under {args.check}")
        return 0
    if args.remove is not None:
        removed = args.remove in entries
        if removed:
            entries.remove(args.remove)
            context.save_config(config)
        if _emit_json(
            context,
            args,
            {
                "action": "remove",
                "book_id": args.remove,
                "check": args.check,
                "removed": removed,
            },
        ):
            return 2
        if args.format != "json":
            if removed:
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
