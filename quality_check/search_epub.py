"""Search EPUB content and record the per-library search history."""

from __future__ import annotations

import argparse
import json
import os
import re
import sys
import tempfile
import zipfile
from pathlib import Path

from . import checks_epub
from .cli import (
    _add_report_options,
    _emit_report,
    _parse_args,
    _progress_books,
    _scope,
    _write_json_file,
)

SEARCH_HISTORY_LIMIT = 10
SEARCH_EPUB_SCOPES = frozenset({"html", "plaintext", "css", "opf", "ncx", "zip"})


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
    parser.add_argument("--ignore-case", action="store_true", help=argparse.SUPPRESS)
    parser.add_argument(
        "--case-sensitive",
        action="store_true",
        help="match case exactly (the default is case-insensitive)",
    )
    parser.add_argument("--all-matches", action="store_true")
    parser.add_argument(
        "--exclude-matches",
        action="store_true",
        help="flag books where the expression matched NOTHING",
    )
    scope = parser.add_mutually_exclusive_group()
    scope.add_argument("--ids", "--id", action="append", default=None)
    scope.add_argument("--search", default=None)
    parser.add_argument("--format", default="text", choices=("text", "json"))
    _add_report_options(parser)
    args, parse_code = _parse_args(context, parser, argv)
    if parse_code is not None:
        return parse_code
    if args.page and args.format != "text":
        print("ERROR: --page requires text output", file=sys.stderr)
        return 2
    if getattr(args, "output", None):
        # Same --output preflight as check (#159): a failed report target
        # must not leave a written --json file behind. Probed without
        # creating anything.
        out_target = Path(args.output).expanduser()
        if out_target.is_dir():
            print(
                "ERROR: --output needs a report file path, not a directory",
                file=sys.stderr,
            )
            return 2
        out_parent = out_target.resolve().parent
        if not out_parent.is_dir() or not os.access(out_parent, os.W_OK):
            print(
                "ERROR: --output's directory is missing or unwritable",
                file=sys.stderr,
            )
            return 2
    if args.history:
        history = _search_history(context)
        report = json.dumps({"history": history}, indent=1)
        if _write_json_file(context, args, report):
            return 2
        if args.format == "text":
            report = "\n".join(history) or "(no search history)"
        return _emit_report(context, args, report, title="quality_check search history")
    db = context.db
    try:
        selected = _scope(args, db)
    except (ValueError, ParseException) as exc:
        selector = "--search" if args.search is not None else "--ids"
        print(f"ERROR: invalid {selector}: {exc}", file=sys.stderr)
        return 2
    books_by_id = {b["id"]: b for b in db.get_all_books()}
    targets = set(books_by_id) if selected is None else selected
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
    formats_bulk = db.get_formats_bulk(sorted(targets))
    for book_id in _progress_books(
        context,
        sorted(targets),
        "Searching EPUBs",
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
                        raw = checks_epub.read_text_member(archive, name).decode(
                            "utf-8", "replace"
                        )
                    except (
                        checks_epub.OversizedMember,
                        *checks_epub.ARCHIVE_READ_ERRORS,
                    ) as exc:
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
    if args.format == "json" or args.json:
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
        if _write_json_file(context, args, report):
            return 2
    if args.format == "text":
        if args.quiet:
            lines = []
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
