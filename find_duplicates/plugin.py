# Ported from kiwidude68/calibre_plugins find_duplicates (GPL-3), copyright
# 2011 Grant Drake, for the CalibreQuarry plugin host. The matcher ladder
# (identical / similar / soundex / fuzzy / ignore per field), the
# EPUB-free grouping pipeline (shrink, subset-clean, sort, the exemption
# partition with its don't-repartition subtlety), the three search types,
# and the exemption schema (bookExemptions / authorExemptions) are
# upstream's, carried verbatim per the parity crosswalk
# (docs/crosswalk.md). Recorded substitutions: calibre's get_udc() decode
# becomes a local NFKD-strip approximation; the soundex implementation is
# upstream's Jorgensen public-domain port; per-library exemption storage
# moves from the library database's namespaced preferences to the plugin's
# own config (keyed by the absolute library path), so the GUI plugin's and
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
          [--format text|json]  [--against PATH]
  exempt  --books ID,ID... | --authors A[,A...] | --list
          | --remove INDEX [--kind book|author] | --clear
          [--format text|json]
  merge   --keeper ID --ids ID,... [--fields F,...] [--dry-run]
          [--format text|json]
  remove-duplicate-formats (--ids ID,... | --search QUERY) [--format FMT]
          [--dry-run] [--output-format text|json]
  delete  (--ids ID,... | --search QUERY) [--dry-run] [--format text|json]
  variations [--item authors|series|publishers|tags]
          [--match similar|soundex|fuzzy] [--format text|json]
  rename  --kind authors|series|publishers|tags --from OLD --to NEW
          [--dry-run] [--format text|json]

Group reports replace upstream's marked-book highlighting; exemptions
persist in this plugin's config keyed per library, where upstream uses
the library database's namespaced preferences.
"""

from __future__ import annotations

import argparse
import contextlib
import hashlib
import io
import json
import re
import sqlite3
import shutil
import sys
import tempfile
import unicodedata
from collections import defaultdict
from datetime import datetime, timezone
from pathlib import Path

DEFAULT_TITLE_SOUNDEX = 6
DEFAULT_AUTHOR_SOUNDEX = 8
DEFAULT_TAGS_SOUNDEX = 4
DEFAULT_IDENTIFIER_TYPE = "isbn"
MATCHERS = ("identical", "similar", "soundex", "fuzzy", "ignore")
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


def _decode_ascii(text: str) -> str:
    """The get_udc() substitution: an NFKD strip to plain ASCII."""
    return unicodedata.normalize("NFKD", text).encode("ascii", "ignore").decode("ascii")


# ------------------------------------------------------- matcher ladder

IGNORE_AUTHOR_WORDS = frozenset(
    ["von", "van", "jr", "sr", "i", "ii", "iii", "second", "third", "md", "phd"]
)


def _fuzzy_it(text: str) -> str:
    """The automerge strip: punctuation, leading article, separators."""
    text = text.strip().lower()
    text = re.sub(r"[\[\](){}<>'\";,:#]", "", text)
    text = re.sub(r"^(a|the|an)\s+", "", text, flags=re.IGNORECASE)
    text = re.sub(r"[-._]", " ", text)
    text = re.sub(r"\s+", " ", text)
    return text.strip()


def _soundex(name: str, length: int = 4) -> str:
    """Knuth-conforming soundex (Gregory Jorgensen's public-domain port,
    carried verbatim from upstream)."""
    digits = "01230120022455012623010202"
    sndx = ""
    fc = ""
    orda = ord("A")
    ordz = ord("Z")
    for c in name.upper():
        ordc = ord(c)
        if orda <= ordc <= ordz:
            if not fc:
                fc = c
            d = digits[ordc - orda]
            if not sndx or (d != sndx[-1]):
                sndx += d
    sndx = fc + sndx[1:]
    sndx = sndx.replace("0", "")
    return (sndx + (length * "0"))[:length]


_TITLE_SUBTITLE = re.compile(r"([\(\[\{].*?[\)\]\}]|[/:\\].*$)")
_TITLE_PATTERNS = [
    (
        r"(?i)[({\[](\d{4}|omnibus|anthology|hardcover|paperback|mass\s*market|edition|ed\.)[\])}]",
        "",
    ),
    (r"(?i)[({\[].*?(edition|ed.).*?[\]})]", ""),
    (r"(\d+),(\d+)", r"\1\2"),
    (r"(\s-)", " "),
    (r"'(?!s)", ""),
    (r'[:,;+!@#$%^&*(){}.`~"\s\[\]/]', " "),
]
_TITLE_SUBSTITUTIONS = tuple(
    (re.compile(pattern, re.IGNORECASE), replacement)
    for pattern, replacement in _TITLE_PATTERNS
)
_AUTHOR_PUNCTUATION = re.compile(r'[,!@#$%^&*(){}`~"\s\[\]/]')


def _get_title_tokens(title: str):
    """Fuzzy-title tokens: subtitle dropped, edition parens dropped,
    a/the dropped, lowercase (upstream's patterns verbatim)."""
    if not title:
        return
    trimmed = _TITLE_SUBTITLE.sub("", title)
    if len(trimmed) > 1:
        title = trimmed
    for pat, repl in _TITLE_SUBSTITUTIONS:
        title = pat.sub(repl, title)
    title = _decode_ascii(title)
    for token in title.split():
        token = token.strip()
        if token and token.lower() not in ("a", "the"):
            yield token.lower()


def identical_title_match(title, lang=None):
    return (lang or "") + title.lower()


def similar_title_match(title, lang=None):
    result = _fuzzy_it(_decode_ascii(title))
    return (lang or "") + result


def soundex_title_match(title, lang=None, length=DEFAULT_TITLE_SOUNDEX):
    result = _soundex(similar_title_match(title), length)
    return (lang or "") + result


def fuzzy_title_match(title, lang=None):
    tokens = list(_get_title_tokens(title))
    for i, tok in enumerate(tokens):
        if tok in ("&", "and", "or", "aka") and i > 0:
            tokens = tokens[:i]
            break
    result = "".join(tokens)
    return (lang or "") + result


def _get_author_tokens(author: str, strip_initials: bool = False):
    """Author tokens in first..last order (comma rotation), ignore words
    dropped, apostrophes kept for Irish names (upstream verbatim)."""
    if not author:
        return
    if "|" in author:
        from cquarry.helpers import unpipe_author

        author = unpipe_author(author)
    author = re.sub(r",([^\s])", ", \\1", author)
    au = re.sub(r"[-+.:;]", " ", author)
    au = _decode_ascii(au)
    parts = au.split()
    if "," in au:
        # ln, fn form: rotate the surname from the front to the end
        parts = parts[1:] + parts[:1]
    min_length = 1 if strip_initials else 0
    for tok in parts:
        tok = _AUTHOR_PUNCTUATION.sub("", tok).strip()
        if len(tok) > min_length and tok.lower() not in IGNORE_AUTHOR_WORDS:
            yield tok.lower()


def identical_authors_match(author):
    return author.lower(), None


def similar_authors_match(author):
    tokens = list(_get_author_tokens(author, strip_initials=True))
    ahash = " ".join(tokens)
    rev_ahash = None
    if len(tokens) > 1:
        tokens = tokens[1:] + tokens[:1]
        rev_ahash = " ".join(tokens)
    return ahash, rev_ahash


def soundex_authors_match(author, length=DEFAULT_AUTHOR_SOUNDEX):
    tokens = list(_get_author_tokens(author))
    if len(tokens) <= 1:
        return _soundex("".join(tokens), length), None
    # Surname fronted so the soundex focuses on it (upstream's rule).
    new_tokens = [tokens[-1]]
    new_tokens.extend(tokens[:-1])
    ahash = _soundex("".join(new_tokens), length)
    rev_ahash = None
    if len(tokens) > 1:
        rev_ahash = _soundex("".join(tokens), length)
    return ahash, rev_ahash


def fuzzy_authors_match(author):
    tokens = list(_get_author_tokens(author))
    if not tokens:
        return "", None
    if len(tokens) == 1:
        return tokens[0], None
    # Initial plus surname, no reversed permutation: A. Bronte is
    # "ABronte", never "BA" (upstream's comment, behavior is the point).
    return "".join([tokens[0][0], tokens[-1]]), None


TITLE_FNS = {
    "identical": identical_title_match,
    "similar": similar_title_match,
    "soundex": soundex_title_match,
    "fuzzy": fuzzy_title_match,
}
AUTHOR_FNS = {
    "identical": identical_authors_match,
    "similar": similar_authors_match,
    "soundex": soundex_authors_match,
    "fuzzy": fuzzy_authors_match,
}


# ------------------------------------------------------------- exemptions


class ExemptionMap:
    """Upstream's map: member -> the exemption sets containing it."""

    def __init__(self, exemptions) -> None:
        self._sets = [set(items) for items in exemptions]
        self._map: dict = defaultdict(list)
        for entry in self._sets:
            for key in entry:
                self._map[key].append(entry)

    def merge_sets(self, key):
        merged: set = set()
        for entry in self._map.get(key, ()):
            merged |= entry
        merged.discard(key)
        return merged


def _partition_using_exemptions(data_items, exemptions_map):
    """Upstream's partition: exempted pairs never co-occur; a partitioning
    item never re-partitions its own split (the subset subtlety its
    comment documents). Verbatim behavior over sorted items."""
    data_items = sorted(data_items)
    results = [set(data_items)]
    partitioning_ids = [None]
    for one_dup in data_items:
        if one_dup not in exemptions_map._map:
            continue
        ndm_entry = exemptions_map.merge_sets(one_dup)
        for i, res in enumerate(results):
            if one_dup in res:
                if one_dup == partitioning_ids[i]:
                    results[i] = (res - ndm_entry) | {one_dup}
                    continue
                results[i] = (res - ndm_entry) | {one_dup}
                for nd in ndm_entry:
                    if nd > one_dup and nd in res:
                        results.append((res - ndm_entry - {one_dup}) | {nd})
                        partitioning_ids.append(nd)
    out = [sorted(r) for r in results if len(r) > 1]
    out.sort()
    return out


def _clean_dup_groups(candidates_map):
    """Sets, smallest first, dropping any set that is a subset of another."""
    res = [set(d) for d in candidates_map.values()]
    res.sort(key=len)
    out = []
    for i, a in enumerate(res):
        for b in res[i + 1 :]:
            if a.issubset(b):
                break
        else:
            out.append(a)
    return out


def _shrink(candidates_map):
    for key in list(candidates_map.keys()):
        if len(candidates_map[key]) < 2:
            del candidates_map[key]


# ---------------------------------------------------------------- reading


def _parse_args(parser: argparse.ArgumentParser, argv: list[str]):
    """Strict argparse wrapper: exits 2 on bad flags/typos, 0 on --help."""
    try:
        return parser.parse_args(argv), None
    except SystemExit as exc:
        code = int(exc.code) if isinstance(exc.code, int) else 2
        return None, code


def _emit_search_report(context, args, report: str) -> int:
    if args.page:
        context.page("find_duplicates search", report)
        return 0
    try:
        with context.open_output(args.output) as (stream, _path):
            print(report, file=stream)
    except (ValueError, OSError) as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return 2
    return 0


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


def _books_by_id(db) -> dict[int, dict]:
    return {b["id"]: b for b in db.get_all_books()}


def _book_entry(db, book_id, books_by_id=None):
    if books_by_id is not None:
        return books_by_id.get(book_id)
    return db.get_book(book_id, include_comments=False)


def _book_authors(db, book_id, books_by_id=None) -> list[str]:
    book = _book_entry(db, book_id, books_by_id)
    return list(book.get("authors") or []) if book else []


def _book_title(db, book_id, books_by_id=None) -> str:
    book = _book_entry(db, book_id, books_by_id)
    return book.get("title", "") if book else ""


def _book_languages(db, book_id, books_by_id=None) -> str:
    book = _book_entry(db, book_id, books_by_id)
    return "".join(sorted(book.get("languages") or [])) if book else ""


def _book_identifiers(db, book_id, books_by_id=None) -> dict[str, str]:
    if books_by_id is not None:
        book = books_by_id.get(book_id)
        return dict(book.get("identifiers") or {}) if book else {}
    return db.get_identifiers(book_id)


def _formats_of(context, book_id) -> dict:
    return context.format_paths(book_id)


def _bulk_format_paths(db, books):
    """Resolve candidate formats in one pass over the engine path index."""
    indexed = defaultdict(dict)
    for raw_path, book_id in db.format_path_index().items():
        if book_id in books:
            path = Path(raw_path)
            indexed[book_id][path.suffix[1:].upper()] = path
    # A path shared by two stale catalog rows has only one owner in the
    # reverse index. Recover the other entry from its catalog row.
    for book_id, book in books.items():
        expected = set(book.get("formats") or ())
        if expected - indexed[book_id].keys():
            indexed[book_id] = {
                fmt: Path(detail["path"])
                for fmt, detail in db.get_formats(book_id).items()
                if detail.get("path")
            }
    return indexed


def _sha_of(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


# -------------------------------------------------------------- algorithms


class _Base:
    mode = "book"

    def __init__(self, book_exemptions, author_exemptions) -> None:
        self.book_exemptions = book_exemptions
        self.author_exemptions = author_exemptions

    def exemption_map(self):
        source = (
            self.author_exemptions if self.mode == "author" else self.book_exemptions
        )
        return ExemptionMap(source)

    def run(
        self,
        context,
        book_ids,
        include_languages=False,
        sort_by_title=True,
        *,
        books_by_id=None,
        quiet=False,
    ):
        if books_by_id is None:
            books_by_id = _books_by_id(context.db)
        candidates = defaultdict(set)
        extra = {"books_by_id": books_by_id}
        with context.progress(len(book_ids), "Finding duplicates", quiet=quiet) as bar:
            for book_id in book_ids:
                self.find_candidate(
                    context, book_id, candidates, include_languages, extra
                )
                bar.update(1)
        _shrink(candidates)
        return self.run_from_candidates(
            context, candidates, sort_by_title, books_by_id=books_by_id
        )

    def run_from_candidates(
        self, context, candidates, sort_by_title=True, *, books_by_id=None
    ):
        candidates = self.sort_candidates(
            candidates, context, sort_by_title, books_by_id=books_by_id
        )
        candidates_list = _clean_dup_groups(candidates)
        emap = self.exemption_map()
        books_for_group: dict[int, list] = {}
        groups_for_book: dict = defaultdict(set)
        group_id = 0
        for members in candidates_list:
            partitions = _partition_using_exemptions(members, emap)
            if self.mode == "author":
                partitions = [
                    sorted(self.book_ids_for(partition)) for partition in partitions
                ]
                partitions = [p for p in partitions if len(p) > 1]
            for partition in partitions:
                if len(partition) > 1:
                    group_id += 1
                    books_for_group[group_id] = partition
                    for book_id in partition:
                        groups_for_book[book_id].add(group_id)
        return books_for_group, groups_for_book

    def sort_candidates(
        self, candidates, context, sort_by_title=True, *, books_by_id=None
    ):
        """By the fuzzy key itself, or by group size then key descending."""
        if sort_by_title:
            keys = sorted(candidates.keys())
        else:
            keys = sorted(
                candidates.keys(),
                key=lambda k: "%04d%s" % (len(candidates[k]), str(k)),
                reverse=True,
            )
        return {k: candidates[k] for k in keys}


class TitleAuthorAlgorithm(_Base):
    def __init__(self, title_eval, author_eval, **kw) -> None:
        super().__init__(**kw)
        self.title_eval = title_eval
        self.author_eval = author_eval

    def find_candidate(self, context, book_id, candidates, include_languages, extra):
        db = context.db
        books_by_id = extra.get("books_by_id") if isinstance(extra, dict) else None
        lang = _book_languages(db, book_id, books_by_id) if include_languages else None
        title_hash = self.title_eval(_book_title(db, book_id, books_by_id), lang)
        if self.author_eval:
            for author in _book_authors(db, book_id, books_by_id):
                author_hash, rev_hash = self.author_eval(author)
                candidates[title_hash + author_hash].add(book_id)
                if rev_hash and rev_hash != author_hash:
                    candidates[title_hash + rev_hash].add(book_id)
            return
        candidates[title_hash].add(book_id)


class AuthorOnlyAlgorithm(_Base):
    """Candidates keyed by author hash with author NAMES as members; the
    group's book ids come from the author->books map; exemptions are
    per author name (upstream's author search mode)."""

    mode = "author"

    def __init__(self, author_eval, **kw) -> None:
        super().__init__(**kw)
        self.author_eval = author_eval
        self.author_bookids: dict = defaultdict(set)

    def find_candidate(self, context, book_id, candidates, include_languages, extra):
        books_by_id = extra.get("books_by_id") if isinstance(extra, dict) else None
        authors = _book_authors(context.db, book_id, books_by_id)
        if not authors:
            return
        for author in authors:
            self.author_bookids[author].add(book_id)
            author_hash, rev_hash = self.author_eval(author)
            candidates[author_hash].add(author)
            if rev_hash and rev_hash != author_hash:
                candidates[rev_hash].add(author)

    def book_ids_for(self, partition):
        ids: set = set()
        for author in partition:
            ids |= self.author_bookids.get(author, set())
        return ids

    def sort_candidates(
        self, candidates, context, sort_by_title=True, *, books_by_id=None
    ):
        if sort_by_title:
            keys = sorted(candidates.keys())
        else:
            keys = sorted(
                candidates.keys(),
                key=lambda k: "%04d%s" % (len(candidates[k]), str(k)),
                reverse=True,
            )
        return {k: candidates[k] for k in keys}


class IdentifierAlgorithm(_Base):
    def __init__(self, identifier_type=DEFAULT_IDENTIFIER_TYPE, **kw) -> None:
        super().__init__(**kw)
        self.identifier_type = identifier_type

    def find_candidate(self, context, book_id, candidates, include_languages, extra):
        books_by_id = extra.get("books_by_id") if isinstance(extra, dict) else None
        value = _book_identifiers(context.db, book_id, books_by_id).get(
            self.identifier_type, ""
        )
        if value:
            candidates[value].add(book_id)

    def sort_candidates(
        self, candidates, context, sort_by_title=True, *, books_by_id=None
    ):
        def title_key(k):
            first = min(candidates[k])
            return _fuzzy_it(_book_title(context.db, first, books_by_id))

        if sort_by_title:
            keys = sorted(candidates.keys(), key=title_key)
        else:
            keys = sorted(
                candidates.keys(),
                key=lambda k: "%04d%s" % (len(candidates[k]), str(k)),
                reverse=True,
            )
        return {k: candidates[k] for k in keys}


def _sha_cache_path(context) -> Path | None:
    try:
        return context.cache_dir() / "sha_cache.json"
    except OSError:
        return None


def _load_sha_cache(path: Path | None) -> dict:
    if path is None or not path.is_file():
        return {}
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except OSError, UnicodeError, json.JSONDecodeError:
        return {}


def _save_sha_cache(path: Path | None, data: dict) -> None:
    if path is None:
        return
    try:
        with tempfile.NamedTemporaryFile(
            mode="w", encoding="utf-8", dir=path.parent, delete=False
        ) as stream:
            tmp = Path(stream.name)
            try:
                json.dump(data, stream, indent=1, sort_keys=True)
                stream.close()
                tmp.replace(path)
            finally:
                tmp.unlink(missing_ok=True)
    except OSError:
        pass


class BinaryCompareAlgorithm(IdentifierAlgorithm):
    """Two passes: exact size collisions, then SHA over the survivors,
    with a per-library mtime-keyed SHA cache in the host cache directory."""

    def run(
        self,
        context,
        book_ids,
        include_languages=False,
        sort_by_title=True,
        *,
        books_by_id=None,
        quiet=False,
    ):
        if books_by_id is None:
            books_by_id = _books_by_id(context.db)
        cache_path = _sha_cache_path(context)
        legacy_cache = cache_path is not None and not cache_path.exists()
        if legacy_cache:
            try:
                old_path = context.config_path().parent / "sha_cache.json"
            except OSError:
                old_path = None
            all_caches = _load_sha_cache(old_path)
        else:
            all_caches = _load_sha_cache(cache_path)
        library_key = str(Path(context.db_path).resolve())
        cache = dict(all_caches.get(library_key, {}))
        dirty = False
        sizes: dict = defaultdict(set)
        scope = {
            book_id: books_by_id[book_id]
            for book_id in book_ids
            if book_id in books_by_id
        }
        paths_by_book = _bulk_format_paths(context.db, scope)
        for book_id in book_ids:
            for fmt, path in paths_by_book.get(book_id, {}).items():
                try:
                    stat = path.stat()
                except OSError:
                    continue
                sizes[stat.st_size].add((book_id, fmt, path, stat.st_mtime))
        _shrink(sizes)
        candidates: dict = defaultdict(set)
        with context.progress(
            sum(map(len, sizes.values())), "Comparing formats", quiet=quiet
        ) as bar:
            for size, group in sizes.items():
                for book_id, fmt, path, mtime in group:
                    bar.update(1)
                    key = f"{book_id}:{fmt}"
                    cached = cache.get(key)
                    if (
                        cached
                        and cached.get("mtime") == mtime
                        and cached.get("size") == size
                        and cached.get("path") == str(path)
                    ):
                        sha = cached["sha"]
                    else:
                        try:
                            sha = _sha_of(path)
                        except OSError:
                            continue
                        cache[key] = {
                            "path": str(path),
                            "mtime": mtime,
                            "size": size,
                            "sha": sha,
                        }
                        dirty = True
                    candidates[(sha, size)].add(book_id)
        if dirty or (legacy_cache and all_caches):
            all_caches[library_key] = cache
            _save_sha_cache(cache_path, all_caches)
        return self.run_from_candidates(
            context, candidates, sort_by_title, books_by_id=books_by_id
        )


def _make_algorithm(args, lib_cfg):
    """(algorithm, error): the error string is a usage refusal (exit 2)."""
    book_ex = lib_cfg["bookExemptions"]
    author_ex = lib_cfg["authorExemptions"]
    search_type = args.type
    if search_type == "identifier":
        return IdentifierAlgorithm(
            args.identifier_type, book_exemptions=book_ex, author_exemptions=author_ex
        ), None
    if search_type == "binary":
        return BinaryCompareAlgorithm(
            book_exemptions=book_ex, author_exemptions=author_ex
        ), None
    title_match = args.title_match
    author_match = args.author_match
    if title_match == "ignore" and author_match == "ignore":
        return None, "--title-match ignore needs --author-match other than ignore"
    if title_match == "ignore" and author_match == "identical":
        return None, (
            "--title-match ignore with --author-match identical matches every "
            "book; pick a real author matcher (upstream's own refusal)"
        )

    def title_eval(title, lang=None):
        if title_match == "soundex":
            return soundex_title_match(title, lang, args.soundex_title)
        return TITLE_FNS[title_match](title, lang)

    if author_match == "ignore":
        return TitleAuthorAlgorithm(
            title_eval, None, book_exemptions=book_ex, author_exemptions=author_ex
        ), None

    if author_match == "soundex":

        def author_eval(author):
            return soundex_authors_match(author, args.soundex_author)

    else:
        author_eval = AUTHOR_FNS[author_match]

    if title_match == "ignore":
        return AuthorOnlyAlgorithm(
            author_eval, book_exemptions=book_ex, author_exemptions=author_ex
        ), None
    return TitleAuthorAlgorithm(
        title_eval, author_eval, book_exemptions=book_ex, author_exemptions=author_ex
    ), None


def _targets(context, args, db):
    if args.ids:
        return set(_parse_ids(args.ids))
    if args.search:
        return set(db.search(args.search))
    return set(db.all_ids())


def _parse_ids(raw: str) -> list[int]:
    return [int(p.strip()) for p in raw.split(",") if p.strip()]


def _describe_book(context, book_id, books_by_id=None) -> str:
    db = context.db
    book = _book_entry(db, book_id, books_by_id)
    title = book.get("title", "") if book else f"book {book_id}"
    authors = ", ".join(book.get("authors") or []) if book else ""
    if book and "formats" in book:
        fmts = "/".join(sorted(book.get("formats") or ()))
    else:
        fmts = "/".join(sorted(_formats_of(context, book_id)))
    bits = [f"#{book_id} {title}"]
    if authors:
        bits.append(authors)
    if fmts:
        bits.append(f"[{fmts}]")
    return " | ".join(bits)


KEEPER_CRITERIA = ("format", "completeness", "cover", "oldest", "newest")
KEEPER_FIELDS = (
    "title",
    "authors",
    "identifiers",
    "publisher",
    "pubdate",
    "series",
    "tags",
    "languages",
    "rating",
)


def _rank_group(book_ids, books_by_id, criteria):
    def rank(book_id):
        book = books_by_id.get(book_id, {})
        formats = set(book.get("formats") or ())
        format_score = next(
            (
                len(FORMAT_PREFERENCE) - i
                for i, fmt in enumerate(FORMAT_PREFERENCE)
                if fmt in formats
            ),
            0,
        )
        scores = {
            "format": format_score,
            "completeness": sum(
                bool(book.get(field))
                and (field != "pubdate" or not str(book[field]).startswith("0101-"))
                for field in KEEPER_FIELDS
            ),
            "cover": bool(book.get("has_cover")),
            "oldest": -book_id,
            "newest": book_id,
        }
        return (*(scores[criterion] for criterion in criteria), -book_id)

    return sorted(book_ids, key=rank, reverse=True)


def search(context, argv: list[str]) -> int:
    """The duplicate search: groups rendered as the report (the recorded
    CLI twin of upstream's marked-book highlighting)."""
    from cquarry.search import ParseException

    args, parse_code = _parse_search_args(argv)
    if parse_code is not None:
        return parse_code
    db = context.db
    _config, lib_cfg = _library_config(context)
    algorithm, error = _make_algorithm(args, lib_cfg)
    if error:
        print(f"ERROR: {error}", file=sys.stderr)
        return 2
    try:
        targets = _targets(context, args, db)
    except (ValueError, ParseException) as exc:
        selector = "--search" if args.search is not None else "--ids"
        print(f"ERROR: invalid {selector}: {exc}", file=sys.stderr)
        return 2
    if args.against:
        return _cross_library(context, args, db, targets=targets)
    books_by_id = _books_by_id(db)
    if args.type == "identifier":
        targets = {
            b
            for b in targets
            if _book_identifiers(db, b, books_by_id).get(args.identifier_type)
        }
    elif args.type == "binary":
        targets = {
            b
            for b in targets
            if (books_by_id.get(b) or {}).get("formats")
            or (b not in books_by_id and _formats_of(context, b))
        }
    books_for_group, groups_for_book = algorithm.run(
        context,
        sorted(targets),
        include_languages=args.include_languages,
        sort_by_title=args.sort != "count",
        books_by_id=books_by_id,
        quiet=args.format == "json",
    )

    suggested = {}
    if args.prefer:
        books_for_group = {
            gid: _rank_group(ids, books_by_id, args.prefer)
            for gid, ids in books_for_group.items()
        }
        suggested = {str(gid): ids[0] for gid, ids in books_for_group.items()}

    if args.format == "json":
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
        return _emit_search_report(
            context, args, json.dumps(payload, indent=1, sort_keys=True)
        )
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
    for gid, ids in books_for_group.items():
        lines.append(f"group {gid} ({len(ids)} book(s)):")
        for book_id in ids:
            suffix = " [suggested keeper]" if suggested.get(str(gid)) == book_id else ""
            lines.append(f"  {_describe_book(context, book_id, books_by_id)}{suffix}")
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


def _cross_library(context, args, db, *, targets=None):
    """The recorded report-only comparison: the second library opens
    read-only, exemptions do not apply (upstream's own rule)."""
    from cquarry.db import CalibreDB
    from cquarry_cli.output import refused_target

    # open_output guards the bound library. A comparison has a second one.
    if args.output and (reason := refused_target(args.output, args.against)):
        print(f"ERROR: refusing to write the output: {reason}", file=sys.stderr)
        return 2

    local_targets = targets if targets is not None else _targets(context, args, db)
    matches: list[dict] = []
    lines: list[str] = [f"cross-library: local vs {args.against}"]
    try:
        against = CalibreDB(args.against)
        try:
            target_books = {b["id"]: b for b in against.get_all_books()}
        except BaseException:
            against.close()
            raise
    except (OSError, sqlite3.Error, ValueError) as exc:
        print(f"ERROR: cannot read --against {args.against}: {exc}", file=sys.stderr)
        return 2
    try:
        local_books = {
            b["id"]: b for b in db.get_all_books() if b["id"] in local_targets
        }
        if args.type == "identifier":
            target_by_val: dict[str, list[int]] = defaultdict(list)
            for target_id in sorted(target_books):
                tval = (target_books[target_id].get("identifiers") or {}).get(
                    args.identifier_type
                )
                if tval:
                    target_by_val[tval].append(target_id)
            for book_id in sorted(local_books):
                value = (local_books[book_id].get("identifiers") or {}).get(
                    args.identifier_type
                )
                if not value:
                    continue
                for target_id in target_by_val.get(value, ()):
                    ltitle = local_books[book_id].get("title", "")
                    ttitle = target_books[target_id].get("title", "")
                    matches.append(
                        {
                            "local_id": book_id,
                            "local_title": ltitle,
                            "target_id": target_id,
                            "target_title": ttitle,
                            "identifier_type": args.identifier_type,
                            "identifier": value,
                        }
                    )
                    lines.append(
                        f"  #{book_id} {ltitle} == target #{target_id} {ttitle} "
                        f"({args.identifier_type} {value})"
                    )
        elif args.type == "binary":
            local_sizes: dict[int, list[tuple[int, str, Path]]] = defaultdict(list)
            target_sizes: dict[int, list[tuple[int, str, Path]]] = defaultdict(list)
            local_paths = _bulk_format_paths(db, local_books)
            target_paths = _bulk_format_paths(against, target_books)
            for book_id in sorted(local_books):
                for fmt, path in local_paths[book_id].items():
                    try:
                        local_sizes[path.stat().st_size].append((book_id, fmt, path))
                    except OSError:
                        pass
            for target_id in sorted(target_books):
                for fmt, p in target_paths[target_id].items():
                    try:
                        target_sizes[p.stat().st_size].append((target_id, fmt, p))
                    except OSError:
                        pass
            shared = set(local_sizes) & set(target_sizes)
            for size in sorted(shared):
                target_by_sha: dict[str, list[tuple[int, str]]] = defaultdict(list)
                for target_id, tfmt, tpath in target_sizes[size]:
                    try:
                        tsha = _sha_of(tpath)
                    except OSError:
                        continue
                    target_by_sha[tsha].append((target_id, tfmt))
                for book_id, fmt, lpath in local_sizes[size]:
                    try:
                        lsha = _sha_of(lpath)
                    except OSError:
                        continue
                    for target_id, tfmt in target_by_sha.get(lsha, ()):
                        ltitle = local_books[book_id].get("title", "")
                        ttitle = target_books[target_id].get("title", "")
                        matches.append(
                            {
                                "local_id": book_id,
                                "local_title": ltitle,
                                "local_format": fmt,
                                "target_id": target_id,
                                "target_title": ttitle,
                                "target_format": tfmt,
                                "size": size,
                                "sha256": lsha,
                            }
                        )
                        lines.append(
                            f"  #{book_id} {ltitle} [{fmt}] == target #{target_id} "
                            f"{ttitle} [{tfmt}] (byte-identical, {size} bytes)"
                        )
        else:

            def _title_eval(title, lang=None):
                if args.title_match == "ignore":
                    return ""
                if args.title_match == "soundex":
                    return soundex_title_match(title, lang, args.soundex_title)
                return TITLE_FNS[args.title_match](title, lang)

            if args.author_match == "ignore":
                author_eval = None
            elif args.author_match == "soundex":

                def author_eval(author):
                    return soundex_authors_match(author, args.soundex_author)
            else:
                author_eval = AUTHOR_FNS[args.author_match]

            def _hash_map(books_by_id):
                hashes: dict[str, set[int]] = defaultdict(set)
                for bid, book in books_by_id.items():
                    lang = (
                        "".join(sorted(book.get("languages") or []))
                        if args.include_languages
                        else None
                    )
                    title_hash = _title_eval(book.get("title", ""), lang)
                    if author_eval is None:
                        hashes[title_hash].add(bid)
                        continue
                    authors = list(book.get("authors") or [])
                    if not authors:
                        if args.title_match != "ignore":
                            hashes[title_hash].add(bid)
                        continue
                    for author in authors:
                        ahash, rev = author_eval(author)
                        hashes[title_hash + ahash].add(bid)
                        if rev and rev != ahash:
                            hashes[title_hash + rev].add(bid)
                return hashes

            local_hashes = _hash_map(local_books)
            target_hashes = _hash_map(target_books)
            seen_pairs: set[tuple[int, int]] = set()
            for key in sorted(set(local_hashes) & set(target_hashes)):
                for book_id in sorted(local_hashes[key]):
                    for target_id in sorted(target_hashes[key]):
                        if (book_id, target_id) in seen_pairs:
                            continue
                        seen_pairs.add((book_id, target_id))
                        ltitle = local_books[book_id].get("title", "")
                        ttitle = target_books[target_id].get("title", "")
                        matches.append(
                            {
                                "local_id": book_id,
                                "local_title": ltitle,
                                "target_id": target_id,
                                "target_title": ttitle,
                            }
                        )
                        lines.append(
                            f"  #{book_id} {ltitle} == target #{target_id} {ttitle}"
                        )
    finally:
        against.close()

    if args.format == "json":
        payload = {
            "type": args.type,
            "local_library_path": str(Path(context.db_path).resolve()),
            "target_library_path": str(Path(args.against).resolve()),
            "count": len(matches),
            "matches": matches,
            "timestamp": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        }
        return _emit_search_report(
            context, args, json.dumps(payload, indent=1, sort_keys=True)
        )
    lines.append(f"summary: {len(matches)} cross-library match(es)")
    return _emit_search_report(context, args, "\n".join(lines))


def _parse_search_args(argv):
    parser = argparse.ArgumentParser(prog="find_duplicates search")
    parser.add_argument(
        "--type",
        default="titleauthor",
        choices=("titleauthor", "binary", "identifier", "isbn"),
    )
    parser.add_argument("--title-match", default="identical", choices=match_choices())
    parser.add_argument("--author-match", default="identical", choices=match_choices())
    parser.add_argument("--identifier-type", default=DEFAULT_IDENTIFIER_TYPE)
    parser.add_argument("--soundex-title", type=int, default=DEFAULT_TITLE_SOUNDEX)
    parser.add_argument("--soundex-author", type=int, default=DEFAULT_AUTHOR_SOUNDEX)
    parser.add_argument("--include-languages", action="store_true")
    scope = parser.add_mutually_exclusive_group()
    scope.add_argument("--ids", default=None)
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
    args, code = _parse_args(parser, argv)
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
    return MATCHERS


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
    parser.add_argument(
        "--books", default=None, help="comma-separated book ids of one exempt set"
    )
    parser.add_argument(
        "--authors", default=None, help="comma-separated author names of one exempt set"
    )
    parser.add_argument("--list", action="store_true")
    parser.add_argument("--remove", type=int, default=None, metavar="INDEX")
    parser.add_argument(
        "--kind",
        choices=("book", "author"),
        default=None,
        help="exemption bucket for --remove (book or author)",
    )
    parser.add_argument("--clear", action="store_true")
    parser.add_argument("--format", default="text", choices=("text", "json"))
    args, parse_code = _parse_args(parser, argv)
    if parse_code is not None:
        return parse_code
    config, lib = _library_config(context)
    if args.list or (
        args.books is None
        and args.authors is None
        and args.remove is None
        and not args.clear
    ):
        if args.format == "json":
            print(
                json.dumps(
                    {
                        "action": "list",
                        "bookExemptions": lib["bookExemptions"],
                        "authorExemptions": lib["authorExemptions"],
                    },
                    indent=1,
                    sort_keys=True,
                )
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
        if args.format == "json":
            print(json.dumps({"action": "clear", "cleared": True}, indent=1))
        else:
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
        if args.format == "json":
            print(
                json.dumps(
                    {
                        "action": "remove",
                        "bucket": removed_from,
                        "index": args.remove,
                        "removed": removed,
                    },
                    indent=1,
                    sort_keys=True,
                )
            )
        else:
            print(
                f"exempt set [{args.remove}] removed"
                if removed
                else f"no exempt set [{args.remove}]"
            )
        return 0 if removed else 1
    if args.books:
        try:
            entry = _parse_ids(args.books)
        except ValueError as exc:
            print(f"ERROR: invalid --books: {exc}", file=sys.stderr)
            return 2
        if len(entry) < 2:
            print("ERROR: an exempt set needs at least two book ids", file=sys.stderr)
            return 2
        lib["bookExemptions"].append(entry)
        bucket = "bookExemptions"
    elif args.authors:
        entry = [a.strip() for a in args.authors.split(",") if a.strip()]
        if len(entry) < 2:
            print(
                "ERROR: an exempt set needs at least two author names",
                file=sys.stderr,
            )
            return 2
        lib["authorExemptions"].append(entry)
        bucket = "authorExemptions"
    else:
        return 0
    context.save_config(config)
    if args.format == "json":
        print(
            json.dumps(
                {"action": "add", "bucket": bucket, "entry": entry},
                indent=1,
                sort_keys=True,
            )
        )
    else:
        print(f"exempt set recorded ({len(entry)} member(s))")
    return 0


# ----------------------------------------------------------------- actions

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


# ------------------------------------------------------------- variations

VARIATION_ITEMS = ("authors", "series", "publishers", "tags")


def _unique_names(db, item):
    """Upstream's variation source: unique entity names in one table read."""
    return sorted(
        e["name"]
        for e in db.get_entities(item)
        if e.get("name") and e.get("count", 0) > 0
    )


def _variation_hash(name, item, match):
    if match == "similar":
        fns = {
            "authors": similar_authors_match,
            "series": lambda s: (_fuzzy_it(s), None),
            "publishers": lambda s: (_fuzzy_it(s), None),
            "tags": lambda s: (_fuzzy_it(s), None),
        }
        if item == "authors":
            return similar_authors_match(name)[0]
        return fns[item](name)[0]
    if match == "soundex":
        if item == "authors":
            length = DEFAULT_AUTHOR_SOUNDEX
        elif item == "tags":
            length = DEFAULT_TAGS_SOUNDEX
        else:
            length = DEFAULT_TITLE_SOUNDEX
        source = name
        if item == "authors":
            tokens = list(_get_author_tokens(name))
            source = (tokens[-1] + "".join(tokens[:-1])) if tokens else ""
        return _soundex(_fuzzy_it(source), length)
    # fuzzy
    if item == "authors":
        return fuzzy_authors_match(name)[0]
    tokens = list(_get_title_tokens(name))
    return tokens[0] if tokens else ""


def variations(context, argv: list[str]) -> int:
    """Upstream's variation report: clusters of one field's names that the
    chosen matcher considers the same (the rename verb's supply)."""
    parser = argparse.ArgumentParser(prog="find_duplicates variations")
    parser.add_argument("--item", default="authors", choices=VARIATION_ITEMS)
    parser.add_argument(
        "--match", default="similar", choices=("similar", "soundex", "fuzzy")
    )
    parser.add_argument("--format", default="text", choices=("text", "json"))
    args, parse_code = _parse_args(parser, argv)
    if parse_code is not None:
        return parse_code
    db = context.db
    names = _unique_names(db, args.item)
    clusters: dict = defaultdict(set)
    for name in names:
        clusters[_variation_hash(name, args.item, args.match)].add(name)
    _shrink(clusters)

    if args.format == "json":
        print(
            json.dumps(
                {
                    "item": args.item,
                    "match": args.match,
                    "clusters": [sorted(c) for c in clusters.values()],
                },
                indent=1,
                sort_keys=True,
            )
        )
        return 0
    if not clusters:
        print(f"no {args.item} variations under {args.match}")
        return 0
    print(f"variations: {args.item} under {args.match}")
    for i, (_key, cluster) in enumerate(sorted(clusters.items()), 1):
        print(f"  cluster {i}: {' | '.join(sorted(cluster))}")
    print(f"summary: {len(clusters)} cluster(s) over {len(names)} name(s)")
    return 0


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
