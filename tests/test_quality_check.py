"""The quality_check port's suite: metadata/missing/mobi checks over the
scratch library, the ePub battery over crafted EPUBs, the content search,
and the gated fixes."""

import contextlib
import io
import json
import random
import re
import shutil
import struct
import subprocess
import tempfile
import unicodedata
import unittest
import zipfile
from pathlib import Path
from unittest import mock

from tests._harness import (
    ENGINE_AVAILABLE,
    connect_udfs,
    HOST_AVAILABLE,
    REPO,
    PluginTestCase,
    clear_scratch,
    db_connect,
    ensure_custom_column_schema,
    load_plugin,
    run_plugin_verb,
    verify,
    write_epub_fixture,
)

PLUGIN_DIR = REPO / "quality_check"
plugin = load_plugin("quality_check")

if HOST_AVAILABLE:
    # Capture the real guard before setUp patches it: the live notes tier
    # dispatches through Calibre's own binaries, which refuse a second
    # writer while the main Calibre program runs.
    from cquarry_cli import guards as _cq_guards

    _REAL_CALIBRE_RUNNING = _cq_guards.calibre_running
else:

    def _REAL_CALIBRE_RUNNING():
        return True


def _make_epub(
    path: Path,
    docs: dict[str, str],
    opf_extras: str = "",
    spine_ids: list[str] | None = None,
) -> None:
    items = []
    spine = []
    ids = spine_ids or list(docs)
    for name in docs:
        items.append(
            f'<item id="{name}" href="{name}.xhtml"'
            ' media-type="application/xhtml+xml"/>'
        )
    for name in ids:
        spine.append(f'<itemref idref="{name}"/>')
    opf = (
        '<?xml version="1.0"?><package'
        ' xmlns="http://www.idpf.org/2007/opf" version="2.0">'
        f"<metadata/>{opf_extras}<manifest>{''.join(items)}</manifest>"
        f"<spine>{''.join(spine)}</spine></package>"
    )
    with zipfile.ZipFile(path, "w") as z:
        z.writestr("mimetype", "application/epub+zip")
        z.writestr(
            "META-INF/container.xml",
            '<?xml version="1.0"?><container version="1.0"'
            ' xmlns="urn:oasis:names:tc:opendocument:xmlns:container">'
            '<rootfiles><rootfile full-path="content.opf"'
            ' media-type="application/oebps-package+xml"/></rootfiles></container>',
        )
        z.writestr("content.opf", opf)
        for name, text in docs.items():
            z.writestr(f"{name}.xhtml", text)


@unittest.skipUnless(HOST_AVAILABLE, "the calibrequarry host is not installed")
class TestCheckVerb(PluginTestCase):
    PLUGIN_NAME = "quality_check"
    CLEAR_SCRATCH = True

    def _context(self, apply: bool = False):
        return self.make_context(apply=apply)

    def _manifest(self):
        return self.manifest()

    def _seed(self, title, authors=("Author",), isbn=None):
        with db_connect(self.scratch) as conn:
            conn.execute(
                "INSERT INTO books (title, sort, author_sort, timestamp, pubdate,"
                " has_cover, last_modified, series_index, path, uuid)"
                " VALUES (?, ?, ?, '2026-01-01', '2026-01-01', 0, '2026-01-01',"
                " 1.0, ?, ?)",
                (title, title, ", ".join(authors), f"p{title[:8]}", f"u{title[:8]}"),
            )
            bid = conn.execute("SELECT last_insert_rowid()").fetchone()[0]
            for a in authors:
                row = conn.execute(
                    "SELECT id FROM authors WHERE name = ?", (a,)
                ).fetchone()
                aid = row[0] if row else None
                if aid is None:
                    conn.execute("INSERT INTO authors (name) VALUES (?)", (a,))
                    aid = conn.execute("SELECT last_insert_rowid()").fetchone()[0]
                conn.execute(
                    "INSERT INTO books_authors_link (book, author) VALUES (?, ?)",
                    (bid, aid),
                )
            if isbn:
                conn.execute(
                    "INSERT INTO identifiers (book, type, val) VALUES (?, 'isbn', ?)",
                    (bid, isbn),
                )
        return bid

    def _check(self, argv):
        code, out, _err = self.run_verb(argv, apply=False)
        return code, out

    def test_missing_family_flags_blank_isbn(self) -> None:
        self._seed("Book One")
        code, out = self._check(["check", "--family", "missing"])
        self.assertEqual(code, 1)
        self.assertIn("check_missing_isbn", out)

    def test_exact_identifier_search_treats_true_as_literal(self):
        selected = self._seed("Selected")
        other = self._seed("Other")
        with db_connect(self.scratch) as conn:
            conn.executemany(
                "INSERT INTO identifiers(book, type, val) VALUES (?, 'vendor', ?)",
                [(selected, "true"), (other, "other")],
            )
        code, out = self._check(
            [
                "check",
                "--family",
                "missing",
                "--search",
                "identifiers:vendor:=true",
                "--format",
                "json",
            ]
        )
        self.assertEqual(code, 1, out)
        payload = json.loads(out)
        self.assertEqual(payload["scope"], 1)
        self.assertEqual(payload["results"]["check_missing_isbn"], [selected])

    def test_metadata_title_case_flags(self) -> None:
        self._seed("the design of design")
        code, out = self._check(["check", "--family", "metadata"])
        self.assertEqual(code, 1)
        self.assertIn("check_title_case", out)

    def test_stored_author_commas_do_not_count_as_non_alphabetic(self):
        piped = self._seed("Piped", authors=("Smith| John",))
        digits = self._seed("Digits", authors=("John2 Smith",))
        code, out = self._check(["check", "--family", "metadata", "--format", "json"])
        self.assertEqual(code, 1, out)
        results = json.loads(out)["results"]
        self.assertEqual(results["check_authors_non_alphabetic"], [digits])
        self.assertNotIn(piped, results.get("check_authors_initials", []))

    def test_metadata_bad_isbn_checksum_flags(self) -> None:
        self._seed("Book", isbn="9780140445687")
        code, out = self._check(["check", "--family", "metadata"])
        self.assertIn("check_isbn", out)

    def test_duplicate_isbn_groups_flag(self) -> None:
        import re as _re

        self._seed("Book A", isbn="9780140445688")
        self._seed("Book B", isbn="9780140445688")
        code, out = self._check(["check", "--family", "metadata"])
        self.assertIn("check_dup_isbn", out)
        del _re

    def test_prepared_metadata_checks_use_selected_books_and_report_keys(self):
        ids = [
            self._seed(title, isbn="9780140445688")
            for title in ("First", "Duplicate", "Third", "Outside")
        ]
        first, duplicate, third, outside = ids
        with db_connect(self.scratch) as conn:
            series = conn.execute(
                "INSERT INTO series(name) VALUES ('Example Series') RETURNING id"
            ).fetchone()[0]
            conn.executemany(
                "INSERT INTO books_series_link(book, series) VALUES (?, ?)",
                [(book_id, series) for book_id in ids],
            )
            conn.executemany(
                "UPDATE books SET series_index = ?, pubdate = ? WHERE id = ?",
                [
                    (1, "2020-01-01", first),
                    (1, "2020-01-01", duplicate),
                    (3, "2018-01-01", third),
                    (2, "2019-01-01", outside),
                ],
            )
        selected = ids[:3]
        rc, out, err = self.run_verb(
            [
                "check",
                "--family",
                "metadata",
                "--ids",
                ",".join(map(str, selected)),
                "--format",
                "json",
            ]
        )
        self.assertEqual(rc, 1, err)
        payload = json.loads(out)
        self.assertEqual(payload["scope"], 3)
        results = payload["results"]
        self.assertEqual(results["check_dup_isbn"], selected)
        self.assertEqual(results["check_duplicate_series"], [first, duplicate])
        self.assertEqual(results["check_series_gaps"], selected)
        self.assertEqual(results["check_series_pubdate"], selected)

    def test_clean_book_has_no_metadata_defects(self) -> None:
        with db_connect(self.scratch) as conn:
            conn.execute(
                "INSERT INTO books (title, sort, author_sort, timestamp, pubdate,"
                " has_cover, last_modified, series_index, path, uuid)"
                " VALUES ('The Design of Design', 'Design of Design, The',"
                " 'Brooks, Frederick', '2026-01-02 00:00:00+00:00',"
                " '2010-04-01 00:00:00+00:00', 0, '2026-01-02 00:00:00+00:00',"
                " 1.0, 'Frederick Brooks/The Design of Design (1)', 'uuid-clean')"
            )
            bid = conn.execute("SELECT last_insert_rowid()").fetchone()[0]
            conn.execute(
                "INSERT INTO authors (name, sort) VALUES ('Frederick Brooks', 'Brooks, Frederick')"
            )
            aid = conn.execute("SELECT last_insert_rowid()").fetchone()[0]
            conn.execute(
                "INSERT INTO books_authors_link (book, author) VALUES (?, ?)",
                (bid, aid),
            )
            conn.execute(
                "INSERT INTO identifiers (book, type, val) VALUES (?, 'isbn', '9780140445688')",
                (bid,),
            )
        code, out = self._check(
            ["check", "--family", "metadata", "--ids", str(bid), "--format", "json"]
        )
        payload = json.loads(out)
        # Authors either have commas or do not (mutually exclusive preference
        # checks); every defect check must stay clean.
        self.assertEqual(payload["errors"], [])
        self.assertEqual(set(payload["results"]), {"check_authors_no_commas"})
        self.assertEqual(code, 1)

    def test_metadata_family_prefetches_without_n_plus_one_get_book(self) -> None:
        self._seed("Book Alpha", isbn="9780140445688")
        self._seed("Book Beta", isbn="9780195019193")
        ctx = self._context(False)
        with mock.patch.object(
            ctx.db, "get_book", side_effect=AssertionError("N+1 get_book call")
        ):
            buf = io.StringIO()
            with contextlib.redirect_stdout(buf):
                run_plugin_verb(
                    self._manifest(), ctx, ["check", "--family", "metadata"]
                )
        self.assertNotIn("check errors", buf.getvalue())

    def test_language_aware_title_sort_and_strictly_alphabetic_pref(self) -> None:
        with db_connect(self.scratch) as conn:
            conn.execute(
                "INSERT INTO books (title, sort, author_sort, timestamp, pubdate,"
                " has_cover, last_modified, series_index, path, uuid)"
                " VALUES ('Le Petit Prince', 'Petit Prince, Le', 'Saint-Exupery',"
                " '2026-01-01', '1943-04-06', 0, '2026-01-01', 1.0, 'p_fr', 'u_fr')"
            )
            bid = conn.execute("SELECT last_insert_rowid()").fetchone()[0]
            conn.execute("INSERT OR IGNORE INTO languages (lang_code) VALUES ('fra')")
            lid = conn.execute(
                "SELECT id FROM languages WHERE lang_code = 'fra'"
            ).fetchone()[0]
            conn.execute(
                "INSERT INTO books_languages_link (book, lang_code) VALUES (?, ?)",
                (bid, lid),
            )
            # The v28 insert trigger rewrites sort through the default
            # title_sort UDF; real libraries hold language-aware sorts,
            # so write it the way the GUI layer does (a non-title update
            # does not refire the trigger).
            conn.execute(
                "UPDATE books SET sort = 'Petit Prince, Le' WHERE id = ?", (bid,)
            )
        _code, out = self._check(
            ["check", "--family", "metadata", "--ids", str(bid), "--format", "json"]
        )
        payload = json.loads(out)
        self.assertNotIn("check_title_sort", payload["results"])

        # Flipping title_series_sorting to strictly_alphabetic makes 'Petit Prince, Le'
        # mismatch the expected 'Le Petit Prince'.
        with db_connect(self.scratch) as conn:
            conn.execute(
                "INSERT OR REPLACE INTO preferences (key, val)"
                " VALUES ('title_series_sorting', '\"strictly_alphabetic\"')"
            )
        _code2, out2 = self._check(
            ["check", "--family", "metadata", "--ids", str(bid), "--format", "json"]
        )
        payload2 = json.loads(out2)
        self.assertIn("check_title_sort", payload2["results"])

    def test_json_shape(self) -> None:
        self._seed("Book One")
        code, out = self._check(["check", "--family", "missing", "--format", "json"])
        import json

        payload = json.loads(out)
        self.assertIn("results", payload)
        self.assertIn("scope", payload)

    def test_epub_battery_over_crafted_epub(self) -> None:
        book_id = self._seed("Book With Epub")
        docs = {"ch1": "<html><body><p>hello</p></body></html>"}
        extras = (
            '<manifest><item id="ncx" href="toc.ncx"'
            ' media-type="application/x-dtbncx+xml"/></manifest>'
        )
        with contextlib.redirect_stdout(io.StringIO()):
            _make_epub(self.tmp / "b.epub", docs, opf_extras=extras)
            shutil.copy(self.tmp / "b.epub", self.tmp / "src.epub")
        # install the format at the engine's layout
        conn = connect_udfs(self.scratch)
        row = conn.execute("SELECT path FROM books WHERE id = ?", (book_id,)).fetchone()
        conn.execute(
            "INSERT INTO data (book, format, uncompressed_size, name)"
            " VALUES (?, 'EPUB', 100, 'E')",
            (book_id,),
        )
        conn.commit()
        conn.close()
        d = self.scratch.parent / row[0]
        d.mkdir(parents=True, exist_ok=True)
        shutil.copy(self.tmp / "src.epub", d / "E.epub")
        code, out = self._check(["check", "--family", "epub"])
        self.assertEqual(code, 1)
        self.assertIn("check_epub_toc_size", out)  # no NCX in the crafted book

    def test_damaged_epub_and_unexpected_check_error_are_reported(self):
        bid = self._seed("Damaged EPUB")
        with db_connect(self.scratch) as conn:
            conn.execute(
                "INSERT INTO data (book, format, uncompressed_size, name) VALUES (?, 'EPUB', 100, 'E')",
                (bid,),
            )
        with self.make_context() as context:
            path = context.format_paths(bid)["EPUB"]
        path.parent.mkdir(parents=True)
        write_epub_fixture(path, "Damaged member", damaged=True)
        argv = ["check", "--family", "epub"]
        code, out, err = self.run_verb([*argv, "--format", "json"])
        self.assertEqual(code, 1, out + err)
        self.assertEqual(json.loads(out)["results"]["check_epub_corrupt_zip"], [bid])

        failure = mock.Mock(side_effect=ValueError("unexpected check failure"))
        ctx = self.make_context()
        with mock.patch.dict(plugin.EPUB_CHECKS, {"test_raising_check": failure}):
            for fmt in ("text", "json"):
                stdout = io.StringIO()
                with contextlib.redirect_stdout(stdout):
                    plugin.check(ctx, [*argv[1:], "--format", fmt])
                out = stdout.getvalue()
                if fmt == "json":
                    self.assertTrue(
                        any(
                            "test_raising_check" in row
                            for row in json.loads(out)["errors"]
                        )
                    )
                else:
                    self.assertIn("check errors", out)
                    self.assertIn("unexpected check failure", out)


def _make_mobi(
    exth_records: list[tuple[int, bytes]] | None,
    *,
    palm_type: bytes = b"BOOK",
    title: bytes = b"Sample Mobi Title",
    extra_records: list[bytes] | None = None,
) -> bytes:
    """Build a minimal valid single- or multi-record MOBI/PalmDB binary."""
    extra_records = extra_records or []
    nrecs = 1 + len(extra_records)
    rec0_offset = 78 + nrecs * 8 + 2
    mobi_hdr_len = 232
    rec0 = bytearray(16 + mobi_hdr_len)
    rec0[16:20] = b"MOBI"
    struct.pack_into(">I", rec0, 20, mobi_hdr_len)
    struct.pack_into(">I", rec0, 28, 65001)  # UTF-8
    exth_bytes = b""
    if exth_records is not None:
        struct.pack_into(">I", rec0, 128, 0x40)
        body = bytearray()
        for rtype, rval in exth_records:
            body += struct.pack(">II", rtype, len(rval) + 8) + rval
        pad = b"\x00" * (4 - (len(body) % 4))
        exth_bytes = (
            b"EXTH" + struct.pack(">II", 12 + len(body), len(exth_records)) + body + pad
        )
    title_offset = 16 + mobi_hdr_len + len(exth_bytes)
    struct.pack_into(">I", rec0, 0x54, title_offset)
    struct.pack_into(">I", rec0, 0x58, len(title))
    rec0 += exth_bytes + title
    rec0 += b"\x00" * (4 - (len(rec0) % 4))

    header = bytearray(rec0_offset)
    header[0:4] = b"Test"
    header[60:64] = palm_type
    header[64:68] = b"MOBI"
    struct.pack_into(">H", header, 76, nrecs)
    off = rec0_offset
    all_recs = [bytes(rec0), *extra_records]
    for idx, rec in enumerate(all_recs):
        struct.pack_into(">I", header, 78 + idx * 8, off)
        off += len(rec)
    return bytes(header) + b"".join(all_recs)


def _make_jpeg_with_large_exif(width: int, height: int) -> bytes:
    """Build a valid JPEG with >64 KB APP1 padding and 0xFF fill bytes before SOF0."""
    app1_payload = b"\x00" * 65500  # > 64 KB ahead of SOF0
    app1 = b"\xff\xe1" + struct.pack(">H", len(app1_payload) + 2) + app1_payload
    sof0_payload = struct.pack(">BHHB", 8, height, width, 1)
    sof0 = b"\xff\xff\xff\xc0" + struct.pack(">H", len(sof0_payload) + 2) + sof0_payload
    return b"\xff\xd8" + app1 + sof0 + b"\xff\xd9"


class TestQualityCheckUnits(unittest.TestCase):
    def test_mobi_write_preflight_requires_protection_fields_inside_the_header(self):
        mobi = plugin.fixes.mobi_exth
        metadata = bytearray(192)
        struct.pack_into(">H", metadata, 12, 1)
        with self.assertRaisesRegex(mobi.NotMobiError, "DRM header truncated"):
            mobi._validate_update_header(metadata, 0xA0, 0x40)

    def test_epub_checks_find_artifact_members(self):
        from tempfile import TemporaryDirectory

        with TemporaryDirectory() as temp:
            path = Path(temp) / "artifacts.epub"
            with zipfile.ZipFile(path, "w") as archive:
                for name in (
                    "META-INF/calibre_bookmarks.txt",
                    "iTunesMetadata.plist",
                    "images/.DS_Store",
                    "nested.epub",
                ):
                    archive.writestr(name, "")
            with plugin.checks_epub.EpubBook(path) as book:
                for check in (
                    plugin.checks_epub.check_bookmark_file,
                    plugin.checks_epub.check_itunes_files,
                    plugin.checks_epub.check_os_artifacts,
                    plugin.checks_epub.check_inside_epub,
                ):
                    with self.subTest(check=check.__name__):
                        self.assertTrue(check(book))

    def test_epub_links_use_real_attributes_and_same_document_targets(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "image.epub"
            with zipfile.ZipFile(path, "w") as archive:
                archive.writestr(
                    "OEBPS/chapter.xhtml",
                    """<p><!-- <img src="missing.png"/> -->
                    <img data-src="placeholder.png" src="real.png"/>
                    <svg><image xlink:href="real.png?scale=1#image"/></svg></p>""",
                )
                archive.writestr("OEBPS/real.png", b"fixture")
            epub = plugin.checks_epub
            with epub.EpubBook(path) as book:
                self.assertFalse(epub.check_broken_image_links(book))
                book.drm = True
                self.assertIsNone(epub.check_replaceable_cover(book))
                self.assertIsNone(epub.check_no_replaceable_cover(book))
            self.assertEqual(
                epub._resolve("OEBPS/toc.ncx", "?view=1#top"), "OEBPS/toc.ncx"
            )
            self.assertEqual(
                epub._resolve("OEBPS/toc.ncx", "ch%3F.xhtml?view=1#top"),
                "OEBPS/ch?.xhtml",
            )

    def test_check_author_sort_uses_the_same_fallback_as_fix(self):
        checks = plugin.checks_db
        book = {
            "authors": ["Jane Example"],
            "author_sorts": [],
            "author_sort": "Outdated",
        }
        self.assertTrue(checks.check_author_sort(None, 1, book=book))
        book["author_sort"] = checks.compute_author_sort(None, 1, book)
        self.assertFalse(checks.check_author_sort(None, 1, book=book))

    def test_formatted_author_initials_preserves_full_names_and_modes(self) -> None:
        fmt = plugin.checks_db.formatted_author_initials
        self.assertEqual(fmt("Brandon Sanderson", "A.B."), "Brandon Sanderson")
        self.assertEqual(fmt("Joe Bloggs", "A.B."), "Joe Bloggs")
        self.assertEqual(fmt("Bloggs, Joe", "A.B."), "Bloggs, Joe")
        self.assertEqual(fmt("JR Bloggs", "A.B."), "J.R. Bloggs")
        self.assertEqual(fmt("Joe Bloggs Jr.", "A.B."), "Joe Bloggs Jr.")
        self.assertEqual(fmt("Joe Bloggs Ph.D.", "A.B."), "Joe Bloggs Ph.D.")
        self.assertEqual(fmt("Joe Bloggs ii", "A.B."), "Joe Bloggs ii")
        self.assertEqual(fmt("Joe X Bloggs", "A.B."), "Joe X. Bloggs")
        self.assertEqual(fmt("J. A. Bloggs", "A.B."), "J.A. Bloggs")
        self.assertEqual(fmt("J.A. Bloggs", "A. B."), "J. A. Bloggs")
        self.assertEqual(fmt("J.A. Bloggs", "A B"), "J A Bloggs")
        self.assertEqual(fmt("J. A. Bloggs", "AB"), "JA Bloggs")
        for name in (
            "Mrs. Gaskell",
            "Mr. Bean",
            "Ms. Marvel",
            "Charles IV",
            "St.John",
            "Jr., John",
            "J.R.R. Tolkien",
            "J.-P. Sartre",
            "J.R., Smith",
        ):
            with self.subTest(name=name):
                self.assertEqual(fmt(name), name)
        self.assertEqual(fmt("J.-P., Sartre", "AB"), "J-P, Sartre")

    def test_titlecase_calibre_parity(self) -> None:
        tc = plugin.checks_db._titlecase
        self.assertEqual(tc("Mix"), "Mix")
        self.assertEqual(tc("Vi and Vo"), "Vi and Vo")
        self.assertEqual(tc("THE LORD OF THE RINGS"), "The Lord of the Rings")
        self.assertEqual(tc("the design of design"), "The Design of Design")
        self.assertEqual(tc("iPhone Guide"), "iPhone Guide")

    def test_mobi_exth_rejects_topaz_and_corrupt_bounds_cleanly(self) -> None:
        from quality_check.mobi_exth import NotMobiError, read_exth

        with tempfile.TemporaryDirectory() as tmp:
            topaz = Path(tmp) / "book.azw"
            topaz.write_bytes(b"TPZ0" + b"\x00" * 200)
            with self.assertRaises(NotMobiError):
                read_exth(topaz)

            trunc = Path(tmp) / "short.mobi"
            trunc.write_bytes(b"\x00" * 64)
            with self.assertRaises(NotMobiError):
                read_exth(trunc)

            bad_rec_len = bytearray(_make_mobi([(501, b"EBOK")]))
            exth_pos = bad_rec_len.index(b"EXTH")
            struct.pack_into(">I", bad_rec_len, exth_pos + 16, 4)  # rec_len < 8
            corrupt = Path(tmp) / "corrupt.mobi"
            corrupt.write_bytes(bytes(bad_rec_len))
            with self.assertRaises(NotMobiError):
                read_exth(corrupt)

    @unittest.skipUnless(ENGINE_AVAILABLE, "the cquarry engine is not installed")
    def test_image_dimensions_handles_large_exif_and_fill_bytes(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            jpg = Path(tmp) / "cover.jpg"
            jpg.write_bytes(_make_jpeg_with_large_exif(640, 960))
            self.assertEqual(plugin.checks_db.image_dimensions(jpg), (640, 960))

    def test_epub_oebps_valid_book_has_no_false_positives(self) -> None:
        ce = plugin.checks_epub
        container = (
            '<?xml version="1.0"?>'
            '<container version="1.0" xmlns="urn:oasis:names:tc:opendocument:xmlns:container">'
            '<rootfiles><rootfile full-path="OEBPS/content.opf"'
            ' media-type="application/oebps-package+xml"/></rootfiles></container>'
        )
        opf = (
            '<?xml version="1.0"?>'
            '<package xmlns="http://www.idpf.org/2007/opf"'
            ' xmlns:dc="http://purl.org/dc/elements/1.1/" version="3.0">'
            "<metadata>"
            "<dc:title>Valid Book</dc:title>"
            "<dc:creator>Author</dc:creator>"
            '<meta property="dcterms:modified">2026-01-01T00:00:00Z</meta>'
            "</metadata>"
            "<manifest>"
            '<item id="ncx" href="toc.ncx" media-type="application/x-dtbncx+xml"/>'
            '<item id="ch1" href="./Text/ch1.xhtml" media-type="application/xhtml+xml"/>'
            '<item id="fig1" href="Images/fig%201.png" media-type="image/png"/>'
            '<item id="cov" href="Images/cover.jpg" media-type="image/jpeg"/>'
            "</manifest>"
            '<spine toc="ncx"><itemref idref="ch1"/></spine>'
            '<guide><reference type="text" href="Text/ch1.xhtml"/></guide>'
            "</package>"
        )
        opf_with_cover_meta = opf.replace(
            "</metadata>",
            '<meta content="cov" name="cover"/></metadata>',
        )
        ncx = (
            '<?xml version="1.0"?>'
            '<ncx xmlns="http://www.daisy.org/z3986/2005/ncx/" version="2005-1">'
            "<navMap>"
            '<navPoint id="n1"><navLabel><text>1</text></navLabel><content src="Text/ch1.xhtml"/></navPoint>'
            '<navPoint id="n2"><navLabel><text>2</text></navLabel><content src="Text/ch1.xhtml#s2"/></navPoint>'
            '<navPoint id="n3"><navLabel><text>3</text></navLabel><content src="Text/ch1.xhtml#s3"/></navPoint>'
            "</navMap></ncx>"
        )
        enc = (
            '<?xml version="1.0"?>'
            '<encryption xmlns="urn:oasis:names:tc:opendocument:xmlns:container"'
            ' xmlns:enc="http://www.w3.org/2001/04/xmlenc#">'
            "<enc:EncryptedData>"
            '<enc:EncryptionMethod Algorithm="http://ns.adobe.com/pdf/enc#RC"/>'
            "</enc:EncryptedData></encryption>"
        )
        html = (
            '<html><head><style>body { font-family: "Georgia"; }</style></head>'
            "<body><p>\u201cSmart quotes only.\u201d</p>"
            "<img src='../Images/fig%201.png'/>"
            '<img src="data:image/png;base64,iVBORw0KGgo="/>'
            "</body></html>"
        )
        with tempfile.TemporaryDirectory() as tmp:
            p_clean = Path(tmp) / "clean.epub"
            with zipfile.ZipFile(p_clean, "w") as z:
                z.writestr("mimetype", "application/epub+zip")
                z.writestr("META-INF/container.xml", container)
                z.writestr("META-INF/encryption.xml", enc)
                z.writestr("OEBPS/content.opf", opf)
                z.writestr("OEBPS/toc.ncx", ncx)
                z.writestr("OEBPS/Text/ch1.xhtml", html)
                z.writestr("OEBPS/Images/fig 1.png", b"\x89PNG\r\n\x1a\n")
                z.writestr("OEBPS/Images/cover.jpg", b"\xff\xd8\xff\xd9")
            with ce.EpubBook(p_clean) as book:
                self.assertFalse(ce.check_non_dc_metadata(book))
                self.assertFalse(ce.check_drm(book))
                self.assertFalse(ce.check_toc_size(book))
                self.assertFalse(ce.check_toc_hierarchical(book))
                self.assertFalse(ce.check_toc_broken_links(book))
                self.assertFalse(ce.check_guide_broken_links(book))
                self.assertFalse(ce.check_broken_image_links(book))
                self.assertFalse(ce.check_smarten_punctuation(book))

            p_cov = Path(tmp) / "calibre_cover_order.epub"
            with zipfile.ZipFile(p_cov, "w") as z:
                z.writestr("mimetype", "application/epub+zip")
                z.writestr("META-INF/container.xml", container)
                z.writestr("OEBPS/content.opf", opf_with_cover_meta)
                z.writestr("OEBPS/toc.ncx", ncx)
                z.writestr("OEBPS/Text/ch1.xhtml", html)
                z.writestr("OEBPS/Images/fig 1.png", b"\x89PNG\r\n\x1a\n")
                z.writestr("OEBPS/Images/cover.jpg", b"\xff\xd8\xff\xd9")
            with ce.EpubBook(p_cov) as book:
                self.assertTrue(ce.check_non_dc_metadata(book))
                self.assertTrue(ce.check_replaceable_cover(book))
                self.assertFalse(ce.check_unused_images(book))

    def test_epub_toc_hierarchical_detects_nested_navPoint(self) -> None:
        ce = plugin.checks_epub
        ncx = (
            '<?xml version="1.0"?>'
            '<ncx xmlns="http://www.daisy.org/z3986/2005/ncx/" version="2005-1">'
            "<navMap>"
            '<navPoint id="n1"><navLabel><text>Part</text></navLabel><content src="ch1.xhtml"/>'
            '<navPoint id="n2"><navLabel><text>Ch 1</text></navLabel><content src="ch1.xhtml"/></navPoint>'
            "</navPoint></navMap></ncx>"
        )
        with tempfile.TemporaryDirectory() as tmp:
            p = Path(tmp) / "hier.epub"
            _make_epub(
                p,
                {"ch1": "<html><body><p>hi</p></body></html>"},
                opf_extras="",
            )
            with zipfile.ZipFile(p, "w") as z:
                z.writestr("mimetype", "application/epub+zip")
                z.writestr(
                    "META-INF/container.xml",
                    '<?xml version="1.0"?><container version="1.0"'
                    ' xmlns="urn:oasis:names:tc:opendocument:xmlns:container">'
                    '<rootfiles><rootfile full-path="content.opf"'
                    ' media-type="application/oebps-package+xml"/></rootfiles></container>',
                )
                z.writestr(
                    "content.opf",
                    '<?xml version="1.0"?><package xmlns="http://www.idpf.org/2007/opf" version="2.0">'
                    "<metadata/><manifest>"
                    '<item id="ncx" href="toc.ncx" media-type="application/x-dtbncx+xml"/>'
                    '<item id="ch1" href="ch1.xhtml" media-type="application/xhtml+xml"/>'
                    '</manifest><spine toc="ncx"><itemref idref="ch1"/></spine></package>',
                )
                z.writestr("toc.ncx", ncx)
                z.writestr("ch1.xhtml", "<html><body><p>hi</p></body></html>")
            with ce.EpubBook(p) as book:
                self.assertTrue(ce.check_toc_hierarchical(book))

    def test_seven_new_epub_checks_and_member_read_caching(self) -> None:
        ce = plugin.checks_epub
        self.assertEqual(len(plugin.EPUB_CHECKS), 41)
        container = (
            '<?xml version="1.0"?>'
            '<container version="1.0" xmlns="urn:oasis:names:tc:opendocument:xmlns:container">'
            '<rootfiles><rootfile full-path="OEBPS/content.opf"'
            ' media-type="application/oebps-package+xml"/></rootfiles></container>'
        )
        opf = (
            '<?xml version="1.0"?>'
            '<package xmlns="http://www.idpf.org/2007/opf"'
            ' xmlns:dc="http://purl.org/dc/elements/1.1/" version="2.0">'
            "<metadata>"
            "<dc:title>Jacket Book</dc:title>"
            '<meta name="calibre:timestamp" content="2026-01-01"/>'
            '<meta name="cover" content="cov"/>'
            "</metadata>"
            "<manifest>"
            '<item id="j1" href="jacket.xhtml" media-type="application/xhtml+xml"/>'
            '<item id="j2" href="jacket2.xhtml" media-type="application/xhtml+xml"/>'
            '<item id="covpage" href="titlepage.xhtml" media-type="application/xhtml+xml"/>'
            '<item id="cov" href="cover.jpg" media-type="image/jpeg"/>'
            '<item id="css" href="style.css" media-type="text/css"/>'
            "</manifest>"
            '<spine><itemref idref="j1"/></spine>'
            '<guide><reference type="cover" href="titlepage.xhtml"/></guide>'
            "</package>"
        )
        cur_jacket = (
            '<html><head><meta name="calibre-content" content="jacket"/></head>'
            "<body><p>jacket</p></body></html>"
        )
        leg_jacket = '<html><body><h1 class="calibrerescale">Legacy</h1></body></html>'
        svg_cover = (
            '<html><head><meta name="calibre:cover" content="true"/></head>'
            '<body><svg xmlns="http://www.w3.org/2000/svg"></svg></body></html>'
        )
        with tempfile.TemporaryDirectory() as tmp:
            p_full = Path(tmp) / "full.epub"
            with zipfile.ZipFile(p_full, "w") as z:
                z.writestr("mimetype", "application/epub+zip")
                z.writestr("META-INF/container.xml", container)
                z.writestr("OEBPS/content.opf", opf)
                z.writestr("OEBPS/jacket.xhtml", cur_jacket)
                z.writestr("OEBPS/jacket2.xhtml", leg_jacket)
                z.writestr("OEBPS/titlepage.xhtml", svg_cover)
                z.writestr("OEBPS/cover.jpg", b"\xff\xd8\xff\xd9")
                z.writestr("OEBPS/style.css", "body { text-align: justify; }")
            with ce.EpubBook(p_full) as book:
                self.assertTrue(ce.check_epub_jacket(book))
                self.assertFalse(ce.check_epub_no_jacket(book))
                self.assertTrue(ce.check_epub_legacy_jacket(book))
                self.assertTrue(ce.check_epub_multiple_jackets(book))
                self.assertFalse(ce.check_no_replaceable_cover(book))
                self.assertFalse(ce.check_no_calibre_svg_cover(book))
                self.assertFalse(ce.check_not_converted(book))

            # Verify archive.read is called at most once per member across all 41 checks
            with ce.EpubBook(p_full) as book:
                read_counts: dict[str, int] = {}
                orig_read = book.archive.read

                def _counting_read(name, *a, **kw):
                    read_counts[name] = read_counts.get(name, 0) + 1
                    return orig_read(name, *a, **kw)

                book.archive.read = _counting_read
                for fn in plugin.EPUB_CHECKS.values():
                    fn(book)
                for member, count in read_counts.items():
                    self.assertEqual(
                        count, 1, f"{member} was decompressed {count} times"
                    )

            p_bare = Path(tmp) / "bare.epub"
            _make_epub(p_bare, {"ch1": "<html><body><p>plain</p></body></html>"})
            with ce.EpubBook(p_bare) as book:
                self.assertFalse(ce.check_epub_jacket(book))
                self.assertTrue(ce.check_epub_no_jacket(book))
                self.assertFalse(ce.check_epub_legacy_jacket(book))
                self.assertFalse(ce.check_epub_multiple_jackets(book))
                self.assertTrue(ce.check_no_replaceable_cover(book))
                self.assertTrue(ce.check_no_calibre_svg_cover(book))
                self.assertTrue(ce.check_not_converted(book))

    def test_mobi_update_exth_asin_roundtrip_shifts_records_and_preserves_payloads(
        self,
    ) -> None:
        from quality_check.mobi_exth import NotMobiError, read_exth, update_exth_asin

        rec1 = b"RECORD-ONE-BODY-PAYLOAD" * 10
        rec2 = b"RECORD-TWO-TAIL-PAYLOAD" * 15
        raw = _make_mobi(
            [(100, b"Original Author"), (401, b"\x64")],
            title=b"My Mobi Title",
            extra_records=[rec1, rec2],
        )
        with tempfile.TemporaryDirectory() as tmp:
            p = Path(tmp) / "multi.mobi"
            p.write_bytes(raw)
            new_size = update_exth_asin(p, "B09TEST123", b"EBOK")
            self.assertEqual(new_size, p.stat().st_size)
            exth = read_exth(p)
            self.assertEqual(exth[113], b"B09TEST123")
            self.assertEqual(exth[504], b"B09TEST123")
            self.assertEqual(exth[501], b"EBOK")
            self.assertEqual(exth[100], b"Original Author")
            self.assertEqual(exth[401], b"\x64")

            # Verify PalmDB record offsets and record payloads survived shift intact
            updated = p.read_bytes()
            nrecs = struct.unpack(">H", updated[76:78])[0]
            self.assertEqual(nrecs, 3)
            offs = [
                struct.unpack(">I", updated[78 + i * 8 : 82 + i * 8])[0]
                for i in range(nrecs)
            ]
            self.assertEqual(updated[offs[1] : offs[2]], rec1)
            self.assertEqual(updated[offs[2] :], rec2)
            # Title offset inside record 0 still points at 'My Mobi Title'
            rec0 = updated[offs[0] : offs[1]]
            t_off, t_len = struct.unpack(">II", rec0[0x54:0x5C])
            self.assertEqual(rec0[t_off : t_off + t_len], b"My Mobi Title")

            # Topaz is rejected cleanly
            tpz = Path(tmp) / "book.azw"
            tpz.write_bytes(b"TPZ0" + b"\x00" * 128)
            with self.assertRaises(NotMobiError):
                update_exth_asin(tpz, "B09TEST123", b"EBOK")


@unittest.skipUnless(HOST_AVAILABLE, "the calibrequarry host is not installed")
class TestCheckKeyDocs(unittest.TestCase):
    def test_readme_lists_every_excludable_check(self) -> None:
        text = (REPO / "quality_check" / "README.md").read_text(encoding="utf-8")
        section = text.split("## Check keys")[1].split("If Calibre is busy")[0]
        self.assertEqual(
            sorted(re.findall(r"`(check_[a-z_]+)`", section)),
            sorted(plugin.EXCLUDABLE_CHECKS),
        )


class TestBoundedReads(PluginTestCase):
    """#170: media is verified without being kept, and an oversized text
    member is an explicit error instead of an unbounded read."""

    PLUGIN_NAME = "quality_check"
    CLEAR_SCRATCH = True

    def _epub(self, path, *extra):
        _make_epub(path, {"ch1": "<html><body><p>needle</p></body></html>"})
        with zipfile.ZipFile(path, "a", zipfile.ZIP_DEFLATED) as archive:
            for name, data in extra:
                archive.writestr(name, data)
        return path

    def _install(self, *extra):
        with db_connect(self.scratch) as conn:
            conn.execute(
                "INSERT INTO books (title, sort, author_sort, timestamp, pubdate,"
                " has_cover, last_modified, series_index, path, uuid) VALUES"
                " ('Big', 'Big', 'A', '2026-01-01', '2026-01-01', 0,"
                " '2026-01-01', 1.0, 'big', 'big')"
            )
            bid = conn.execute("SELECT max(id) FROM books").fetchone()[0]
            conn.execute(
                "INSERT INTO data (book, format, uncompressed_size, name)"
                " VALUES (?, 'EPUB', 100, 'E')",
                (bid,),
            )
        folder = self.scratch.parent / "big"
        folder.mkdir()
        self._epub(folder / "E.epub", *extra)
        return bid

    def _run(self, limit, verb, *argv):
        """Run a verb in this module's copy of the plugin, where the limit
        can be patched (the host loads its own copy)."""
        out, err = io.StringIO(), io.StringIO()
        with (
            mock.patch.object(plugin.checks_epub, "MAX_TEXT_MEMBER_BYTES", limit),
            self.make_context() as context,
            contextlib.redirect_stdout(out),
            contextlib.redirect_stderr(err),
        ):
            code = plugin.register(context)[verb](context, list(argv))
        return code, out.getvalue(), err.getvalue()

    def test_media_is_verified_without_being_cached(self):
        ce = plugin.checks_epub
        picture = random.Random(1).randbytes(200_000)
        path = self._epub(self.tmp / "art.epub", ("art.jpg", picture))
        with ce.EpubBook(path) as book:
            self.assertFalse(ce.check_corrupt_zip_entry(book))
            self.assertEqual(
                set(book._bytes_cache), {"META-INF/container.xml", "content.opf"}
            )
            offset = book.archive.getinfo("art.jpg").header_offset
        data = bytearray(path.read_bytes())
        data[offset + 150_000] ^= 0xFF
        path.write_bytes(data)
        with ce.EpubBook(path) as book:
            self.assertTrue(ce.check_corrupt_zip_entry(book))

    def test_oversized_page_is_a_named_error_not_a_finding(self):
        bid = self._install(("big.xhtml", "x" * 5000))
        code, out, err = self._run(
            4000, "check", "--family", "epub", "--format", "json"
        )
        payload = json.loads(out)
        self.assertEqual(code, 1, err)
        self.assertNotIn("check_epub_corrupt_zip", payload["results"])
        self.assertTrue(
            any(
                f"check_epub_address_tags #{bid}" in row
                and "big.xhtml expands to 5,000 bytes" in row
                for row in payload["errors"]
            ),
            payload["errors"],
        )

    def test_oversized_package_skips_the_book_with_one_error(self):
        bid = self._install()
        _code, out, _err = self._run(
            10, "check", "--family", "epub", "--format", "json"
        )
        payload = json.loads(out)
        self.assertEqual(payload["results"], {})
        self.assertEqual(len(payload["errors"]), 1)
        self.assertIn(f"epub checks #{bid}: OversizedMember", payload["errors"][0])

    def test_search_reports_an_oversized_member_and_continues(self):
        bid = self._install(("big.xhtml", "needle" * 1000))
        code, out, err = self._run(
            4000,
            "search-epub",
            "--pattern",
            "needle",
            "--ids",
            str(bid),
            "--all-matches",
        )
        self.assertIn("ch1.xhtml", out)
        self.assertNotIn("big.xhtml", out)
        self.assertIn(f"ERROR: EPUB for #{bid}, big.xhtml: big.xhtml expands to", err)


class TestFixAndSearch(PluginTestCase):
    PLUGIN_NAME = "quality_check"

    def _context(self, apply: bool):
        return self.make_context(apply=apply)

    def _manifest(self):
        return self.manifest()

    def _seed_author(self, name) -> int:
        with db_connect(self.scratch) as conn:
            conn.execute("INSERT INTO books (title, path, uuid) VALUES ('B', 'p', 'u')")
            bid = conn.execute("SELECT last_insert_rowid()").fetchone()[0]
            conn.execute("INSERT INTO authors (name) VALUES (?)", (name,))
            aid = conn.execute("SELECT last_insert_rowid()").fetchone()[0]
            conn.execute(
                "INSERT INTO books_authors_link (book, author) VALUES (?, ?)",
                (bid, aid),
            )
        return bid

    def test_fix_swap_dry_then_apply(self) -> None:
        bid = self._seed_author("Bronte, A.")
        # dry
        buffer = io.StringIO()
        with contextlib.redirect_stdout(buffer):
            code = run_plugin_verb(
                self._manifest(),
                self._context(False),
                ["fix", "--key", "fix_swap_author_names", "--ids", str(bid)],
            )
        self.assertEqual(code, 0)
        self.assertIn("DRY RUN", buffer.getvalue())
        conn = connect_udfs(self.scratch)
        name = conn.execute(
            "SELECT a.name FROM books_authors_link bl"
            " JOIN authors a ON a.id = bl.author WHERE bl.book = ?",
            (bid,),
        ).fetchone()[0]
        conn.close()
        self.assertEqual(name, "Bronte, A.")
        # apply
        buffer = io.StringIO()
        with contextlib.redirect_stdout(buffer):
            code = run_plugin_verb(
                self._manifest(),
                self._context(True),
                ["fix", "--key", "fix_swap_author_names", "--ids", str(bid)],
            )
        self.assertEqual(code, 0)
        conn = connect_udfs(self.scratch)
        name = conn.execute(
            "SELECT a.name FROM books_authors_link bl"
            " JOIN authors a ON a.id = bl.author WHERE bl.book = ?",
            (bid,),
        ).fetchone()[0]
        conn.close()
        self.assertEqual(name, "A. Bronte")

    def test_fix_ascii_authors_defers_names_without_an_ascii_form(self) -> None:
        bid = self._seed_author("王 小明")
        rc, out, err = self.run_verb(
            ["fix", "--key", "fix_ascii_authors", "--ids", str(bid), "--format", "json"]
        )
        self.assertEqual(rc, 0, err)
        report = json.loads(out)
        self.assertEqual(report["action_count"], 0)
        self.assertEqual(len(report["deferred"]), 1)
        self.assertIn("王 小明", report["deferred"][0])

    def test_fix_normalize_fields_defers_only_readonly_values_that_need_nfc(self):
        bid = self._seed_author("Example")
        with self._context(False) as context:
            db = context.db
            columns = {"label": "note", "editable": False, "datatype": "text"}
            for value, expected in (
                ("Café", []),
                ("Cafe\u0301", [f"#{bid} #note non-NFC (column is read-only)"]),
            ):
                with (
                    self.subTest(value=value),
                    mock.patch.object(
                        type(db), "get_custom_columns", return_value={1: columns}
                    ),
                    mock.patch.object(type(db), "field", return_value=value),
                ):
                    rc, out, err = self.run_verb(
                        [
                            "fix",
                            "--key",
                            "fix_normalize_fields",
                            "--ids",
                            str(bid),
                            "--format",
                            "json",
                        ]
                    )
                    self.assertEqual(rc, 0, err)
                    self.assertEqual(json.loads(out)["deferred"], expected)

    def test_search_epub_scope_html(self) -> None:
        bid = self._seed_author("Someone")
        docs = {"ch1": "<html><body><p>the magic word is Xylophone</p></body></html>"}
        with zipfile.ZipFile(self.tmp / "b.epub", "w") as z:
            z.writestr("ch1.xhtml", docs["ch1"])
        d = self.tmp / "lib" / "p"
        d.mkdir(parents=True)
        shutil.copy(self.tmp / "b.epub", d / "E.epub")
        conn = connect_udfs(self.scratch)
        conn.execute(
            "INSERT INTO data (book, format, uncompressed_size, name)"
            " VALUES (?, 'EPUB', 10, 'E')",
            (bid,),
        )
        conn.commit()
        conn.close()
        rc, help_text, err = self.run_verb(["search-epub", "--help"])
        self.assertEqual(rc, 0, err)
        self.assertIn("--case-sensitive", help_text)
        self.assertIn("default is case-insensitive", help_text)
        self.assertNotIn("--ignore-case", help_text)
        for flags, expected in (
            ([], 1),
            (["--ignore-case"], 1),
            (["--case-sensitive"], 0),
            (["--ignore-case", "--case-sensitive"], 0),
        ):
            with self.subTest(flags=flags):
                rc, output, err = self.run_verb(
                    ["search-epub", "--pattern", "xylophone", "--ids", str(bid), *flags]
                )
                self.assertEqual(rc, 0, err)
                self.assertIn(f"{expected} book(s) flagged", output)

    def test_search_epub_excludes_matches_using_bulk_catalogue_paths(self):
        from cquarry.write import WritableCalibreDB

        with WritableCalibreDB(str(self.scratch)) as writer:
            ids = []
            for label, content in (("hit", "Needle"), ("miss", "Other text")):
                source = self.tmp / f"{label}.epub"
                with zipfile.ZipFile(source, "w") as archive:
                    archive.writestr("chapter.xhtml", f"<p>{content}</p>")
                ids.append(writer.add_book(label, ["Example"], formats=[source]))
        with mock.patch(
            "cquarry_cli.plugins.gates.PluginContext.format_paths",
            side_effect=AssertionError("per-book format read"),
        ):
            rc, out, err = self.run_verb(
                [
                    "search-epub",
                    "--ids",
                    f"{ids[0]},{ids[1]}",
                    "--pattern",
                    "needle",
                    "--exclude-matches",
                    "--format",
                    "json",
                ]
            )
        self.assertEqual(rc, 0, err)
        self.assertEqual(json.loads(out)["flagged"], [ids[1]])

    def test_combined_search_views_and_corrupt_member_continuation(self):
        damaged = self._seed_author("First")
        with db_connect(self.scratch) as conn:
            # The helper seeds one book with a fixed path, so make its sibling
            # explicit and leave the first book at that path.
            good = conn.execute(
                "INSERT INTO books(title, sort, author_sort, path, uuid) "
                "VALUES ('Healthy', 'Healthy', 'Healthy', 'healthy', 'healthy') RETURNING id"
            ).fetchone()[0]
            conn.executemany(
                "INSERT INTO data(book, format, uncompressed_size, name) VALUES (?, 'EPUB', 100, 'E')",
                [(damaged,), (good,)],
            )
        with self.make_context() as context:
            first = context.format_paths(damaged)["EPUB"]
            second = context.format_paths(good)["EPUB"]
        for path in (first, second):
            path.parent.mkdir(parents=True)
        write_epub_fixture(first, "Damaged member", damaged=True)
        _make_epub(second, {"ch1": "<p>hel<em>lo</em></p>"})
        rc, out, err = self.run_verb(["check", "--family", "epub", "--format", "json"])
        self.assertEqual(rc, 1, out + err)
        report = json.loads(out)
        self.assertEqual(report["results"]["check_epub_corrupt_zip"], [damaged])
        self.assertEqual(report["errors"], [])
        for pattern in ("<p>", "hello"):
            with self.subTest(pattern=pattern):
                rc, out, err = self.run_verb(
                    [
                        "search-epub",
                        "--pattern",
                        pattern,
                        "--scope",
                        "html,plaintext",
                        "--format",
                        "json",
                    ]
                )
                self.assertEqual(rc, 0, out + err)
                self.assertEqual(json.loads(out)["flagged"], [good])
                self.assertIn(f"#{damaged}", err)
        rc, _, err = self.run_verb(
            [
                "search-epub",
                "--pattern",
                "hello",
                "--ids",
                str(good),
                "--search",
                "id:1",
            ]
        )
        self.assertEqual(rc, 2, err)
        self.assertIn("not allowed", err)

    def test_host_verify_passes(self) -> None:
        report, manifest, _digest = verify(PLUGIN_DIR)
        self.assertTrue(report.ok, report.lines)
        self.assertEqual(manifest.name, "quality_check")
        self.assertTrue(
            any("probe 'check --family epub' exited 0" in line for line in report.lines)
        )

    def test_fix_reformat_initials_does_not_wipe_normal_names(self) -> None:
        bid = self._seed_author("Brandon Sanderson")
        buffer = io.StringIO()
        with contextlib.redirect_stdout(buffer):
            code = run_plugin_verb(
                self._manifest(),
                self._context(True),
                ["fix", "--key", "fix_reformat_initials", "--ids", str(bid)],
            )
        self.assertEqual(code, 0)
        conn = connect_udfs(self.scratch)
        name = conn.execute(
            "SELECT a.name FROM books_authors_link bl"
            " JOIN authors a ON a.id = bl.author WHERE bl.book = ?",
            (bid,),
        ).fetchone()[0]
        conn.close()
        self.assertEqual(name, "Brandon Sanderson")

    def test_fix_author_sort_and_title_sort_compute_and_apply(self) -> None:
        conn = connect_udfs(self.scratch)
        conn.execute(
            "INSERT INTO books (title, sort, author_sort, path, uuid)"
            " VALUES ('The Way of Kings', 'WRONG', 'WRONG', 'p2', 'u2')"
        )
        bid = conn.execute("SELECT last_insert_rowid()").fetchone()[0]
        conn.execute(
            "INSERT INTO authors (name, sort) VALUES ('Brandon Sanderson', 'Sanderson, Brandon')"
        )
        aid = conn.execute("SELECT last_insert_rowid()").fetchone()[0]
        conn.execute(
            "INSERT INTO books_authors_link (book, author) VALUES (?, ?)", (bid, aid)
        )
        conn.commit()
        conn.close()

        with contextlib.redirect_stdout(io.StringIO()):
            code_a = run_plugin_verb(
                self._manifest(),
                self._context(True),
                ["fix", "--key", "fix_author_sort", "--ids", str(bid)],
            )
            code_t = run_plugin_verb(
                self._manifest(),
                self._context(True),
                ["fix", "--key", "fix_title_sort", "--ids", str(bid)],
            )
        self.assertEqual(code_a, 0)
        self.assertEqual(code_t, 0)
        conn = connect_udfs(self.scratch)
        row = conn.execute(
            "SELECT sort, author_sort FROM books WHERE id = ?", (bid,)
        ).fetchone()
        conn.close()
        self.assertEqual(row[0], "Way of Kings, The")
        self.assertEqual(row[1], "Sanderson, Brandon")

    def test_mobi_family_all_four_checks(self) -> None:
        b_ok = self._seed_author("Mobi Good")
        b_bad = self._seed_author("Mobi Bad")
        conn = connect_udfs(self.scratch)
        conn.execute("UPDATE books SET path = 'm_ok' WHERE id = ?", (b_ok,))
        conn.execute("UPDATE books SET path = 'm_bad' WHERE id = ?", (b_bad,))
        good_bytes = _make_mobi(
            [(501, b"EBOK"), (113, b"B001234567"), (504, b"B001234567"), (401, b"\x64")]
        )
        bad_bytes = _make_mobi([(501, b"PDOC"), (401, b"\x0a")])
        for bid, rel, data in [(b_ok, "m_ok", good_bytes), (b_bad, "m_bad", bad_bytes)]:
            d = self.scratch.parent / rel
            d.mkdir(parents=True, exist_ok=True)
            (d / "Book.mobi").write_bytes(data)
            conn.execute(
                "INSERT INTO data (book, format, uncompressed_size, name)"
                " VALUES (?, 'MOBI', ?, 'Book')",
                (bid, len(data)),
            )
        conn.commit()
        conn.close()
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            code = run_plugin_verb(
                self._manifest(),
                self._context(False),
                ["check", "--family", "mobi", "--ids", f"{b_ok},{b_bad}"],
            )
        self.assertEqual(code, 1)
        out = buf.getvalue()
        self.assertIn(f"check_mobi_missing_ebok: 1 book(s) [#{b_bad}]", out)
        self.assertIn(f"check_mobi_missing_asin: 1 book(s) [#{b_bad}]", out)
        self.assertIn(f"check_mobi_share_disabled: 1 book(s) [#{b_bad}]", out)
        self.assertIn(f"check_mobi_clipping_limit: 1 book(s) [#{b_bad}]", out)

    def test_series_gaps_pubdate_and_author_sort_link_order(self) -> None:
        conn = connect_udfs(self.scratch)
        conn.execute("INSERT INTO series (name) VALUES ('GapSeries')")
        sid = conn.execute("SELECT last_insert_rowid()").fetchone()[0]
        conn.execute(
            "INSERT INTO authors (name, sort) VALUES ('Zeta Author', 'Zeta, Author'),"
            " ('Alpha Author', 'Alpha, Author')"
        )
        z_id = conn.execute(
            "SELECT id FROM authors WHERE name = 'Zeta Author'"
        ).fetchone()[0]
        a_id = conn.execute(
            "SELECT id FROM authors WHERE name = 'Alpha Author'"
        ).fetchone()[0]
        conn.execute(
            "INSERT INTO books (title, sort, author_sort, pubdate, timestamp, series_index, path, uuid)"
            " VALUES ('Book One', 'Book One', 'Zeta, Author & Alpha, Author',"
            " '2020-01-01 00:00:00+00:00', '2026-01-01 00:00:00+00:00', 1.0, 's1', 'us1')"
        )
        b1 = conn.execute("SELECT last_insert_rowid()").fetchone()[0]
        conn.execute(
            "INSERT INTO books (title, sort, author_sort, pubdate, timestamp, series_index, path, uuid)"
            " VALUES ('Book Three', 'Book Three', 'Zeta, Author & Alpha, Author',"
            " '2018-01-01 00:00:00+00:00', '2026-01-01 00:00:00+00:00', 3.0, 's3', 'us3')"
        )
        b3 = conn.execute("SELECT last_insert_rowid()").fetchone()[0]
        for bid in (b1, b3):
            conn.execute(
                "INSERT INTO books_series_link (book, series) VALUES (?, ?)", (bid, sid)
            )
            conn.execute(
                "INSERT INTO books_authors_link (book, author) VALUES (?, ?), (?, ?)",
                (bid, z_id, bid, a_id),
            )
        conn.commit()
        conn.close()
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            code = run_plugin_verb(
                self._manifest(),
                self._context(False),
                ["check", "--family", "metadata", "--ids", f"{b1},{b3}"],
            )
        self.assertEqual(code, 1)
        out = buf.getvalue()
        self.assertNotIn("check errors", out)
        self.assertIn("check_series_gaps", out)
        self.assertIn("check_series_pubdate", out)
        self.assertNotIn("check_author_sort", out)

    def test_covers_family_is_wired(self) -> None:
        bid = self._seed_author("Cover Book")
        conn = connect_udfs(self.scratch)
        conn.execute(
            "UPDATE books SET has_cover = 1, path = 'cov_dir' WHERE id = ?", (bid,)
        )
        conn.commit()
        conn.close()
        cdir = self.scratch.parent / "cov_dir"
        cdir.mkdir(parents=True, exist_ok=True)
        (cdir / "cover.jpg").write_bytes(_make_jpeg_with_large_exif(200, 300))

        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            code = run_plugin_verb(
                self._manifest(),
                self._context(False),
                [
                    "check",
                    "--family",
                    "covers",
                    "--cover-mode",
                    "dimensions",
                    "--cover-op",
                    "lt",
                    "--cover-width",
                    "400",
                    "--ids",
                    str(bid),
                ],
            )
        self.assertEqual(code, 1)
        self.assertIn("check_cover_dimensions", buf.getvalue())

    def test_search_epub_zip_scope_all_matches_and_invalid_regex(self) -> None:
        bid = self._seed_author("Search Book")
        conn = connect_udfs(self.scratch)
        conn.execute("UPDATE books SET path = 'srch' WHERE id = ?", (bid,))
        conn.execute(
            "INSERT INTO data (book, format, uncompressed_size, name)"
            " VALUES (?, 'EPUB', 100, 'E')",
            (bid,),
        )
        conn.commit()
        conn.close()
        d = self.scratch.parent / "srch"
        d.mkdir(parents=True, exist_ok=True)
        with zipfile.ZipFile(d / "E.epub", "w") as z:
            z.writestr(
                "OEBPS/Text/chapter_one.xhtml",
                "<html><body><p>first needle here and second needle there</p></body></html>",
            )
        # zip scope searches entry names even for .xhtml files
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            code = run_plugin_verb(
                self._manifest(),
                self._context(False),
                [
                    "search-epub",
                    "--pattern",
                    "chapter_one",
                    "--scope",
                    "zip",
                    "--ids",
                    str(bid),
                ],
            )
        self.assertEqual(code, 0)
        self.assertIn("1 book(s) flagged", buf.getvalue())

        # --all-matches reports both occurrences with context
        buf2 = io.StringIO()
        with contextlib.redirect_stdout(buf2):
            code = run_plugin_verb(
                self._manifest(),
                self._context(False),
                [
                    "search-epub",
                    "--pattern",
                    "needle",
                    "--scope",
                    "html",
                    "--all-matches",
                    "--ids",
                    str(bid),
                ],
            )
        self.assertEqual(code, 0)
        out2 = buf2.getvalue()
        self.assertIn("first ", out2)
        self.assertIn("second ", out2)

        # invalid regex returns exit 2 cleanly
        err = io.StringIO()
        with contextlib.redirect_stderr(err):
            code = run_plugin_verb(
                self._manifest(),
                self._context(False),
                ["search-epub", "--pattern", "[unclosed", "--ids", str(bid)],
            )
        self.assertEqual(code, 2)

    def test_fix_book_size_repairs_stale_uncompressed_size(self) -> None:
        bid = self._seed_author("Size Author")
        d = self.scratch.parent / "sz_dir"
        d.mkdir(parents=True, exist_ok=True)
        payload = b"real ebook bytes" * 30
        (d / "Book.epub").write_bytes(payload)
        with db_connect(self.scratch) as conn:
            conn.execute("UPDATE books SET path = 'sz_dir' WHERE id = ?", (bid,))
            conn.execute(
                "INSERT INTO data (book, format, uncompressed_size, name)"
                " VALUES (?, 'EPUB', 12, 'Book')",
                (bid,),
            )
        code_d, out_d, _ = self.run_verb(
            [
                "fix",
                "--key",
                "check_fix_book_size",
                "--ids",
                str(bid),
                "--format",
                "json",
            ],
            apply=False,
        )
        self.assertEqual(code_d, 0)
        self.assertEqual(json.loads(out_d)["action_count"], 1)

        code_a, out_a, _ = self.run_verb(
            [
                "fix",
                "--key",
                "check_fix_book_size",
                "--ids",
                str(bid),
                "--format",
                "json",
            ],
            apply=True,
        )
        self.assertEqual(code_a, 0)
        self.assertTrue(json.loads(out_a)["applied"])
        with db_connect(self.scratch) as conn:
            stored = conn.execute(
                "SELECT uncompressed_size FROM data WHERE book = ? AND format = 'EPUB'",
                (bid,),
            ).fetchone()[0]
        self.assertEqual(stored, len(payload))

    def test_fix_mobi_asin_dry_apply_priority_and_rollback(self) -> None:
        from quality_check.mobi_exth import read_exth

        bid = self._seed_author("Mobi Author")
        d = self.scratch.parent / "mobi_fix"
        d.mkdir(parents=True, exist_ok=True)
        initial = _make_mobi([(501, b"PDOC")], extra_records=[b"BODY-REC"])
        mpath = d / "Book.mobi"
        mpath.write_bytes(initial)
        with db_connect(self.scratch) as conn:
            conn.execute("UPDATE books SET path = 'mobi_fix' WHERE id = ?", (bid,))
            conn.execute(
                "INSERT INTO data (book, format, uncompressed_size, name)"
                " VALUES (?, 'MOBI', ?, 'Book')",
                (bid, len(initial)),
            )
            conn.execute(
                "INSERT INTO identifiers (book, type, val) VALUES (?, 'amazon_uk', 'UK12345678')",
                (bid,),
            )
            conn.execute(
                "INSERT INTO identifiers (book, type, val) VALUES (?, 'amazon', 'B00AMAZON1')",
                (bid,),
            )

        # Dry run touches nothing on disk
        code_d, out_d, _ = self.run_verb(
            [
                "fix",
                "--key",
                "fix_mobi_asin",
                "--ids",
                f"{bid},{bid}",
                "--format",
                "json",
            ],
            apply=False,
        )
        self.assertEqual(code_d, 0)
        self.assertEqual(json.loads(out_d)["action_count"], 1)
        self.assertEqual(mpath.read_bytes(), initial)

        # Refused writes may prepare scratch files, but never touch the book.
        original_stat = mpath.stat()
        real_update = plugin.fixes.mobi_exth.update_exth_asin

        def update_only_staged(target, *args):
            self.assertFalse(target.is_relative_to(self.scratch.parent))
            return real_update(target, *args)

        for running, backup in ((True, str(self.backup_dir)), (False, None)):
            with (
                self.subTest(running=running, backup=backup),
                self._context(True) as refused,
                mock.patch("cquarry_cli.guards.calibre_running", return_value=running),
                mock.patch.object(
                    plugin.fixes.mobi_exth,
                    "update_exth_asin",
                    side_effect=update_only_staged,
                ),
                mock.patch.object(
                    Path, "write_bytes", side_effect=AssertionError("direct write")
                ),
            ):
                refused.backup_dir = backup
                with self.assertRaises(PermissionError):
                    plugin.fix(refused, ["--key", "fix_mobi_asin", "--ids", str(bid)])
                self.assertEqual(mpath.read_bytes(), initial)
                self.assertEqual(mpath.stat().st_mtime_ns, original_stat.st_mtime_ns)

        # Rollback when WriteGate.apply returns non-zero restores exact bytes
        ctx_fail = self._context(True)
        with (
            mock.patch.object(type(ctx_fail.write), "apply", return_value=1),
            contextlib.redirect_stdout(io.StringIO()),
        ):
            code_f = run_plugin_verb(
                self._manifest(),
                ctx_fail,
                ["fix", "--key", "fix_mobi_asin", "--ids", str(bid)],
            )
        self.assertEqual(code_f, 1)
        self.assertEqual(mpath.read_bytes(), initial)

        # Real apply updates EXTH (amazon beats amazon_uk) and refreshes stored size
        code_a, out_a, _ = self.run_verb(
            ["fix", "--key", "fix_mobi_asin", "--ids", str(bid), "--format", "json"],
            apply=True,
        )
        self.assertEqual(code_a, 0)
        self.assertTrue(json.loads(out_a)["applied"])
        exth = read_exth(mpath)
        self.assertEqual(exth[113], b"B00AMAZON1")
        self.assertEqual(exth[504], b"B00AMAZON1")
        self.assertEqual(exth[501], b"EBOK")
        with db_connect(self.scratch) as conn:
            stored_size = conn.execute(
                "SELECT uncompressed_size FROM data WHERE book = ? AND format = 'MOBI'",
                (bid,),
            ).fetchone()[0]
        self.assertEqual(stored_size, mpath.stat().st_size)

    def test_fix_normalize_fields_nfc_includes_title(self) -> None:
        nfd_author = unicodedata.normalize("NFD", "Ren\u00e9 Descartes")
        nfc_author = unicodedata.normalize("NFC", nfd_author)
        nfd_pub = unicodedata.normalize("NFD", "Caf\u00e9 Press")
        nfc_pub = unicodedata.normalize("NFC", nfd_pub)
        nfd_tag = unicodedata.normalize("NFD", "Philosoph\u00e9")
        nfc_tag = unicodedata.normalize("NFC", nfd_tag)
        nfd_title = unicodedata.normalize("NFD", "M\u00e9ditations")
        nfd_comment = unicodedata.normalize("NFD", "<p>Na\u00efve note</p>")
        nfc_comment = unicodedata.normalize("NFC", nfd_comment)
        with db_connect(self.scratch) as conn:
            conn.execute(
                "INSERT INTO books (title, sort, author_sort, path, uuid)"
                " VALUES (?, ?, ?, 'nfd_dir', 'uuid-nfd')",
                (nfd_title, nfd_title, nfd_author),
            )
            bid = conn.execute("SELECT last_insert_rowid()").fetchone()[0]
            conn.execute(
                "INSERT INTO authors (name, sort) VALUES (?, ?)",
                (nfd_author, nfd_author),
            )
            aid = conn.execute("SELECT last_insert_rowid()").fetchone()[0]
            conn.execute(
                "INSERT INTO books_authors_link (book, author) VALUES (?, ?)",
                (bid, aid),
            )
            conn.execute("INSERT INTO publishers (name) VALUES (?)", (nfd_pub,))
            pid = conn.execute("SELECT last_insert_rowid()").fetchone()[0]
            conn.execute(
                "INSERT INTO books_publishers_link (book, publisher) VALUES (?, ?)",
                (bid, pid),
            )
            conn.execute("INSERT INTO tags (name) VALUES (?)", (nfd_tag,))
            tid = conn.execute("SELECT last_insert_rowid()").fetchone()[0]
            conn.execute(
                "INSERT INTO books_tags_link (book, tag) VALUES (?, ?)", (bid, tid)
            )
            conn.execute(
                "INSERT INTO comments (book, text) VALUES (?, ?)", (bid, nfd_comment)
            )

        code_a, out_a, _ = self.run_verb(
            [
                "fix",
                "--key",
                "fix_normalize_fields",
                "--ids",
                str(bid),
                "--format",
                "json",
            ],
            apply=True,
        )
        self.assertEqual(code_a, 0)
        payload = json.loads(out_a)
        self.assertTrue(payload["applied"])
        nfc_title = unicodedata.normalize("NFC", nfd_title)
        with db_connect(self.scratch) as conn:
            got_title = conn.execute(
                "SELECT title FROM books WHERE id = ?", (bid,)
            ).fetchone()[0]
            got_author = conn.execute(
                "SELECT a.name FROM books_authors_link bl JOIN authors a ON a.id = bl.author WHERE bl.book = ?",
                (bid,),
            ).fetchone()[0]
            got_pub = conn.execute(
                "SELECT p.name FROM books_publishers_link bl JOIN publishers p ON p.id = bl.publisher WHERE bl.book = ?",
                (bid,),
            ).fetchone()[0]
            got_tag = conn.execute(
                "SELECT t.name FROM books_tags_link bl JOIN tags t ON t.id = bl.tag WHERE bl.book = ?",
                (bid,),
            ).fetchone()[0]
            got_comment = conn.execute(
                "SELECT text FROM comments WHERE book = ?", (bid,)
            ).fetchone()[0]
        self.assertEqual(got_title, nfc_title)
        self.assertEqual(payload["deferred"], [])
        self.assertEqual(got_author, nfc_author)
        self.assertEqual(got_pub, nfc_pub)
        self.assertEqual(got_tag, nfc_tag)
        self.assertEqual(got_comment, nfc_comment)

    def _shared_entity_rows(self) -> list[tuple]:
        with db_connect(self.scratch) as conn:
            return conn.execute(
                "SELECT b.id, t.name, s.name, b.series_index, t.id, s.id "
                "FROM books AS b "
                "JOIN books_tags_link AS bt ON bt.book = b.id "
                "JOIN tags AS t ON t.id = bt.tag "
                "JOIN books_series_link AS bs ON bs.book = b.id "
                "JOIN series AS s ON s.id = bs.series "
                "ORDER BY b.id"
            ).fetchall()

    def _check_shared_entity_normalization(self, scope: list[str]) -> None:
        nfc = "Café"
        nfd = unicodedata.normalize("NFD", nfc)
        clear_scratch(self.scratch)
        with db_connect(self.scratch) as conn:
            conn.executemany(
                "INSERT INTO books (id, title, path, uuid, series_index) "
                "VALUES (?, ?, ?, ?, ?)",
                [(1, "Selected", "one", "u1", 2.5), (2, "Other", "two", "u2", 7.25)],
            )
            conn.execute("INSERT INTO tags (id, name) VALUES (1, ?)", (nfd,))
            conn.execute("INSERT INTO series (id, name) VALUES (1, ?)", (nfd,))
            conn.execute(
                "INSERT INTO books_tags_link (book, tag) VALUES (1, 1), (2, 1)"
            )
            conn.execute(
                "INSERT INTO books_series_link (book, series) VALUES (1, 1), (2, 1)"
            )
        before = self._shared_entity_rows()
        argv = ["fix", "--key", "fix_normalize_fields", "--format", "json", *scope]
        code, out, err = self.run_verb(argv)
        self.assertEqual(code, 0, (out, err))
        self.assertEqual(json.loads(out)["action_count"], 2)
        self.assertEqual(self._shared_entity_rows(), before)

        code, out, err = self.run_verb(argv, apply=True)
        self.assertEqual(code, 0, (out, err))
        self.assertTrue(json.loads(out)["applied"])
        selected, other = self._shared_entity_rows()
        self.assertEqual(selected[:4], (1, nfc, nfc, 2.5))
        if scope:
            self.assertEqual(other, before[1])
        else:
            self.assertEqual(other[:4], (2, nfc, nfc, 7.25))

    def test_normalization_limits_shared_entities_to_ids(self) -> None:
        self._check_shared_entity_normalization(["--ids", "1"])

    def test_normalization_limits_shared_entities_to_search_results(self) -> None:
        self._check_shared_entity_normalization(["--search", "title:=Selected"])

    def test_normalization_of_shared_entities_defaults_to_whole_library(self) -> None:
        self._check_shared_entity_normalization([])

    def test_normalization_updates_custom_text_and_preserves_series_index(self) -> None:
        from cquarry.write import WritableCalibreDB

        bid = self._seed_author("Author")
        other = self._seed_author("Unselected")
        nfc = "Café"
        nfd = unicodedata.normalize("NFD", nfc)
        ensure_custom_column_schema(self.scratch)
        with contextlib.closing(WritableCalibreDB(str(self.scratch))) as db:
            db.create_custom_column("subtitle", "Subtitle", "text")
            for label in ("cycle", "zero", "readonly"):
                db.create_custom_column(label, label.title(), "series")
                db.set_custom_column(bid, label, nfd)
            db.set_custom_column(other, "cycle", nfd)
            db.set_custom_column(bid, "#subtitle", nfd)
            db.set_custom_series_index(bid, "#cycle", 8.25)
            db.set_custom_series_index(bid, "#zero", 0.0)
            db.set_custom_series_index(other, "#cycle", 3.5)
            # A comments column is real direct storage (no entity row to
            # rename), so it exercises the per-book gated write fallback.
            db.create_custom_column("plain", "Plain", "comments")
            db.set_custom_column(bid, "plain", nfd)
        with db_connect(self.scratch) as conn:
            conn.execute(
                "UPDATE custom_columns SET editable = 0 WHERE label = 'readonly'"
            )

        code, out, err = self.run_verb(
            [
                "fix",
                "--key",
                "fix_normalize_fields",
                "--ids",
                str(bid),
                "--format",
                "json",
            ],
            apply=True,
        )
        self.assertEqual(code, 0, (out, err))
        db = self._context(False).db
        self.assertEqual(db.field(bid, "#subtitle"), nfc)
        self.assertEqual(db.field(bid, "#cycle_index"), 8.25)
        self.assertEqual(db.field(bid, "#cycle"), nfc)
        self.assertEqual(db.field(bid, "#zero"), nfc)
        self.assertEqual(db.field(bid, "#zero_index"), 0.0)
        self.assertEqual(db.field(other, "#cycle"), nfd)
        self.assertEqual(db.field(other, "#cycle_index"), 3.5)
        self.assertEqual(db.field(bid, "#readonly"), nfd)
        self.assertEqual(db.field(bid, "#plain"), nfc)
        self.assertIn("#readonly", " ".join(json.loads(out)["deferred"]))

    def test_normalization_renames_multi_valued_text_items(self) -> None:
        from cquarry.write import WritableCalibreDB

        bid = self._seed_author("Author")
        other = self._seed_author("Unselected")
        nfc = "Épopée"
        nfd = unicodedata.normalize("NFD", nfc)
        with contextlib.closing(WritableCalibreDB(str(self.scratch))) as db:
            db.create_custom_column("subjects", "Subjects", "text", is_multiple=True)
            db.set_custom_column(bid, "subjects", [nfd, "plain"])
            db.set_custom_column(other, "subjects", [nfd])
        code, out, err = self.run_verb(
            [
                "fix",
                "--key",
                "fix_normalize_fields",
                "--ids",
                str(bid),
                "--format",
                "json",
            ],
            apply=True,
        )
        self.assertEqual(code, 0, (out, err))
        db = self._context(False).db
        got = db.field(bid, "#subjects")
        self.assertIn(nfc, got)
        self.assertIn("plain", got)
        self.assertNotIn(nfd, got)
        self.assertIn(nfd, db.field(other, "#subjects"))

    def test_normalization_never_splits_a_value_with_a_comma(self) -> None:
        # cquarry 3.19.0 splits a renamed value by default (#246).
        from cquarry.write import WritableCalibreDB

        bid = self._seed_author("Author")
        nfc = "Épopée, moderne"
        nfd = unicodedata.normalize("NFD", nfc)
        with contextlib.closing(WritableCalibreDB(str(self.scratch))) as db:
            column = db.create_custom_column(
                "subjects", "Subjects", "text", is_multiple=True
            )
            db.set_custom_column(bid, "subjects", ["placeholder"])
            db.add_tag(bid, nfd)
        with db_connect(self.scratch) as conn:
            conn.execute(f"UPDATE custom_column_{column} SET value = ?", (nfd,))
        code, out, err = self.run_verb(
            ["fix", "--key", "fix_normalize_fields", "--ids", str(bid)], apply=True
        )
        self.assertEqual(code, 0, (out, err))
        with db_connect(self.scratch) as conn:
            tags = conn.execute(
                "SELECT t.name FROM tags t JOIN books_tags_link l ON l.tag = t.id"
                " WHERE l.book = ?",
                (bid,),
            ).fetchall()
            values = conn.execute(
                f"SELECT value FROM custom_column_{column}"
            ).fetchall()
        self.assertEqual(tags, [(nfc,)])
        self.assertEqual(values, [(nfc,)])

    def _seed_notes_sidecar(self, doc):
        """Seed a live tags entity and an NFD note for it in a minimal
        .calnotes sidecar; returns (notes_db_path, item_id). The minimal
        schema serves the stdlib-read paths only (planning and preview);
        the real dispatch tier seeds through Calibre itself."""
        with db_connect(self.scratch) as conn:
            conn.execute("INSERT INTO tags (name) VALUES ('Notes Tag')")
            item = conn.execute(
                "SELECT id FROM tags WHERE name = 'Notes Tag'"
            ).fetchone()[0]
        sidecar = self.scratch.parent / ".calnotes"
        sidecar.mkdir(exist_ok=True)
        notes_db = sidecar / "notes.db"
        with db_connect(notes_db) as conn:
            conn.execute(
                "CREATE TABLE IF NOT EXISTS notes"
                " (id INTEGER PRIMARY KEY, colname TEXT NOT NULL,"
                " item INTEGER NOT NULL, doc TEXT NOT NULL)"
            )
            conn.execute(
                "INSERT INTO notes (colname, item, doc) VALUES ('tags', ?, ?)",
                (item, doc),
            )
        return notes_db, item

    def test_fix_normalize_notes_dry_run_plans_nfc_rewrites(self) -> None:
        nfd_doc = unicodedata.normalize("NFD", "Na\u00efve reading notes")
        db_path, item = self._seed_notes_sidecar(nfd_doc)
        code, out, err = self.run_verb(
            ["fix", "--key", "fix_normalize_notes", "--format", "json"]
        )
        self.assertEqual(code, 0, err)
        payload = json.loads(out)
        self.assertFalse(payload["applied"])
        self.assertTrue(payload["dry_run"])
        self.assertEqual(payload["action_count"], 1)
        self.assertIn(f"tags[{item}]", payload["actions"][0])
        with db_connect(db_path) as conn:
            got = conn.execute(
                "SELECT doc FROM notes WHERE item = ?", (item,)
            ).fetchone()[0]
        self.assertEqual(got, nfd_doc)

    def test_fix_normalize_notes_reports_a_snapshot_refusal(self) -> None:
        # The engine raises this for a linked sidecar or a failed read, and
        # it is not a ValueError (#239).
        from cquarry.writenotes import NotesSnapshotError

        for apply in (False, True):
            with (
                self.subTest(apply=apply),
                mock.patch(
                    "cquarry.writenotes.NotesWriter.plan_notes",
                    side_effect=NotesSnapshotError("Linked path is not allowed"),
                ),
                mock.patch(
                    "cquarry_cli.plugins.gates.WriteGate.apply_notes"
                ) as dispatch,
            ):
                result = self.run_verb(
                    ["fix", "--key", "fix_normalize_notes", "--format", "json"],
                    apply=apply,
                )
                self.assertEqual(result, (2, "", "ERROR: Linked path is not allowed\n"))
                dispatch.assert_not_called()

    def test_fix_normalize_notes_without_a_sidecar_is_a_noop(self) -> None:
        code, out, err = self.run_verb(
            ["fix", "--key", "fix_normalize_notes", "--format", "json"]
        )
        self.assertEqual(code, 0, err)
        payload = json.loads(out)
        self.assertEqual(payload["action_count"], 0)
        self.assertFalse(payload["applied"])

    @unittest.skipUnless(
        shutil.which("calibre-debug")
        and shutil.which("calibredb")
        and not _REAL_CALIBRE_RUNNING(),
        "the live notes tier needs an installed, closed Calibre",
    )
    def test_fix_normalize_notes_applies_through_the_notes_gate(self) -> None:
        # The notes dispatch needs a library Calibre itself accepts
        # (set_notes_for refuses the synthetic scratch shape), so this
        # tier builds a real calibredb library, seeds the note through
        # Calibre's own API, corrupts the doc to NFD, and runs the verb.
        nfd_doc = unicodedata.normalize("NFD", "Na\u00efve reading notes")
        nfc_doc = unicodedata.normalize("NFC", nfd_doc)
        real_lib = self.tmp / "reallib"
        real_lib.mkdir()
        book = self.tmp / "one.txt"
        book.write_text("One content\n", encoding="utf-8")
        subprocess.run(
            [
                shutil.which("calibredb"),
                "--with-library",
                str(real_lib),
                "add",
                "--title",
                "One",
                "--authors",
                "Alpha One",
                "--tags",
                "Notes Tag",
                str(book),
            ],
            check=True,
            capture_output=True,
            timeout=600,
        )
        self.scratch = real_lib / "metadata.db"
        with db_connect(self.scratch) as conn:
            item = conn.execute(
                "SELECT id FROM tags WHERE name = 'Notes Tag'"
            ).fetchone()[0]
        bootstrap = self.tmp / "seed_notes.py"
        bootstrap.write_text(
            "from calibre.library import db\n"
            f"cache = db({str(real_lib)!r}).new_api\n"
            f"cache.set_notes_for('tags', {item}, {nfd_doc!r})\n"
            "print('seeded')\n",
            encoding="utf-8",
        )
        subprocess.run(
            [shutil.which("calibre-debug"), "-e", str(bootstrap)],
            check=True,
            capture_output=True,
            timeout=600,
        )
        notes_db = real_lib / ".calnotes" / "notes.db"
        code, out, err = self.run_verb(
            ["fix", "--key", "fix_normalize_notes", "--format", "json"], apply=True
        )
        self.assertEqual(code, 0, err)
        self.assertTrue(json.loads(out)["applied"])
        with db_connect(notes_db) as conn:
            got = conn.execute(
                "SELECT doc FROM notes WHERE colname = 'tags' AND item = ?",
                (item,),
            ).fetchone()[0]
        self.assertEqual(got, nfc_doc)

    def test_check_fix_book_paths_dry_run_then_repairs_the_catalogued_file(
        self,
    ) -> None:
        bid = self._seed_author("Bronte| Anne")
        old_rel = f"Old Author/Old Title ({bid})"
        old_dir = self.scratch.parent / old_rel
        old_dir.mkdir(parents=True)
        old_file = old_dir / "Old Title.epub"
        old_file.write_bytes(b"book payload")
        with db_connect(self.scratch) as conn:
            conn.execute("UPDATE books SET path = ? WHERE id = ?", (old_rel, bid))
            conn.execute(
                "INSERT INTO data (book, format, uncompressed_size, name)"
                " VALUES (?, 'EPUB', 12, 'Old Title')",
                (bid,),
            )
        argv = [
            "fix",
            "--key",
            "check_fix_book_paths",
            "--ids",
            str(bid),
            "--format",
            "json",
        ]

        rc, stdout, err = self.run_verb(argv, apply=False)
        self.assertEqual(rc, 0, err)
        dry = json.loads(stdout)
        expected = f"Bronte, Anne/B ({bid})"
        self.assertTrue(any(expected in line for line in dry["plan_lines"]))
        self.assertEqual(dry["action_count"], 1)
        self.assertEqual(dry["deferred"], [])
        self.assertTrue(old_file.exists())
        self.assertFalse(list(self.backup_dir.glob("metadata-*.db")))

        gate_type = type(self._context(False).plan)
        with mock.patch.object(
            gate_type,
            "plan_update_path",
            autospec=True,
            side_effect=gate_type.plan_update_path,
        ) as plan:
            rc, stdout, err = self.run_verb(argv, apply=True)
        self.assertEqual(rc, 0, err)
        self.assertTrue(json.loads(stdout)["applied"])
        self.assertEqual(plan.call_args.args[1:], (bid,))
        self.assertEqual(plan.call_args.kwargs, {"quiet": True})
        self.assertTrue(list(self.backup_dir.glob("metadata-*.db")))
        self.assertFalse(old_dir.exists())
        with db_connect(self.scratch) as conn:
            self.assertEqual(
                conn.execute("SELECT path FROM books WHERE id = ?", (bid,)).fetchone(),
                (expected,),
            )
            stem = conn.execute(
                "SELECT name FROM data WHERE book = ?", (bid,)
            ).fetchone()[0]
        self.assertEqual(stem, "B - Bronte, Anne")
        self.assertEqual(
            (self.scratch.parent / expected / f"{stem}.epub").read_bytes(),
            b"book payload",
        )

        rc, stdout, err = self.run_verb(argv, apply=True)
        self.assertEqual(rc, 0, err)
        self.assertEqual(json.loads(stdout)["action_count"], 0)

    def test_fix_swap_first_author_polarity_and_french_title_sort(self) -> None:
        with db_connect(self.scratch) as conn:
            conn.execute(
                "INSERT INTO books (title, sort, author_sort, path, uuid)"
                " VALUES ('Le Petit Prince', 'WRONG', 'WRONG', 'p_fr2', 'u_fr2')"
            )
            bid = conn.execute("SELECT last_insert_rowid()").fetchone()[0]
            conn.execute("INSERT OR IGNORE INTO languages (lang_code) VALUES ('fra')")
            lid = conn.execute(
                "SELECT id FROM languages WHERE lang_code = 'fra'"
            ).fetchone()[0]
            conn.execute(
                "INSERT INTO books_languages_link (book, lang_code) VALUES (?, ?)",
                (bid, lid),
            )
            for name in ("Alice Smith", "Jones, Bob"):
                conn.execute("INSERT INTO authors (name) VALUES (?)", (name,))
                aid = conn.execute("SELECT last_insert_rowid()").fetchone()[0]
                conn.execute(
                    "INSERT INTO books_authors_link (book, author) VALUES (?, ?)",
                    (bid, aid),
                )

        code_s, _out_s, _ = self.run_verb(
            ["fix", "--key", "fix_swap_author_names", "--ids", str(bid)], apply=True
        )
        code_t, _out_t, _ = self.run_verb(
            ["fix", "--key", "fix_title_sort", "--ids", str(bid)], apply=True
        )
        self.assertEqual(code_s, 0)
        self.assertEqual(code_t, 0)
        with db_connect(self.scratch) as conn:
            authors = [
                r[0]
                for r in conn.execute(
                    "SELECT a.name FROM books_authors_link bl JOIN authors a ON a.id = bl.author"
                    " WHERE bl.book = ? ORDER BY bl.id",
                    (bid,),
                ).fetchall()
            ]
            sort_val = conn.execute(
                "SELECT sort FROM books WHERE id = ?", (bid,)
            ).fetchone()[0]
        # First author had no comma -> target_with_comma=True -> second author stays comma form
        self.assertEqual(
            [a.replace("|", ",") for a in authors], ["Smith, Alice", "Jones, Bob"]
        )
        self.assertEqual(sort_val, "Petit Prince, Le")

    def test_search_history_records_valid_patterns_once_and_caps_at_ten(self) -> None:
        for pattern in [*(f"term{i}" for i in range(11)), "term3"]:
            code, out, err = self.run_verb(
                ["search-epub", "--pattern", pattern, "--ids", "999"]
            )
            self.assertEqual(code, 0, (out, err))
        self.assertEqual(self.run_verb(["search-epub", "--pattern", "["])[0], 2)
        report = self.tmp / "history.json"
        code, out, err = self.run_verb(
            ["search-epub", "--history", "--format", "json", "--output", str(report)]
        )
        self.assertEqual((code, out, err), (0, "", ""))
        patterns = json.loads(report.read_text())["history"]
        self.assertEqual(
            patterns,
            [
                "term3",
                "term10",
                "term9",
                "term8",
                "term7",
                "term6",
                "term5",
                "term4",
                "term2",
                "term1",
            ],
        )
        ctx = self._context(False)
        self.assertEqual(
            json.loads((ctx.cache_dir() / "search_history.json").read_text()), patterns
        )
        self.assertEqual(ctx.load_config(), {})

    def test_legacy_exclusion_reads_and_removes_via_stable_library_key(self) -> None:
        book_id = self._seed_author("Author")
        with db_connect(self.scratch) as conn:
            conn.execute("UPDATE library_id SET uuid = 'stable-library'")
        ctx = self._context(False)
        check = "check_cover_no_cover"
        legacy = str(self.scratch.resolve())
        ctx.save_config(
            {"libraries": {legacy: {"exclusionsByCheck": {check: [book_id]}}}}
        )
        argv = [
            "check",
            "--family",
            "covers",
            "--ids",
            str(book_id),
            "--format",
            "json",
        ]
        code, out, err = self.run_verb(argv)
        self.assertEqual(code, 0, (out, err))
        self.assertEqual(json.loads(out)["results"], {})
        self.assertEqual(set(ctx.load_config()["libraries"]), {legacy})
        code, out, err = self.run_verb(
            ["exclude", "--check", check, "--remove", str(book_id)]
        )
        self.assertEqual(code, 0, (out, err))
        self.assertEqual(
            ctx.load_config()["libraries"]["stable-library"]["exclusionsByCheck"][
                check
            ],
            [],
        )
        code, out, err = self.run_verb(argv)
        self.assertEqual(code, 1, (out, err))
        self.assertEqual(json.loads(out)["results"][check], [book_id])

    def test_strict_cli_rejects_typos_and_json_on_search_and_exclude(self) -> None:
        for argv in (
            ["check", "--bogus"],
            ["check", "--search", "  "],
            ["check", "--ids", ""],
            ["check", "--family", "covers", "--cover-size", "50", "--cover-op", "eq"],
            ["fix", "--key", "fix_title_sort", "--bogus"],
            ["search-epub", "--pattern", "hi", "--scope", "notascope"],
            ["search-epub", "--pattern", "hi", "--search", ""],
            ["search-epub", "--pattern", "hi", "--ids", ""],
            ["exclude", "--bogus"],
            ["exclude", "--list", "--add", "1", "--check", "check_title_case"],
            ["exclude", "--check", "check_not_a_real_check", "--add", "1"],
            ["exclude", "--check", "check_missing_tags", "--add", "1"],
        ):
            code, _out, err = self.run_verb(argv)
            self.assertEqual(code, 2, argv)
            self.assertTrue(err.strip())

        code_c, out_c, err = self.run_verb(
            ["check", "--family", "covers", "--ids", "999999", "--format", "json"]
        )
        self.assertEqual(code_c, 0, err)
        self.assertEqual(json.loads(out_c)["results"], {})

        code_s, out_s, _ = self.run_verb(
            ["search-epub", "--pattern", "hi", "--format", "json"]
        )
        self.assertEqual(code_s, 0)
        self.assertIn("flagged", json.loads(out_s))

        code_e, out_e, _ = self.run_verb(
            [
                "exclude",
                "--check",
                "check_title_case",
                "--add",
                "1",
                "--format",
                "json",
            ]
        )
        self.assertEqual(code_e, 0)
        self.assertTrue(json.loads(out_e)["added"])


class TestFixCorrectnessWave(TestFixAndSearch):
    """The v0.27.0 fix-correctness wave (#158): malformed MOBI tables
    refuse at staging instead of exploding at apply, padded built-in
    series/tags ride the per-book gated write, and the ASCII
    approximation strips the boundary space a dropped glyph leaves."""

    def _seed_mobi(self, payload: bytes, sub: str) -> int:
        bid = self._seed_author("Mobi Author")
        d = self.scratch.parent / sub
        d.mkdir(parents=True, exist_ok=True)
        mpath = d / "Book.mobi"
        mpath.write_bytes(payload)
        with db_connect(self.scratch) as conn:
            conn.execute("UPDATE books SET path = ? WHERE id = ?", (sub, bid))
            conn.execute(
                "INSERT INTO data (book, format, uncompressed_size, name)"
                " VALUES (?, 'MOBI', ?, 'Book')",
                (bid, len(payload)),
            )
            conn.execute(
                "INSERT INTO identifiers (book, type, val) VALUES (?, 'amazon', 'B00AMAZON1')",
                (bid,),
            )
        return bid

    def test_mobi_asin_malformed_table_refuses_at_staging(self) -> None:
        import struct

        initial = bytearray(_make_mobi([(501, b"PDOC")], extra_records=[b"BODY-REC"]))
        # A valid record 0 with a record offset past the file end: the
        # shape that used to pass dry run and explode at apply (#158).
        struct.pack_into(">I", initial, 86, 999999)
        payload = bytes(initial)
        bid = self._seed_mobi(payload, "mobi_bad")
        code_d, out_d, _ = self.run_verb(
            ["fix", "--key", "fix_mobi_asin", "--ids", f"{bid}", "--format", "json"],
            apply=False,
        )
        self.assertEqual(code_d, 0)
        self.assertEqual(json.loads(out_d)["action_count"], 0)
        code_a, out_a, err_a = self.run_verb(
            ["fix", "--key", "fix_mobi_asin", "--ids", f"{bid}", "--format", "json"],
            apply=True,
        )
        self.assertNotIn("Traceback", err_a)
        self.assertEqual(code_a, 0)
        self.assertEqual(json.loads(out_a)["action_count"], 0)
        self.assertEqual(
            (self.scratch.parent / "mobi_bad" / "Book.mobi").read_bytes(), payload
        )

    def test_normalize_padded_series_rides_the_per_book_write(self) -> None:
        bid = self._seed_author("Series Author")
        nfd_padded = " \u0043\u0061\u0066\u0065\u0301 "
        with db_connect(self.scratch) as conn:
            conn.execute("INSERT INTO series (name) VALUES (?)", (nfd_padded,))
            sid = conn.execute("SELECT last_insert_rowid()").fetchone()[0]
            conn.execute(
                "INSERT INTO books_series_link (book, series) VALUES (?, ?)",
                (bid, sid),
            )
            conn.execute("UPDATE books SET series_index = 2.0 WHERE id = ?", (bid,))
        code_d, out_d, _ = self.run_verb(
            [
                "fix",
                "--key",
                "fix_normalize_fields",
                "--ids",
                f"{bid}",
                "--format",
                "json",
            ],
            apply=False,
        )
        self.assertEqual(code_d, 0)
        actions = json.loads(out_d)["actions"]
        self.assertTrue(
            any(a.startswith(f"set series on book {bid}") for a in actions),
            actions,
        )
        code_a, _out, err_a = self.run_verb(
            [
                "fix",
                "--key",
                "fix_normalize_fields",
                "--ids",
                f"{bid}",
                "--format",
                "json",
            ],
            apply=True,
        )
        self.assertNotIn("Traceback", err_a)
        self.assertEqual(code_a, 0)
        with db_connect(self.scratch) as conn:
            name, index = conn.execute(
                "SELECT s.name, b.series_index FROM books b "
                "JOIN books_series_link l ON l.book = b.id "
                "JOIN series s ON s.id = l.series WHERE b.id = ?",
                (bid,),
            ).fetchone()
        self.assertEqual(name, "Caf\u00e9")
        self.assertEqual(index, 2.0)

    def test_normalize_padded_tags_ride_one_per_book_write(self) -> None:
        bid = self._seed_author("Tag Author")
        nfd_padded = " \u0043\u0061\u0066\u0065\u0301 "
        with db_connect(self.scratch) as conn:
            for tag in (nfd_padded, "sci-fi"):
                conn.execute("INSERT INTO tags (name) VALUES (?)", (tag,))
                tid = conn.execute("SELECT last_insert_rowid()").fetchone()[0]
                conn.execute(
                    "INSERT INTO books_tags_link (book, tag) VALUES (?, ?)",
                    (bid, tid),
                )
        code_d, out_d, _ = self.run_verb(
            [
                "fix",
                "--key",
                "fix_normalize_fields",
                "--ids",
                f"{bid}",
                "--format",
                "json",
            ],
            apply=False,
        )
        self.assertEqual(code_d, 0)
        actions = json.loads(out_d)["actions"]
        self.assertTrue(
            any(a.startswith(f"set tags on book {bid}") for a in actions),
            actions,
        )
        code_a, _out, err_a = self.run_verb(
            [
                "fix",
                "--key",
                "fix_normalize_fields",
                "--ids",
                f"{bid}",
                "--format",
                "json",
            ],
            apply=True,
        )
        self.assertNotIn("Traceback", err_a)
        self.assertEqual(code_a, 0)
        with db_connect(self.scratch) as conn:
            tags = [
                r[0]
                for r in conn.execute(
                    "SELECT t.name FROM books_tags_link l "
                    "JOIN tags t ON t.id = l.tag WHERE l.book = ? ORDER BY t.name",
                    (bid,),
                )
            ]
        self.assertEqual(tags, ["Caf\u00e9", "sci-fi"])

    def test_ascii_authors_strips_dropped_glyph_space(self) -> None:
        bid = self._seed_author("Ren\u00e9 \u738b")
        code_d, out_d, _ = self.run_verb(
            [
                "fix",
                "--key",
                "fix_ascii_authors",
                "--ids",
                f"{bid}",
                "--format",
                "json",
            ],
            apply=False,
        )
        self.assertEqual(code_d, 0)
        self.assertIn("['Rene']", out_d)
        code_a, _out, err_a = self.run_verb(
            [
                "fix",
                "--key",
                "fix_ascii_authors",
                "--ids",
                f"{bid}",
                "--format",
                "json",
            ],
            apply=True,
        )
        self.assertNotIn("Traceback", err_a)
        self.assertEqual(code_a, 0)
        with db_connect(self.scratch) as conn:
            (name,) = conn.execute(
                "SELECT a.name FROM books_authors_link l "
                "JOIN authors a ON a.id = l.author WHERE l.book = ?",
                (bid,),
            ).fetchone()
        self.assertEqual(name, "Rene")


class TestCliCorrectnessWave(PluginTestCase):
    """The v0.27.1 CLI-correctness wave (#159): cover thresholds demand
    their arguments, no-op exclusions leave config.json untouched, a
    failed --output never leaves a written --json file behind, and a
    query-only guide reference does not flag the package itself."""

    PLUGIN_NAME = "quality_check"

    def _seed_author(self, name) -> int:
        with db_connect(self.scratch) as conn:
            conn.execute("INSERT INTO books (title, path, uuid) VALUES ('B', 'p', 'u')")
            bid = conn.execute("SELECT last_insert_rowid()").fetchone()[0]
            conn.execute("INSERT INTO authors (name) VALUES (?)", (name,))
            aid = conn.execute("SELECT last_insert_rowid()").fetchone()[0]
            conn.execute(
                "INSERT INTO books_authors_link (book, author) VALUES (?, ?)",
                (bid, aid),
            )
        return bid

    def test_cover_thresholds_demand_their_arguments(self) -> None:
        bid = self._seed_author("Cover Author")
        cases = (
            [
                "check",
                "--family",
                "covers",
                "--cover-mode",
                "dimensions",
                "--cover-op",
                "eq",
                "--ids",
                f"{bid}",
            ],
            [
                "check",
                "--family",
                "covers",
                "--cover-mode",
                "size",
                "--ids",
                f"{bid}",
            ],
            ["check", "--max-tags", "-1", "--ids", f"{bid}"],
        )
        for argv in cases:
            code, _out, err = self.run_verb(argv, apply=False)
            self.assertEqual(code, 2, argv)
            self.assertIn("ERROR", err)

    def test_cover_thresholds_reject_nonfinite_values(self) -> None:
        for flag in ("--cover-size", "--cover-aspect", "--cover-tolerance"):
            for value in ("nan", "inf", "-inf"):
                with self.subTest(flag=flag, value=value):
                    argv = ["check", "--family", "covers", f"{flag}={value}"]
                    if flag == "--cover-tolerance":
                        argv += ["--cover-aspect", "0.66"]
                    code, out, err = self.run_verb(argv)
                    self.assertEqual((code, out), (2, ""), err)
                    self.assertIn(flag, err)
                    self.assertIn("finite", err)

    def test_cover_aspect_needs_a_positive_ratio_but_allows_zero_tolerance(
        self,
    ) -> None:
        bid = self._seed_author("Cover Author")
        for options, expected in (
            (["--cover-aspect", "0"], 2),
            (["--cover-mode", "aspect", "--cover-aspect", "0"], 2),
            (["--cover-aspect", "0.66", "--cover-tolerance", "-0.1"], 2),
            (["--cover-mode", "aspect"], 0),
            (["--cover-aspect", "0.66", "--cover-tolerance", "0"], 0),
            (["--cover-size", "0.5"], 0),
        ):
            with self.subTest(options=options):
                code, _out, err = self.run_verb(
                    ["check", "--family", "covers", "--ids", str(bid), *options]
                )
                self.assertEqual(code, expected, err)
                if expected == 2:
                    self.assertIn(options[-2], err)

    def test_cover_aspect_validates_before_report_and_matches_exact_ratio(self) -> None:
        bid = self._seed_author("Cover Author")
        with db_connect(self.scratch) as conn:
            (path,) = conn.execute(
                "SELECT path FROM books WHERE id = ?", (bid,)
            ).fetchone()
        folder = self.scratch.parent / path
        folder.mkdir(parents=True, exist_ok=True)
        (folder / "cover.jpg").write_bytes(_make_jpeg_with_large_exif(200, 400))
        report = self.tmp / "aspect.json"
        for family in ("all", "covers"):
            with self.subTest(family=family):
                code, out, err = self.run_verb(
                    [
                        "check",
                        "--family",
                        family,
                        "--ids",
                        str(bid),
                        "--cover-aspect",
                        "0",
                        "--json",
                        str(report),
                    ]
                )
                self.assertEqual((code, out), (2, ""), err)
                self.assertIn("--cover-aspect", err)
                self.assertFalse(report.exists())
        for ratio, expected in (("0.5", 1), ("0.51", 0)):
            with self.subTest(ratio=ratio):
                code, out, err = self.run_verb(
                    [
                        "check",
                        "--family",
                        "covers",
                        "--ids",
                        str(bid),
                        "--cover-aspect",
                        ratio,
                        "--cover-tolerance",
                        "0",
                        "--cover-op",
                        "eq",
                        "--format",
                        "json",
                    ]
                )
                self.assertEqual(code, expected, err)
                self.assertEqual(
                    json.loads(out)["results"].get("check_cover_aspect", []),
                    [bid] if expected else [],
                )

    def test_exclude_noop_leaves_config_untouched(self) -> None:
        import os

        home = Path(os.environ["CQUARRY_PLUGIN_HOME"])
        code, _out, _err = self.run_verb(
            [
                "exclude",
                "--check",
                "check_title_case",
                "--remove",
                "999",
                "--format",
                "json",
            ],
            apply=False,
        )
        self.assertEqual(code, 0)
        self.assertFalse((home / "config.json").exists())
        code, out, _err = self.run_verb(
            [
                "exclude",
                "--check",
                "check_title_case",
                "--add",
                "7",
                "--format",
                "json",
            ],
            apply=False,
        )
        self.assertEqual(code, 0)
        self.assertTrue(json.loads(out)["added"])
        config = home / "config" / "quality_check" / "config.json"
        first = config.read_bytes()
        code, out, _err = self.run_verb(
            [
                "exclude",
                "--check",
                "check_title_case",
                "--add",
                "7",
                "--format",
                "json",
            ],
            apply=False,
        )
        self.assertEqual(code, 0)
        self.assertFalse(json.loads(out)["added"])
        self.assertEqual(config.read_bytes(), first)

    def test_check_output_preflight_gates_the_json(self) -> None:
        bid = self._seed_author("Report Author")
        # Outside the library root: scratch.parent IS the library root
        # (scratch is the db path), so the reports live one level up.
        outdir = self.scratch.parent.parent / "outdir"
        outdir.mkdir(parents=True, exist_ok=True)
        json_path = self.scratch.parent.parent / "ok.json"
        code, _out, err = self.run_verb(
            [
                "check",
                "--ids",
                f"{bid}",
                "--json",
                str(json_path),
                "--output",
                str(outdir),
            ],
            apply=False,
        )
        self.assertEqual(code, 2)
        self.assertIn("got directory", err)
        self.assertFalse(json_path.exists())

    def test_guide_query_only_href_is_not_broken(self) -> None:
        from types import SimpleNamespace

        from quality_check.checks_epub import check_guide_broken_links

        book = SimpleNamespace(
            drm=False,
            opf_name="content.opf",
            guide=[("text", "?q=1")],
            manifest_hrefs={"x": "content.opf"},
        )
        self.assertFalse(check_guide_broken_links(book))

    def test_cover_float_options_reject_nan_and_inf(self) -> None:
        # nan slips past every ordering comparison and inf is a limit no
        # cover has; both are usage errors, not silent no-op checks (#222).
        for flag, value in (
            ("--cover-size", "nan"),
            ("--cover-size", "inf"),
            ("--cover-aspect", "nan"),
            ("--cover-tolerance", "inf"),
        ):
            with self.subTest(flag=flag, value=value):
                err = io.StringIO()
                with contextlib.redirect_stderr(err):
                    code = run_plugin_verb(
                        self.manifest(),
                        self.make_context(apply=False),
                        ["check", flag, value, "--ids", "1"],
                    )
                self.assertEqual(code, 2)
                self.assertIn("finite", err.getvalue())


if __name__ == "__main__":
    unittest.main()
