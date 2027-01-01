# Ported from kiwidude68/calibre_plugins find_duplicates (GPL-3), copyright
# 2011 Grant Drake, for the CalibreQuarry plugin host. The matcher ladder
# (identical / similar / soundex / fuzzy / ignore per field), the
# EPUB-free grouping pipeline (shrink, subset-clean, sort, the exemption
# partition with its don't-repartition subtlety), the three search types,
# and the exemption schema (bookExemptions / authorExemptions) are
# upstream's, carried verbatim per the parity crosswalk
# (docs/crosswalk.md). Recorded substitutions: calibre's get_udc() decode
# becomes a local accent strip that keeps other alphabets; the soundex implementation is
# upstream's Jorgensen public-domain port; per-library exemption storage
# moves from the library database's namespaced preferences to the plugin's
# own config (keyed by the library UUID), so the GUI plugin's and
# this plugin's exemption sets are independent; the tags soundex length
# quirk (upstream's tags matcher reading the publisher length) is the
# recorded deliberate correction. Provenance: README.md and spec.md.

"""The find_duplicates plugin: duplicate books across the matcher ladder,
byte-identical formats, and identifiers, plus gated merge, deletion,
binary-format deduplication, variations, and bulk entity rename verbs.

Verbs (dry-run by default; mutating verbs require --apply):

  search  --type titleauthor|binary|identifier|isbn  [--title-match M]
          [--author-match M]  [--identifier-type isbn]
          [--soundex-title N] [--soundex-author N]  [--include-languages]
          [--ids ID,...]  [--search QUERY]  [--sort title|count]
          [--prefer CRITERIA,...]  [--output PATH | --page]
          [--format text|json]  [--against PATH]
  exempt  --books ID,ID... | --authors A[,A...] | --list
          | --remove INDEX [--kind book|author] | --clear
          [--format text|json]
  merge   --keeper ID --ids ID,... [--fields F,...] [--drop-uncarried]
          [--format text|json]
  remove-duplicate-formats (--ids ID,... | --search QUERY) [--format FMT]
          [--trash] [--output-format text|json]
  delete  (--ids ID,... | --search QUERY) [--trash] [--format text|json]
  variations [--item authors|series|publishers|tags]
          [--match similar|soundex|fuzzy|scored] [--threshold N] [--limit N]
          [--format text|json]
  rename  --kind authors|series|publishers|tags --from OLD --to NEW
          [--ids ID,... | --search QUERY] [--format text|json]

Group reports replace upstream's marked-book highlighting; exemptions
persist in this plugin's config keyed per library, where upstream uses
the library database's namespaced preferences.
"""

from __future__ import annotations

import argparse
import json
import sys
from collections import defaultdict
from datetime import datetime, timezone
from pathlib import Path

from . import algorithms, matching
from .actions import delete_books, merge, remove_duplicate_formats, rename
from .algorithms import DEFAULT_IDENTIFIER_TYPE, KEEPER_CRITERIA
from .algorithms import BinaryCompareAlgorithm as BinaryCompareAlgorithm
from .algorithms import ExemptionMap as ExemptionMap
from .cli import (
    _emit_json,
    _emit_search_report,
    _parse_args,
    _parse_ids,
    _targets,
    _write_json_file,
)
from .matching import DEFAULT_AUTHOR_SOUNDEX as DEFAULT_AUTHOR_SOUNDEX
from .matching import fuzzy_authors_match as fuzzy_authors_match
from .matching import fuzzy_title_match as fuzzy_title_match
from .matching import similar_authors_match as similar_authors_match
from .matching import similar_title_match as similar_title_match
from .matching import soundex_authors_match as soundex_authors_match


def _describe_book(context, book_id, books_by_id=None) -> str:
    db = context.db
    book = algorithms._book_entry(db, book_id, books_by_id)
    title = book.get("title", "") if book else f"book {book_id}"
    authors = ", ".join(book.get("authors") or []) if book else ""
    if book and "formats" in book:
        fmts = "/".join(sorted(book.get("formats") or ()))
    else:
        fmts = "/".join(sorted(algorithms._formats_of(context, book_id)))
    bits = [f"#{book_id} {title}"]
    if authors:
        bits.append(authors)
    if fmts:
        bits.append(f"[{fmts}]")
    return " | ".join(bits)


def search(context, argv: list[str]) -> int:
    """The duplicate search: groups rendered as the report (the recorded
    CLI twin of upstream's marked-book highlighting)."""
    from cquarry.search import ParseException

    args, parse_code = _parse_search_args(context, argv)
    if parse_code is not None:
        return parse_code
    for flag, value in (
        ("--soundex-title", getattr(args, "soundex_title", None)),
        ("--soundex-author", getattr(args, "soundex_author", None)),
    ):
        if value is not None and value <= 0:
            print(f"ERROR: {flag} needs a positive length", file=sys.stderr)
            return 2
    if getattr(args, "output", None):
        # The report target must be usable before the --json file is
        # written (#157), the same contract quality_check's check verb
        # carries since #159.
        out_target = Path(args.output).expanduser()
        try:
            # The host's usability check covers directory targets and
            # parent writability (#227).
            from cquarry_cli.output import validate_output_file

            validate_output_file(str(out_target), context.db_path, create_parent=False)
        except ValueError as exc:
            print(f"ERROR: {exc}", file=sys.stderr)
            return 2
    db = context.db
    _config, lib_cfg = _library_config(context)
    algorithm, error = algorithms._make_algorithm(args, lib_cfg)
    if error:
        print(f"ERROR: {error}", file=sys.stderr)
        return 2
    try:
        targets = _targets(context, args, db)
    except (ValueError, ParseException) as exc:
        selector = "--search" if args.search is not None else "--ids"
        print(f"ERROR: invalid {selector}: {exc}", file=sys.stderr)
        return 2
    if args.against is not None and not str(args.against).strip():
        print("ERROR: --against must not be blank", file=sys.stderr)
        return 2
    if args.against is not None:
        return algorithms._cross_library(context, args, db, targets=targets)
    books_by_id = algorithms._books_by_id(db)
    if args.type == "identifier":
        targets = {
            b
            for b in targets
            if algorithms._book_identifiers(db, b, books_by_id).get(
                args.identifier_type
            )
        }
    elif args.type == "binary":
        targets = {
            b
            for b in targets
            if (books_by_id.get(b) or {}).get("formats")
            or (b not in books_by_id and algorithms._formats_of(context, b))
        }
    books_for_group, groups_for_book = algorithm.run(
        context,
        sorted(targets),
        include_languages=args.include_languages,
        sort_by_title=args.sort != "count",
        books_by_id=books_by_id,
        quiet=args.quiet or args.format == "json",
    )

    suggested = {}
    if args.prefer:
        books_for_group = {
            gid: algorithms._rank_group(ids, books_by_id, args.prefer)
            for gid, ids in books_for_group.items()
        }
        suggested = {str(gid): ids[0] for gid, ids in books_for_group.items()}

    if args.format == "json" or args.json:
        get_uuid = getattr(db, "get_library_uuid", None)
        payload = {
            "books_for_group": {str(g): ids for g, ids in books_for_group.items()},
            "entangled_groups_for_book": {
                str(b): sorted(g) for b, g in groups_for_book.items() if len(g) > 1
            },
            "library_uuid": get_uuid() if callable(get_uuid) else None,
            "library_path": str(Path(context.db_path).resolve()),
            "timestamp": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        }
        if args.prefer:
            payload["suggested_keeper"] = suggested
        report = json.dumps(payload, indent=1, sort_keys=True)
        if _write_json_file(context, args, report):
            return 2
        if args.format == "json":
            return _emit_search_report(context, args, report)
    lines = [
        f"search: {args.type}"
        + (
            f" ({args.title_match} title, {args.author_match} author)"
            if args.type == "titleauthor"
            else ""
        )
        + f"; scope: {len(targets)} book(s); exemptions: "
        + f"{len(lib_cfg.get('bookExemptions', []))} book set(s), "
        + f"{len(lib_cfg.get('authorExemptions', []))} author set(s)"
    ]
    if not args.quiet:
        for gid, ids in books_for_group.items():
            lines.append(f"group {gid} ({len(ids)} book(s)):")
            for book_id in ids:
                suffix = (
                    " [suggested keeper]" if suggested.get(str(gid)) == book_id else ""
                )
                lines.append(
                    f"  {_describe_book(context, book_id, books_by_id)}{suffix}"
                )
        entangled = sorted(b for b, g in groups_for_book.items() if len(g) > 1)
        if entangled:
            lines.append(
                "entangled: "
                + ", ".join(
                    f"#{b} in {len(groups_for_book[b])} group(s)" for b in entangled
                )
            )
    covered = len({b for ids in books_for_group.values() for b in ids})
    lines.append(f"summary: {len(books_for_group)} group(s) covering {covered} book(s)")
    return _emit_search_report(context, args, "\n".join(lines))


def _parse_search_args(context, argv):
    parser = argparse.ArgumentParser(prog="find_duplicates search")
    parser.add_argument(
        "--type",
        default="titleauthor",
        choices=("titleauthor", "binary", "identifier", "isbn"),
    )
    parser.add_argument("--title-match", default="identical", choices=match_choices())
    parser.add_argument("--author-match", default="identical", choices=match_choices())
    parser.add_argument("--identifier-type", default=DEFAULT_IDENTIFIER_TYPE)
    parser.add_argument(
        "--soundex-title", type=int, default=matching.DEFAULT_TITLE_SOUNDEX
    )
    parser.add_argument("--soundex-author", type=int, default=DEFAULT_AUTHOR_SOUNDEX)
    parser.add_argument("--include-languages", action="store_true")
    scope = parser.add_mutually_exclusive_group()
    scope.add_argument("--ids", "--id", action="append", default=None)
    scope.add_argument("--search", default=None)
    parser.add_argument("--sort", default="title", choices=("title", "count"))
    parser.add_argument(
        "--prefer",
        metavar="CRITERIA",
        help=f"suggest a keeper using comma-separated criteria: {', '.join(KEEPER_CRITERIA)}",
    )
    parser.add_argument("--format", default="text", choices=("text", "json"))
    parser.add_argument("--against", default=None)
    destination = parser.add_mutually_exclusive_group()
    destination.add_argument(
        "--output", metavar="PATH", help="write the report to a file"
    )
    destination.add_argument(
        "--page", action="store_true", help="page the interactive text report"
    )
    args, code = _parse_args(context, parser, argv)
    if code is not None:
        return None, code
    if args.page and args.format != "text":
        print("ERROR: --page requires text output", file=sys.stderr)
        return None, 2
    if args.prefer is not None:
        criteria = tuple(part.strip() for part in args.prefer.split(","))
        if any(part not in KEEPER_CRITERIA for part in criteria):
            print(
                f"ERROR: --prefer expects {', '.join(KEEPER_CRITERIA)}", file=sys.stderr
            )
            return None, 2
        if args.against:
            print("ERROR: --prefer requires an in-library search", file=sys.stderr)
            return None, 2
        args.prefer = criteria
    if args.type == "isbn":
        args.type = "identifier"
    return args, None


def match_choices():
    return matching.MATCHERS


def _library_config(context):
    config = context.load_config()
    key = context.library_key()
    libraries = config.setdefault("libraries", {})
    if key not in libraries:
        legacy = str(Path(context.db_path).resolve())
        libraries[key] = libraries.pop(legacy, {})
    lib = libraries[key]
    lib.setdefault("bookExemptions", [])
    lib.setdefault("authorExemptions", [])
    return config, lib


def exempt(context, argv: list[str]) -> int:
    """Record not-duplicate pairs (upstream's mark-as-exempt, stored per
    library in the plugin config)."""
    parser = argparse.ArgumentParser(prog="find_duplicates exempt")
    actions = parser.add_mutually_exclusive_group()
    actions.add_argument("--books", help="comma-separated book ids of one exempt set")
    actions.add_argument(
        "--authors", help="comma-separated author names of one exempt set"
    )
    actions.add_argument(
        "--author",
        action="append",
        help="one exact author name; repeat for each author",
    )
    actions.add_argument("--list", action="store_true")
    actions.add_argument("--remove", type=int, metavar="INDEX")
    parser.add_argument(
        "--kind",
        choices=("book", "author"),
        default=None,
        help="exemption bucket for --remove (book or author)",
    )
    actions.add_argument("--clear", action="store_true")
    parser.add_argument("--format", default="text", choices=("text", "json"))
    args, parse_code = _parse_args(context, parser, argv)
    if parse_code is not None:
        return parse_code
    config, lib = _library_config(context)
    if args.list or (
        args.books is None
        and args.authors is None
        and args.author is None
        and args.remove is None
        and not args.clear
    ):
        if _emit_json(
            context,
            args,
            {
                "action": "list",
                "bookExemptions": lib["bookExemptions"],
                "authorExemptions": lib["authorExemptions"],
            },
        ):
            return 2
        if args.format == "json":
            return 0
        if args.quiet:
            print(
                f"{len(lib['bookExemptions'])} book set(s), {len(lib['authorExemptions'])} author set(s)"
            )
            return 0
        print("book exempt set(s):")
        for i, entry in enumerate(lib["bookExemptions"]):
            print(f"  [{i}] {', '.join('#' + str(b) for b in entry)}")
        print("author exempt set(s):")
        for i, entry in enumerate(lib["authorExemptions"]):
            print(f"  [{i}] {entry}")
        return 0
    if args.clear:
        lib["bookExemptions"] = []
        lib["authorExemptions"] = []
        context.save_config(config)
        if _emit_json(
            context, args, {"action": "clear", "cleared": True}, sort_keys=False
        ):
            return 2
        if args.format != "json":
            print("exemptions cleared for this library")
        return 0
    if args.remove is not None:
        if args.kind == "book":
            keys = ("bookExemptions",)
        elif args.kind == "author":
            keys = ("authorExemptions",)
        else:
            keys = ("bookExemptions", "authorExemptions")
        removed = False
        removed_from = None
        for key in keys:
            if 0 <= args.remove < len(lib[key]):
                del lib[key][args.remove]
                removed = True
                removed_from = key
                break
        if removed:
            context.save_config(config)
        if _emit_json(
            context,
            args,
            {
                "action": "remove",
                "bucket": removed_from,
                "index": args.remove,
                "removed": removed,
            },
        ):
            return 2
        if args.format != "json":
            print(
                f"exempt set [{args.remove}] removed"
                if removed
                else f"no exempt set [{args.remove}]"
            )
        return 0 if removed else 1
    if args.books is not None:
        try:
            entry = list(dict.fromkeys(_parse_ids(args.books)))
        except ValueError as exc:
            print(f"ERROR: invalid --books: {exc}", file=sys.stderr)
            return 2
        if len(entry) < 2:
            print("ERROR: an exempt set needs at least two book ids", file=sys.stderr)
            return 2
        lib["bookExemptions"].append(entry)
        bucket = "bookExemptions"
    else:
        names = args.author if args.author is not None else args.authors.split(",")
        entry = list(dict.fromkeys(name.strip() for name in names if name.strip()))
        if len(entry) < 2:
            print(
                "ERROR: an exempt set needs at least two author names",
                file=sys.stderr,
            )
            return 2
        lib["authorExemptions"].append(entry)
        bucket = "authorExemptions"
    context.save_config(config)
    if _emit_json(context, args, {"action": "add", "bucket": bucket, "entry": entry}):
        return 2
    if args.format != "json":
        print(f"exempt set recorded ({len(entry)} member(s))")
    return 0


VARIATION_ITEMS = ("authors", "series", "publishers", "tags")


def _unique_names(db, item):
    """Upstream's variation source: unique entity names in one table read."""
    return sorted(
        e["name"]
        for e in db.get_entities(item)
        if e.get("name") and e.get("count", 0) > 0
    )


def _scored_variations(context, args) -> int:
    """Report cquarry's scored name pairs. Similarity does not chain, so the
    pairs are never joined into clusters."""
    from cquarry.curation import find_similar_entities

    threshold = 0.84 if args.threshold is None else args.threshold
    limit = 200 if args.limit is None else args.limit
    found = find_similar_entities(
        context.db, args.item, threshold=threshold, max_candidates=sys.maxsize
    )
    # The engine also pairs names that no book uses. Drop them before
    # counting, so the total matches what this verb would list.
    pairs = [
        pair
        for pair in found.to_dict()["pairs"]
        if pair["first"]["book_count"] and pair["second"]["book_count"]
    ]
    shown = pairs[:limit]
    if _emit_json(
        context,
        args,
        {
            "item": args.item,
            "match": args.match,
            "threshold": threshold,
            "pair_count": len(pairs),
            "pairs": shown,
        },
    ):
        return 2
    if args.format == "json":
        return 0
    if not pairs:
        print(f"no {args.item} variations under {args.match}")
        return 0
    print(f"variations: {args.item} under {args.match}")
    if not args.quiet:
        for pair in shown:
            first, second = pair["first"], pair["second"]
            print(
                f"  {pair['score']:.2f}  {pair['reason']:<12}  "
                f"{first['name']} ({first['book_count']}) | "
                f"{second['name']} ({second['book_count']})"
            )
    more = f", first {len(shown)} listed" if len(shown) < len(pairs) else ""
    print(f"summary: {len(pairs)} pair(s){more}")
    return 0


def variations(context, argv: list[str]) -> int:
    """Upstream's variation report: clusters of one field's names that the
    chosen matcher considers the same (the rename verb's supply). The scored
    matcher is a CLI extension that lists pairs instead."""
    parser = argparse.ArgumentParser(prog="find_duplicates variations")
    parser.add_argument("--item", default="authors", choices=VARIATION_ITEMS)
    parser.add_argument(
        "--match",
        default="similar",
        choices=("similar", "soundex", "fuzzy", "scored"),
    )
    parser.add_argument(
        "--threshold",
        type=float,
        help="lowest spelling score to list, 0.5 to 1 (scored only, default 0.84)",
    )
    parser.add_argument(
        "--limit", type=int, help="most pairs to list (scored only, default 200)"
    )
    parser.add_argument("--format", default="text", choices=("text", "json"))
    args, parse_code = _parse_args(context, parser, argv)
    if parse_code is not None:
        return parse_code
    problem = None
    if args.match != "scored":
        if args.threshold is not None or args.limit is not None:
            problem = "--threshold and --limit need --match scored"
    elif args.threshold is not None and not 0.5 <= args.threshold <= 1:
        problem = "--threshold must be from 0.5 to 1"
    elif args.limit is not None and args.limit < 1:
        problem = "--limit must be positive"
    if problem:
        print(f"ERROR: {problem}", file=sys.stderr)
        return 2
    if args.match == "scored":
        return _scored_variations(context, args)
    db = context.db
    names = _unique_names(db, args.item)
    clusters: dict = defaultdict(set)
    for name in names:
        for key in matching._variation_keys(name, args.item, args.match):
            if key:
                clusters[key].add(name)
    algorithms._shrink(clusters)
    groups = list(
        dict.fromkeys(tuple(sorted(group)) for _, group in sorted(clusters.items()))
    )

    if _emit_json(
        context,
        args,
        {
            "item": args.item,
            "match": args.match,
            "clusters": groups,
        },
    ):
        return 2
    if args.format == "json":
        return 0
    if not groups:
        print(f"no {args.item} variations under {args.match}")
        return 0
    print(f"variations: {args.item} under {args.match}")
    if not args.quiet:
        for i, cluster in enumerate(groups, 1):
            print(f"  cluster {i}: {' | '.join(cluster)}")
    print(f"summary: {len(groups)} cluster(s) over {len(names)} name(s)")
    return 0


def register(context):
    return {
        "search": search,
        "exempt": exempt,
        "merge": merge,
        "remove-duplicate-formats": remove_duplicate_formats,
        "delete": delete_books,
        "variations": variations,
        "rename": rename,
    }
