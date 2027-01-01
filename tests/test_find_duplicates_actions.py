"""The find_duplicates actions suite: merge, duplicate-format removal,
deletion, and the variations/rename pair -- every action through the
host's gates over scratch libraries with REAL format files (the file
copies are the layer mocks cannot cover; the live-seam lesson)."""

import contextlib
import io
import json
import os
import unicodedata
import unittest
import warnings
from pathlib import Path
from unittest import mock

from tests._harness import (
    HOST_AVAILABLE,
    clear_scratch,
    connect_udfs,
    REPO,
    PluginTestCase,
    db_connect,
    load_plugin,
    run_plugin_verb,
    verify,
)

PLUGIN_DIR = REPO / "find_duplicates"
plugin = load_plugin("find_duplicates", "cquarry_plugin_find_duplicates_actions")


def _seed_library(db_path, books):
    """books: list of (title, authors list, publisher or None)."""
    with db_connect(db_path) as conn:
        for title, authors, publisher in books:
            conn.execute(
                "INSERT INTO books (title, sort, author_sort, timestamp, pubdate,"
                " has_cover, last_modified, series_index, path, uuid)"
                " VALUES (?, ?, ?, '2026-01-01', '2026-01-01', 0,"
                " '2026-01-01', 1.0, ?, ?)",
                (
                    title,
                    title,
                    ", ".join(authors),
                    f"p{title[:10].replace(' ', '_')}"
                    f"{conn.execute('SELECT COUNT(*) FROM books').fetchone()[0] + 1}",
                    f"uuid-{title[:10]}-{conn.execute('SELECT COUNT(*) FROM books').fetchone()[0]}",
                ),
            )
            book_id = conn.execute("SELECT last_insert_rowid()").fetchone()[0]
            for author in authors:
                row = conn.execute(
                    "SELECT id FROM authors WHERE name = ?", (author,)
                ).fetchone()
                if row is None:
                    conn.execute(
                        "INSERT INTO authors (name, sort) VALUES (?, ?)",
                        (author, author),
                    )
                    aid = conn.execute("SELECT last_insert_rowid()").fetchone()[0]
                else:
                    aid = row[0]
                conn.execute(
                    "INSERT INTO books_authors_link (book, author) VALUES (?, ?)",
                    (book_id, aid),
                )
            if publisher:
                row = conn.execute(
                    "SELECT id FROM publishers WHERE name = ?", (publisher,)
                ).fetchone()
                if row is None:
                    conn.execute(
                        "INSERT INTO publishers (name) VALUES (?)", (publisher,)
                    )
                    pid = conn.execute("SELECT last_insert_rowid()").fetchone()[0]
                else:
                    pid = row[0]
                conn.execute(
                    "INSERT INTO books_publishers_link (book, publisher) VALUES (?, ?)",
                    (book_id, pid),
                )


def _install_format(db_path, book_id, fmt, payload: bytes, stem="Ebook") -> Path:
    with db_connect(db_path) as conn:
        row = conn.execute("SELECT path FROM books WHERE id = ?", (book_id,)).fetchone()
        conn.execute(
            "INSERT INTO data (book, format, uncompressed_size, name) VALUES (?, ?, ?, ?)",
            (book_id, fmt, len(payload), stem),
        )
    d = db_path.parent / row[0]
    d.mkdir(parents=True, exist_ok=True)
    f = d / f"{stem}.{fmt.lower()}"
    f.write_bytes(payload)
    return f


@unittest.skipUnless(HOST_AVAILABLE, "the calibrequarry host is not installed")
class TestActions(PluginTestCase):
    PLUGIN_NAME = "find_duplicates"
    CLEAR_SCRATCH = True

    def _context(self, apply: bool):
        return self.make_context(apply=apply)

    def _manifest(self):
        return self.manifest()

    def _run(self, argv, apply=False) -> tuple[int, str]:
        code, out, _err = self.run_verb(argv, apply=apply)
        return code, out

    def _db(self):
        return connect_udfs(self.scratch)

    def test_merge_dry_run_touches_nothing(self) -> None:
        _seed_library(
            self.scratch,
            [
                ("Keeper Book", ["Keeper Author"], "Keeper Press"),
                ("Dup Book", ["Dup Author"], "Dup Press"),
            ],
        )
        conn = self._db()
        keeper = conn.execute(
            "SELECT id FROM books WHERE title = 'Keeper Book'"
        ).fetchone()[0]
        dup = conn.execute("SELECT id FROM books WHERE title = 'Dup Book'").fetchone()[
            0
        ]
        conn.close()
        payload = b"the dup book payload" * 50
        _install_format(self.scratch, dup, "EPUB", payload)
        code, out = self._run(
            ["merge", "--keeper", str(keeper), "--ids", str(dup)], apply=False
        )
        self.assertEqual(code, 0)
        self.assertIn("DRY RUN", out)
        self.assertIn("copy", out)
        self.assertIn(f"remove #{dup}", out)
        conn = self._db()
        self.assertEqual(conn.execute("SELECT COUNT(*) FROM books").fetchone()[0], 2)
        self.assertEqual(conn.execute("SELECT COUNT(*) FROM data").fetchone()[0], 1)
        conn.close()

    def test_merge_gate_refusal_leaves_keeper_directory_untouched(self) -> None:
        _seed_library(
            self.scratch, [("Keeper", ["Author"], None), ("Source", ["Author"], None)]
        )
        with db_connect(self.scratch) as db:
            (keeper, dup) = [
                row[0] for row in db.execute("SELECT id FROM books ORDER BY id")
            ]
        keep_file = _install_format(self.scratch, keeper, "MOBI", b"keeper")
        _install_format(self.scratch, dup, "EPUB", b"source")
        original_stat = keep_file.parent.stat()
        args = ["merge", "--keeper", str(keeper), "--ids", str(dup)]
        for running, backup in ((True, str(self.backup_dir)), (False, None)):
            with (
                self.subTest(running=running, backup=backup),
                self._context(True) as context,
                mock.patch("cquarry_cli.guards.calibre_running", return_value=running),
                mock.patch(
                    "shutil.copy", side_effect=AssertionError("copy before gate")
                ),
                contextlib.redirect_stdout(io.StringIO()),
            ):
                context.backup_dir = backup
                with self.assertRaises(PermissionError):
                    run_plugin_verb(self._manifest(), context, args)
            self.assertEqual(list(keep_file.parent.iterdir()), [keep_file])
            self.assertEqual(
                keep_file.parent.stat().st_mtime_ns, original_stat.st_mtime_ns
            )

    def test_merge_with_all_missing_sources_skips_apply(self) -> None:
        _seed_library(self.scratch, [("Keeper", ["Author"], None)])
        with db_connect(self.scratch) as db:
            keeper = db.execute("SELECT id FROM books").fetchone()[0]
        args = ["merge", "--keeper", str(keeper), "--ids", str(keeper + 100)]
        with self._context(True) as context:
            with mock.patch.object(
                type(context.write), "apply", return_value=0
            ) as apply_batch:
                code, output = self._run(args + ["--format", "json"], apply=True)
                self.assertEqual(code, 0)
                self.assertFalse(json.loads(output)["applied"])
                code, output = self._run(args, apply=True)
                self.assertEqual(code, 0)
                self.assertIn("nothing to merge", output)
                self.assertNotIn("merged", output)
            apply_batch.assert_not_called()

    def test_merge_discards_copy_when_later_database_action_fails(self) -> None:
        _seed_library(
            self.scratch, [("Keeper", ["Author"], None), ("Source", ["Author"], None)]
        )
        with db_connect(self.scratch) as db:
            (keeper, dup) = [
                row[0] for row in db.execute("SELECT id FROM books ORDER BY id")
            ]
            keeper_path = db.execute(
                "SELECT path FROM books WHERE id = ?", (keeper,)
            ).fetchone()[0]
        payload = b"source"
        src = _install_format(self.scratch, dup, "EPUB", payload)
        with mock.patch(
            "cquarry.write.WritableCalibreDB.remove_book",
            side_effect=ValueError("fixture failure"),
        ):
            rc, _, err = self.run_verb(
                ["merge", "--keeper", str(keeper), "--ids", str(dup)], apply=True
            )
        self.assertEqual(rc, 1, err)
        self.assertIn("fixture failure", err)
        self.assertFalse((self.scratch.parent / keeper_path).exists())
        self.assertEqual(src.read_bytes(), payload)
        with self._context(False) as context:
            self.assertEqual(context.format_paths(keeper), {})
            self.assertIsNotNone(context.db.get_book(dup))

    def test_merge_moves_formats_fills_and_removes(self) -> None:
        _seed_library(
            self.scratch,
            [
                # the keeper carries NO publisher: the merge's fill-blank
                # adopts the source's (a keeper value would win)
                ("Keeper Book", ["Keeper Author"], None),
                ("Dup Book", ["Smith| John"], "Dup Press"),
            ],
        )
        conn = self._db()
        keeper = conn.execute(
            "SELECT id FROM books WHERE title = 'Keeper Book'"
        ).fetchone()[0]
        dup = conn.execute("SELECT id FROM books WHERE title = 'Dup Book'").fetchone()[
            0
        ]
        conn.close()
        payload = b"the dup book payload" * 50
        _install_format(self.scratch, dup, "EPUB", payload)
        _install_format(self.scratch, keeper, "MOBI", b"keeper mobi" * 40, stem="Kep")
        code, out = self._run(
            [
                "merge",
                "--keeper",
                str(keeper),
                "--ids",
                str(dup),
                "--fields",
                "authors,publisher,comments",
            ],
            apply=True,
        )
        self.assertEqual(code, 0)
        self.assertIn("applied", out)
        conn = self._db()
        self.assertEqual(
            [r[0] for r in conn.execute("SELECT title FROM books").fetchall()],
            ["Keeper Book"],
        )
        keeper_fmts = sorted(
            r[0]
            for r in conn.execute(
                "SELECT format FROM data WHERE book = ?", (keeper,)
            ).fetchall()
        )
        self.assertEqual(keeper_fmts, ["EPUB", "MOBI"])
        # the copied payload exists at the keeper's format file (resolve via
        # the engine: the author re-lay may have renamed the file)
        context = self._context(True)
        epub_path = context.format_paths(keeper)["EPUB"]
        self.assertTrue(epub_path.exists())
        self.assertEqual(epub_path.read_bytes(), payload)
        # the publisher filled from the source; authors unioned
        pub = conn.execute(
            "SELECT p.name FROM books_publishers_link bl"
            " JOIN publishers p ON p.id = bl.publisher WHERE bl.book = ?",
            (keeper,),
        ).fetchall()
        self.assertEqual([r[0] for r in pub], ["Dup Press"])
        authors = [
            r[0]
            for r in conn.execute(
                "SELECT a.name FROM books_authors_link bl"
                " JOIN authors a ON a.id = bl.author WHERE bl.book = ?",
                (keeper,),
            ).fetchall()
        ]
        self.assertEqual(sorted(authors), ["Keeper Author", "Smith| John"])
        conn.close()

    def test_merge_conflicting_isbn_never_overwrites(self) -> None:
        _seed_library(
            self.scratch,
            [
                ("Keeper Book", ["Keeper Author"], None),
                ("Dup Book", ["Dup Author"], None),
            ],
        )
        conn = self._db()
        keeper = conn.execute(
            "SELECT id FROM books WHERE title = 'Keeper Book'"
        ).fetchone()[0]
        dup = conn.execute("SELECT id FROM books WHERE title = 'Dup Book'").fetchone()[
            0
        ]
        conn.execute(
            "INSERT INTO identifiers (book, type, val) VALUES (?, 'isbn', 'A')",
            (keeper,),
        )
        conn.execute(
            "INSERT INTO identifiers (book, type, val) VALUES (?, 'isbn', 'B')",
            (dup,),
        )
        conn.commit()
        conn.close()
        code, out = self._run(
            [
                "merge",
                "--keeper",
                str(keeper),
                "--ids",
                str(dup),
                "--fields",
                "identifiers",
            ],
            apply=True,
        )
        self.assertEqual(code, 0)
        self.assertIn("CONFLICT", out)
        conn = self._db()
        self.assertEqual(
            conn.execute(
                "SELECT val FROM identifiers WHERE book = ? AND type = 'isbn'",
                (keeper,),
            ).fetchone()[0],
            "A",
        )
        conn.close()

    def test_remove_duplicate_formats_keeps_earliest(self) -> None:
        _seed_library(
            self.scratch,
            [
                ("Book One", ["Author"], None),
                ("Book Two", ["Author"], None),
            ],
        )
        payload = b"byte identical payload" * 100
        f1 = _install_format(self.scratch, 3, "EPUB", payload, stem="One")
        _install_format(self.scratch, 4, "EPUB", payload, stem="Two")
        import os

        os.utime(f1, (1000000, 1000000))  # book 3's copy is older
        code, out = self._run(["remove-duplicate-formats", "--ids", "3,4"], apply=True)
        self.assertEqual(code, 0)
        conn = self._db()
        remaining = [
            r[0]
            for r in conn.execute(
                "SELECT book FROM data WHERE format = 'EPUB'"
            ).fetchall()
        ]
        conn.close()
        self.assertEqual(remaining, [3])  # book 4's duplicate format removed

    def test_remove_duplicate_formats_only_hashes_size_collisions(self):
        _seed_library(
            self.scratch, [("First", ["Author"], None), ("Second", ["Author"], None)]
        )
        with self._context(False) as ctx:
            first, second = sorted(ctx.db.all_ids())
        one = _install_format(self.scratch, first, "EPUB", b"identical")
        two = _install_format(self.scratch, second, "EPUB", b"identical")
        _install_format(self.scratch, second, "TXT", b"other length")
        with (
            mock.patch.object(
                plugin.actions, "_sha_of", wraps=plugin.actions._sha_of
            ) as digest,
            mock.patch(
                "cquarry_cli.plugins.gates.PluginContext.format_paths",
                side_effect=AssertionError("per-book format read"),
            ),
            self._context(False) as context,
            contextlib.redirect_stdout(io.StringIO()) as stdout,
        ):
            code = plugin.actions.remove_duplicate_formats(
                context,
                ["--ids", f"{first},{second}", "--output-format", "json"],
            )
        self.assertEqual(code, 0)
        self.assertEqual({call.args[0] for call in digest.call_args_list}, {one, two})
        self.assertEqual(len(json.loads(stdout.getvalue())["removals"]), 1)

    def test_write_plans_use_each_selected_book_once(self) -> None:
        _seed_library(self.scratch, [("One Copy", ["Author"], None)])
        with self._context(False) as context:
            (bid,) = context.db.all_ids()
        original = _install_format(self.scratch, bid, "EPUB", b"only copy")
        selectors = (["--ids", f"{bid},{bid}"], ["--id", str(bid), "--id", str(bid)])
        for selection in selectors:
            with self.subTest(selection=selection):
                code, out, err = self.run_verb(
                    ["remove-duplicate-formats", *selection, "--output-format", "json"]
                )
                self.assertEqual(code, 0, err)
                self.assertEqual(json.loads(out)["removals"], [])
                code, out, err = self.run_verb(
                    ["delete", *selection, "--format", "json"]
                )
                self.assertEqual(code, 0, err)
                self.assertEqual(
                    [row["book_id"] for row in json.loads(out)["targets"]], [bid]
                )
        self.assertEqual(original.read_bytes(), b"only copy")

    def test_remove_duplicate_formats_skips_an_unreadable_hash(self) -> None:
        _seed_library(self.scratch, [("Unreadable", ["Author"], None)])
        with self._context(False) as context:
            (bid,) = context.db.all_ids()
        unreadable = _install_format(self.scratch, bid, "EPUB", b"format")
        path_open = Path.open

        def open_file(path, *args, **kwargs):
            if path == unreadable:
                raise PermissionError("unreadable")
            return path_open(path, *args, **kwargs)

        with mock.patch.object(Path, "open", open_file):
            code, out = self._run(["remove-duplicate-formats", "--ids", str(bid)])
        self.assertEqual(code, 0)
        self.assertIn("no byte-identical format duplicates", out)

    def test_merge_fills_an_unset_publication_date_from_the_first_real_date(
        self,
    ) -> None:
        _seed_library(
            self.scratch,
            [(title, ["Author"], None) for title in ("Keeper", "Undated", "Dated")],
        )
        with self._context(False) as context:
            keeper, undated, dated = sorted(context.db.all_ids())
        sentinel = "0101-01-01 00:00:00+00:00"
        with db_connect(self.scratch) as conn:
            conn.executemany(
                "UPDATE books SET pubdate = ? WHERE id = ?",
                [(sentinel, keeper), (sentinel, undated), ("1997-03-09", dated)],
            )
        code, out = self._run(
            [
                "merge",
                "--keeper",
                str(keeper),
                "--ids",
                f"{undated},{dated}",
                "--fields",
                "pubdate",
            ],
            apply=True,
        )
        self.assertEqual(code, 0, out)
        self.assertNotIn("fill from source -> '0101", out)
        with self._context(False) as context:
            self.assertTrue(
                context.db.get_book(keeper)["pubdate"].startswith("1997-03-09")
            )

    def test_delete_removes_named_rows(self) -> None:
        _seed_library(
            self.scratch,
            [
                ("Doomed", ["Author"], None),
                ("Survivor", ["Author"], None),
            ],
        )
        conn = self._db()
        doomed = conn.execute("SELECT id FROM books WHERE title = 'Doomed'").fetchone()[
            0
        ]
        conn.close()
        code, out = self._run(["delete", "--ids", str(doomed)], apply=True)
        self.assertEqual(code, 0)
        conn = self._db()
        self.assertEqual(
            [r[0] for r in conn.execute("SELECT title FROM books").fetchall()],
            ["Survivor"],
        )
        conn.close()

    def test_delete_trash_is_opt_in_and_dry_run_is_read_only(self) -> None:
        _seed_library(
            self.scratch, [("Row Only", ["A"], None), ("To Trash", ["A"], None)]
        )
        with db_connect(self.scratch) as conn:
            row_only, to_trash = [
                row[0] for row in conn.execute("SELECT id FROM books ORDER BY id")
            ]
        kept_file = _install_format(self.scratch, row_only, "EPUB", b"keep")
        moved_file = _install_format(self.scratch, to_trash, "EPUB", b"trash")
        trash = self.scratch.parent / ".caltrash"
        argv = ["delete", "--ids", str(to_trash), "--trash", "--format", "json"]
        code, out, err = self.run_verb(argv)
        self.assertEqual(code, 0, err)
        self.assertIn("trash", out)
        self.assertTrue(moved_file.is_file())
        self.assertFalse(trash.exists())
        code, out, err = self.run_verb(argv, apply=True)
        self.assertEqual(code, 0, (out, err))
        self.assertFalse(moved_file.exists())
        self.assertIn(b"trash", [p.read_bytes() for p in trash.rglob("*.epub")])
        code, out, err = self.run_verb(["delete", "--ids", str(row_only)], apply=True)
        self.assertEqual(code, 0, (out, err))
        self.assertEqual(kept_file.read_bytes(), b"keep")

    def _duplicate_formats(self):
        """Three books holding identical EPUBs, oldest first."""
        _seed_library(self.scratch, [(t, ["A"], None) for t in ("Old", "Mid", "New")])
        with db_connect(self.scratch) as conn:
            ids = [r[0] for r in conn.execute("SELECT id FROM books ORDER BY id")]
        files = []
        for age, book_id in enumerate(ids):
            path = _install_format(self.scratch, book_id, "EPUB", b"same bytes")
            os.utime(path, (1_000_000 + age, 1_000_000 + age))
            files.append(path)
        return ids, files

    def _formats(self):
        with db_connect(self.scratch) as conn:
            return [r[0] for r in conn.execute("SELECT book FROM data ORDER BY book")]

    def test_remove_duplicate_formats_trash_is_opt_in(self) -> None:
        (old, mid, new), files = self._duplicate_formats()
        trash = self.scratch.parent / ".caltrash"
        argv = ["remove-duplicate-formats", "--output-format", "json"]
        code, out, err = self.run_verb([*argv, "--ids", f"{old},{mid}"], apply=True)
        self.assertEqual(code, 0, (out, err))
        self.assertNotIn("delete_files", out)
        self.assertTrue(files[1].is_file(), "a row-only removal touched the file")

        argv += ["--ids", f"{old},{new}", "--trash"]
        code, out, err = self.run_verb(argv)
        self.assertEqual(code, 0, (out, err))
        self.assertEqual(json.loads(out)["removals"][0]["delete_files"], "trash")
        self.assertTrue(files[2].is_file())
        self.assertFalse(trash.exists())
        code, out, err = self.run_verb(argv, apply=True)
        self.assertEqual(code, 0, (out, err))
        self.assertFalse(files[2].exists())
        self.assertTrue(files[0].is_file())
        self.assertEqual(self._formats(), [old])
        trashed = [p.read_bytes() for p in trash.rglob("*") if p.is_file()]
        self.assertIn(b"same bytes", trashed)

    def test_trash_never_takes_a_file_another_row_uses(self) -> None:
        (old, mid, new), files = self._duplicate_formats()
        with db_connect(self.scratch) as conn:
            # `new`'s row now names `mid`'s file, and only `mid` is selected.
            conn.execute(
                "UPDATE books SET path = (SELECT path FROM books WHERE id = ?)"
                " WHERE id = ?",
                (mid, new),
            )
            conn.execute(
                "UPDATE data SET name = (SELECT name FROM data WHERE book = ?)"
                " WHERE book = ?",
                (mid, new),
            )
        argv = ["remove-duplicate-formats", "--ids", f"{old},{mid}", "--trash"]
        code, out, err = self.run_verb(argv)
        self.assertEqual(code, 0, (out, err))
        self.assertIn("another entry uses it", out)
        code, out, err = self.run_verb(argv, apply=True)
        self.assertEqual(code, 0, (out, err))
        self.assertEqual(self._formats(), [old, new])
        self.assertEqual(files[1].read_bytes(), b"same bytes")

    def test_rename_is_limited_to_the_selected_books(self) -> None:
        def tagged():
            with db_connect(self.scratch) as conn:
                return {
                    (book, name)
                    for book, name in conn.execute(
                        "SELECT l.book, t.name FROM books_tags_link l"
                        " JOIN tags t ON t.id = l.tag"
                    )
                }

        def seed():
            with db_connect(self.scratch) as conn:
                conn.execute("DELETE FROM books_tags_link")
                conn.execute("DELETE FROM tags")
                tag = conn.execute(
                    "INSERT INTO tags (name) VALUES ('Sci-Fi') RETURNING id"
                ).fetchone()[0]
                conn.executemany(
                    "INSERT INTO books_tags_link (book, tag) VALUES (?, ?)",
                    [(first, tag), (second, tag)],
                )

        _seed_library(self.scratch, [("First", ["A"], None), ("Second", ["A"], None)])
        with db_connect(self.scratch) as conn:
            first, second = (
                r[0] for r in conn.execute("SELECT id FROM books ORDER BY id")
            )
        base = ["rename", "--kind", "tags", "--from", "Sci-Fi", "--to", "SF"]
        for selector in (["--ids", str(first)], ["--search", "title:=First"]):
            with self.subTest(selector=selector):
                seed()
                before = tagged()
                argv = [*base, *selector, "--format", "json"]
                code, out, err = self.run_verb(argv)
                self.assertEqual(code, 0, (out, err))
                self.assertEqual(json.loads(out)["book_ids"], [first])
                self.assertIn("on selected books", json.loads(out)["action"])
                self.assertEqual(tagged(), before)
                code, out, err = self.run_verb(argv, apply=True)
                self.assertEqual(code, 0, (out, err))
                self.assertEqual(tagged(), {(first, "SF"), (second, "Sci-Fi")})
        seed()
        for selector in (["--ids", ","], ["--ids", "x"], ["--search", "title:=Nope"]):
            with self.subTest(refused=selector):
                code, out, err = self.run_verb([*base, *selector], apply=True)
                self.assertEqual(code, 2, (out, err))
                self.assertIn(selector[0], err)
                self.assertEqual(tagged(), {(first, "Sci-Fi"), (second, "Sci-Fi")})
        code, out, err = self.run_verb([*base, "--format", "json"], apply=True)
        self.assertEqual(code, 0, (out, err))
        self.assertNotIn("book_ids", json.loads(out))
        self.assertEqual(tagged(), {(first, "SF"), (second, "SF")})

    def _highlight(self, book_id, uuid, text, fmt="EPUB") -> None:
        data = {
            "type": "highlight",
            "uuid": uuid,
            "timestamp": "2026-01-01T00:00:00.000Z",
            "highlighted_text": text,
        }
        with db_connect(self.scratch) as conn:
            conn.execute(
                "INSERT INTO annotations (book, format, user_type, user, timestamp,"
                " annot_id, annot_type, annot_data, searchable_text)"
                " VALUES (?, ?, 'local', 'viewer', 1.0, ?, 'highlight', ?, ?)",
                (book_id, fmt, uuid, json.dumps(data), text),
            )

    def _highlights(self) -> list[tuple[int, str]]:
        with db_connect(self.scratch) as conn:
            return conn.execute(
                "SELECT book, annot_id FROM annotations ORDER BY annot_id"
            ).fetchall()

    def test_merge_carries_highlights_and_extra_files(self) -> None:
        _seed_library(
            self.scratch,
            [
                ("Keeper", ["Alice"], None),
                ("Source A", ["Bob"], None),
                ("Source B", ["Alice"], None),
            ],
        )
        with self._context(False) as context:
            keeper, first, second = sorted(context.db.all_ids())
        for number, book_id in enumerate((keeper, first, second)):
            file = _install_format(self.scratch, book_id, "EPUB", b"same file")
            if book_id != keeper:
                (file.parent / "data").mkdir()
                (file.parent / "data/notes.txt").write_text(f"notes {number}")
                self._highlight(book_id, f"u{number}", "marked")
        argv = ["merge", "--keeper", str(keeper), "--ids", f"{first},{second}"]
        code, out, err = self.run_verb([*argv, "--format", "json"])
        self.assertEqual(code, 0, (out, err))
        plan = json.loads(out)
        self.assertEqual(plan["annotations"]["written"], 2)
        self.assertEqual(
            [(row["book"], row["written_as"]) for row in plan["files"]],
            [(first, "data/notes.txt"), (second, "data/merge conflict/notes.txt")],
        )
        self.assertEqual((plan["problems"], plan["lost"]), ([], []))
        self.assertIn(
            "    EPUB: copy 1 highlight(s) and bookmark(s)", plan["plan_lines"]
        )
        self.assertEqual(self._highlights(), [(first, "u1"), (second, "u2")])

        # The author union moves the keeper's folder in the same batch.
        code, out, err = self.run_verb(argv, apply=True)
        self.assertEqual(code, 0, (out, err))
        self.assertIn("merged 2 source book(s)", out)
        self.assertEqual(self._highlights(), [(keeper, "u1"), (keeper, "u2")])
        with self._context(False) as context:
            self.assertEqual(set(context.db.all_ids()), {keeper})
            self.assertEqual(context.db.get_book(keeper)["authors"], ["Alice", "Bob"])
            folder = context.format_paths(keeper)["EPUB"].parent
        self.assertEqual((folder / "data/notes.txt").read_text(), "notes 1")
        self.assertEqual(
            (folder / "data/merge conflict/notes.txt").read_text(), "notes 2"
        )

    def test_merge_refuses_to_lose_highlights_unless_told_to(self) -> None:
        _seed_library(
            self.scratch, [("Keeper", ["Author"], None), ("Source", ["Author"], None)]
        )
        with self._context(False) as context:
            keeper, source = sorted(context.db.all_ids())
        _install_format(self.scratch, keeper, "EPUB", b"one edition")
        _install_format(self.scratch, source, "EPUB", b"another edition")
        self._highlight(source, "u1", "marked")
        argv = ["merge", "--keeper", str(keeper), "--ids", str(source)]
        lost = "EPUB: 1 highlight(s), the keeper's file is a different one"
        with mock.patch(
            "cquarry_cli.plugins.gates.WriteGate.apply",
            side_effect=AssertionError("a refused merge reached apply"),
        ):
            for apply in (False, True):
                with self.subTest(apply=apply):
                    code, out, err = self.run_verb(argv, apply=apply)
                    self.assertEqual(code, 1, (out, err))
                    self.assertIn(f"CAN'T MERGE: {lost}", out)
                    self.assertIn(f"#{source} {lost}", err)
                    self.assertIn("--drop-uncarried", err)
                    code, out, err = self.run_verb(
                        [*argv, "--format", "json"], apply=apply
                    )
                    payload = json.loads(out)
                    self.assertEqual((code, payload["exit_code"]), (1, 1))
                    self.assertFalse(payload["applied"])
                    self.assertEqual(payload["problems"][0]["reason"], "file_differs")
        self.assertEqual(self._highlights(), [(source, "u1")])

        code, out, err = self.run_verb([*argv, "--drop-uncarried"])
        self.assertEqual(code, 0, (out, err))
        self.assertIn(f"LOST: {lost}", out)
        self.assertEqual(self._highlights(), [(source, "u1")])
        code, out, err = self.run_verb(
            [*argv, "--drop-uncarried", "--format", "json"], apply=True
        )
        self.assertEqual(code, 0, (out, err))
        self.assertEqual(json.loads(out)["lost"][0]["kind"], "annotations")
        self.assertEqual(self._highlights(), [])

    def test_merge_offers_no_override_for_an_occupied_trash_folder(self) -> None:
        _seed_library(
            self.scratch, [("Keeper", ["Author"], None), ("Source", ["Author"], None)]
        )
        with self._context(False) as context:
            keeper, source = sorted(context.db.all_ids())
        (self.scratch.parent / ".caltrash/b" / str(source)).mkdir(parents=True)
        code, out, err = self.run_verb(
            ["merge", "--keeper", str(keeper), "--ids", str(source)]
            + ["--drop-uncarried"],
            apply=True,
        )
        self.assertEqual(code, 1, (out, err))
        self.assertIn("already occupied", err)
        self.assertNotIn("--drop-uncarried", err)
        with self._context(False) as context:
            self.assertEqual(set(context.db.all_ids()), {keeper, source})

    def _share_folder(self, owner, book_id, change=str):
        """Point `book_id` at `owner`'s folder, its path altered by `change`."""
        with db_connect(self.scratch) as conn:
            (path,) = conn.execute(
                "SELECT path FROM books WHERE id = ?", (owner,)
            ).fetchone()
            conn.execute(
                "UPDATE books SET path = ? WHERE id = ?", (change(path), book_id)
            )

    def test_merge_refuses_a_source_that_shares_another_books_folder(self) -> None:
        _seed_library(
            self.scratch,
            [(title, ["Author"], None) for title in ("Keeper", "Source", "Other")],
        )
        with self._context(False) as context:
            keeper, source, other = sorted(context.db.all_ids())
        files = {
            owner: _install_format(self.scratch, owner, "EPUB", b"kept")
            for owner in (keeper, other)
        }
        for owner, change in ((keeper, str), (other, str), (other, str.upper)):
            with self.subTest(owner=owner, change=change):
                self._share_folder(owner, source, change)
                for apply in (False, True):
                    code, out, err = self.run_verb(
                        ["merge", "--keeper", str(keeper), "--ids", str(source)]
                        + ["--drop-uncarried", "--format", "json"],
                        apply=apply,
                    )
                    self.assertEqual(code, 1, (out, err))
                    self.assertIn(f"shared with book(s) [{owner}]", err)
                    self.assertNotIn("merges anyway", err)
                    (problem,) = json.loads(out)["problems"]
                    self.assertEqual(
                        (problem["book"], problem["name"]), (source, "folder")
                    )
                self.assertEqual(files[owner].read_bytes(), b"kept")

    def test_delete_trash_refuses_a_folder_another_book_uses(self) -> None:
        _seed_library(
            self.scratch, [(t, ["Author"], None) for t in ("Kept", "Extra", "Alone")]
        )
        with self._context(False) as context:
            kept, extra, alone = sorted(context.db.all_ids())
        file = _install_format(self.scratch, kept, "EPUB", b"kept")
        argv = ["delete", "--ids", f"{extra},{alone}"]
        for change in (str, str.upper, lambda path: path.replace("/", "\\")):
            self._share_folder(kept, extra, change)
            for apply in (False, True):
                with self.subTest(change=change, apply=apply):
                    with mock.patch(
                        "cquarry_cli.plugins.gates.WriteGate.apply"
                    ) as write:
                        code, out, err = self.run_verb(
                            [*argv, "--trash", "--format", "json"], apply=apply
                        )
                    write.assert_not_called()
                    self.assertEqual(code, 1, (out, err))
                    self.assertIn(f"#{extra} folder: it is shared", err)
                    report = json.loads(out)
                    self.assertFalse(report["applied"])
                    self.assertEqual([p["book"] for p in report["problems"]], [extra])
        code, out, err = self.run_verb([*argv, "--trash"])
        self.assertEqual(code, 1, (out, err))
        self.assertIn(f"CAN'T TRASH: its folder is shared with book(s) [{kept}]", out)

        # Removing only the entry is how such a library is repaired.
        code, out, err = self.run_verb(argv, apply=True)
        self.assertEqual(code, 0, (out, err))
        self.assertEqual(file.read_bytes(), b"kept")
        with self._context(False) as context:
            self.assertEqual(set(context.db.all_ids()), {kept})

    def test_delete_trash_is_refused_when_the_folder_is_shared_after_planning(
        self,
    ) -> None:
        """The engine rechecks inside the write, from cquarry 3.21.1 (#250)."""
        from cquarry_cli.plugins.gates import WriteGate

        _seed_library(self.scratch, [(t, ["Author"], None) for t in ("Kept", "Extra")])
        with self._context(False) as context:
            kept, extra = sorted(context.db.all_ids())
        file = _install_format(self.scratch, kept, "EPUB", b"kept")
        apply = WriteGate.apply

        def share_then_apply(*args, **kwargs):
            self._share_folder(kept, extra)
            return apply(*args, **kwargs)

        with mock.patch.object(WriteGate, "apply", share_then_apply):
            code, out, err = self.run_verb(
                ["delete", "--ids", str(extra), "--trash"], apply=True
            )
        self.assertEqual(code, 1, (out, err))
        self.assertIn("shared with book(s)", err)
        self.assertEqual(file.read_bytes(), b"kept")
        with self._context(False) as context:
            self.assertEqual(set(context.db.all_ids()), {kept, extra})

    def test_merge_reports_the_metadata_it_leaves_behind(self) -> None:
        from cquarry.write import WritableCalibreDB

        _seed_library(
            self.scratch, [("Keeper", ["Author"], None), ("Source", ["Author"], None)]
        )
        with self._context(False) as context:
            keeper, source = sorted(context.db.all_ids())
        with contextlib.closing(WritableCalibreDB(str(self.scratch))) as db:
            for label in ("genre", "same", "empty"):
                db.create_custom_column(label, label.title(), "text")
            db.set_custom_column(keeper, "genre", "Essay")
            db.set_custom_column(source, "genre", "Novel")
            for book_id in (keeper, source):
                db.set_custom_column(book_id, "same", "Yes")
            db.set_series(source, "Saga", 2.0)
        with db_connect(self.scratch) as conn:
            conn.execute("UPDATE books SET has_cover = 1 WHERE id = ?", (source,))
        argv = ["merge", "--keeper", str(keeper), "--ids", str(source)]
        code, out, err = self.run_verb(argv)
        self.assertEqual(code, 0, (out, err))
        self.assertIn("not copied: cover, series, #genre\n", out)
        code, out, err = self.run_verb([*argv, "--format", "json"])
        self.assertEqual(
            json.loads(out)["not_copied"],
            [{"book": source, "fields": ["cover", "series", "#genre"]}],
        )

    def test_merge_trash_keeps_the_copied_format_and_recovers_the_source(self) -> None:
        _seed_library(
            self.scratch, [("Keeper", ["A"], None), ("Absorbed", ["A"], None)]
        )
        with db_connect(self.scratch) as conn:
            keeper, absorbed = [
                row[0] for row in conn.execute("SELECT id FROM books ORDER BY id")
            ]
        source = _install_format(self.scratch, absorbed, "EPUB", b"merge me")
        code, out, err = self.run_verb(
            [
                "merge",
                "--keeper",
                str(keeper),
                "--ids",
                str(absorbed),
                "--trash",
                "--format",
                "json",
            ],
            apply=True,
        )
        self.assertEqual(code, 0, (out, err))
        self.assertIn("merge --trash is deprecated", err)
        self.assertTrue(json.loads(out)["applied"])
        self.assertFalse(source.exists())
        self.assertEqual(
            self.make_context().format_paths(keeper)["EPUB"].read_bytes(), b"merge me"
        )
        trash = self.scratch.parent / ".caltrash"
        self.assertIn(b"merge me", [p.read_bytes() for p in trash.rglob("*.epub")])

    def test_variations_report_and_rename(self) -> None:
        _seed_library(
            self.scratch,
            [
                ("Book One", ["Kevin Anderson"], None),
                ("Book Two", ["Anderson, Kevin"], None),
                ("Book Three", ["Unrelated Author"], None),
            ],
        )
        code, out = self._run(["variations", "--item", "authors", "--match", "fuzzy"])
        self.assertEqual(code, 0)
        self.assertIn("Kevin Anderson", out)
        code, out = self._run(
            [
                "rename",
                "--kind",
                "authors",
                "--from",
                "Anderson, Kevin",
                "--to",
                "Kevin Anderson",
            ],
            apply=True,
        )
        self.assertEqual(code, 0)
        conn = self._db()
        names = [r[0] for r in conn.execute("SELECT name FROM authors").fetchall()]
        conn.close()
        self.assertNotIn("Anderson, Kevin", names)
        self.assertIn("Kevin Anderson", names)

    def test_actions_are_dry_by_default(self) -> None:
        _seed_library(
            self.scratch,
            [
                ("Doomed", ["Author"], None),
                ("Survivor", ["Author"], None),
            ],
        )
        conn = self._db()
        doomed = conn.execute("SELECT id FROM books WHERE title = 'Doomed'").fetchone()[
            0
        ]
        conn.close()
        code, out = self._run(["delete", "--ids", str(doomed)], apply=False)
        self.assertEqual(code, 0)
        self.assertIn("DRY RUN", out)
        conn = self._db()
        self.assertEqual(conn.execute("SELECT COUNT(*) FROM books").fetchone()[0], 2)
        conn.close()

    def test_host_verify_still_passes(self) -> None:
        report, manifest, _digest = verify(PLUGIN_DIR)
        self.assertTrue(report.ok, report.lines)
        self.assertEqual(manifest.version, self.manifest().version)

    def test_merge_rating_converts_internal_scale(self) -> None:
        _seed_library(
            self.scratch,
            [
                ("Keeper Four", ["Author A"], None),
                ("Source Four", ["Author A"], None),
                ("Keeper Two", ["Author B"], None),
                ("Source Two", ["Author B"], None),
            ],
        )
        conn = self._db()
        ids = {
            t: bid for bid, t in conn.execute("SELECT id, title FROM books").fetchall()
        }
        conn.execute("INSERT OR IGNORE INTO ratings (rating) VALUES (8)")
        conn.execute("INSERT OR IGNORE INTO ratings (rating) VALUES (4)")
        r8 = conn.execute("SELECT id FROM ratings WHERE rating = 8").fetchone()[0]
        r4 = conn.execute("SELECT id FROM ratings WHERE rating = 4").fetchone()[0]
        conn.execute(
            "INSERT INTO books_ratings_link (book, rating) VALUES (?, ?)",
            (ids["Source Four"], r8),
        )
        conn.execute(
            "INSERT INTO books_ratings_link (book, rating) VALUES (?, ?)",
            (ids["Source Two"], r4),
        )
        conn.commit()
        conn.close()

        code, _out = self._run(
            [
                "merge",
                "--keeper",
                str(ids["Keeper Four"]),
                "--ids",
                str(ids["Source Four"]),
                "--fields",
                "rating",
            ],
            apply=True,
        )
        self.assertEqual(code, 0)
        code2, _out2 = self._run(
            [
                "merge",
                "--keeper",
                str(ids["Keeper Two"]),
                "--ids",
                str(ids["Source Two"]),
                "--fields",
                "rating",
            ],
            apply=True,
        )
        self.assertEqual(code2, 0)
        conn = self._db()
        got4 = conn.execute(
            "SELECT r.rating FROM books_ratings_link bl JOIN ratings r ON r.id = bl.rating WHERE bl.book = ?",
            (ids["Keeper Four"],),
        ).fetchone()
        got2 = conn.execute(
            "SELECT r.rating FROM books_ratings_link bl JOIN ratings r ON r.id = bl.rating WHERE bl.book = ?",
            (ids["Keeper Two"],),
        ).fetchone()
        conn.close()
        self.assertEqual(got4[0], 8)
        self.assertEqual(got2[0], 4)

    def test_merge_rating_fill_has_no_deprecation_warning(self) -> None:
        """The rating fill path uses normalize_rating, not the deprecated alias."""
        _seed_library(
            self.scratch,
            [("Keeper Six", ["Author C"], None), ("Source Six", ["Author C"], None)],
        )
        conn = self._db()
        ids = {
            t: bid for bid, t in conn.execute("SELECT id, title FROM books").fetchall()
        }
        conn.execute("INSERT OR IGNORE INTO ratings (rating) VALUES (6)")
        r6 = conn.execute("SELECT id FROM ratings WHERE rating = 6").fetchone()[0]
        conn.execute(
            "INSERT INTO books_ratings_link (book, rating) VALUES (?, ?)",
            (ids["Source Six"], r6),
        )
        conn.commit()
        conn.close()

        with warnings.catch_warnings():
            warnings.simplefilter("error", DeprecationWarning)
            code, _out = self._run(
                [
                    "merge",
                    "--keeper",
                    str(ids["Keeper Six"]),
                    "--ids",
                    str(ids["Source Six"]),
                    "--fields",
                    "rating",
                ],
                apply=True,
            )
        self.assertEqual(code, 0)

    def test_merge_multi_source_accumulates_without_clobber(self) -> None:
        _seed_library(
            self.scratch,
            [
                ("Keeper", ["Alice"], None),
                ("Src One", ["Bob"], "Press One"),
                ("Src Two", ["Carol"], "Press Two"),
            ],
        )
        conn = self._db()
        ids = {
            t: bid for bid, t in conn.execute("SELECT id, title FROM books").fetchall()
        }
        conn.execute(
            "INSERT INTO identifiers (book, type, val) VALUES (?, 'isbn', '111')",
            (ids["Src One"],),
        )
        conn.execute(
            "INSERT INTO identifiers (book, type, val) VALUES (?, 'isbn', '222')",
            (ids["Src Two"],),
        )
        conn.commit()
        conn.close()

        code, out = self._run(
            [
                "merge",
                "--keeper",
                str(ids["Keeper"]),
                "--ids",
                f"{ids['Src One']},{ids['Src Two']}",
                "--fields",
                "authors,publisher,identifiers",
            ],
            apply=True,
        )
        self.assertEqual(code, 0)
        self.assertIn("CONFLICT", out)
        conn = self._db()
        authors = [
            r[0]
            for r in conn.execute(
                "SELECT a.name FROM books_authors_link bl JOIN authors a ON a.id = bl.author"
                " WHERE bl.book = ? ORDER BY bl.id",
                (ids["Keeper"],),
            ).fetchall()
        ]
        pub = conn.execute(
            "SELECT p.name FROM books_publishers_link bl JOIN publishers p ON p.id = bl.publisher"
            " WHERE bl.book = ?",
            (ids["Keeper"],),
        ).fetchone()
        isbn = conn.execute(
            "SELECT val FROM identifiers WHERE book = ? AND type = 'isbn'",
            (ids["Keeper"],),
        ).fetchone()
        conn.close()
        self.assertEqual(authors, ["Alice", "Bob", "Carol"])
        self.assertEqual(pub[0], "Press One")
        self.assertEqual(isbn[0], "111")

    def test_rename_kind_accepts_editable_custom_columns(self) -> None:
        from cquarry.write import WritableCalibreDB

        _seed_library(
            self.scratch, [("Keeper", ["Author"], None), ("Source", ["Author"], None)]
        )
        conn = connect_udfs(self.scratch)
        ids = [
            row[0]
            for row in conn.execute("SELECT id FROM books ORDER BY id").fetchall()
        ]
        conn.close()
        nfc = "Épopée"
        nfd = unicodedata.normalize("NFD", nfc)
        with contextlib.closing(WritableCalibreDB(str(self.scratch))) as db:
            db.create_custom_column("genre", "Genre", "series")
            for book_id in ids:
                db.set_custom_column(book_id, "genre", nfd)
        code, out = self._run(
            ["rename", "--kind", "#genre", "--from", nfd, "--to", nfc], apply=True
        )
        self.assertEqual(code, 0, out)
        with self._context(False) as context:
            for book_id in ids:
                self.assertEqual(context.db.field(book_id, "#genre"), nfc)

    def test_rename_keeps_a_name_with_a_separator_whole(self) -> None:
        # cquarry 3.19.0 splits these by default (#246).
        for kind, table, new in (
            ("authors", "authors", "Simon & Schuster"),
            ("tags", "tags", "Modern Art, New"),
        ):
            with self.subTest(kind=kind):
                clear_scratch(self.scratch)
                _seed_library(self.scratch, [("Book", ["Old"], None)])
                with db_connect(self.scratch) as conn:
                    conn.execute("INSERT INTO tags (name) VALUES ('Old')")
                    conn.execute(
                        "INSERT INTO books_tags_link (book, tag)"
                        " SELECT b.id, t.id FROM books b, tags t"
                    )
                code, out, err = self.run_verb(
                    ["rename", "--kind", kind, "--from", "Old", "--to", new],
                    apply=True,
                )
                self.assertEqual(code, 0, (out, err))
                with db_connect(self.scratch) as conn:
                    names = [
                        row[0] for row in conn.execute(f"SELECT name FROM {table}")
                    ]
                self.assertEqual(names, [new])

    def test_rename_kind_rejects_unknown_kinds(self) -> None:
        code, _out, err = self.run_verb(
            ["rename", "--kind", "widget", "--from", "a", "--to", "b"]
        )
        self.assertNotEqual(code, 0)
        self.assertIn("#label", err)

    def test_merge_missing_keeper_returns_error(self) -> None:
        _seed_library(self.scratch, [("Only Book", ["Author"], None)])
        code, _out, err = self.run_verb(["merge", "--keeper", "9999", "--ids", "1"])
        self.assertNotEqual(code, 0)
        self.assertIn("9999", err)

    def test_merge_refuses_when_only_the_source_has_a_readable_format(self):
        _seed_library(
            self.scratch, [("Keeper", ["Author"], None), ("Source", ["Author"], None)]
        )
        with self._context(False) as context:
            keeper_id, source_id = sorted(context.db.all_ids())
        source = _install_format(self.scratch, source_id, "EPUB", b"source EPUB")
        keeper = _install_format(self.scratch, keeper_id, "EPUB", b"keeper EPUB")
        keeper.unlink()
        with mock.patch(
            "cquarry_cli.plugins.gates.WriteGate.apply",
            side_effect=AssertionError("merge with an unusable keeper reached apply"),
        ) as write:
            for apply in (False, True):
                with self.subTest(apply=apply):
                    rc, _, err = self.run_verb(
                        [
                            "merge",
                            "--keeper",
                            str(keeper_id),
                            "--id",
                            str(source_id),
                            "--trash",
                            "--format",
                            "json",
                        ],
                        apply=apply,
                    )
                    self.assertEqual(rc, 1, err)
                    self.assertIn(f"keeper #{keeper_id} has no readable EPUB file", err)
                    self.assertIn(f"source #{source_id}", err)
            write.assert_not_called()
        self.assertEqual(source.read_bytes(), b"source EPUB")
        with self._context(False) as context:
            self.assertEqual(set(context.db.all_ids()), {keeper_id, source_id})

    def test_merge_keeps_the_keepers_own_format_on_collision(self) -> None:
        _seed_library(
            self.scratch, [("Keeper", ["Author"], None), ("Source", ["Author"], None)]
        )
        conn = self._db()
        keeper, dup = [
            row[0] for row in conn.execute("SELECT id FROM books ORDER BY id")
        ]
        conn.close()
        keeper_payload = b"the keeper's own epub"
        source_payload = b"the source epub payload"
        keeper_epub = _install_format(
            self.scratch, keeper, "EPUB", keeper_payload, stem="Kep"
        )
        source_epub = _install_format(self.scratch, dup, "EPUB", source_payload)
        code, out = self._run(
            ["merge", "--keeper", str(keeper), "--ids", str(dup)], apply=True
        )
        self.assertEqual(code, 0, out)
        self.assertEqual(keeper_epub.read_bytes(), keeper_payload)
        self.assertFalse(source_epub.exists())
        trash = self.scratch.parent / ".caltrash"
        self.assertIn(source_payload, [p.read_bytes() for p in trash.rglob("*.epub")])
        with self._context(False) as context:
            formats = context.format_paths(keeper)
        self.assertIn("EPUB", formats)
        self.assertEqual(Path(formats["EPUB"]).read_bytes(), keeper_payload)

    def test_merge_rolls_back_copied_files_on_apply_failure(self) -> None:
        _seed_library(
            self.scratch,
            [
                ("Keeper", ["Author A"], None),
                ("Dup", ["Author B"], None),
            ],
        )
        conn = self._db()
        ids = {
            t: bid for bid, t in conn.execute("SELECT id, title FROM books").fetchall()
        }
        keeper_rel = conn.execute(
            "SELECT path FROM books WHERE id = ?", (ids["Keeper"],)
        ).fetchone()[0]
        conn.close()
        _install_format(self.scratch, ids["Dup"], "EPUB", b"epub bytes" * 20)
        keeper_dir = self.scratch.parent / keeper_rel
        ctx = self._context(True)
        buf = io.StringIO()
        with (
            mock.patch.object(type(ctx.write), "apply", return_value=1),
            contextlib.redirect_stdout(buf),
        ):
            code = run_plugin_verb(
                self._manifest(),
                ctx,
                ["merge", "--keeper", str(ids["Keeper"]), "--ids", str(ids["Dup"])],
            )
        self.assertEqual(code, 1)
        self.assertNotIn("merged ", buf.getvalue())
        leftovers = list(keeper_dir.glob("merge*.epub")) if keeper_dir.exists() else []
        self.assertEqual(leftovers, [])

    def test_variation_hash_author_soundex_uses_author_length(self) -> None:
        (h,) = plugin.matching._variation_keys("Sanderson", "authors", "soundex")
        self.assertEqual(len(h), plugin.DEFAULT_AUTHOR_SOUNDEX)

    def test_variation_entity_drop_words_and_reversed_author_cluster(self):
        variation = plugin.matching._variation_keys
        self.assertEqual(
            variation("The Éditions Ltd", "publishers", "similar"), ("editions",)
        )
        self.assertEqual(
            variation("A École And The Arts", "series", "similar"), ("ecole arts",)
        )
        self.assertEqual(
            variation("Thé Art", "tags", "soundex"), variation("Art", "tags", "soundex")
        )
        self.assertEqual(
            variation("A. Éditions LLC", "publishers", "fuzzy"), ("a editions",)
        )
        _seed_library(
            self.scratch, [("One", ["John Smith"], None), ("Two", ["Smith John"], None)]
        )
        code, out = self._run(
            [
                "variations",
                "--item",
                "authors",
                "--match",
                "similar",
                "--format",
                "json",
            ]
        )
        self.assertEqual(code, 0, out)
        self.assertEqual(json.loads(out)["clusters"], [["John Smith", "Smith John"]])

    def _scored(self, *extra):
        code, out = self._run(
            ["variations", "--match", "scored", "--format", "json", *extra]
        )
        self.assertEqual(code, 0, out)
        return json.loads(out)

    def test_scored_variations_list_pairs_with_reasons_and_counts(self) -> None:
        _seed_library(
            self.scratch,
            [
                ("One", ["Fyodor Dostoevsky"], None),
                ("Two", ["Fyodor Dostoevsky"], None),
                ("Three", ["Fyodor Dostoyevsky"], None),
                ("Four", ["Dostoevsky Fyodor"], None),
                ("Five", ["Unrelated Person"], None),
            ],
        )
        payload = self._scored()
        self.assertNotIn("clusters", payload)
        self.assertEqual(payload["threshold"], 0.84)
        self.assertEqual(payload["pair_count"], len(payload["pairs"]))
        first = payload["pairs"][0]
        self.assertEqual((first["reason"], first["score"]), ("same-words", 1.0))
        self.assertEqual(
            [(first[k]["name"], first[k]["book_count"]) for k in ("first", "second")],
            [("Fyodor Dostoevsky", 2), ("Dostoevsky Fyodor", 1)],
        )
        self.assertIn("spelling", {pair["reason"] for pair in payload["pairs"]})
        # The ported matcher cannot pair the two spellings.
        _code, out = self._run(["variations", "--format", "json"])
        self.assertNotIn("Fyodor Dostoyevsky", sum(json.loads(out)["clusters"], []))

        short = self._scored("--limit", "1")
        self.assertEqual(short["pairs"], payload["pairs"][:1])
        self.assertEqual(short["pair_count"], payload["pair_count"])
        _code, out = self._run(["variations", "--match", "scored", "--limit", "1"])
        self.assertIn(f"{payload['pair_count']} pair(s), first 1 listed", out)
        strict = self._scored("--threshold", "1")
        self.assertNotIn("spelling", {pair["reason"] for pair in strict["pairs"]})

    def test_scored_variations_leave_out_names_with_no_books(self) -> None:
        _seed_library(self.scratch, [("One", ["Fyodor Dostoevsky"], None)])
        with db_connect(self.scratch) as conn:
            conn.execute(
                "INSERT INTO authors (name, sort) VALUES ('Fyodor Dostoyevsky', 'x')"
            )
        payload = self._scored()
        self.assertEqual((payload["pair_count"], payload["pairs"]), (0, []))

    def test_scored_options_refuse_bad_values_and_other_matchers(self) -> None:
        for argv in (
            ["--match", "scored", "--threshold", "nan"],
            ["--match", "scored", "--threshold", "0.4"],
            ["--match", "scored", "--limit", "0"],
            ["--match", "fuzzy", "--limit", "5"],
            ["--threshold", "0.9"],
        ):
            with self.subTest(argv=argv):
                code, out, err = self.run_verb(["variations", *argv])
                self.assertEqual((code, out), (2, ""))
                self.assertTrue(err.startswith("ERROR: --"), err)

    def test_variations_reads_entities_without_get_book(self) -> None:
        _seed_library(
            self.scratch,
            [
                ("Book One", ["Kevin Anderson"], None),
                ("Book Two", ["Anderson, Kevin"], None),
            ],
        )
        ctx = self._context(False)
        with mock.patch.object(
            ctx.db, "get_book", side_effect=AssertionError("N+1 get_book call")
        ):
            buf = io.StringIO()
            with contextlib.redirect_stdout(buf):
                code = run_plugin_verb(
                    self._manifest(),
                    ctx,
                    [
                        "variations",
                        "--item",
                        "authors",
                        "--match",
                        "fuzzy",
                        "--format",
                        "json",
                    ],
                )
        self.assertEqual(code, 0)
        payload = json.loads(buf.getvalue())
        self.assertEqual(len(payload["clusters"]), 1)

    def test_action_verbs_json_output_dry_run_override_and_strict_flags(self) -> None:
        _seed_library(
            self.scratch,
            [
                ("Keeper", ["Author One"], None),
                ("Source", ["Author Two"], None),
            ],
        )
        with db_connect(self.scratch) as conn:
            ids = {
                t: bid
                for bid, t in conn.execute("SELECT id, title FROM books").fetchall()
            }
        # Unknown flag exits 2 on every action verb
        for argv in (
            ["merge", "--keeper", "1", "--ids", "2", "--nope"],
            ["delete", "--ids", "1", "--nope"],
            ["remove-duplicate-formats", "--ids", "1", "--nope"],
            ["rename", "--from", "A", "--to", "B", "--nope"],
        ):
            code, _out, err = self.run_verb(argv)
            self.assertEqual(code, 2, argv)
            self.assertIn("unrecognized arguments", err)

        # --dry-run overrides --apply and --format json emits clean JSON
        code, out, _ = self.run_verb(
            [
                "delete",
                "--ids",
                str(ids["Source"]),
                "--dry-run",
                "--format",
                "json",
            ],
            apply=True,
        )
        self.assertEqual(code, 0)
        del_payload = json.loads(out)
        self.assertTrue(del_payload["dry_run"])
        self.assertFalse(del_payload["applied"])
        with db_connect(self.scratch) as conn:
            self.assertEqual(
                conn.execute("SELECT COUNT(*) FROM books").fetchone()[0], 2
            )

        # merge --format json --apply emits pure JSON (no interleaved batch text)
        code, out, _ = self.run_verb(
            [
                "merge",
                "--keeper",
                str(ids["Keeper"]),
                "--ids",
                str(ids["Source"]),
                "--format",
                "json",
            ],
            apply=True,
        )
        self.assertEqual(code, 0)
        merge_payload = json.loads(out)
        self.assertTrue(merge_payload["applied"])
        self.assertEqual(merge_payload["keeper"], ids["Keeper"])

        # rename --format json --apply emits pure JSON
        code, out, _ = self.run_verb(
            [
                "rename",
                "--kind",
                "authors",
                "--from",
                "Author One",
                "--to",
                "Author Prime",
                "--format",
                "json",
            ],
            apply=True,
        )
        self.assertEqual(code, 0)
        ren_payload = json.loads(out)
        self.assertTrue(ren_payload["applied"])
        self.assertEqual(ren_payload["to"], "Author Prime")

    def test_remove_duplicate_formats_output_json_and_format_filter(self) -> None:
        _seed_library(
            self.scratch,
            [
                ("Book A", ["Author"], None),
                ("Book B", ["Author"], None),
            ],
        )
        with db_connect(self.scratch) as conn:
            bids = [
                r[0]
                for r in conn.execute("SELECT id FROM books ORDER BY id").fetchall()
            ]
        payload = b"identical bytes" * 40
        f1 = _install_format(self.scratch, bids[0], "EPUB", payload, stem="A")
        _install_format(self.scratch, bids[1], "EPUB", payload, stem="B")
        os.utime(f1, (1000000, 1000000))
        code, out, _ = self.run_verb(
            [
                "remove-duplicate-formats",
                "--ids",
                f"{bids[0]},{bids[1]}",
                "--format",
                "EPUB",
                "--output-format",
                "json",
            ],
            apply=True,
        )
        self.assertEqual(code, 0)
        res = json.loads(out)
        self.assertTrue(res["applied"])
        self.assertEqual(len(res["removals"]), 1)
        self.assertEqual(res["removals"][0]["book_id"], bids[1])


class TestFindDuplicatesCorrectnessWave(PluginTestCase):
    """The v0.27.2 wave (#157): the author union dedupes by normalized
    display form so pipe/comma spellings merge, blank selectors and bare
    "#" refuse with exit 2, nonexistent delete ids are reported skips,
    and a failed --output gates the --json file."""

    PLUGIN_NAME = "find_duplicates"

    def _run(self, argv, apply=False) -> tuple[int, str]:
        code, out, _err = self.run_verb(argv, apply=apply)
        return code, out

    def _db(self):
        return connect_udfs(self.scratch)

    def _seed_pair(self, keeper_authors, source_authors):
        from tests.test_find_duplicates_actions import _seed_library

        _seed_library(
            self.scratch,
            [
                ("Keeper Book", keeper_authors, "Keeper Press"),
                ("Dup Book", source_authors, "Dup Press"),
            ],
        )
        conn = self._db()
        keeper = conn.execute(
            "SELECT id FROM books WHERE title = 'Keeper Book'"
        ).fetchone()[0]
        dup = conn.execute("SELECT id FROM books WHERE title = 'Dup Book'").fetchone()[
            0
        ]
        conn.close()
        return keeper, dup

    def test_merge_pipe_comma_author_dedupes_and_applies(self) -> None:
        keeper, dup = self._seed_pair(["Smith| Jane"], ["Smith, Jane"])
        code_d, out_d = self._run(
            ["merge", "--keeper", str(keeper), "--ids", str(dup)], apply=False
        )
        self.assertEqual(code_d, 0)
        self.assertNotIn("Smith, Jane', 'Smith| Jane", out_d)
        code_a, _out_a = self._run(
            ["merge", "--keeper", str(keeper), "--ids", str(dup)], apply=True
        )
        self.assertEqual(code_a, 0)
        conn = self._db()
        authors = [
            r[0]
            for r in conn.execute(
                "SELECT a.name FROM books_authors_link l "
                "JOIN authors a ON a.id = l.author WHERE l.book = ?",
                (keeper,),
            )
        ]
        conn.close()
        # One entry, the KEEPER's spelling first: set_authors would have
        # refused the two spellings as one duplicate author at apply.
        self.assertEqual(len(authors), 1)
        self.assertEqual(authors[0], "Smith| Jane")

    def test_blank_selectors_refuse_with_exit_two(self) -> None:
        code, _out = self._run(["search", "--ids", ""], apply=False)
        self.assertEqual(code, 2)
        code, _out = self._run(
            ["search", "--against", "", "--prefer", "format"], apply=False
        )
        self.assertEqual(code, 2)
        code, _out = self._run(
            [
                "search",
                "--type",
                "titleauthor",
                "--author-match",
                "soundex",
                "--soundex-author",
                "0",
            ],
            apply=False,
        )
        self.assertEqual(code, 2)
        code, _out = self._run(
            [
                "search",
                "--type",
                "titleauthor",
                "--title-match",
                "soundex",
                "--soundex-title",
                "-3",
            ],
            apply=False,
        )
        self.assertEqual(code, 2)

    def test_rename_bare_octothorpe_refuses(self) -> None:
        code, _out = self._run(
            ["rename", "--kind", "#", "--from", "a", "--to", "b"], apply=False
        )
        self.assertEqual(code, 2)

    def test_delete_missing_id_is_a_reported_skip(self) -> None:
        code, out = self._run(["delete", "--ids", "999999"], apply=False)
        self.assertEqual(code, 0)
        self.assertIn("MISSING BOOK, skipped", out)

    def test_delete_apply_reports_real_actions_and_shows_skips(self) -> None:
        # A nonexistent id never takes a backup or a write transaction, the
        # removal count is the plan's size, and the skip lines still show
        # (#219).
        with mock.patch(
            "cquarry_cli.plugins.gates.WriteGate.apply", return_value=0
        ) as apply_gate:
            code, out = self._run(["delete", "--ids", "2,999999"], apply=True)
        self.assertEqual(code, 0)
        self.assertIn("MISSING BOOK, skipped", out)
        self.assertIn("removed 1 book(s)", out)
        self.assertEqual(apply_gate.call_count, 1)
        self.assertEqual(len(apply_gate.call_args.args[1]), 1)

        code, out = self._run(["delete", "--ids", "999999"], apply=True)
        self.assertEqual(code, 0)
        self.assertIn("MISSING BOOK, skipped", out)
        self.assertNotIn("removed", out)

    def test_search_output_preflight_gates_the_json(self) -> None:
        outdir = self.scratch.parent / "outdir"
        outdir.mkdir(parents=True, exist_ok=True)
        json_path = self.scratch.parent / "ok.json"
        code, _out = self._run(
            ["search", "--json", str(json_path), "--output", str(outdir)],
            apply=False,
        )
        self.assertEqual(code, 2)
        self.assertFalse(json_path.exists())


if __name__ == "__main__":
    unittest.main()
