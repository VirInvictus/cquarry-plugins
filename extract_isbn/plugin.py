# Ported from kiwidude68/calibre_plugins extract_isbn (GPL-3), copyright
# 2011 Grant Drake, for the CalibreQuarry plugin host. The scan regex, the
# strip passes, the -10/-13 prefix handling, the same-digit rejection, the
# validation order, the EPUB_FILE_SCANS window table, and the front /
# rear-reversed / middle walk order are upstream's, carried verbatim per
# the parity crosswalk (docs/crosswalk.md). ISBN-10 / ISBN-13 check-digit
# validation delegates to cquarry.helpers.isbn_check_digit_is_valid
# (cquarry >= 1.32.0). Recorded substitutions (crosswalk rows): calibre's
# EbookIterator becomes stdlib zip + container.xml + OPF spine parsing; the HTMLPreProcessor pass is
# not ported (it services calibre's converter; raw utf-8 replace decoding
# suffices for scanning); pdftohtml becomes pdftotext with pdfinfo for
# the page count. Provenance: this package's README.md and spec.md.

"""The extract_isbn plugin: printed ISBNs from book files, adopted into
the library's isbn identifiers.

Scan contract (1:1 with upstream): the book's formats are tried in the
preference order (EPUB first, PDF near-last, TXT last), the first format
yielding an ISBN stops, PDFs read the first 10 pages then the last 5 (one
whole-document pass at 15 pages or fewer, page count via pdfinfo), EPUBs
walk the spine (front forward, rear reversed, middle forward per
EPUB_FILE_SCANS), TXT reads whole, and the ISBN rules are upstream's: the
9-22 char window ending in a digit or x/X, style blocks stripped, tags
replaced with ``!``, the ``-10 ``/``-13 `` prefix strip, the
all-identical-digit rejection, ISBN-13s gated on the prefix set (default
977/978/979, ``--prefixes`` extends it) then checksummed, ISBN-10s
checksummed with no prefix gate, first ISBN-13 else first ISBN-10.

Write policy (the host's recorded rule, stricter than upstream's
overwrite): a stored identical isbn skips; a stored DIFFERENT isbn skips
and reports (a conflict is reviewer-visible, never auto-overwritten); an
absent isbn writes through the host's WriteGate. The dry run IS the
prompt; the report's changed-ids line is pipe-ready.
"""

from __future__ import annotations

import argparse
import contextlib
import io
import json
import posixpath
import re
import subprocess
import sys
import xml.etree.ElementTree as ET
import zipfile
import zlib
from pathlib import Path
from urllib.parse import unquote

# The engine's own format preference order (EPUB first, PDF near-last,
# TXT last; unknown formats keep library order after the known ones).
FORMAT_PREFERENCE = (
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
)
PDF_FRONT_PAGES = 10
PDF_BACK_PAGES = 5
PDF_WHOLE_PASS_MAX = PDF_FRONT_PAGES + PDF_BACK_PAGES
# Upstream's DRM heuristic: an extraction this small is not a real
# copyright page, it is an encrypted or image-only file.
MIN_TEXT_BYTES = 100

# (Min #files, #files at start, #files at end to scan in reverse)
EPUB_FILE_SCANS = [
    (15, 10, -5),
    (10, 6, -4),
    (6, 4, -2),
    (3, 2, -1),
    (2, 1, -1),
    (1, 1, 0),
]


def _spawn(cmd: list[str], timeout: int = 300) -> tuple[int, str, str]:
    """The read-only poppler spawn: text mode decodes with errors=replace."""
    proc = subprocess.run(
        cmd, capture_output=True, text=True, errors="replace", timeout=timeout
    )
    return proc.returncode, proc.stdout, proc.stderr


# ---------------------------------------------------------------- scanner

ISBN_DASHES = "\u2013\u00ad\u2015\u2014\u2010\u2011\u2012\u2212"
RE_ISBN = re.compile(r"\s*([0-9\-\." + ISBN_DASHES + r"\^ ]{9,22}[0-9xX])", re.UNICODE)
ISBN_DASH_TABLE = str.maketrans(dict.fromkeys(ISBN_DASHES, "-"))
RE_STRIP_STYLE = re.compile("<style[^<]+</style>", re.MULTILINE | re.UNICODE)
RE_STRIP_MARKUP = re.compile("<[^>]+>", re.UNICODE)
RE_SAME_DIGIT = re.compile(r"(\d)\1{9,12}$")

DEFAULT_ISBN13_PREFIXES = ("977", "978", "979")


def check_isbn(text: str) -> bool:
    """Checksum validation for ISBN-10 / ISBN-13 via cquarry.helpers."""
    from cquarry.helpers import isbn_check_digit_is_valid

    return isbn_check_digit_is_valid(text)


class BookScanner:
    """Upstream's scanner: collect candidates, validate, prefer 13 over 10."""

    def __init__(
        self, valid_isbn13s: tuple[str, ...] = DEFAULT_ISBN13_PREFIXES
    ) -> None:
        self.isbns10: list[str] = []
        self.isbns13: list[str] = []
        self.valid_isbn13s = tuple(valid_isbn13s)

    def get_isbn_result(self) -> str | None:
        if self.isbns13:
            return self.isbns13[0]
        if self.isbns10:
            return self.isbns10[0]
        return None

    def has_identifier(self) -> bool:
        return len(self.isbns13) + len(self.isbns10) > 0

    def look_for_identifiers_in_text(
        self, book_files: list[str], forward: bool = True
    ) -> None:
        """Scan text chunks for identifiers; stops once one valid ISBN exists."""
        if not forward:
            book_files = list(reversed(book_files))
        for book_file in book_files:
            # Strip all the html markup tags out in case we get clashes with
            # svg covers (upstream's own comment; the behavior is the point).
            book_file = RE_STRIP_STYLE.sub("", book_file)
            book_file = RE_STRIP_MARKUP.sub("!", book_file)
            if forward:
                for match in RE_ISBN.finditer(book_file):
                    txt = match.group(1)
                    # PDF formatting can spread an ISBN over multiple lines.
                    txt = txt.replace("\n", "")
                    self._evaluate_isbn_match(txt)
            else:
                matches = RE_ISBN.findall(book_file)
                for match in reversed(matches):
                    self._evaluate_isbn_match(match)
            if self.has_identifier():
                break

    def _evaluate_isbn_match(self, original_text: str) -> None:
        # The regex can get "fooled" by "ISBN-10 1-4020-4136-5": it returns
        # "-10 1-4020-4136-5", so strip the 4-char prefix (upstream's rule).
        original_text = original_text.translate(ISBN_DASH_TABLE)
        if original_text.startswith(("-10 ", "-13 ")):
            original_text = original_text[4:]
        txt = re.sub("[^0-9X]", "", original_text.upper())
        txt_len = len(txt)
        # Repeating digits like 1111111111 are never ISBNs (upstream kept
        # this even after calibre grew its own check).
        if txt == "0123456789" or RE_SAME_DIGIT.fullmatch(txt):
            return
        if txt_len == 10 and check_isbn(txt):
            self.isbns10.append(txt)
        elif txt_len == 13 and txt[:3] in self.valid_isbn13s and check_isbn(txt):
            self.isbns13.append(txt)


def scan_texts(
    texts: list[str],
    forward: bool = True,
    prefixes: tuple[str, ...] = DEFAULT_ISBN13_PREFIXES,
) -> str | None:
    """One-shot scan over prepared text chunks (the scanner's thin driver)."""
    scanner = BookScanner(prefixes)
    scanner.look_for_identifiers_in_text(texts, forward=forward)
    return scanner.get_isbn_result()


# ------------------------------------------------------------------- EPUB


EPUB_READ_ERRORS = (zipfile.BadZipFile, EOFError, RuntimeError, OSError, zlib.error)
#: Far above any real chapter or package document.
MAX_TEXT_MEMBER_BYTES = 32 * 1024 * 1024


def _read_member(archive: zipfile.ZipFile, name: str) -> bytes:
    """Read one whole text member. zipfile never returns more than the
    declared size, so refusing on that bounds the read."""
    size = archive.getinfo(name).file_size
    if size > MAX_TEXT_MEMBER_BYTES:
        raise ValueError(
            f"{name} expands to {size:,} bytes (limit {MAX_TEXT_MEMBER_BYTES:,})"
        )
    return archive.read(name)


def _local(tag: str) -> str:
    return tag.rsplit("}", 1)[-1]


def _spine_paths(epub_path: Path) -> list[str]:
    """The spine's member names, in order, via container.xml + OPF."""
    with zipfile.ZipFile(epub_path) as archive:
        container = ET.fromstring(_read_member(archive, "META-INF/container.xml"))
        opf_path = None
        for el in container.iter():
            if _local(el.tag) == "rootfile" and el.get("full-path"):
                # Percent escapes and dot segments are valid in the
                # declaration; the archive lookup wants the member name.
                opf_path = posixpath.normpath(unquote(el.get("full-path")))
                break
        if opf_path is None:
            raise ValueError("no rootfile in the container.xml")
        opf = ET.fromstring(_read_member(archive, opf_path))
        hrefs: dict[str, str] = {}
        spine_ids: list[str] = []
        for el in opf.iter():
            if _local(el.tag) == "item" and el.get("id") and el.get("href"):
                hrefs[el.get("id")] = el.get("href")
            elif _local(el.tag) == "itemref" and el.get("idref"):
                spine_ids.append(el.get("idref"))
        opf_dir = opf_path.rsplit("/", 1)[0] if "/" in opf_path else ""
        names: list[str] = []
        for idref in spine_ids:
            href = hrefs.get(idref)
            if href is None:
                continue
            href = unquote(href.split("#", 1)[0].split("?", 1)[0])
            joined = f"{opf_dir}/{href}" if opf_dir else href
            names.append(posixpath.normpath(joined))
        return names


def scan_epub(epub_path: Path, prefixes: tuple[str, ...]) -> tuple[str | None, str]:
    """Scan one EPUB under the upstream windows; (isbn|None, detail)."""
    try:
        names = _spine_paths(epub_path)
    except (*EPUB_READ_ERRORS, KeyError, ET.ParseError, ValueError) as e:
        return None, f"unreadable EPUB: {e}"
    if not names:
        return None, "empty spine"
    count = len(names)
    first_files: list[str] = []
    last_files: list[str] = []
    middle_files: list[str] = []
    for min_files, front_count, rear_count in EPUB_FILE_SCANS:
        if count >= min_files:
            first_files = names[:front_count]
            if rear_count != 0:
                last_files = names[rear_count:]
            if count - min_files > 0:
                middle_files = names[front_count:rear_count]
            break
    missing = oversized = 0
    hit: tuple[str, str] | None = None
    try:
        with zipfile.ZipFile(epub_path) as archive:
            available = set(archive.namelist())

            def read(name: str) -> str | None:
                nonlocal missing, oversized
                if name not in available:
                    missing += 1
                    return None
                try:
                    return _read_member(archive, name).decode("utf-8", "replace")
                except ValueError:
                    oversized += 1
                    return None

            for name in first_files:
                text = read(name)
                if text is None:
                    continue
                isbn = scan_texts([text], forward=True, prefixes=prefixes)
                if isbn:
                    hit = (isbn, f"front file {name}")
                    break
            if hit is None:
                for name in reversed(last_files):
                    text = read(name)
                    if text is None:
                        continue
                    isbn = scan_texts([text], forward=False, prefixes=prefixes)
                    if isbn:
                        hit = (isbn, f"rear file {name} (reversed)")
                        break
            if hit is None:
                for name in middle_files:
                    text = read(name)
                    if text is None:
                        continue
                    isbn = scan_texts([text], forward=True, prefixes=prefixes)
                    if isbn:
                        hit = (isbn, f"middle file {name}")
                        break
    except EPUB_READ_ERRORS as e:
        return None, f"unreadable EPUB: {e}"
    if hit is not None:
        return hit
    detail = (
        f"no isbn in the first {len(first_files)}, last {len(last_files)}, and "
        f"remaining {len(middle_files)} of {count} spine file(s)"
    )
    if missing:
        detail += f"; {missing} spine file(s) missing from the archive"
    if oversized:
        detail += f"; {oversized} spine file(s) too large to scan"
    return None, detail


# -------------------------------------------------------------------- PDF


def _pdf_page_count(path: Path) -> int | None:
    try:
        _rc, out, _err = _spawn(["pdfinfo", str(path)], timeout=60)
    except OSError, subprocess.TimeoutExpired:
        return None
    match = re.search(r"^Pages:\s+(\d+)$", out, re.MULTILINE)
    return int(match.group(1)) if match else None


def _pdftotext(
    path: Path, first: int | None, last: int | None
) -> tuple[str | None, str | None]:
    cmd = ["pdftotext", "-enc", "UTF-8"]
    if first is not None:
        cmd += ["-f", str(first), "-l", str(last)]
    cmd += [str(path), "-"]
    try:
        rc, out, err = _spawn(cmd)
    except (OSError, subprocess.TimeoutExpired) as exc:
        return None, f"pdftotext failed: {exc}"
    if rc != 0:
        msg = err.strip() or f"exit {rc}"
        return None, f"pdftotext failed ({msg})"
    return out, None


def scan_pdf(path: Path, prefixes: tuple[str, ...]) -> tuple[str | None, str]:
    """Scan one PDF under the upstream windows; (isbn|None, detail)."""
    pages = _pdf_page_count(path)
    if pages is None:
        return None, "page count unavailable (pdfinfo)"
    windows: list[tuple[int | None, int | None]] = []
    if pages <= PDF_WHOLE_PASS_MAX:
        windows.append((None, None))
    else:
        windows.append((1, PDF_FRONT_PAGES))
        windows.append((pages - PDF_BACK_PAGES + 1, pages))
    empty_spans: list[str] = []
    errors: list[str] = []
    had_text = False
    for first, last in windows:
        span = f"pages {first}-{last}" if first is not None else f"all {pages} pages"
        text, err = _pdftotext(path, first, last)
        if err is not None:
            errors.append(f"{span}: {err}")
            continue
        if len((text or "").encode("utf-8", "replace")) < MIN_TEXT_BYTES:
            empty_spans.append(span)
            continue
        had_text = True
        isbn = scan_texts([text or ""], forward=True, prefixes=prefixes)
        if isbn:
            return isbn, span
    if errors:
        # A failed rear window is reported even when the front window
        # produced text without an ISBN: the error explains the miss
        # better than a bare "no isbn" does.
        return None, "; ".join(errors)
    if not had_text and empty_spans:
        return (
            None,
            f"{', '.join(empty_spans)}: empty or near-empty extraction "
            "(the encrypted or image-only class)",
        )
    spans = (
        "all pages"
        if windows[0] == (None, None)
        else (f"pages 1-{PDF_FRONT_PAGES} then the last {PDF_BACK_PAGES}")
    )
    return None, f"no isbn in {spans} of {pages}"


# ------------------------------------------------------------------- text


def scan_text_file(path: Path, prefixes: tuple[str, ...]) -> tuple[str | None, str]:
    try:
        text = path.read_bytes().decode("utf-8", "replace")
    except OSError as exc:
        return None, f"unreadable text: {exc}"
    isbn = scan_texts([text], forward=True, prefixes=prefixes)
    return (isbn, "whole file") if isbn else (None, "no isbn in the whole file")


# ------------------------------------------------------------------- verb


def _parse_ids(raw: str) -> list[int]:
    ids: list[int] = []
    for part in raw.split(","):
        part = part.strip()
        if part:
            ids.append(int(part))
    return ids


def _ordered_formats(paths: dict) -> list[tuple[str, Path]]:
    known = [f for f in FORMAT_PREFERENCE if f in paths]
    unknown = sorted(f for f in paths if f not in FORMAT_PREFERENCE)
    return [(fmt, paths[fmt]) for fmt in known + unknown]


def _apply_identifiers(context, rows, *, quiet: bool) -> int:
    actions = [
        context.write.plan_identifier(book_id, "isbn", isbn) for book_id, isbn in rows
    ]
    # PlanGate actions can print to stdout even with quiet=True.
    output = (
        contextlib.redirect_stdout(io.StringIO()) if quiet else contextlib.nullcontext()
    )
    with output:
        return context.write.apply(
            context.db_path, actions, backup_dir=context.backup_dir, quiet=quiet
        )


def scan(context, argv: list[str]) -> int:
    """The scan verb: report found ISBNs; --apply (host flag) writes them."""
    from cquarry.helpers import isbn_normalize, to_isbn13
    from cquarry.search import ParseException

    parser = argparse.ArgumentParser(prog="extract_isbn scan")
    parser.add_argument(
        "--prefixes",
        default=",".join(DEFAULT_ISBN13_PREFIXES),
        help="comma-separated valid ISBN-13 prefixes (default: 977,978,979)",
    )
    parser.add_argument(
        "--upgrade-isbn10",
        action="store_true",
        help="plan an update when the printed ISBN-13 is equivalent to the stored ISBN-10",
    )
    scope = parser.add_mutually_exclusive_group()
    scope.add_argument(
        "--ids", "--id", action="append", help="comma-separated book IDs (repeatable)"
    )
    scope.add_argument("--search", default=None, help="Calibre search expression")
    parser.add_argument(
        "--format",
        default="text",
        choices=("text", "json"),
        help="output format (default: text)",
    )
    parser.add_argument(
        "--json", type=Path, metavar="FILE", help="also write the JSON report"
    )
    parser.add_argument(
        "--quiet", action="store_true", help="suppress progress and per-book detail"
    )
    destination = parser.add_mutually_exclusive_group()
    destination.add_argument(
        "--output",
        default=None,
        help="write report to PATH (guarded against overwriting metadata.db)",
    )
    destination.add_argument(
        "--page",
        action="store_true",
        help="display text report through the host pager when interactive",
    )
    # The legacy --dry-run shadow of the host's own dry-run rail is
    # deprecated (#228): hidden from help, a warning on use, still honored
    # until a removal release.
    parser.add_argument("--dry-run", action="store_true", help=argparse.SUPPRESS)
    try:
        args = parser.parse_args(argv)
    except SystemExit as exc:
        return int(exc.code) if isinstance(exc.code, int) else 2
    if getattr(args, "dry_run", False):
        # The legacy --dry-run shadow is deprecated (#228); the host's own
        # dry-run rail (no --apply) is the supported spelling.
        print(
            "WARNING: --dry-run is deprecated; omit --apply for a dry run",
            file=sys.stderr,
        )
    try:
        if args.json:
            path = args.json.expanduser()
            library = context.library_dir.resolve()
            if any(
                target.is_relative_to(library)
                for target in (path.resolve(), path.parent.resolve() / path.name)
            ):
                raise ValueError("report destination is inside the library")
            # The host's usability check: directory targets, the nearest existing
            # ancestor, writability, /dev/null (#227).
            from cquarry_cli.output import validate_output_file

            validate_output_file(str(path), context.db_path, create_parent=False)
        if (
            args.json
            and args.output
            and args.json.expanduser().resolve()
            == Path(args.output).expanduser().resolve()
        ):
            raise ValueError("--output and --json need different destinations")
    except (OSError, ValueError) as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return 2
    if args.page and args.format != "text":
        print(
            "ERROR: --page is only supported for text output on stdout",
            file=sys.stderr,
        )
        return 2
    prefixes = tuple(p.strip() for p in args.prefixes.split(",") if p.strip())
    ids: set[int] | None = None
    if args.ids is not None:
        try:
            ids = set(_parse_ids(",".join(args.ids)))
        except ValueError as exc:
            print(f"ERROR: invalid --ids: {exc}", file=sys.stderr)
            return 2
        if not ids:
            print("ERROR: --ids is empty; name at least one book id", file=sys.stderr)
            return 2
    search = args.search
    db = context.db
    books_by_id = {b["id"]: b for b in db.get_all_books()}
    if search is not None:
        try:
            if not search.strip():
                raise ValueError("--search may not be blank")
            targets = set(db.search(search))
        except (ValueError, ParseException) as exc:
            print(f"ERROR: invalid --search: {exc}", file=sys.stderr)
            return 2
    elif ids is not None:
        targets = ids
    else:
        targets = set(books_by_id)

    counts = {
        "write": 0,
        "same": 0,
        "conflict": 0,
        "none": 0,
        "noformat": 0,
        "error": 0,
    }
    write_rows: list[tuple[int, str]] = []
    records: list[dict] = []
    lines: list[str] = [f"scan: {len(targets)} book(s) in scope"]
    sorted_targets = sorted(targets)
    formats_bulk = db.get_formats_bulk(sorted_targets)
    with context.progress(
        len(sorted_targets),
        "extract_isbn: scanning",
        quiet=args.quiet or args.format == "json",
    ) as bar:
        for book_id in sorted_targets:
            try:
                book = books_by_id.get(book_id)
                title = book["title"] if book else f"book {book_id}"
                stored = (book.get("identifiers") or {}).get("isbn") if book else None
                try:
                    paths = {
                        fmt: Path(detail["path"])
                        for fmt, detail in formats_bulk.get(book_id, {}).items()
                        if detail.get("path")
                    }
                    if book and set(book.get("formats") or ()) - paths.keys():
                        # The bulk read leaves out rows it cannot resolve;
                        # the per-book read says why.
                        paths = context.format_paths(book_id)
                except ValueError as exc:
                    # A malformed row skips the book with its recorded
                    # reason, never an aborted scan (#160), and the text
                    # report shows it (#221).
                    counts["error"] += 1
                    records.append(
                        {
                            "book_id": book_id,
                            "title": title,
                            "error": f"invalid catalogued format path ({exc})",
                        }
                    )
                    if not args.quiet:
                        lines.append(
                            f"  #{book_id} {title}: invalid catalogued format "
                            f"path ({exc})"
                        )
                    continue
                if not paths:
                    counts["noformat"] += 1
                    records.append(
                        {
                            "book_id": book_id,
                            "title": title,
                            "status": "noformat",
                            "stored": stored,
                            "found": None,
                            "detail": "no formats on the book",
                        }
                    )
                    if not args.quiet:
                        lines.append(f"  #{book_id} {title}: no formats on the book")
                    continue
                found: str | None = None
                detail = ""
                scanned_detail: str | None = None
                fallback_detail: str | None = None
                for fmt, path in _ordered_formats(paths):
                    if fmt in ("EPUB", "PDF", "TXT"):
                        if not path.exists():
                            if scanned_detail is None:
                                scanned_detail = (
                                    f"{fmt}: file missing on disk ({path.name})"
                                )
                            continue
                        if fmt == "EPUB":
                            found, fmt_detail = scan_epub(path, prefixes)
                        elif fmt == "PDF":
                            found, fmt_detail = scan_pdf(path, prefixes)
                        else:
                            found, fmt_detail = scan_text_file(path, prefixes)
                        if found:
                            detail = fmt_detail
                            break
                        if scanned_detail is None:
                            scanned_detail = fmt_detail
                    else:
                        if fallback_detail is None:
                            fallback_detail = (
                                f"{fmt}: not supported by the stdlib scanner (deferred)"
                            )
                if found is None:
                    detail = scanned_detail or fallback_detail or "no supported format"
                    status = "none"
                    message = f"no isbn found ({detail})"
                else:
                    same = stored == found or (
                        stored is not None
                        and check_isbn(stored)
                        and to_isbn13(stored) == to_isbn13(found)
                    )
                    upgrade = (
                        args.upgrade_isbn10
                        and same
                        and len(isbn_normalize(stored)) == 10
                        and len(found) == 13
                    )
                    if upgrade:
                        status = "write"
                        detail = f"{detail}; upgrade equivalent stored ISBN-10"
                        message = f"upgrade isbn {stored} to {found} ({detail})"
                    elif same:
                        status = "same"
                        message = f"same isbn stored ({stored}), skipped"
                    elif stored is not None:
                        status = "conflict"
                        message = (
                            f"CONFLICT, stored {stored} vs found {found} "
                            f"({detail}); review, never auto-overwritten"
                        )
                    else:
                        status = "write"
                        message = f"found {found} ({detail})"
                    if status == "write":
                        write_rows.append((book_id, found))
                counts[status] += 1
                records.append(
                    {
                        "book_id": book_id,
                        "title": title,
                        "status": status,
                        "stored": stored,
                        "found": found,
                        "detail": detail,
                    }
                )
                if not args.quiet:
                    lines.append(f"  #{book_id} {title}: {message}")
            finally:
                bar.update(1)

    effective_write = context.can_write and not args.dry_run
    json_mode = args.format == "json"
    if not json_mode:
        summary = (
            f"summary: {counts['write']} write, {counts['same']} same, "
            f"{counts['conflict']} conflict, {counts['none']} none-found, "
            f"{counts['noformat']} no-format"
        )
        if counts["error"]:
            summary += f", {counts['error']} error"
        lines.append(summary)
        if write_rows:
            lines.append("changed ids: " + ",".join(str(bid) for bid, _ in write_rows))

    code = 0
    applied = 0
    applying = False
    try:
        json_output = (
            context.open_output(args.json)
            if args.json
            else contextlib.nullcontext((None, None))
        )
        with (
            context.open_output(args.output) as (stream, _resolved),
            json_output as (json_stream, _),
        ):
            if not json_mode and not args.page:
                print("\n".join(lines), file=stream)
            if effective_write and write_rows:
                applying = True
                code = _apply_identifiers(
                    context,
                    write_rows,
                    quiet=args.quiet or json_mode or args.page or bool(args.output),
                )
                applying = False
                if code == 0:
                    applied = len(write_rows)
            if json_mode or json_stream is not None:
                payload = {
                    "applied": applied,
                    "changed_ids": [bid for bid, _ in write_rows],
                    "counts": counts,
                    "dry_run": not effective_write,
                    "exit_code": code,
                    "results": records,
                    "scope": len(targets),
                }
                report = json.dumps(payload, indent=1, sort_keys=True)
                if json_stream is not None:
                    print(report, file=json_stream)
                if json_mode:
                    print(report, file=stream)
            if args.page:
                if applied:
                    lines.append(f"applied {applied} identifier write(s)")
                context.page("extract_isbn scan", "\n".join(lines))
            elif applied and not json_mode:
                print(f"applied {applied} identifier write(s)", file=stream)
    except (ValueError, OSError) as exc:
        if applying or not (args.output or args.json):
            raise
        print(f"ERROR: {exc}", file=sys.stderr)
        return 2
    return code


def register(context):
    return {"scan": scan}
