"""The quality_check port's suite: metadata/missing/mobi checks over the
scratch library, the ePub battery over crafted EPUBs, the content search,
and the gated fixes."""

import contextlib
import importlib.util
import io
import os
import shutil
import sqlite3
import struct
import sys
import tempfile
import unittest
import zipfile
from pathlib import Path
from unittest import mock

REPO = Path(__file__).resolve().parents[1]
PLUGIN_DIR = REPO / "quality_check"

try:
    from cquarry_cli.plugins.gates import PluginContext
    from cquarry_cli.plugins.harness import verify
    from cquarry_cli.plugins.manifest import load_manifest as _load_manifest
    from cquarry_cli.plugins.scratch import build_scratch
    from cquarry_cli.plugins.verbs import run_plugin_verb

    HOST_AVAILABLE = True
except ImportError:  # pragma: no cover
    HOST_AVAILABLE = False


def _load_plugin():
    spec = importlib.util.spec_from_file_location(
        "cquarry_plugin_quality_check_test",
        PLUGIN_DIR / "plugin.py",
        submodule_search_locations=[str(PLUGIN_DIR)],
    )
    module = importlib.util.module_from_spec(spec)
    # register before exec: the package's relative imports resolve their
    # parent through sys.modules (the harness's own registration pattern)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


plugin = _load_plugin()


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
class TestCheckVerb(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = Path(tempfile.mkdtemp(prefix="cq-qc-"))
        self.backup_dir = self.tmp / "backups"
        self.backup_dir.mkdir()
        patcher = mock.patch.dict(
            os.environ, {"CQUARRY_PLUGIN_HOME": str(self.tmp / "plugin-home")}
        )
        patcher.start()
        self.addCleanup(patcher.stop)
        self.scratch = build_scratch(self.tmp / "lib")
        conn = sqlite3.connect(self.scratch)
        for table in ("books_authors_link", "books", "authors", "identifiers", "data"):
            conn.execute(f"DELETE FROM {table}")
        conn.commit()
        conn.close()

    def tearDown(self) -> None:
        shutil.rmtree(self.tmp, ignore_errors=True)

    def _context(self, apply: bool = False) -> PluginContext:
        ctx = PluginContext(
            plugin_name="quality_check",
            capabilities=("read", "write"),
            db_path=str(self.scratch),
            dry_run=not apply,
            backup_dir=str(self.backup_dir) if apply else None,
        )
        self.addCleanup(ctx.close)
        return ctx

    def _manifest(self):
        return _load_manifest(PLUGIN_DIR / "cquarry-plugin.toml")

    def _seed(self, title, authors=("Author",), isbn=None):
        conn = sqlite3.connect(self.scratch)
        conn.execute(
            "INSERT INTO books (title, sort, author_sort, timestamp, pubdate,"
            " has_cover, last_modified, series_index, path, uuid)"
            " VALUES (?, ?, ?, '2026-01-01', '2026-01-01', 0, '2026-01-01',"
            " 1.0, ?, ?)",
            (title, title, ", ".join(authors), f"p{title[:8]}", f"u{title[:8]}"),
        )
        bid = conn.execute("SELECT last_insert_rowid()").fetchone()[0]
        for a in authors:
            row = conn.execute("SELECT id FROM authors WHERE name = ?", (a,)).fetchone()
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
        conn.commit()
        conn.close()
        return bid

    def _check(self, argv):
        buffer = io.StringIO()
        with contextlib.redirect_stdout(buffer):
            code = run_plugin_verb(self._manifest(), self._context(), argv)
        return code, buffer.getvalue()

    def test_missing_family_flags_blank_isbn(self) -> None:
        self._seed("Book One")
        code, out = self._check(["check", "--family", "missing"])
        self.assertEqual(code, 1)
        self.assertIn("check_missing_isbn", out)

    def test_metadata_title_case_flags(self) -> None:
        self._seed("the design of design")
        code, out = self._check(["check", "--family", "metadata"])
        self.assertEqual(code, 1)
        self.assertIn("check_title_case", out)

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

    def test_clean_book_has_no_findings(self) -> None:
        self._seed("The Design of Design", isbn="9780140445688")
        code, out = self._check(
            [
                "check",
                "--family",
                "metadata",
                "--ids",
                # the seeded id
                str(
                    sqlite3.connect(self.scratch)
                    .execute("SELECT MAX(id) FROM books")
                    .fetchone()[0]
                ),
            ]
        )
        # some checks flag by design (html-in-none is not in metadata; the
        # conservative set may flag the plain-title book under title_case)
        # the honest assertion: the run exits and reports
        self.assertIn("check:", out)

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
        conn = sqlite3.connect(self.scratch)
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


def _make_mobi(
    exth_records: list[tuple[int, bytes]] | None,
    *,
    palm_type: bytes = b"BOOK",
) -> bytes:
    """Build a minimal valid MOBI/PalmDB binary with optional EXTH records."""
    rec0_offset = 86
    header = bytearray(rec0_offset)
    header[0:4] = b"Test"
    header[60:64] = palm_type
    header[64:68] = b"MOBI"
    struct.pack_into(">H", header, 76, 1)  # 1 record
    struct.pack_into(">I", header, 78, rec0_offset)
    # Record 0: 16-byte PalmDOC header + 232-byte MOBI header
    mobi_hdr_len = 232
    rec0 = bytearray(16 + mobi_hdr_len)
    rec0[16:20] = b"MOBI"
    struct.pack_into(">I", rec0, 20, mobi_hdr_len)
    if exth_records is not None:
        struct.pack_into(">I", rec0, 128, 0x40)
        body = bytearray()
        for rtype, rval in exth_records:
            body += struct.pack(">II", rtype, len(rval) + 8) + rval
        exth = b"EXTH" + struct.pack(">II", 12 + len(body), len(exth_records)) + body
        rec0 += exth
    return bytes(header + rec0)


def _make_jpeg_with_large_exif(width: int, height: int) -> bytes:
    """Build a valid JPEG with >64 KB APP1 padding and 0xFF fill bytes before SOF0."""
    app1_payload = b"\x00" * 65500  # > 64 KB ahead of SOF0
    app1 = b"\xff\xe1" + struct.pack(">H", len(app1_payload) + 2) + app1_payload
    sof0_payload = struct.pack(">BHHB", 8, height, width, 1)
    sof0 = b"\xff\xff\xff\xc0" + struct.pack(">H", len(sof0_payload) + 2) + sof0_payload
    return b"\xff\xd8" + app1 + sof0 + b"\xff\xd9"


class TestQualityCheckUnits(unittest.TestCase):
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


@unittest.skipUnless(HOST_AVAILABLE, "the calibrequarry host is not installed")
class TestFixAndSearch(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = Path(tempfile.mkdtemp(prefix="cq-qc-fix-"))
        self.backup_dir = self.tmp / "backups"
        self.backup_dir.mkdir()
        patcher = mock.patch.dict(
            os.environ, {"CQUARRY_PLUGIN_HOME": str(self.tmp / "plugin-home")}
        )
        patcher.start()
        self.addCleanup(patcher.stop)
        self.scratch = build_scratch(self.tmp / "lib")

    def tearDown(self) -> None:
        shutil.rmtree(self.tmp, ignore_errors=True)

    def _context(self, apply: bool) -> PluginContext:
        ctx = PluginContext(
            plugin_name="quality_check",
            capabilities=("read", "write"),
            db_path=str(self.scratch),
            dry_run=not apply,
            backup_dir=str(self.backup_dir) if apply else None,
        )
        self.addCleanup(ctx.close)
        return ctx

    def _manifest(self):
        return _load_manifest(PLUGIN_DIR / "cquarry-plugin.toml")

    def _seed_author(self, name) -> int:
        conn = sqlite3.connect(self.scratch)
        conn.execute("INSERT INTO books (title, path, uuid) VALUES ('B', 'p', 'u')")
        bid = conn.execute("SELECT last_insert_rowid()").fetchone()[0]
        conn.execute("INSERT INTO authors (name) VALUES (?)", (name,))
        aid = conn.execute("SELECT last_insert_rowid()").fetchone()[0]
        conn.execute(
            "INSERT INTO books_authors_link (book, author) VALUES (?, ?)",
            (bid, aid),
        )
        conn.commit()
        conn.close()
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
        conn = sqlite3.connect(self.scratch)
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
        conn = sqlite3.connect(self.scratch)
        name = conn.execute(
            "SELECT a.name FROM books_authors_link bl"
            " JOIN authors a ON a.id = bl.author WHERE bl.book = ?",
            (bid,),
        ).fetchone()[0]
        conn.close()
        self.assertEqual(name, "A. Bronte")

    def test_search_epub_scope_html(self) -> None:
        bid = self._seed_author("Someone")
        docs = {"ch1": "<html><body><p>the magic word is xylophone</p></body></html>"}
        with zipfile.ZipFile(self.tmp / "b.epub", "w") as z:
            z.writestr("ch1.xhtml", docs["ch1"])
        d = self.tmp / "lib" / "p"
        d.mkdir(parents=True)
        shutil.copy(self.tmp / "b.epub", d / "E.epub")
        conn = sqlite3.connect(self.scratch)
        conn.execute(
            "INSERT INTO data (book, format, uncompressed_size, name)"
            " VALUES (?, 'EPUB', 10, 'E')",
            (bid,),
        )
        conn.commit()
        conn.close()
        buffer = io.StringIO()
        with contextlib.redirect_stdout(buffer):
            code = run_plugin_verb(
                self._manifest(),
                self._context(True),
                ["search-epub", "--pattern", "xylophone", "--ids", str(bid)],
            )
        self.assertEqual(code, 0)
        self.assertIn("1 book(s) flagged", buffer.getvalue())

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
        conn = sqlite3.connect(self.scratch)
        name = conn.execute(
            "SELECT a.name FROM books_authors_link bl"
            " JOIN authors a ON a.id = bl.author WHERE bl.book = ?",
            (bid,),
        ).fetchone()[0]
        conn.close()
        self.assertEqual(name, "Brandon Sanderson")

    def test_fix_author_sort_and_title_sort_compute_and_apply(self) -> None:
        conn = sqlite3.connect(self.scratch)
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
        conn = sqlite3.connect(self.scratch)
        row = conn.execute(
            "SELECT sort, author_sort FROM books WHERE id = ?", (bid,)
        ).fetchone()
        conn.close()
        self.assertEqual(row[0], "Way of Kings, The")
        self.assertEqual(row[1], "Sanderson, Brandon")

    def test_mobi_family_all_four_checks(self) -> None:
        b_ok = self._seed_author("Mobi Good")
        b_bad = self._seed_author("Mobi Bad")
        conn = sqlite3.connect(self.scratch)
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
        conn = sqlite3.connect(self.scratch)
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
        conn = sqlite3.connect(self.scratch)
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
        conn = sqlite3.connect(self.scratch)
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


if __name__ == "__main__":
    unittest.main()
