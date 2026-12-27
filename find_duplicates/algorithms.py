"""In-library grouping, binary comparisons and cross-library matching."""

from __future__ import annotations

import hashlib
import json
import sqlite3
import sys
import tempfile
from collections import defaultdict
from datetime import datetime, timezone
from pathlib import Path

from .cli import _emit_search_report, _targets, _write_json_file
from .matching import (
    AUTHOR_FNS,
    TITLE_FNS,
    _fuzzy_it,
    soundex_authors_match,
    soundex_title_match,
)

DEFAULT_IDENTIFIER_TYPE = "isbn"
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
                key=lambda k: (len(candidates[k]), str(k)),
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
                key=lambda k: (len(candidates[k]), str(k)),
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
        library_cache = all_caches.get(library_key)
        cache = dict(library_cache) if isinstance(library_cache, dict) else {}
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
                        isinstance(cached, dict)
                        and isinstance(cached.get("sha"), str)
                        and cached["sha"]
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
            # A no-letter title has no soundex (#157): a per-title
            # sentinel keeps unrelated titles out of one "0000" cluster.
            return (
                soundex_title_match(title, lang, args.soundex_title) or f"\x00{title}"
            )
        return TITLE_FNS[title_match](title, lang)

    if author_match == "ignore":
        return TitleAuthorAlgorithm(
            title_eval, None, book_exemptions=book_ex, author_exemptions=author_ex
        ), None

    if author_match == "soundex":

        def author_eval(author):
            ahash, rev = soundex_authors_match(author, args.soundex_author)
            if not ahash:
                # Same no-soundex sentinel as the title side (#157).
                return f"\x00{author}", None
            return ahash, rev

    else:
        author_eval = AUTHOR_FNS[author_match]

    if title_match == "ignore":
        return AuthorOnlyAlgorithm(
            author_eval, book_exemptions=book_ex, author_exemptions=author_ex
        ), None
    return TitleAuthorAlgorithm(
        title_eval, author_eval, book_exemptions=book_ex, author_exemptions=author_ex
    ), None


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
                len(FORMAT_PREFERENCE) + 1 - i
                for i, fmt in enumerate(FORMAT_PREFERENCE)
                if fmt in formats
            ),
            int(bool(formats)),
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
                    ahash, rev = soundex_authors_match(author, args.soundex_author)
                    if not ahash:
                        # Same no-soundex sentinel as the title side (#157).
                        return f"\x00{author}", None
                    return ahash, rev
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
                    for author in book.get("authors") or ():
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

    if args.format == "json" or args.json:
        payload = {
            "type": args.type,
            "local_library_path": str(Path(context.db_path).resolve()),
            "target_library_path": str(Path(args.against).resolve()),
            "count": len(matches),
            "matches": matches,
            "timestamp": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        }
        report = json.dumps(payload, indent=1, sort_keys=True)
        if _write_json_file(context, args, report):
            return 2
        if args.format == "json":
            return _emit_search_report(context, args, report)
    if args.quiet:
        lines = lines[:1]
    lines.append(f"summary: {len(matches)} cross-library match(es)")
    return _emit_search_report(context, args, "\n".join(lines))
