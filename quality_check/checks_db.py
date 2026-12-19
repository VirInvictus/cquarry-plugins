# Ported from kiwidude68/calibre_plugins quality_check (GPL-3), copyright
# kiwidude/Grant Drake, for the CalibreQuarry plugin host. The check
# battery's logic, thresholds, patterns, and the saved-regex search carry
# verbatim per the parity crosswalk (docs/crosswalk.md). Recorded
# substitutions: the unidecode checks approximate through an NFKD strip
# (the same recorded substitution as find_duplicates), the css_margins
# comparison reads no calibre page-setup prefs (the recorded substitution:
# flag margin blocks per the core patterns only), and ISBN validation,
# cover sizing, author-sort, and language-aware title-sort delegate to
# cquarry >= 1.32.0 engine helpers. Provenance: README.md and spec.md.

"""The check families that read the DATABASE (metadata quality, missing
data, covers, MOBI/AZW EXTH) plus the shared engines (titlecase, NFKD
approximation, expected book paths, image size). Each check returns True
when the book is FLAGGED (offending); None means "not applicable/skipped"."""

from __future__ import annotations

import os
import re
import unicodedata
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

_PATH_LIMIT = 100
_WINDOWS_RESERVED_NAMES = frozenset(
    {
        "CON",
        "PRN",
        "AUX",
        "NUL",
        "COM1",
        "COM2",
        "COM3",
        "COM4",
        "COM5",
        "COM6",
        "COM7",
        "COM8",
        "COM9",
        "LPT1",
        "LPT2",
        "LPT3",
        "LPT4",
        "LPT5",
        "LPT6",
        "LPT7",
        "LPT8",
        "LPT9",
    }
)
_FILENAME_ILLEGAL = frozenset('\\|?*<>":+/') | {chr(i) for i in range(32)}


def _decode_ascii(text: str) -> str:
    """The NFKD-strip approximation (the recorded unidecode substitution)."""
    return unicodedata.normalize("NFKD", text).encode("ascii", "ignore").decode("ascii")


def _ascii_filename(text: str, substitute: str = "_") -> str:
    """Calibre/cquarry path-component sanitization with NFKD transliteration."""
    decomposed = unicodedata.normalize("NFKD", text)
    stripped = "".join(ch for ch in decomposed if not unicodedata.combining(ch))
    one = stripped.encode("ascii", "replace").decode("ascii").replace("?", substitute)
    one = "".join(substitute if ch in _FILENAME_ILLEGAL else ch for ch in one)
    one = re.sub(r"\s", " ", one).strip()
    bname, ext = os.path.splitext(one)
    one = re.sub(r"^\.+$", "_", bname)
    one = one.replace("..", substitute)
    one += ext
    if one and one[-1] in (".", " "):
        one = one[:-1] + substitute
    if one.startswith("."):
        one = substitute + one[1:]
    return one


def construct_expected_book_path(
    book_id: int, title: str, authors: list[str] | tuple[str, ...] | None
) -> str:
    """Compute Calibre's expected ``Author/Title (id)`` relative path
    (upstream backend.construct_path_name parity for check_fix_book_paths)."""
    from cquarry.helpers import unpipe_author

    first_author = unpipe_author(authors[0]) if authors else ""
    id_part = f" ({book_id})"
    limit = _PATH_LIMIT - (len(id_part) // 2) - 2
    author = _ascii_filename(first_author)[:limit]
    title_part = _ascii_filename((title or "").lstrip())[:limit].rstrip()
    if not title_part:
        title_part = "Unknown"[:limit]
    while author and author[-1] in (" ", "."):
        author = author[:-1]
    if not author:
        author = _ascii_filename("Unknown")
    if author.upper() in _WINDOWS_RESERVED_NAMES:
        author += "w"
    return f"{author}/{title_part}{id_part}"


def title_sort_prefs(db) -> tuple[str | None, dict | None]:
    """Read library title-sort preferences once per pass (cquarry >= 1.32.0)."""
    get_pref = getattr(db, "get_preference", None)
    if not callable(get_pref):
        return None, None
    raw_order = get_pref("title_series_sorting")
    ts_order = raw_order if isinstance(raw_order, str) else None
    raw_articles = get_pref("per_language_title_sort_articles")
    ts_articles = raw_articles if isinstance(raw_articles, dict) else None
    return ts_order, ts_articles


def compute_title_sort(
    book: dict,
    *,
    ts_order: str | None = None,
    ts_articles: dict | None = None,
) -> str:
    """Compute language- and preference-aware title sort via cquarry >= 1.32.0."""
    from cquarry.helpers import title_sort

    langs = book.get("languages") or []
    book_lang = langs[0] if langs else None
    return title_sort(
        book.get("title") or "",
        order=ts_order,
        lang=book_lang,
        articles=ts_articles,
    )


def compute_author_sort(db, book_id: int, book: dict | None = None) -> str:
    """Compute author_sort in Calibre link order (author_sorts fallback to
    cquarry.helpers.author_to_author_sort)."""
    from cquarry.helpers import author_to_author_sort

    row = _resolve_book(db, book_id, book)
    if not row:
        return ""
    sort_fields = [s for s in (row.get("author_sorts") or []) if s]
    if sort_fields:
        return " & ".join(sort_fields)
    authors = list(row.get("authors") or [])
    return " & ".join(author_to_author_sort(a) for a in authors)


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


def _resolve_book(db, book_id: int, book: dict | None = None) -> dict | None:
    if book is not None:
        return book
    return db.get_book(book_id, include_comments=False)


def _book_isbn(db, book_id: int, book: dict | None = None) -> str:
    if book is not None and "identifiers" in book:
        return (book.get("identifiers") or {}).get("isbn", "")
    return db.get_identifiers(book_id).get("isbn", "")


def check_title_sort(
    db,
    book_id,
    *,
    book: dict | None = None,
    ts_order: str | None = None,
    ts_articles: dict | None = None,
) -> bool:
    row = _resolve_book(db, book_id, book)
    if not row:
        return False
    if ts_order is None and ts_articles is None:
        ts_order, ts_articles = title_sort_prefs(db)
    stored = row.get("title_sort") or ""
    expected = compute_title_sort(row, ts_order=ts_order, ts_articles=ts_articles)
    return stored != expected


def check_isbn_checksum(db, book_id, *, book: dict | None = None) -> bool:
    isbn = _book_isbn(db, book_id, book)
    if not isbn:
        return False
    return not _check_isbn_text(isbn)


def _check_isbn_text(text: str) -> bool:
    """ISBN-10 / ISBN-13 check-digit validation via cquarry.helpers."""
    from cquarry.helpers import isbn_check_digit_is_valid

    return isbn_check_digit_is_valid(text)


def check_author_sort(db, book_id, *, book: dict | None = None) -> bool:
    row = _resolve_book(db, book_id, book)
    if not row:
        return False
    stored = row.get("author_sort") or ""
    sort_fields = [s for s in (row.get("author_sorts") or []) if s]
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


def check_pubdate_unchanged(db, book_id, *, book: dict | None = None) -> bool:
    row = _resolve_book(db, book_id, book)
    if not row:
        return False
    return bool(row.get("pubdate")) and row.get("timestamp") == row.get("pubdate")


def check_duplicate_isbn(db, book_id, groups, *, book: dict | None = None) -> bool:
    isbn = _book_isbn(db, book_id, book)
    return bool(isbn) and len(groups.get(isbn, ())) > 1


def check_duplicate_series(db, book_id, groups, *, book: dict | None = None) -> bool:
    row = _resolve_book(db, book_id, book)
    series = row.get("series") if row else None
    if not series:
        return False
    key = (series, round(float(row.get("series_index") or 0), 4))
    return len(groups.get(key, ())) > 1


def check_series_gaps(
    db, book_id, indexes_by_series, *, book: dict | None = None
) -> bool:
    row = _resolve_book(db, book_id, book)
    series = row.get("series") if row else None
    if not series:
        return False
    all_ints = indexes_by_series.get(series)
    if not all_ints:
        return False
    max_index = max(all_ints)
    if max_index >= 1000:
        return False
    return any(m not in all_ints for m in range(1, max_index))


def find_disordered_series_books(
    db, book_ids, *, books_by_id: dict[int, dict] | None = None
) -> set[int]:
    """Return book ids belonging to any series whose pubdate decreases as
    series_index rises (index < 1 anthologies ignored, matching upstream)."""
    series_books: dict[str, list[int]] = defaultdict(list)
    series_entries: dict[str, list[tuple[float, str]]] = defaultdict(list)
    for book_id in sorted(book_ids):
        book = (
            books_by_id.get(book_id)
            if books_by_id is not None
            else db.get_book(book_id, include_comments=False)
        )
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


def check_excess_tags(
    db, book_id, max_tags, exclusions=(), *, book: dict | None = None
) -> bool:
    row = _resolve_book(db, book_id, book)
    tags = row.get("tags") or [] if row else []
    counted = [t for t in tags if t not in exclusions]
    return len(counted) > max_tags


def _book_comments(
    db, book_id: int, comments_map: dict[int, str] | None = None
) -> str | None:
    if comments_map is not None:
        return comments_map.get(book_id)
    book = db.get_book(book_id, include_comments=True)
    return book.get("comments") if book else None


def check_html_in_comments(
    db, book_id, *, comments_map: dict[int, str] | None = None
) -> bool:
    comments = _book_comments(db, book_id, comments_map)
    return bool(comments and RE_HTML_CLOSING.search(comments))


def check_no_html_in_comments(
    db, book_id, *, comments_map: dict[int, str] | None = None
) -> bool:
    comments = _book_comments(db, book_id, comments_map)
    # upstream's intended pattern list (its comma bug is the recorded
    # correction); a book with plain-text comments flags here
    return bool(comments and not RE_HTML_CLOSING.search(comments))


def check_authors_commas(db, book_id, *, book: dict | None = None) -> bool:
    return any("," in a or "|" in a for a in _book_authors(db, book_id, book))


def check_authors_no_commas(db, book_id, *, book: dict | None = None) -> bool:
    return any("," not in a and "|" not in a for a in _book_authors(db, book_id, book))


def check_authors_case(db, book_id, *, book: dict | None = None) -> bool:
    return any(
        a.isupper() or a.islower()
        for a in _book_authors(db, book_id, book)
        if len(a) > 1
    )


def check_authors_non_alpha(db, book_id, *, book: dict | None = None) -> bool:
    from cquarry.helpers import unpipe_author

    for author in _book_authors(db, book_id, book):
        decoded = _decode_ascii(unpipe_author(author))
        if re.search(r"[^A-Za-z'\.,\- ]", decoded):
            return True
    return False


def check_authors_non_ascii(db, book_id, *, book: dict | None = None) -> bool:
    return any(_decode_ascii(a) != a for a in _book_authors(db, book_id, book))


def check_authors_initials(
    db, book_id, mode="A.B.", *, book: dict | None = None
) -> bool:
    from cquarry.helpers import unpipe_author

    names = map(unpipe_author, _book_authors(db, book_id, book))
    return any(_initials_format(name, mode) != name for name in names)


def check_titles_with_series_info(db, book_id, *, book: dict | None = None) -> bool:
    row = _resolve_book(db, book_id, book)
    title = row.get("title", "") if row else ""
    return bool(title) and ("-" in title or bool(re.match(r"[0-9]", title)))


def check_title_case(db, book_id, *, book: dict | None = None) -> bool:
    row = _resolve_book(db, book_id, book)
    title = row.get("title", "") if row else ""
    return bool(title) and title != _titlecase(title)


def _book_authors(db, book_id, book: dict | None = None) -> list[str]:
    row = _resolve_book(db, book_id, book)
    return list(row.get("authors") or []) if row else []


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
    """Resolve cover.jpg through CalibreDB.get_cover_path (cquarry >= 1.32.0)."""
    try:
        resolved = db.get_cover_path(book_id, verify=True)
    except ValueError:
        return None
    return Path(resolved) if resolved else None


# ------------------------------------------------------------- MOBI family

MOBI_FORMATS = ("MOBI", "AZW", "AZW3")


def read_book_mobi_exth(
    db, book_id: int, *, formats=MOBI_FORMATS, bulk: dict[int, dict] | None = None
) -> dict[str, dict[int, bytes]]:
    """Read EXTH records once per MOBI-family format present for ``book_id``.

    ``bulk`` is a :meth:`cquarry.db.CalibreDB.get_formats_bulk` map taken
    once for the whole selection; without it the per-book read is used."""
    out: dict[str, dict[int, bytes]] = {}
    for fmt, path in _mobi_paths(db, book_id, formats=formats, bulk=bulk):
        try:
            out[fmt.upper()] = read_exth(path)
        except NotMobiError, ValueError, OSError:
            continue
    return out


def check_mobi_missing_ebok(
    db, book_id, *, exth_by_fmt: dict[str, dict[int, bytes]] | None = None
) -> bool:
    return _mobi_check(
        db,
        book_id,
        lambda exth: exth.get(501) != b"EBOK",
        exth_by_fmt=exth_by_fmt,
    )


def check_mobi_missing_asin(
    db, book_id, *, exth_by_fmt: dict[str, dict[int, bytes]] | None = None
) -> bool:
    return _mobi_check(
        db,
        book_id,
        lambda exth: not exth.get(113),
        exth_by_fmt=exth_by_fmt,
    )


def check_mobi_share_disabled(
    db, book_id, *, exth_by_fmt: dict[str, dict[int, bytes]] | None = None
) -> bool:
    """MOBI only (upstream check_mobi.py:131): EXTH 113 present and == EXTH 504."""
    return _mobi_check(
        db,
        book_id,
        lambda exth: not (exth.get(113) and exth.get(504) == exth.get(113)),
        formats=("MOBI",),
        exth_by_fmt=exth_by_fmt,
    )


def check_mobi_clipping_limit(
    db, book_id, *, exth_by_fmt: dict[str, dict[int, bytes]] | None = None
) -> bool:
    def _has_limit(exth: dict[int, bytes]) -> bool:
        val = exth.get(401)
        if not val:
            return False
        limit = int.from_bytes(val, "big")
        return 0 < limit < 100

    return _mobi_check(db, book_id, _has_limit, exth_by_fmt=exth_by_fmt)


def _mobi_check(
    db,
    book_id,
    predicate,
    formats=MOBI_FORMATS,
    *,
    exth_by_fmt: dict[str, dict[int, bytes]] | None = None,
) -> bool:
    """True when ANY matching MOBI-family format of the book trips predicate.
    No EXTH at all yields {} so missing_ebok/asin/share flag like upstream."""
    allowed = {f.upper() for f in formats}
    if exth_by_fmt is not None:
        return any(
            predicate(exth)
            for fmt, exth in exth_by_fmt.items()
            if fmt.upper() in allowed
        )
    for _fmt, path in _mobi_paths(db, book_id, formats=formats):
        try:
            exth = read_exth(path)
        except NotMobiError, ValueError, OSError:
            continue
        if predicate(exth):
            return True
    return False


def _mobi_paths(db, book_id, formats=MOBI_FORMATS, bulk: dict[int, dict] | None = None):
    allowed = {f.upper() for f in formats}
    rows = bulk.get(book_id, {}) if bulk is not None else db.get_formats(book_id)
    out = []
    for fmt, detail in rows.items():
        if fmt.upper() not in allowed:
            continue
        p = Path(detail["path"])
        if p.exists():
            out.append((fmt, p))
    return out
