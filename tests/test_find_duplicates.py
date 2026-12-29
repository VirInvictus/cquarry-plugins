"""The find_duplicates port's suite: matcher units, the grouping pipeline,
and the verbs end to end over scratch libraries.

Matcher expectations are ported from upstream's own self-test suite
(matching.py's calibre-debug block) and its recorded behaviors; the
exemption-partition case is the one documented in upstream's partition
comment. The end-to-end tests run the loaded plugin through the host's
harness against scratch libraries seeded with duplicate-shaped books.
"""

import contextlib
import io
import json
import unittest
from unittest import mock

from tests._harness import (
    HOST_AVAILABLE,
    REPO,
    PluginTestCase,
    build_scratch,
    clear_scratch,
    db_connect,
    load_plugin,
    run_plugin_verb,
    verify,
)

PLUGIN_DIR = REPO / "find_duplicates"
plugin = load_plugin("find_duplicates")


class TestMatcherLadder(unittest.TestCase):
    def test_group_size_sort_uses_numeric_sizes(self):
        algorithm = plugin.algorithms.AuthorOnlyAlgorithm(
            plugin.similar_authors_match, book_exemptions=[], author_exemptions=[]
        )
        groups = {"a": set(range(9_999)), "z": set(range(10_000))}
        self.assertEqual(
            list(algorithm.sort_candidates(groups, None, False)), ["z", "a"]
        )

    def test_format_preference_ranks_any_format_above_no_format(self):
        books = {1: {}, 2: {"formats": ["CBZ", "DJVU"]}, 3: {"formats": ["EPUB"]}}
        self.assertEqual(
            plugin.algorithms._rank_group([1, 2, 3], books, ("format",)),
            [3, 2, 1],
        )

    def test_soundex_classic_pair(self) -> None:
        self.assertEqual(plugin.matching._soundex("Robert", 4), "R163")
        self.assertEqual(plugin.matching._soundex("Rupert", 4), "R163")

    def test_fuzzy_title_strips_and_truncates(self) -> None:
        # the "and" tail truncates aggressively (upstream's rule): both
        # shapes reduce to "design"; the edition paren drops with the tail
        self.assertEqual(
            plugin.fuzzy_title_match("The Design and Evolution of C++"), "design"
        )
        self.assertEqual(
            plugin.fuzzy_title_match("Design and Evolution of C++, The (2nd Edition)"),
            "design",
        )

    def test_similar_title_automerge_strip(self) -> None:
        # a TRUE pair under the strip: the leading-article rule runs once,
        # so "The: A Novel" does NOT match "A Novel" upstream either
        self.assertEqual(
            plugin.similar_title_match("The Design Patterns"),
            plugin.similar_title_match("Design Patterns"),
        )
        self.assertEqual(
            plugin.similar_title_match("Design!, the"), "design! the"
        )  # ! stays (upstream class)

    def test_author_tokens_rotate_comma_form(self) -> None:
        similar, rev = plugin.similar_authors_match("Anderson, Kevin J.")
        self.assertEqual(similar, "kevin anderson")  # the initial J. strips
        self.assertEqual(rev, "anderson kevin")
        name, rev2 = plugin.similar_authors_match("Kevin J. Anderson")
        self.assertEqual(name, "kevin anderson")
        self.assertEqual(rev2, "anderson kevin")

    def test_author_order_free_match(self) -> None:
        a = plugin.similar_authors_match("Anderson, Kevin")
        b = plugin.similar_authors_match("Kevin Anderson")
        self.assertTrue(a[0] in b or a[1] in b or a[0] == b[0])

    def test_fuzzy_author_initial_rule(self) -> None:
        self.assertEqual(plugin.fuzzy_authors_match("Bronte, A."), ("abronte", None))
        self.assertEqual(plugin.fuzzy_authors_match("A. Bronte"), ("abronte", None))

    def test_author_ignore_words_drop(self) -> None:
        tokens = list(plugin.matching._get_author_tokens("Ursula von der Leyen"))
        self.assertNotIn("von", tokens)

    def test_single_token_author_soundex_respects_length(self) -> None:
        ahash, rev = plugin.soundex_authors_match("Sanderson", length=8)
        self.assertEqual(len(ahash), 8)
        self.assertIsNone(rev)


class TestGrouping(unittest.TestCase):
    def test_subset_groups_removed(self) -> None:
        candidates = {"a": {1, 2}, "b": {1, 2, 3}}
        self.assertEqual(plugin.algorithms._clean_dup_groups(candidates), [{1, 2, 3}])

    def test_shrink_drops_singletons(self) -> None:
        candidates = {"a": {1}, "b": {2, 3}}
        plugin.algorithms._shrink(candidates)
        self.assertEqual(list(candidates), ["b"])

    def test_partition_with_the_upstream_comment_case(self) -> None:
        # (1,2,3,4) with non-dups [(1,2),(2,3)]: the documented subtlety
        # yields (1,3,4) and (2,4), never the subset (3,4).
        emap = plugin.ExemptionMap([[1, 2], [2, 3]])
        self.assertEqual(
            plugin.algorithms._partition_using_exemptions([1, 2, 3, 4], emap),
            [[1, 3, 4], [2, 4]],
        )

    def test_partition_without_exemptions_keeps_the_group(self) -> None:
        emap = plugin.ExemptionMap([])
        self.assertEqual(
            plugin.algorithms._partition_using_exemptions([1, 2, 3], emap), [[1, 2, 3]]
        )


def _seed_library(db_path, books):
    """books: list of (title, authors list, isbn or None)."""
    with db_connect(db_path) as conn:
        for title, authors, isbn in books:
            conn.execute(
                "INSERT INTO books (title, sort, author_sort, timestamp, pubdate,"
                " has_cover, last_modified, series_index, path, uuid)"
                " VALUES (?, ?, ?, '2026-01-01', '2026-01-01', 0,"
                " '2026-01-01', 1.0, ?, ?)",
                (
                    title,
                    title,
                    ", ".join(authors),
                    f"{title[:20].replace(' ', '_')} ({conn.execute('SELECT COUNT(*) FROM books').fetchone()[0] + 1})",
                    f"uuid-{title[:12]}-{conn.execute('SELECT COUNT(*) FROM books').fetchone()[0] + 1}",
                ),
            )
            book_id = conn.execute("SELECT last_insert_rowid()").fetchone()[0]
            for author in authors:
                row = conn.execute(
                    "SELECT id FROM authors WHERE name = ?", (author,)
                ).fetchone()
                aid = row[0] if row else None
                if aid is None:
                    conn.execute(
                        "INSERT INTO authors (name, sort) VALUES (?, ?)",
                        (author, author),
                    )
                    aid = conn.execute("SELECT last_insert_rowid()").fetchone()[0]
                conn.execute(
                    "INSERT INTO books_authors_link (book, author) VALUES (?, ?)",
                    (book_id, aid),
                )
            if isbn:
                conn.execute(
                    "INSERT INTO identifiers (book, type, val) VALUES (?, 'isbn', ?)",
                    (book_id, isbn),
                )


@unittest.skipUnless(HOST_AVAILABLE, "the calibrequarry host is not installed")
class TestVerbs(PluginTestCase):
    PLUGIN_NAME = "find_duplicates"
    CLEAR_SCRATCH = True

    def _context(self):
        return self.make_context(capabilities=("read",), apply=False)

    def _manifest(self):
        return self.manifest()

    def _seed(self, books) -> None:
        _seed_library(self.scratch, books)

    def _search(self, argv) -> tuple[int, str]:
        code, out, _err = self.run_verb(argv, capabilities=("read",), apply=False)
        return code, out

    def test_title_author_variant_pair_groups(self) -> None:
        self._seed(
            [
                ("The Wandering Inn", ["pirateaba"], None),
                ("Wandering Inn, The", ["Pirateaba"], None),
                ("A completely unrelated book", ["Someone Else"], None),
            ]
        )
        code, out = self._search(
            ["search", "--title-match", "fuzzy", "--author-match", "fuzzy"]
        )
        self.assertEqual(code, 0)
        self.assertIn("group 1 (2 book(s))", out)
        self.assertIn("The Wandering Inn", out)
        self.assertNotIn("unrelated", out.split("summary:")[0].replace("scope:", ""))

    def test_other_alphabets_group_only_real_duplicates(self):
        books = [
            ("Война и мир", ["Лев Толстой"], None),
            ("Идиот", ["Фёдор Достоевский"], None),
            ("ИДИОТ", ["Федор Достоевский"], None),
            ("三体", ["刘慈欣"], None),
            ("???", ["J. K."], None),
            ("!!!", ["A. B."], None),
        ]
        self._seed(books)
        other = build_scratch(self.tmp / "other")
        clear_scratch(other)
        _seed_library(other, [("Обломов", ["Иван Гончаров"], None), books[1], books[4]])
        for title, author in (
            ("similar", "similar"),
            ("fuzzy", "fuzzy"),
            ("similar", "ignore"),
            ("fuzzy", "ignore"),
            ("ignore", "similar"),
            ("ignore", "fuzzy"),
            ("soundex", "soundex"),
            ("soundex", "ignore"),
        ):
            argv = ["search", "--title-match", title, "--author-match", author]
            argv += ["--include-languages", "--format", "json"]
            soundex = title == "soundex"
            with self.subTest(title=title, author=author):
                code, out = self._search(argv)
                self.assertEqual(code, 0)
                groups = json.loads(out)["books_for_group"]
                self.assertEqual(
                    [len(group) for group in groups.values()], [] if soundex else [2]
                )
                code, out = self._search([*argv, "--against", str(other)])
                pairs = {
                    (match["local_title"], match["target_title"])
                    for match in json.loads(out)["matches"]
                }
                same = {("Идиот", "Идиот"), ("???", "???")}
                self.assertEqual(
                    pairs, same if soundex else same | {("ИДИОТ", "Идиот")}
                )

    def test_accents_and_typographic_punctuation_fold(self):
        for match in (plugin.similar_title_match, plugin.fuzzy_title_match):
            for left, right in (
                ("Émile", "Emile"),
                ("Ender\u2019s Game", "Ender's Game"),
                ("Bjørn", "Bjorn"),
                ("A\u2014B", "A-B"),
            ):
                with self.subTest(match=match.__name__, left=left):
                    self.assertEqual(match(left), match(right))
        # Vowel signs carry meaning in Indic scripts.
        self.assertNotEqual(
            plugin.similar_title_match("की"), plugin.similar_title_match("का")
        )

    def test_author_reversal_matches_across_orders(self) -> None:
        self._seed(
            [
                ("Book One", ["Anderson, Kevin"], None),
                ("Book Two", ["Kevin Anderson"], None),
                ("Book Three", ["Different Author"], None),
            ]
        )
        code, out = self._search(
            ["search", "--title-match", "ignore", "--author-match", "similar"]
        )
        self.assertEqual(code, 0)
        self.assertIn("group 1 (2 book(s))", out)

    def test_piped_author_matches_display_comma_across_matchers(self):
        self._seed([("Piped", ["Smith| John"], None), ("Plain", ["John Smith"], None)])
        for mode, match in (
            ("similar", plugin.similar_authors_match),
            ("soundex", plugin.soundex_authors_match),
            ("fuzzy", plugin.fuzzy_authors_match),
        ):
            with self.subTest(mode=mode):
                self.assertEqual(match("Smith| John"), match("Smith, John"))
                code, out = self._search(
                    ["search", "--title-match", "ignore", "--author-match", mode]
                )
                self.assertEqual(code, 0, out)
                self.assertIn("group 1 (2 book(s))", out)

    def test_fuzzy_author_initial_rule_groups(self) -> None:
        self._seed(
            [
                ("Ebook One", ["Bronte, A."], None),
                ("Ebook Two", ["A. Bronte"], None),
            ]
        )
        code, out = self._search(
            ["search", "--title-match", "ignore", "--author-match", "fuzzy"]
        )
        self.assertEqual(code, 0)
        self.assertIn("group 1 (2 book(s))", out)

    def test_exact_language_scope_distinguishes_english_and_middle_english(self):
        self._seed(
            [
                ("English first", ["Author A"], "9780140445688"),
                ("English second", ["Author B"], "9780140445688"),
                ("Middle English", ["Author C"], "9780140445688"),
            ]
        )
        with db_connect(self.scratch) as conn:
            conn.execute(
                "INSERT INTO languages(id, lang_code) VALUES (1, 'eng'), (2, 'enm')"
            )
            book_ids = [
                row[0] for row in conn.execute("SELECT id FROM books ORDER BY id")
            ]
            conn.executemany(
                "INSERT INTO books_languages_link(book, lang_code, item_order) VALUES (?, ?, 0)",
                zip(book_ids, (1, 1, 2), strict=True),
            )
        code, out = self._search(
            [
                "search",
                "--type",
                "identifier",
                "--search",
                "languages:=en",
                "--format",
                "json",
            ]
        )
        self.assertEqual(code, 0, out)
        self.assertEqual(
            list(json.loads(out)["books_for_group"].values()), [book_ids[:2]]
        )

    def test_identifier_exact_equality_only(self) -> None:
        self._seed(
            [
                ("Book One", ["Author A"], "978-0-14-044568-8"),
                ("Book Two", ["Author B"], "9780140445688"),
                ("Book Three", ["Author C"], "9780140445688"),
            ]
        )
        code, out = self._search(
            ["search", "--type", "identifier", "--identifier-type", "isbn"]
        )
        self.assertEqual(code, 0)
        self.assertIn("group 1 (2 book(s))", out)
        self.assertIn("Book Two", out.split("group")[1])
        self.assertIn("Book Three", out.split("group")[1])
        self.assertNotIn("Book One", out.split("group")[1])

    def test_keeper_suggestion_is_opt_in_and_advisory(self):
        self._seed(
            [
                ("First", ["Author"], "9780140445688"),
                ("Second", ["Author"], "9780140445688"),
            ]
        )
        with db_connect(self.scratch) as conn:
            first, second = [
                r[0] for r in conn.execute("SELECT id FROM books ORDER BY id")
            ]
            conn.execute(
                "INSERT INTO data (book, format, uncompressed_size, name) VALUES (?, 'EPUB', 100, 'E')",
                (second,),
            )
        base = ["search", "--type", "identifier"]
        code, out = self._search([*base, "--format", "json"])
        self.assertEqual(code, 0, out)
        data = json.loads(out)
        self.assertNotIn("suggested_keeper", data)
        self.assertEqual(list(data["books_for_group"].values()), [[first, second]])

        code, out = self._search(
            [*base, "--prefer", "format,oldest", "--format", "json"]
        )
        self.assertEqual(code, 0, out)
        data = json.loads(out)
        self.assertEqual(list(data["suggested_keeper"].values()), [second])
        self.assertEqual(list(data["books_for_group"].values()), [[second, first]])
        code, out = self._search([*base, "--prefer", "newest"])
        self.assertEqual(code, 0, out)
        self.assertRegex(out, rf"#{second} .*\[suggested keeper\]")
        code, _, err = self.run_verb(
            ["merge", "--ids", str(first), "--prefer", "newest"]
        )
        self.assertEqual(code, 2, err)

    def test_rank_group_has_a_deterministic_fallback_and_uses_available_metadata(self):
        books = {
            1: {"title": "One"},
            2: {"title": "Two", "has_cover": 1},
            3: {"title": "Three", "tags": ["tag"]},
        }
        self.assertEqual(
            plugin.algorithms._rank_group([3, 1, 2], books, ("completeness",)),
            [3, 1, 2],
        )
        self.assertEqual(
            plugin.algorithms._rank_group([3, 1, 2], books, ("cover", "newest")),
            [2, 3, 1],
        )

    def test_binary_groups_byte_identical_formats(self) -> None:
        self._seed(
            [
                ("Book One", ["Author A"], None),
                ("Book Two", ["Author B"], None),
                ("Book Three", ["Author C"], None),
            ]
        )
        payload = b"a very particular ebook payload" * 100
        other = b"something else entirely" * 90
        with db_connect(self.scratch) as conn:
            ids = [
                r[0]
                for r in conn.execute("SELECT id FROM books ORDER BY id").fetchall()
            ]
            targets = [(ids[0], payload), (ids[1], payload), (ids[2], other)]
            for book_id, data in targets:
                row = conn.execute(
                    "SELECT path FROM books WHERE id = ?", (book_id,)
                ).fetchone()
                conn.execute(
                    "INSERT INTO data (book, format, uncompressed_size, name) VALUES (?, 'EPUB', ?, 'E')",
                    (book_id, len(data)),
                )
                d = self.scratch.parent / row[0]
                d.mkdir(parents=True, exist_ok=True)
                (d / "E.epub").write_bytes(data)
        with mock.patch(
            "cquarry.db.CalibreDB.get_formats",
            side_effect=AssertionError("per-book format query"),
        ):
            code, out = self._search(["search", "--type", "binary"])
        self.assertEqual(code, 0)
        self.assertIn("group 1 (2 book(s))", out)
        self.assertIn("Book One", out.split("group")[1])
        self.assertIn("Book Two", out.split("group")[1])
        self.assertNotIn("Book Three", out.split("group")[1])

    def test_exempt_removes_a_pair_and_comeback(self) -> None:
        self._seed(
            [
                ("Same Title", ["Author"], None),
                ("Same Title", ["Author"], None),
            ]
        )
        code, out = self._search(["search", "--title-match", "identical"])
        self.assertIn("group 1 (2 book(s))", out)
        import re as _re

        with contextlib.redirect_stdout(io.StringIO()):
            code = run_plugin_verb(
                self._manifest(),
                self._context(),
                ["exempt", "--books", ",".join(_re.findall(r"#(\d+) ", out))],
            )
        self.assertEqual(code, 0)
        code, out = self._search(["search", "--title-match", "identical"])
        self.assertNotIn("group 1", out)
        buffer = io.StringIO()
        with contextlib.redirect_stdout(buffer):
            run_plugin_verb(self._manifest(), self._context(), ["exempt", "--list"])
        self.assertIn("[0]", buffer.getvalue())
        with contextlib.redirect_stdout(io.StringIO()):
            code = run_plugin_verb(
                self._manifest(), self._context(), ["exempt", "--remove", "0"]
            )
        self.assertEqual(code, 0)
        code, out = self._search(["search", "--title-match", "identical"])
        self.assertIn("group 1 (2 book(s))", out)

    def test_json_shape_carries_upstream_fields(self) -> None:
        self._seed(
            [
                ("Same Title", ["Author"], None),
                ("Same Title", ["Author"], None),
            ]
        )
        code, out = self._search(["search", "--format", "json"])
        import json

        payload = json.loads(out)
        self.assertIn("books_for_group", payload)
        self.assertIn("library_path", payload)
        self.assertIn("timestamp", payload)
        self.assertIn("entangled_groups_for_book", payload)
        self.assertEqual(payload["library_uuid"], self._context().db.get_library_uuid())

    def test_type_isbn_alias_matches_identifier(self) -> None:
        self._seed(
            [
                ("Book One", ["Author A"], "9780140445688"),
                ("Book Two", ["Author B"], "9780140445688"),
            ]
        )
        code, out = self._search(["search", "--type", "isbn"])
        self.assertEqual(code, 0)
        self.assertIn("group 1 (2 book(s))", out)

    def test_binary_search_keeps_config_clean_and_scopes_cache_per_library(
        self,
    ) -> None:
        self._seed([("Book One", ["Author A"], None), ("Book Two", ["Author B"], None)])
        payload = b"library-one-payload" * 50
        with db_connect(self.scratch) as conn:
            ids = [
                r[0]
                for r in conn.execute("SELECT id FROM books ORDER BY id").fetchall()
            ]
            for bid in ids:
                row = conn.execute(
                    "SELECT path FROM books WHERE id = ?", (bid,)
                ).fetchone()
                conn.execute(
                    "INSERT INTO data (book, format, uncompressed_size, name) VALUES (?, 'EPUB', ?, 'E')",
                    (bid, len(payload)),
                )
                d = self.scratch.parent / row[0]
                d.mkdir(parents=True, exist_ok=True)
                (d / "E.epub").write_bytes(payload)
        code, _out = self._search(["search", "--type", "binary"])
        self.assertEqual(code, 0)
        cfg = self._context().load_config()
        self.assertNotIn("shaCache", cfg)
        cache_path = self._context().cache_dir() / "sha_cache.json"
        cache_data = json.loads(cache_path.read_text(encoding="utf-8"))
        self.assertIn(str(self.scratch.resolve()), cache_data)
        self.assertFalse(
            (self._context().config_path().parent / "sha_cache.json").exists()
        )

    def test_malformed_binary_cache_slots_are_rehashed(self):
        self._seed([("Book One", ["Example"], None), ("Book Two", ["Other"], None)])
        entries = {}
        with db_connect(self.scratch) as conn:
            for book_id, folder in conn.execute("SELECT id, path FROM books"):
                conn.execute(
                    "INSERT INTO data (book, format, uncompressed_size, name) VALUES (?, 'EPUB', 4, 'E')",
                    (book_id,),
                )
                epub = self.scratch.parent / folder / "E.epub"
                epub.parent.mkdir()
                epub.write_bytes(b"same")
                entries[f"{book_id}:EPUB"] = {
                    "path": str(epub),
                    "size": 4,
                    "mtime": epub.stat().st_mtime,
                }
        key = str(self.scratch.resolve())
        cache = self._context().cache_dir() / "sha_cache.json"
        for broken in (None, [], dict(entries), dict.fromkeys(entries, "bad")):
            with self.subTest(broken=broken):
                cache.write_text(json.dumps({key: broken}), encoding="utf-8")
                code, out = self._search(["search", "--type", "binary"])
                self.assertEqual(code, 0, out)
                self.assertIn("1 group(s)", out)
                repaired = json.loads(cache.read_text())[key]
                self.assertTrue(
                    all(len(repaired[entry]["sha"]) == 64 for entry in entries)
                )

    def test_title_author_cross_library_skips_authorless_records(self):
        same = [("Shared title", [], None)]
        self._seed(same)
        other = build_scratch(self.tmp / "authorless")
        clear_scratch(other)
        _seed_library(other, same)
        for library in (self.scratch, other):
            with db_connect(library) as conn:
                conn.execute("DELETE FROM books_authors_link")
        for matcher, count in (("identical", 0), ("ignore", 1)):
            with self.subTest(matcher=matcher):
                code, out = self._search(
                    [
                        "search",
                        "--against",
                        str(other),
                        "--type",
                        "titleauthor",
                        "--author-match",
                        matcher,
                        "--format",
                        "json",
                    ]
                )
                self.assertEqual(code, 0, out)
                self.assertEqual(json.loads(out)["count"], count)

    def test_exempt_actions_require_distinct_members_and_exact_names(self):
        for options in (
            ["--list", "--clear"],
            ["--books", "1,1"],
            ["--authors", "Example, Example"],
            ["--author", "Same", "--author", "Same"],
            ["--authors", "One,Two", "--author", "Three"],
        ):
            with self.subTest(options=options):
                code, _, err = self.run_verb(["exempt", *options])
                self.assertEqual(code, 2, err)
        code, out, err = self.run_verb(
            [
                "exempt",
                "--author",
                "Smith, Jane",
                "--author",
                "Jane Smith",
                "--format",
                "json",
            ]
        )
        self.assertEqual(code, 0, err)
        self.assertEqual(json.loads(out)["entry"], ["Smith, Jane", "Jane Smith"])
        code, out, err = self.run_verb(["exempt", "--format", "json"])
        self.assertEqual(code, 0, err)
        self.assertEqual(
            json.loads(out)["authorExemptions"], [["Smith, Jane", "Jane Smith"]]
        )

    def test_exempt_remove_author_when_book_exemptions_exist(self) -> None:
        with contextlib.redirect_stdout(io.StringIO()):
            run_plugin_verb(
                self._manifest(), self._context(), ["exempt", "--books", "1,2"]
            )
            run_plugin_verb(
                self._manifest(),
                self._context(),
                ["exempt", "--authors", "Alice,Bob"],
            )
            code = run_plugin_verb(
                self._manifest(),
                self._context(),
                ["exempt", "--remove", "0", "--kind", "author"],
            )
        self.assertEqual(code, 0)
        lib_cfg = self._context().load_config()["libraries"][
            self._context().library_key()
        ]
        self.assertEqual(lib_cfg["bookExemptions"], [[1, 2]])
        self.assertEqual(lib_cfg["authorExemptions"], [])

    def test_binary_search_reuses_hashes_from_legacy_cache(self) -> None:
        self._seed([("Book One", ["Author"], None), ("Book Two", ["Other"], None)])
        entries = {}
        with db_connect(self.scratch) as conn:
            for bid, folder in conn.execute("SELECT id, path FROM books"):
                conn.execute(
                    "INSERT INTO data (book, format, uncompressed_size, name) VALUES (?, 'EPUB', 4, 'E')",
                    (bid,),
                )
                epub = self.scratch.parent / folder / "E.epub"
                epub.parent.mkdir()
                epub.write_bytes(b"same")
                entries[f"{bid}:EPUB"] = {
                    "path": str(epub),
                    "size": 4,
                    "mtime": epub.stat().st_mtime,
                    "sha": "legacy-cache-hit",
                }
        ctx = self._context()
        legacy = ctx.config_path().with_name("sha_cache.json")
        legacy_data = {str(self.scratch.resolve()): entries}
        legacy.write_text(json.dumps(legacy_data), encoding="utf-8")

        code, out = self._search(["search", "--type", "binary"])
        self.assertEqual(code, 0)
        self.assertIn("1 group(s)", out)
        migrated = ctx.cache_dir() / "sha_cache.json"
        self.assertEqual(json.loads(migrated.read_text()), legacy_data)
        self.assertEqual(json.loads(legacy.read_text()), legacy_data)

    def test_legacy_exemptions_follow_uuid_after_edit(self) -> None:
        self._seed([("Same Title", ["Author"], None)] * 2)
        with db_connect(self.scratch) as conn:
            conn.execute("UPDATE library_id SET uuid = 'stable-library'")
            ids = [row[0] for row in conn.execute("SELECT id FROM books ORDER BY id")]
        ctx = self._context()
        legacy = str(self.scratch.resolve())
        ctx.save_config({"libraries": {legacy: {"bookExemptions": [ids]}}})

        code, out = self._search(["search"])
        self.assertEqual(code, 0)
        self.assertIn("0 group(s)", out)
        self.assertEqual(set(ctx.load_config()["libraries"]), {legacy})
        code, out, err = self.run_verb(["exempt", "--remove", "0"])
        self.assertEqual(code, 0, (out, err))
        self.assertEqual(
            ctx.load_config()["libraries"]["stable-library"]["bookExemptions"], []
        )
        self.assertIn("1 group(s)", self._search(["search"])[1])

    def test_search_exports_cross_library_report_and_guards_both_databases(
        self,
    ) -> None:
        against = build_scratch(self.tmp / "against")
        report = self.tmp / "report.json"
        argv = ["search", "--against", str(against), "--format", "json", "--output"]
        code, out, err = self.run_verb([*argv, str(report)])
        self.assertEqual((code, out, err), (0, "", ""))
        self.assertIn("matches", json.loads(report.read_text()))
        for db_path in (self.scratch, against):
            with self.subTest(db_path=db_path):
                original = db_path.read_bytes()
                code, out, err = self.run_verb([*argv, str(db_path)])
                self.assertEqual((code, out), (2, ""))
                self.assertIn("refusing to write", err)
                self.assertEqual(db_path.read_bytes(), original)

    def test_cross_library_skips_local_scan_respects_options_and_json(self) -> None:
        self._seed(
            [
                ("Shared Title", ["Author Local"], "9780140445688"),
                ("Other Book", ["Someone"], "9780195019193"),
            ]
        )
        other = build_scratch(self.tmp / "other2")
        clear_scratch(other)
        _seed_library(
            other, [("Shared Title", ["Different Target Author"], "9780140445688")]
        )
        # --author-match ignore works in cross-library titleauthor mode
        code, out = self._search(
            [
                "search",
                "--against",
                str(other),
                "--title-match",
                "similar",
                "--author-match",
                "ignore",
                "--format",
                "json",
            ]
        )
        self.assertEqual(code, 0)
        payload = json.loads(out)
        self.assertEqual(payload["count"], 1)
        # identifier mode uses O(N+M) lookup and honors --format json
        code, out = self._search(
            [
                "search",
                "--type",
                "identifier",
                "--against",
                str(other),
                "--format",
                "json",
            ]
        )
        self.assertEqual(code, 0)
        id_payload = json.loads(out)
        self.assertEqual(id_payload["count"], 1)
        # Each library resolves the same format content through its own paths.
        for library in (self.scratch, other):
            with db_connect(library) as conn:
                book_id, relative = conn.execute(
                    "SELECT id, path FROM books WHERE title = 'Shared Title'"
                ).fetchone()
                conn.execute(
                    "INSERT INTO data(book, format, uncompressed_size, name) VALUES (?, 'EPUB', 7, 'E')",
                    (book_id,),
                )
            book_dir = library.parent / relative
            book_dir.mkdir(parents=True, exist_ok=True)
            (book_dir / "E.epub").write_bytes(b"fixture")
        # Binary cross-library does not run the local grouping algorithm.
        with (
            mock.patch.object(
                plugin.BinaryCompareAlgorithm,
                "run",
                side_effect=AssertionError("local scan should not run for --against"),
            ),
            mock.patch(
                "cquarry.db.CalibreDB.get_formats",
                side_effect=AssertionError("per-book format query"),
            ),
        ):
            code, out = self._search(
                [
                    "search",
                    "--type",
                    "binary",
                    "--against",
                    str(other),
                    "--format",
                    "json",
                ]
            )
        self.assertEqual(code, 0)
        matches = json.loads(out)["matches"]
        self.assertEqual(len(matches), 1)
        self.assertEqual(
            (matches[0]["local_format"], matches[0]["target_format"]), ("EPUB", "EPUB")
        )

    def test_cross_library_reports_matches(self) -> None:
        self._seed([("The Same Book", ["Same Author"], "9780140445688")])
        other = build_scratch(self.tmp / "other")
        clear_scratch(other)
        _seed_library(other, [("The Same Book", ["Same Author"], "9780140445688")])
        code, out = self._search(["search", "--against", str(other)])
        self.assertEqual(code, 0)
        self.assertIn("cross-library", out)
        self.assertIn("== target", out)
        self.assertIn("The Same Book", out)

    def test_title_ignore_identical_author_refused(self) -> None:
        self._seed([("Anything", ["Author"], None)])
        code, out = self._search(
            ["search", "--title-match", "ignore", "--author-match", "identical"]
        )
        self.assertEqual(code, 2)

    def test_host_verify_passes_with_probes(self) -> None:
        report, manifest, _digest = verify(PLUGIN_DIR)
        self.assertTrue(report.ok, report.lines)
        self.assertEqual(manifest.name, "find_duplicates")
        self.assertEqual(manifest.api_version, 4)
        self.assertTrue(
            any(
                "probe 'search --type identifier' exited 0" in line
                for line in report.lines
            )
        )
        self.assertTrue(
            any("probe 'exempt --list' exited 0" in line for line in report.lines)
        )

    def test_strict_cli_rejects_unknown_flags_and_exempt_json(self) -> None:
        code, _out, err = self.run_verb(
            ["search", "--bogus-flag"], capabilities=("read",)
        )
        self.assertEqual(code, 2)
        self.assertIn("unrecognized arguments", err)
        code_h, out_h, _err_h = self.run_verb(
            ["search", "--help"], capabilities=("read",)
        )
        self.assertEqual(code_h, 0)
        self.assertIn("--format", out_h)

        code_add, out_add, _ = self.run_verb(
            ["exempt", "--books", "1,2", "--format", "json"], capabilities=("read",)
        )
        self.assertEqual(code_add, 0)
        self.assertEqual(json.loads(out_add)["action"], "add")
        code_list, out_list, _ = self.run_verb(
            ["exempt", "--list", "--format", "json"], capabilities=("read",)
        )
        self.assertEqual(code_list, 0)
        self.assertEqual(json.loads(out_list)["bookExemptions"], [[1, 2]])

    def test_scope_errors_and_missing_cross_library_return_usage_error(self):
        for args, message in (
            (["search", "--ids", "1", "--search", "id:1"], "not allowed"),
            (["delete", "--search", "("], "--search"),
            (
                ["remove-duplicate-formats", "--ids", "1", "--search", "id:1"],
                "not allowed",
            ),
            (["search", "--against", str(self.tmp / "missing.db")], "--against"),
        ):
            with self.subTest(args=args):
                code, _, err = self.run_verb(args)
                self.assertEqual(code, 2, err)
                self.assertIn(message, err)

    def test_failed_exemption_removal_does_not_create_config(self):
        code, out, err = self.run_verb(
            ["exempt", "--remove", "999", "--format", "json"]
        )
        self.assertEqual(code, 1, err)
        self.assertFalse(json.loads(out)["removed"])
        self.assertEqual(list((self.tmp / "plugin-home").rglob("config.json")), [])

    def test_binary_search_reads_formats_in_bulk_and_names_bad_rows(self) -> None:
        self._seed([(t, ["A"], None) for t in ("One", "Two", "Broken")])
        with db_connect(self.scratch) as conn:
            rows = conn.execute("SELECT id, path FROM books ORDER BY id").fetchall()
            conn.executemany(
                "INSERT INTO data (book, format, uncompressed_size, name)"
                " VALUES (?, 'EPUB', 4, 'E')",
                [(row[0],) for row in rows],
            )
            broken = rows[2][0]
            conn.execute("UPDATE books SET path = '../out' WHERE id = ?", (broken,))
        for _id, path in rows[:2]:
            (self.scratch.parent / path).mkdir(parents=True)
            (self.scratch.parent / path / "E.epub").write_bytes(b"same")
        ctx = self._context()
        out, err = io.StringIO(), io.StringIO()
        with (
            mock.patch.object(
                ctx.db, "format_path_index", side_effect=AssertionError("full index")
            ),
            mock.patch.object(
                ctx.db, "get_formats", side_effect=AssertionError("N+1 get_formats")
            ),
            contextlib.redirect_stdout(out),
            contextlib.redirect_stderr(err),
        ):
            code = run_plugin_verb(
                self._manifest(), ctx, ["search", "--type", "binary"]
            )
        self.assertEqual(code, 0, err.getvalue())
        self.assertIn("group 1 (2 book(s))", out.getvalue())
        self.assertIn(f"#{broken} EPUB: invalid catalogued format path", err.getvalue())

    def test_search_prefetches_books_without_per_book_get_book(self) -> None:
        self._seed(
            [
                ("Dune", ["Frank Herbert"], "9780441172719"),
                ("Dune", ["Frank Herbert"], "9780441172719"),
                ("Foundation", ["Isaac Asimov"], "9780553293357"),
            ]
        )
        ctx = self._context()
        with mock.patch.object(
            ctx.db, "get_book", side_effect=AssertionError("N+1 get_book call")
        ):
            buf = io.StringIO()
            with contextlib.redirect_stdout(buf):
                code = run_plugin_verb(self._manifest(), ctx, ["search"])
        self.assertEqual(code, 0)
        self.assertIn("group 1 (2 book(s))", buf.getvalue())


class TestSoundexEmptyHash(unittest.TestCase):
    """A no-letter string has no soundex (#157): "" that never clusters."""

    def test_numeric_and_non_latin_return_empty(self) -> None:
        self.assertEqual(plugin.matching._soundex("1984", 8), "")
        self.assertEqual(plugin.matching._soundex("王小明", 8), "")
        self.assertEqual(plugin.matching._soundex("", 4), "")
        # Latin text keeps the classic form.
        self.assertEqual(plugin.matching._soundex("Robert", 4), "R163")


if __name__ == "__main__":
    unittest.main()
