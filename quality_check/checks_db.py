# Ported from kiwidude68/calibre_plugins quality_check (GPL-3), copyright
# kiwidude/Grant Drake, for the CalibreQuarry plugin host. The check
# battery's logic, thresholds, patterns, and the saved-regex search carry
# verbatim per the parity crosswalk (docs/crosswalk.md). Recorded
# substitutions: the unidecode checks approximate through an NFKD strip
# (the same recorded substitution as find_duplicates), the css_margins
# comparison reads no calibre page-setup prefs (the recorded substitution:
# flag margin blocks per the core patterns only), and the author-sort/
# title-sort computations ride the ENGINE's own helpers. Provenance:
# README.md and spec.md.

"""The check families that read the DATABASE (metadata quality, missing
data, covers, MOBI/AZW EXTH) plus the shared engines (titlecase, NFKD
approximation, image size). Each check returns True when the book is
FLAGGED (offending); None means "not applicable/skipped"."""

from __future__ import annotations

import re
from collections import defaultdict
from pathlib import Path

from .mobi_exth import NotMobiError, read_exth
from .titlecase import titlecase as _titlecase

DEFAULT_MAX_TAGS = 5
RE_HTML_CLOSING = re.compile(
    r"(</b>|</i>|</s>|</u>|</a>|</h\d>|</sub>|</sup>|</ol>|</ul>|</li>|</div>|</p>)",
    re.IGNORECASE,
)
IGNORE_AUTHOR_WORDS = frozenset(
    ["von", "van", "jr", "sr", "i", "ii", "iii", "second", "third", "md", "phd"]
)
IGNORE_INITIAL_TOKENS = frozenset(
    [
        "von",
        "van",
        "jr",
        "jr.",
        "sr",
        "sr.",
        "st",
        "st.",
        "ed",
        "ed.",
        "dr",
        "dr.",
        "phd",
        "ph.d",
        "ph.d.",
    ]
)


def _decode_ascii(text: str) -> str:
    """The NFKD-strip approximation (the recorded unidecode substitution)."""
    return (
        (unicodedata.normalize("NFKD", text).encode("ascii", "ignore").decode("ascii"))
        if (unicodedata := __import__("unicodedata"))
        else text
    )


def _initials_format(author: str, mode: str = "A.B.") -> str:
    """Upstream helpers.get_formatted_author_initials: reformat only actual
    initial tokens (dotted tokens or 1-2 char uppercase tokens) into the
    target mode while preserving full given names and surnames intact."""
    parts = author.split()
    new_parts: list[str] = []
    append_to_previous = False
    for tok in parts:
        if not tok:
            continue
        handled = False
        # Ignore honorifics/suffixes unless ALL-CAPS (e.g. JR is initials, Jr is not).
        if tok.lower() in IGNORE_INITIAL_TOKENS and tok.upper() != tok:
            pass
        elif tok.lower() in ("ii", "iii"):
            pass
        elif tok.isnumeric():
            pass
        elif "." in tok or (tok.upper() == tok and len(tok) <= 2):
            letters = tok.replace(".", "")
            if letters:
                if mode == "A.B.":
                    new_tok = "".join(c + "." for c in letters)
                    if append_to_previous:
                        new_parts[-1] = new_parts[-1] + new_tok
                    else:
                        new_parts.append(new_tok)
                        append_to_previous = True
                elif mode == "A. B.":
                    new_tok = " ".join(c + "." for c in letters)
                    new_parts.append(new_tok)
                elif mode == "A B":
                    new_tok = " ".join(letters)
                    new_parts.append(new_tok)
                elif mode == "AB":
                    new_tok = letters
                    if append_to_previous:
                        new_parts[-1] = new_parts[-1] + new_tok
                    else:
                        new_parts.append(new_tok)
                        append_to_previous = True
                handled = True
        if not handled:
            new_parts.append(tok)
            append_to_previous = False
    return " ".join(new_parts)


def formatted_author_initials(author: str, mode: str = "A.B.") -> str:
    return _initials_format(author, mode)


# ------------------------------------------------------------- image size


def image_dimensions(path: Path) -> tuple[int, int] | None:
    """PNG IHDR / JPEG SOF dimensions via cquarry.helpers.get_image_size
    (streams segment headers, handles 0xFF fill bytes and >64 KB EXIF blocks)."""
    from cquarry.helpers import get_image_size

    return get_image_size(str(path))


# --------------------------------------------------------- metadata checks


def check_title_sort(db, book_id) -> bool:
    from cquarry.helpers import title_sort

    book = db.get_book(book_id, include_comments=False)
    if not book:
        return False
    row = db.conn.execute("SELECT sort FROM books WHERE id = ?", (book_id,)).fetchone()
    stored = row[0] if row else ""
    return stored != title_sort(book["title"])


def check_isbn_checksum(db, book_id) -> bool:
    isbn = db.get_identifiers(book_id).get("isbn", "")
    if not isbn:
        return False
    return not _check_isbn_text(isbn)


def _check_isbn_text(text: str) -> bool:
    """ISBN-10 (mod 11, X check) / ISBN-13 (mod 10, 1-3 weights)."""
    digits = re.sub("[^0-9X]", "", text.upper())
    if len(digits) == 10:
        if not digits[:9].isdigit():
            return False
        total = 0
        for i in range(10):
            value = (
                10
                if (i == 9 and digits[i] == "X")
                else (int(digits[i]) if digits[i].isdigit() else -1)
            )
            if value < 0:
                return False
            total += (10 - i) * value
        return total % 11 == 0
    if len(digits) == 13:
        if not digits.isdigit():
            return False
        total = sum((1 if i % 2 == 0 else 3) * int(digits[i]) for i in range(13))
        return total % 10 == 0
    return False


def check_author_sort(db, book_id) -> bool:
    book = db.get_book(book_id, include_comments=False)
    if not book:
        return False
    stored = book.get("author_sort") or ""
    sort_fields = [s for s in (book.get("author_sorts") or []) if s]
    if not sort_fields:
        sort_fields = [
            r[0]
            for r in db.conn.execute(
                "SELECT a.sort FROM books_authors_link bl JOIN authors a"
                " ON a.id = bl.author WHERE bl.book = ? ORDER BY bl.id",
                (book_id,),
            ).fetchall()
            if r[0]
        ]
    computed = " & ".join(sort_fields)
    return (stored != computed) if computed else False


def check_pubdate_unchanged(db, book_id) -> bool:
    book = db.get_book(book_id, include_comments=False)
    if not book:
        return False
    return bool(book.get("pubdate")) and book.get("timestamp") == book.get("pubdate")


def check_duplicate_isbn(db, book_id, groups) -> bool:
    isbn = db.get_identifiers(book_id).get("isbn", "")
    return bool(isbn) and len(groups.get(isbn, ())) > 1


def check_duplicate_series(db, book_id, groups) -> bool:
    book = db.get_book(book_id, include_comments=False)
    series = book.get("series") if book else None
    if not series:
        return False
    key = (series, round(float(book.get("series_index") or 0), 4))
    return len(groups.get(key, ())) > 1


def check_series_gaps(db, book_id, indexes_by_series) -> bool:
    book = db.get_book(book_id, include_comments=False)
    series = book.get("series") if book else None
    if not series:
        return False
    all_ints = indexes_by_series.get(series)
    if not all_ints:
        return False
    max_index = max(all_ints)
    if max_index >= 1000:
        return False
    return any(m not in all_ints for m in range(1, max_index))


def find_disordered_series_books(db, book_ids) -> set[int]:
    """Return book ids belonging to any series whose pubdate decreases as
    series_index rises (index < 1 anthologies ignored, matching upstream)."""
    series_books: dict[str, list[int]] = defaultdict(list)
    series_entries: dict[str, list[tuple[float, str]]] = defaultdict(list)
    for book_id in sorted(book_ids):
        book = db.get_book(book_id, include_comments=False)
        series = book.get("series") if book else None
        if not series:
            continue
        series_books[series].append(book_id)
        idx = float(book.get("series_index") or 0)
        if idx >= 1:
            pubdate = str(book.get("pubdate") or "0101-01-01")[:19]
            series_entries[series].append((idx, pubdate))
    disordered: set[int] = set()
    for series, entries in series_entries.items():
        entries.sort(key=lambda item: item[0])
        last_pubdate = "0101-01-01"
        for _idx, pubdate in entries:
            if pubdate < last_pubdate:
                disordered.update(series_books[series])
                break
            last_pubdate = pubdate
    return disordered


def check_series_pubdate_order(db, book_id, disordered) -> bool:
    return book_id in disordered


def check_excess_tags(db, book_id, max_tags, exclusions=()) -> bool:
    book = db.get_book(book_id, include_comments=False)
    tags = book.get("tags") or [] if book else []
    counted = [t for t in tags if t not in exclusions]
    return len(counted) > max_tags


def check_html_in_comments(db, book_id) -> bool:
    book = db.get_book(book_id, include_comments=True)
    comments = book.get("comments") if book else None
    return bool(comments and RE_HTML_CLOSING.search(comments))


def check_no_html_in_comments(db, book_id) -> bool:
    book = db.get_book(book_id, include_comments=True)
    comments = book.get("comments") if book else None
    # upstream's intended pattern list (its comma bug is the recorded
    # correction); a book with plain-text comments flags here
    return bool(comments and not RE_HTML_CLOSING.search(comments))


def check_authors_commas(db, book_id) -> bool:
    return any("," in a or "|" in a for a in _book_authors(db, book_id))


def check_authors_no_commas(db, book_id) -> bool:
    return any("," not in a and "|" not in a for a in _book_authors(db, book_id))


def check_authors_case(db, book_id) -> bool:
    return any(
        a.isupper() or a.islower() for a in _book_authors(db, book_id) if len(a) > 1
    )


def check_authors_non_alpha(db, book_id) -> bool:
    for author in _book_authors(db, book_id):
        decoded = _decode_ascii(author)
        if re.search(r"[^A-Za-z'\.,\- ]", decoded):
            return True
    return False


def check_authors_non_ascii(db, book_id) -> bool:
    return any(_decode_ascii(a) != a for a in _book_authors(db, book_id))


def check_authors_initials(db, book_id, mode="A.B.") -> bool:
    return any(_initials_format(a, mode) != a for a in _book_authors(db, book_id))


def check_titles_with_series_info(db, book_id) -> bool:
    book = db.get_book(book_id, include_comments=False)
    title = book.get("title", "") if book else ""
    return bool(title) and ("-" in title or re.match(r"[0-9]", title))


def check_title_case(db, book_id) -> bool:
    book = db.get_book(book_id, include_comments=False)
    title = book.get("title", "") if book else ""
    return bool(title) and title != _titlecase(title)


def _book_authors(db, book_id) -> list[str]:
    book = db.get_book(book_id, include_comments=False)
    return list(book.get("authors") or []) if book else []


# ----------------------------------------------------------- missing family
# Upstream's 11 missing-data checks are literally saved-search expressions
# (check_missing.py:19-41); each carries verbatim, run through the host's
# search API.

MISSING_SEARCHES = (
    ("check_missing_title", 'title:"=Unknown"'),
    ("check_missing_author", 'authors:"=Unknown"'),
    ("check_missing_isbn", "isbn:False"),
    ("check_missing_pubdate", "pubdate:False"),
    ("check_missing_publisher", "publisher:False"),
    ("check_missing_tags", "tags:False"),
    ("check_missing_rating", "rating:False"),
    ("check_missing_comments", "comments:False"),
    ("check_missing_languages", "languages:False"),
    ("check_missing_cover", "cover:False"),
    ("check_missing_formats", "formats:False"),
)


# ------------------------------------------------------------- cover family


def check_cover_size(db, book_id, less, kb) -> bool:
    """Size mode: flag when size < kb (less) or size > kb."""
    path = _cover_path(db, book_id)
    if not path or not path.exists():
        return less is None  # the no-cover option is a separate saved search
    size_kb = path.stat().st_size / 1024
    return size_kb < kb if less else size_kb > kb


def check_cover_dimensions(db, book_id, op, w, h) -> bool:
    path = _cover_path(db, book_id)
    if not path or not path.exists():
        return False
    dims = image_dimensions(path)
    if dims is None:
        return False
    cw, ch = dims
    if op == "lt":
        return bool((w and cw < w) or (h and ch < h))
    if op == "gt":
        return bool((w and cw > w) or (h and ch > h))
    if op == "eq":
        return bool((cw == w if w else True) and (ch == h if h else True))
    if op == "neq":
        return bool((cw != w if w else False) or (ch != h if h else False))
    return False


def check_cover_aspect(db, book_id, op, ratio, tolerance_pct) -> bool:
    path = _cover_path(db, book_id)
    if not path or not path.exists():
        return False
    dims = image_dimensions(path)
    if not dims or not dims[1]:
        return False
    actual = dims[0] / dims[1]
    tolerance = tolerance_pct * ratio / 100
    low, high = ratio - tolerance, ratio + tolerance
    if op == "lt":
        return actual < low
    if op == "gt":
        return actual > high
    if op == "eq":
        return low <= actual <= high
    if op == "neq":
        return actual < low or actual > high
    return False


def _cover_path(db, book_id) -> Path | None:
    book = db.get_book(book_id, include_comments=False)
    if not book or not book.get("has_cover"):
        return None
    root = Path(db.db_path).parent
    return root / book["path"] / "cover.jpg"


# ------------------------------------------------------------- MOBI family

MOBI_FORMATS = ("MOBI", "AZW", "AZW3")


def check_mobi_missing_ebok(db, book_id) -> bool:
    return _mobi_check(db, book_id, lambda exth: exth.get(501) != b"EBOK")


def check_mobi_missing_asin(db, book_id) -> bool:
    return _mobi_check(db, book_id, lambda exth: not exth.get(113))


def check_mobi_share_disabled(db, book_id) -> bool:
    """MOBI only (upstream check_mobi.py:131): EXTH 113 present and == EXTH 504."""
    return _mobi_check(
        db,
        book_id,
        lambda exth: not (exth.get(113) and exth.get(504) == exth.get(113)),
        formats=("MOBI",),
    )


def check_mobi_clipping_limit(db, book_id) -> bool:
    def _has_limit(exth: dict[int, bytes]) -> bool:
        val = exth.get(401)
        if not val:
            return False
        limit = int.from_bytes(val, "big")
        return 0 < limit < 100

    return _mobi_check(db, book_id, _has_limit)


def _mobi_check(db, book_id, predicate, formats=MOBI_FORMATS) -> bool:
    """True when ANY matching MOBI-family format of the book trips predicate.
    No EXTH at all yields {} so missing_ebok/asin/share flag like upstream."""
    for _fmt, path in _mobi_paths(db, book_id, formats=formats):
        try:
            exth = read_exth(path)
        except NotMobiError, ValueError, OSError:
            continue
        if predicate(exth):
            return True
    return False


def _mobi_paths(db, book_id, formats=MOBI_FORMATS):
    root = Path(db.db_path).parent
    book = db.get_book(book_id, include_comments=False)
    if not book:
        return []
    allowed = {f.upper() for f in formats}
    out = []
    for fmt, detail in db.get_formats(book_id).items():
        if fmt.upper() not in allowed:
            continue
        p = root / book["path"] / f"{detail['name']}.{fmt.lower()}"
        if p.exists():
            out.append((fmt, p))
    return out
