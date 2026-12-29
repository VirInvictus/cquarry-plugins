"""The extract_isbn port's suite: scanner units, window walks, and the
end-to-end verb through the host's WriteGate.

The PDF window logic is unit-tested against a mocked spawn; one live class
runs the real poppler over a crafted 20-page PDF (skipped on CI, which has
no poppler: the house skipUnless convention). The end-to-end tests run the
loaded plugin through the host's harness against a scratch library (the
host is a declared test dependency; ci.yml installs it).
"""

import contextlib
import io
import json
import shutil
import subprocess
import tempfile
import unittest
import warnings
import zipfile
from pathlib import Path
from unittest import mock

from tests._harness import (
    ENGINE_AVAILABLE,
    HOST_AVAILABLE,
    REPO,
    PluginTestCase,
    db_connect,
    load_plugin,
    run_plugin_verb,
    verify,
    write_epub_fixture,
)

PLUGIN_DIR = REPO / "extract_isbn"
PDF_TOOLS = bool(shutil.which("pdftotext") and shutil.which("pdfinfo"))
plugin = load_plugin("extract_isbn")

CONTAINER = """<?xml version="1.0"?>
<container version="1.0" xmlns="urn:oasis:names:tc:opendocument:xmlns:container">
  <rootfiles><rootfile full-path="content.opf" media-type="application/oebps-package+xml"/></rootfiles>
</container>
"""


def _opf(doc_count: int) -> str:
    items = "\n".join(
        f'<item id="d{i}" href="doc{i}.xhtml" media-type="application/xhtml+xml"/>'
        for i in range(1, doc_count + 1)
    )
    spine = "\n".join(f'<itemref idref="d{i}"/>' for i in range(1, doc_count + 1))
    return (
        '<?xml version="1.0"?>'
        '<package xmlns="http://www.idpf.org/2007/opf" version="2.0" unique-identifier="id">'
        f"<metadata/><manifest>{items}</manifest><spine>{spine}</spine></package>"
    )


def _make_epub(path: Path, docs: list[str]) -> None:
    with zipfile.ZipFile(path, "w") as z:
        z.writestr("mimetype", "application/epub+zip")
        z.writestr("META-INF/container.xml", CONTAINER)
        z.writestr("content.opf", _opf(len(docs)))
        for i, doc in enumerate(docs, 1):
            z.writestr(f"doc{i}.xhtml", doc)


def _make_pdf(path: Path, page_count: int, text_by_page: dict[int, str]) -> None:
    """A minimal single-font PDF; enough for poppler to extract Tj text."""
    objects: list[bytes] = []
    kids = " ".join(f"{3 + i} 0 R" for i in range(page_count))
    objects.append(b"<< /Type /Catalog /Pages 2 0 R >>")
    objects.append(f"<< /Type /Pages /Kids [{kids}] /Count {page_count} >>".encode())
    for i in range(page_count):
        objects.append(
            f"<< /Type /Page /Parent 2 0 R /Contents {3 + page_count + i} 0 R "
            "/Resources << /Font << /F1 "
            f"{3 + page_count * 2} 0 R >> >> >>".encode()
        )
    for i in range(page_count):
        text = text_by_page.get(i + 1, "")
        stream = f"BT /F1 12 Tf 72 720 Td ({text}) Tj ET".encode()
        objects.append(
            b"<< /Length "
            + str(len(stream)).encode()
            + b" >>\nstream\n"
            + stream
            + b"\nendstream"
        )
    objects.append(b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>")
    out = bytearray(b"%PDF-1.4\n")
    offsets: list[int] = []
    for idx, obj in enumerate(objects, 1):
        offsets.append(len(out))
        out += f"{idx} 0 obj\n".encode() + obj + b"\nendobj\n"
    xref_pos = len(out)
    out += f"xref\n0 {len(objects) + 1}\n".encode()
    out += b"0000000000 65535 f \n"
    for off in offsets:
        out += f"{off:010d} 00000 n \n".encode()
    out += (
        f"trailer\n<< /Size {len(objects) + 1} /Root 1 0 R >>\n"
        f"startxref\n{xref_pos}\n%%EOF\n"
    ).encode()
    path.write_bytes(bytes(out))


GOOD_13 = "9780140445688"
OTHER_13 = "9780195019193"


class TestSource(unittest.TestCase):
    def test_plugin_source_emits_no_syntax_warning(self) -> None:
        source = (PLUGIN_DIR / "plugin.py").read_text(encoding="utf-8")
        with warnings.catch_warnings(record=True) as caught:
            warnings.simplefilter("always", SyntaxWarning)
            compile(source, str(PLUGIN_DIR / "plugin.py"), "exec")
        self.assertEqual(caught, [])


@unittest.skipUnless(ENGINE_AVAILABLE, "the cquarry engine is not installed")
class TestScanner(unittest.TestCase):
    def test_labelled_dashed_13_found(self) -> None:
        isbn = plugin.scan_texts(
            ["Copyright page: ISBN 978-0-14-044568-8 printed here."]
        )
        self.assertEqual(isbn, GOOD_13)

    def test_isbn13_prefix_label_stripped(self) -> None:
        isbn = plugin.scan_texts(["ISBN-13 978-0-14-044568-8"])
        self.assertEqual(isbn, GOOD_13)

    def test_valid_10_with_x_check_found(self) -> None:
        isbn = plugin.scan_texts(["ISBN 0-8044-2957-X"])
        self.assertEqual(isbn, "080442957X")

    def test_valid_10_with_lowercase_x_check_found(self) -> None:
        isbn = plugin.scan_texts(["ISBN 0-8044-2957-x"])
        self.assertEqual(isbn, "080442957X")

    def test_unicode_dash_separators_matched(self) -> None:
        isbn = plugin.scan_texts(["ISBN 978\u20130\u201314\u2013044568\u20138"])
        self.assertEqual(isbn, GOOD_13)

    def test_ocr_dashes_are_accepted_and_dummy_isbn_is_ignored(self):
        for dash in ("\u2010", "\u2011", "\u2012", "\u2212"):
            with self.subTest(dash=dash):
                self.assertEqual(
                    plugin.scan_texts(
                        [f"ISBN{dash}13 " + "978-0-14-044568-8".replace("-", dash)]
                    ),
                    GOOD_13,
                )
        self.assertIsNone(plugin.scan_texts(["Example digits: 0123456789"]))

    def test_10_form_of_the_13_found(self) -> None:
        isbn = plugin.scan_texts(["ISBN 0-14-044568-4"])
        self.assertEqual(isbn, "0140445684")

    def test_invalid_checksum_rejected(self) -> None:
        self.assertIsNone(plugin.scan_texts(["ISBN 978-0-14-044568-7"]))

    def test_prefix_gate_rejects_unknown_13(self) -> None:
        # 9800000000007 carries a valid checksum but the 980 prefix is not
        # in the default set.
        self.assertIsNone(
            plugin.scan_texts(["ISBN 980-0-000-000-000-7".replace("-", "")])
        )

    def test_prefix_extension_accepts(self) -> None:
        isbn = plugin.scan_texts(
            ["ISBN 9800000000007"], prefixes=("977", "978", "979", "980")
        )
        self.assertEqual(isbn, "9800000000007")

    def test_10_has_no_prefix_gate(self) -> None:
        # A checksum-valid 10-form whose 978-cross is fine but whose own
        # leading digits are nothing special.
        isbn = plugin.scan_texts(["ISBN 0-14-044568-4"])
        self.assertEqual(isbn, "0140445684")

    def test_first_13_preferred_over_10(self) -> None:
        text = "ISBN 0-14-044568-4 and ISBN 978-0-14-044568-8"
        self.assertEqual(plugin.scan_texts([text]), GOOD_13)

    def test_rear_direction_scans_backwards(self) -> None:
        text = "tail 978-0-19-501919-3 head " + GOOD_13
        # forward: the first valid match in text order wins; backward: the
        # last one (the reversed evaluation order fills the list first).
        self.assertEqual(plugin.scan_texts([text], forward=True), OTHER_13)
        self.assertEqual(plugin.scan_texts([text], forward=False), GOOD_13)

    def test_style_blocks_stripped(self) -> None:
        text = "<style>.x { content: 'ISBN 978-0-14-044568-8'; }</style><p>nothing</p>"
        self.assertIsNone(plugin.scan_texts([text]))


@unittest.skipUnless(ENGINE_AVAILABLE, "the cquarry engine is not installed")
class TestEpubSpine(unittest.TestCase):
    def test_three_doc_spine_finds_rear(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "book.epub"
            docs = [f"<html><p>chapter {i}</p></html>" for i in range(1, 4)]
            docs[2] = "<html><p>ISBN 978-0-14-044568-8</p></html>"
            _make_epub(path, docs)
            isbn, detail = plugin.scan_epub(path, plugin.DEFAULT_ISBN13_PREFIXES)
            self.assertEqual(isbn, GOOD_13)
            self.assertIn("rear file", detail)

    def test_middle_window_scanned_last(self) -> None:
        # The middle IS scanned, after front and rear fail (upstream's walk
        # order); a hit there reports the middle file.
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "book.epub"
            docs = [f"<html><p>chapter {i}</p></html>" for i in range(1, 21)]
            docs[11] = "<html><p>ISBN 978-0-14-044568-8</p></html>"  # doc 12
            _make_epub(path, docs)
            isbn, detail = plugin.scan_epub(path, plugin.DEFAULT_ISBN13_PREFIXES)
            self.assertEqual(isbn, GOOD_13)
            self.assertIn("middle file", detail)

    def test_rear_window_of_a_20_doc_spine_scanned_reversed(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "book.epub"
            docs = [f"<html><p>chapter {i}</p></html>" for i in range(1, 21)]
            docs[17] = "<html><p>ISBN 978-0-14-044568-8</p></html>"  # doc 18
            _make_epub(path, docs)
            isbn, detail = plugin.scan_epub(path, plugin.DEFAULT_ISBN13_PREFIXES)
            self.assertEqual(isbn, GOOD_13)
            self.assertIn("rear file", detail)

    def test_front_window_wins(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "book.epub"
            docs = [f"<html><p>chapter {i}</p></html>" for i in range(1, 21)]
            docs[1] = "<html><p>ISBN 978-0-14-044568-8</p></html>"  # doc 2
            _make_epub(path, docs)
            isbn, detail = plugin.scan_epub(path, plugin.DEFAULT_ISBN13_PREFIXES)
            self.assertEqual(isbn, GOOD_13)
            self.assertIn("front file", detail)

    def test_unreadable_zip_declines(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "bad.epub"
            path.write_bytes(b"not a zip")
            isbn, detail = plugin.scan_epub(path, plugin.DEFAULT_ISBN13_PREFIXES)
            self.assertIsNone(isbn)
            self.assertIn("unreadable EPUB", detail)

    def test_spine_normalizes_relative_dot_and_dotdot_hrefs(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "nested.epub"
            container = (
                '<?xml version="1.0"?>'
                '<container version="1.0" xmlns="urn:oasis:names:tc:opendocument:xmlns:container">'
                '<rootfiles><rootfile full-path="OEBPS/Sub/content.opf"'
                ' media-type="application/oebps-package+xml"/></rootfiles></container>'
            )
            opf = (
                '<?xml version="1.0"?>'
                '<package xmlns="http://www.idpf.org/2007/opf" version="2.0" unique-identifier="id">'
                "<metadata/>"
                "<manifest>"
                '<item id="d1" href="./doc1.xhtml" media-type="application/xhtml+xml"/>'
                '<item id="d2" href="../Text/doc2.xhtml" media-type="application/xhtml+xml"/>'
                "</manifest>"
                '<spine><itemref idref="d1"/><itemref idref="d2"/></spine>'
                "</package>"
            )
            with zipfile.ZipFile(path, "w") as z:
                z.writestr("mimetype", "application/epub+zip")
                z.writestr("META-INF/container.xml", container)
                z.writestr("OEBPS/Sub/content.opf", opf)
                z.writestr("OEBPS/Sub/doc1.xhtml", "<html><p>cover</p></html>")
                z.writestr(
                    "OEBPS/Text/doc2.xhtml",
                    f"<html><p>ISBN {GOOD_13}</p></html>",
                )
            isbn, detail = plugin.scan_epub(path, plugin.DEFAULT_ISBN13_PREFIXES)
            self.assertEqual(isbn, GOOD_13)
            self.assertIn("OEBPS/Text/doc2.xhtml", detail)


@unittest.skipUnless(ENGINE_AVAILABLE, "the cquarry engine is not installed")
class TestBoundedEpubReads(unittest.TestCase):
    """#170: an oversized member is bounded and named in the detail."""

    ISBN = "<p>ISBN 978-0-14-044568-8</p>"

    def _scan(self, docs, limit):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "book.epub"
            _make_epub(path, docs)
            with mock.patch.object(plugin, "MAX_TEXT_MEMBER_BYTES", limit):
                return plugin.scan_epub(path, plugin.DEFAULT_ISBN13_PREFIXES)

    def test_an_oversized_chapter_does_not_hide_an_isbn_elsewhere(self):
        big = "x" * 5000
        self.assertEqual(self._scan([big, self.ISBN], 4000)[0], "9780140445688")
        isbn, detail = self._scan([big, "<p>none</p>"], 4000)
        self.assertIsNone(isbn)
        self.assertIn("1 spine file(s) too large to scan", detail)

    def test_an_oversized_package_is_unreadable(self):
        isbn, detail = self._scan([self.ISBN], 10)
        self.assertIsNone(isbn)
        self.assertIn("unreadable EPUB: META-INF/container.xml expands to", detail)


class TestPdfWindows(unittest.TestCase):
    def test_whole_pass_at_15_pages(self) -> None:
        calls = []

        def fake_spawn(cmd, timeout=300):
            calls.append(cmd)
            if cmd[0] == "pdfinfo":
                return 0, "Pages:          15\n", ""
            return 0, "x" * 200 + f" {GOOD_13}", ""

        with mock.patch.object(plugin, "_spawn", side_effect=fake_spawn):
            isbn, detail = plugin.scan_pdf(
                Path("book.pdf"), plugin.DEFAULT_ISBN13_PREFIXES
            )
        self.assertEqual(isbn, GOOD_13)
        self.assertIn("all 15 pages", detail)
        text_call = [c for c in calls if c[0] == "pdftotext"][0]
        self.assertNotIn("-f", text_call)

    def test_two_windows_over_20_pages(self) -> None:
        calls = []

        def fake_spawn(cmd, timeout=300):
            calls.append(cmd)
            if cmd[0] == "pdfinfo":
                return 0, "Pages:          20\n", ""
            first = int(cmd[cmd.index("-f") + 1])
            if first == 16:
                return 0, "y" * 200 + f" {GOOD_13}", ""
            return 0, "x" * 200, ""

        with mock.patch.object(plugin, "_spawn", side_effect=fake_spawn):
            isbn, detail = plugin.scan_pdf(
                Path("book.pdf"), plugin.DEFAULT_ISBN13_PREFIXES
            )
        self.assertEqual(isbn, GOOD_13)
        self.assertIn("pages 16-20", detail)
        fronts = [int(c[c.index("-f") + 1]) for c in calls if c[0] == "pdftotext"]
        self.assertEqual(fronts, [1, 16])

    def test_near_empty_extraction_is_the_decline(self) -> None:
        def fake_spawn(cmd, timeout=300):
            if cmd[0] == "pdfinfo":
                return 0, "Pages:          4\n", ""
            return 0, "tiny", ""

        with mock.patch.object(plugin, "_spawn", side_effect=fake_spawn):
            isbn, detail = plugin.scan_pdf(
                Path("book.pdf"), plugin.DEFAULT_ISBN13_PREFIXES
            )
        self.assertIsNone(isbn)
        self.assertIn("empty or near-empty", detail)

    def test_page_count_failure_declines(self) -> None:
        with mock.patch.object(plugin, "_spawn", return_value=(1, "", "boom")):
            isbn, detail = plugin.scan_pdf(
                Path("book.pdf"), plugin.DEFAULT_ISBN13_PREFIXES
            )
        self.assertIsNone(isbn)
        self.assertIn("page count unavailable", detail)

    def test_front_window_near_empty_still_checks_back_window(self) -> None:
        def fake_spawn(cmd, timeout=300):
            if cmd[0] == "pdfinfo":
                return 0, "Pages:          20\n", ""
            first = int(cmd[cmd.index("-f") + 1])
            if first == 1:
                return 0, "tiny", ""
            return 0, "y" * 200 + f" {GOOD_13}", ""

        with mock.patch.object(plugin, "_spawn", side_effect=fake_spawn):
            isbn, detail = plugin.scan_pdf(
                Path("book.pdf"), plugin.DEFAULT_ISBN13_PREFIXES
            )
        self.assertEqual(isbn, GOOD_13)
        self.assertIn("pages 16-20", detail)

    def test_pdftotext_timeout_and_error_decline_cleanly(self) -> None:
        def fake_timeout(cmd, timeout=300):
            if cmd[0] == "pdfinfo":
                return 0, "Pages:          4\n", ""
            raise subprocess.TimeoutExpired(cmd, timeout)

        with mock.patch.object(plugin, "_spawn", side_effect=fake_timeout):
            isbn, detail = plugin.scan_pdf(
                Path("book.pdf"), plugin.DEFAULT_ISBN13_PREFIXES
            )
        self.assertIsNone(isbn)
        self.assertIn("pdftotext", detail)

        def fake_nonzero(cmd, timeout=300):
            if cmd[0] == "pdfinfo":
                return 0, "Pages:          4\n", ""
            return 1, "", "corrupt stream"

        with mock.patch.object(plugin, "_spawn", side_effect=fake_nonzero):
            isbn, detail = plugin.scan_pdf(
                Path("book.pdf"), plugin.DEFAULT_ISBN13_PREFIXES
            )
        self.assertIsNone(isbn)
        self.assertIn("pdftotext", detail)


@unittest.skipUnless(PDF_TOOLS, "poppler not installed")
@unittest.skipUnless(ENGINE_AVAILABLE, "the cquarry engine is not installed")
class TestPdfLive(unittest.TestCase):
    def test_rear_window_finds_page_18_of_20(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "book.pdf"
            filler = {
                i: f"chapter page {i} with running text so every window "
                f"clears the extraction floor of the scanner"
                for i in range(1, 21)
            }
            filler[18] = f"ISBN {GOOD_13}"
            _make_pdf(path, 20, filler)
            isbn, detail = plugin.scan_pdf(path, plugin.DEFAULT_ISBN13_PREFIXES)
            self.assertEqual(isbn, GOOD_13)
            self.assertIn("pages 16-20", detail)

    def test_front_window_finds_page_2_of_20(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "book.pdf"
            filler = {
                i: f"chapter page {i} with running text so every window "
                f"clears the extraction floor of the scanner"
                for i in range(1, 21)
            }
            filler[2] = f"ISBN {GOOD_13}"
            _make_pdf(path, 20, filler)
            isbn, detail = plugin.scan_pdf(path, plugin.DEFAULT_ISBN13_PREFIXES)
            self.assertEqual(isbn, GOOD_13)
            self.assertIn("pages 1-10", detail)


@unittest.skipUnless(HOST_AVAILABLE, "the calibrequarry host is not installed")
class TestVerbEndToEnd(PluginTestCase):
    PLUGIN_NAME = "extract_isbn"

    def _install_format(self, book_id: int, fmt: str, source: Path) -> None:
        with db_connect(self.scratch) as conn:
            row = conn.execute(
                "SELECT path FROM books WHERE id = ?", (book_id,)
            ).fetchone()
            conn.execute(
                "INSERT INTO data (book, format, uncompressed_size, name) VALUES (?, ?, ?, ?)",
                (book_id, fmt, source.stat().st_size, "Ebook"),
            )
        target = self.scratch.parent / row[0]
        target.mkdir(parents=True, exist_ok=True)
        shutil.copy(source, target / f"Ebook.{fmt.lower()}")

    def _context(self, dry_run: bool):
        return self.make_context(apply=not dry_run)

    def _manifest(self):
        return self.manifest()

    def test_corrupt_deflate_does_not_cancel_the_rest_of_the_scan(self):
        damaged = self.tmp / "damaged.epub"
        healthy = self.tmp / "healthy.epub"
        write_epub_fixture(damaged, f"ISBN {OTHER_13}", damaged=True)
        write_epub_fixture(healthy, f"ISBN {GOOD_13}")
        self._install_format(1, "EPUB", damaged)
        self._install_format(2, "EPUB", healthy)
        code, out, err = self.run_verb(["scan", "--format", "json"])
        self.assertEqual(code, 0, out + err)
        first, second = json.loads(out)["results"]
        self.assertIn("unreadable EPUB", first["detail"])
        self.assertEqual(second["found"], GOOD_13)

    def test_selectors_conflict_and_search_errors_are_named(self):
        for selectors, message in (
            (["--ids", "1", "--search", "id:1"], "not allowed"),
            (["--search", "("], "--search"),
        ):
            with self.subTest(selectors=selectors):
                code, _, err = self.run_verb(["scan", *selectors])
                self.assertEqual(code, 2, err)
                self.assertIn(message, err)

    def test_equivalent_isbn_is_preserved_unless_an_upgrade_is_requested(self):
        with db_connect(self.scratch) as conn:
            conn.execute(
                "UPDATE identifiers SET val = '0-14-044568-4' WHERE book = 1 AND type = 'isbn'"
            )
            conn.execute(
                "INSERT OR REPLACE INTO identifiers(book, type, val) VALUES(2, 'isbn', '0-14-044568-5')"
            )
        path = self.tmp / "printed.epub"
        _make_epub(path, [f"<p>ISBN {GOOD_13}</p>"])
        for book_id in (1, 2):
            self._install_format(book_id, "EPUB", path)

        def stored():
            with db_connect(self.scratch) as conn:
                return [
                    row[0]
                    for row in conn.execute(
                        "SELECT val FROM identifiers WHERE type = 'isbn' ORDER BY book"
                    )
                ]

        args = ["scan", "--format", "json"]
        rc, out, err = self.run_verb(args, apply=True)
        self.assertEqual(rc, 0, out + err)
        self.assertEqual(
            [row["status"] for row in json.loads(out)["results"]], ["same", "conflict"]
        )
        self.assertEqual(stored(), ["0-14-044568-4", "0-14-044568-5"])

        args.append("--upgrade-isbn10")
        rc, out, err = self.run_verb(args)
        self.assertEqual(rc, 0, out + err)
        self.assertEqual(json.loads(out)["changed_ids"], [1])
        self.assertEqual(stored(), ["0-14-044568-4", "0-14-044568-5"])

        rc, out, err = self.run_verb(args, apply=True)
        self.assertEqual(rc, 0, out + err)
        self.assertEqual(json.loads(out)["applied"], 1)
        self.assertEqual(stored(), [GOOD_13, "0-14-044568-5"])

    def test_conflict_same_and_write_classes(self) -> None:
        # First-hit-stops means one book yields one class, so the three
        # classes need three books: book 1 (stored GOOD) conflicts, book 2
        # (seeded stored GOOD) matches, book 3 (no stored isbn) would write.
        with tempfile.TemporaryDirectory() as tmp:
            other = Path(tmp) / "other.epub"
            _make_epub(other, ["<html><p>ISBN 978-0-19-501919-3</p></html>"])
            same = Path(tmp) / "same.epub"
            _make_epub(same, ["<html><p>ISBN 978-0-14-044568-8</p></html>"])
            with db_connect(self.scratch) as conn:
                conn.execute(
                    "INSERT INTO books (title, sort, author_sort, timestamp, pubdate,"
                    " has_cover, last_modified, series_index, path, uuid)"
                    " VALUES ('Scratch Three', 'Three, Scratch', 'Three, Scratch',"
                    " '2026-01-03 00:00:00+00:00', '2026-01-03 00:00:00+00:00', 0,"
                    " '2026-01-03 00:00:00+00:00', 1.0, 'Scratch Three (3)',"
                    " 'uuid-scratch-3')"
                )
                conn.execute(
                    "INSERT INTO identifiers (book, type, val) VALUES (2, 'isbn', ?)",
                    (GOOD_13,),
                )
            self._install_format(1, "EPUB", other)
            self._install_format(2, "EPUB", same)
            self._install_format(3, "EPUB", same)
            buffer = io.StringIO()
            with contextlib.redirect_stdout(buffer):
                code = run_plugin_verb(
                    self._manifest(), self._context(True), ["scan", "--ids", "1,2,3"]
                )
        self.assertEqual(code, 0)
        out = buffer.getvalue()
        self.assertIn("CONFLICT", out)
        self.assertIn("same isbn stored", out)
        self.assertIn("changed ids: 3", out)

    def test_dry_run_reports_and_apply_writes(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            fixture = Path(tmp) / "book.epub"
            _make_epub(fixture, ["<html><p>ISBN 978-0-14-044568-8</p></html>"])
            self._install_format(2, "EPUB", fixture)
            buffer = io.StringIO()
            with contextlib.redirect_stdout(buffer):
                code = run_plugin_verb(
                    self._manifest(), self._context(True), ["scan", "--ids", "2"]
                )
        self.assertEqual(code, 0)
        self.assertIn(f"found {GOOD_13}", buffer.getvalue())
        self.assertIn("changed ids: 2", buffer.getvalue())
        with db_connect(self.scratch) as conn:
            stored = conn.execute(
                "SELECT val FROM identifiers WHERE book = 2 AND type = 'isbn'"
            ).fetchone()
        self.assertIsNone(stored, "dry run must not write")

        buffer = io.StringIO()
        with contextlib.redirect_stdout(buffer):
            code = run_plugin_verb(
                self._manifest(), self._context(False), ["scan", "--ids", "2"]
            )
        self.assertEqual(code, 0)
        self.assertIn("applied 1 identifier write(s)", buffer.getvalue())
        with db_connect(self.scratch) as conn:
            stored = conn.execute(
                "SELECT val FROM identifiers WHERE book = 2 AND type = 'isbn'"
            ).fetchone()
        self.assertEqual(stored[0], GOOD_13)

    def test_no_formats_declines(self) -> None:
        buffer = io.StringIO()
        with contextlib.redirect_stdout(buffer):
            code = run_plugin_verb(
                self._manifest(), self._context(True), ["scan", "--ids", "1"]
            )
        self.assertEqual(code, 0)
        self.assertIn("no formats on the book", buffer.getvalue())

    def test_host_verify_passes_with_the_probe(self) -> None:
        report, manifest, _digest = verify(PLUGIN_DIR)
        self.assertTrue(report.ok, report.lines)
        self.assertEqual(manifest.name, "extract_isbn")
        self.assertTrue(
            any("probe 'scan --ids 1' exited 0" in line for line in report.lines)
        )

    def test_scan_trailing_flag_returns_usage_and_help_exits_zero(self) -> None:
        err = io.StringIO()
        with contextlib.redirect_stderr(err):
            code = run_plugin_verb(
                self._manifest(), self._context(True), ["scan", "--prefixes"]
            )
        self.assertEqual(code, 2)
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            code = run_plugin_verb(
                self._manifest(), self._context(True), ["scan", "--help"]
            )
        self.assertEqual(code, 0)
        self.assertIn("--prefixes", out.getvalue())

    def test_scan_missing_file_and_deferred_detail_preservation(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            empty_epub = Path(tmp) / "empty.epub"
            _make_epub(empty_epub, ["<html><p>no isbn at all</p></html>"])
            self._install_format(1, "EPUB", empty_epub)
            self._install_format(1, "MOBI", empty_epub)
            # Book 2 has a catalogued EPUB whose file is missing on disk.
            self._install_format(2, "EPUB", empty_epub)
            ctx = self._context(True)
            ctx.format_paths(2)["EPUB"].unlink()
            buf = io.StringIO()
            with contextlib.redirect_stdout(buf):
                code = run_plugin_verb(
                    self._manifest(), self._context(True), ["scan", "--ids", "1,2"]
                )
        self.assertEqual(code, 0)
        out = buf.getvalue()
        self.assertIn("no isbn in the first", out)
        self.assertIn("file missing on disk", out)

    def test_scan_nonzero_apply_does_not_print_applied(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            fixture = Path(tmp) / "book.epub"
            _make_epub(fixture, [f"<html><p>ISBN {GOOD_13}</p></html>"])
            self._install_format(2, "EPUB", fixture)
            ctx = self._context(False)
            buf = io.StringIO()
            with (
                mock.patch.object(type(ctx.write), "apply", return_value=1),
                contextlib.redirect_stdout(buf),
            ):
                code = run_plugin_verb(self._manifest(), ctx, ["scan", "--ids", "2"])
        self.assertEqual(code, 1)
        self.assertNotIn("applied ", buf.getvalue())

    def test_scan_export_refusal_precedes_apply(self) -> None:
        fixture = self.tmp / "book.epub"
        _make_epub(fixture, [f"<html><p>ISBN {GOOD_13}</p></html>"])
        self._install_format(2, "EPUB", fixture)
        bad_directory = self.tmp / "report-dir"
        bad_directory.mkdir()
        for destination in (self.scratch, bad_directory):
            with self.subTest(destination=destination):
                code, out, err = self.run_verb(
                    [
                        "scan",
                        "--ids",
                        "2",
                        "--format",
                        "json",
                        "--output",
                        str(destination),
                    ],
                    apply=True,
                )
                self.assertEqual((code, out), (2, ""))
                self.assertIn("output", err)
                with db_connect(self.scratch) as conn:
                    row = conn.execute(
                        "SELECT val FROM identifiers WHERE book = 2 AND type = 'isbn'"
                    ).fetchone()
                self.assertIsNone(row)

    def test_scan_reports_use_file_or_pager(self) -> None:
        report = self.tmp / "scan.txt"
        code, out, err = self.run_verb(["scan", "--ids", "1", "--output", str(report)])
        self.assertEqual((code, out, err), (0, "", ""))
        self.assertIn("summary:", report.read_text())
        ctx = self._context(True)
        with mock.patch.object(type(ctx), "page", autospec=True) as page:
            self.assertEqual(
                self.run_verb(["scan", "--ids", "1", "--page"]), (0, "", "")
            )
        self.assertEqual(page.call_args.args[1], "extract_isbn scan")
        self.assertIn("summary:", page.call_args.args[2])
        self.assertEqual(self.run_verb(["scan", "--page", "--format", "json"])[0], 2)

    def test_scan_json_dry_run_apply_and_prefetch(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            fixture = Path(tmp) / "book.epub"
            _make_epub(fixture, [f"<html><p>ISBN {GOOD_13}</p></html>"])
            self._install_format(2, "EPUB", fixture)
            # --dry-run overrides --apply and emits pure JSON
            code, out, _err = self.run_verb(
                ["scan", "--ids", "2", "--format", "json", "--dry-run"], apply=True
            )
            self.assertEqual(code, 0)
            dry_payload = json.loads(out)
            self.assertTrue(dry_payload["dry_run"])
            self.assertEqual(dry_payload["applied"], 0)
            self.assertEqual(dry_payload["changed_ids"], [2])

            # Prefetch: no per-book get_book or get_identifiers queries
            ctx = self.make_context(apply=False)
            with (
                mock.patch.object(
                    ctx.db, "get_book", side_effect=AssertionError("N+1 get_book")
                ),
                mock.patch.object(
                    ctx.db,
                    "get_identifiers",
                    side_effect=AssertionError("N+1 get_identifiers"),
                ),
                mock.patch.object(
                    ctx.db, "get_formats", side_effect=AssertionError("N+1 get_formats")
                ),
            ):
                buf = io.StringIO()
                with contextlib.redirect_stdout(buf):
                    code_p = run_plugin_verb(
                        self.manifest(),
                        ctx,
                        ["scan", "--ids", "1,2,9999", "--format", "json"],
                    )
            self.assertEqual(code_p, 0)

            # --apply with --format json emits pure valid JSON
            code_a, out_a, _err_a = self.run_verb(
                ["scan", "--ids", "2", "--format", "json"], apply=True
            )
            self.assertEqual(code_a, 0)
            app_payload = json.loads(out_a)
            self.assertFalse(app_payload["dry_run"])
            self.assertEqual(app_payload["applied"], 1)


@unittest.skipUnless(ENGINE_AVAILABLE, "the cquarry engine is not installed")
class TestIssue164Regressions(unittest.TestCase):
    def test_url_encoded_container_and_query_hrefs_resolve(self) -> None:
        # #164.4: percent-encoded full-path declarations and ?query hrefs
        # are valid; the archive lookup wants the member names.
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "book.epub"
            opf = (
                '<?xml version="1.0"?>'
                '<package xmlns="http://www.idpf.org/2007/opf" version="2.0" unique-identifier="id">'
                "<metadata/><manifest>"
                '<item id="d1" href="ch one.xhtml" media-type="application/xhtml+xml"/>'
                '<item id="d2" href="two.xhtml?src=feed" media-type="application/xhtml+xml"/>'
                "</manifest>"
                '<spine><itemref idref="d1"/><itemref idref="d2"/></spine></package>'
            )
            container = (
                '<container version="1.0" xmlns="urn:oasis:names:tc:opendocument:xmlns:container">'
                '<rootfiles><rootfile full-path="./My%20Book/book.opf" '
                'media-type="application/oebps-package+xml"/></rootfiles></container>'
            )
            with zipfile.ZipFile(path, "w") as z:
                z.writestr("mimetype", "application/epub+zip")
                z.writestr("META-INF/container.xml", container)
                z.writestr("My Book/book.opf", opf)
                z.writestr("My Book/ch one.xhtml", "<html><p>one</p></html>")
                z.writestr("My Book/two.xhtml", f"<html><p>{GOOD_13}</p></html>")
            names = plugin._spine_paths(path)
            self.assertEqual(names, ["My Book/ch one.xhtml", "My Book/two.xhtml"])
            isbn, detail = plugin.scan_epub(path, plugin.DEFAULT_ISBN13_PREFIXES)
            self.assertEqual(isbn, GOOD_13)

    def test_rear_window_error_surfaces_after_front_text_without_isbn(self) -> None:
        # #164.3: front pages yield text but no ISBN, the rear window
        # fails; the error is the detail, not a bare "no isbn".
        def fake_spawn(cmd, timeout=300):
            if cmd[0] == "pdfinfo":
                return 0, "Pages:          20\n", ""
            first = int(cmd[cmd.index("-f") + 1])
            if first == 16:
                return 1, "", "corrupt page"
            return 0, "x" * 200, ""

        with mock.patch.object(plugin, "_spawn", side_effect=fake_spawn):
            isbn, detail = plugin.scan_pdf(
                Path("book.pdf"), plugin.DEFAULT_ISBN13_PREFIXES
            )
        self.assertIsNone(isbn)
        self.assertIn("pdftotext failed", detail)
        self.assertIn("pages 16-20", detail)


@unittest.skipUnless(ENGINE_AVAILABLE, "the cquarry engine is not installed")
class TestIssue164VerbExits(PluginTestCase):
    PLUGIN_NAME = "extract_isbn"

    def test_empty_ids_refuses_with_exit_2(self) -> None:
        # #164.1: --ids "" ran a silent zero-book scan.
        for raw in ("", " , "):
            code, out, err = self.run_verb(["scan", "--ids", raw])
            self.assertEqual(code, 2, out + err)
            self.assertIn("--ids is empty", err)

    def test_json_directory_and_bad_parent_refuse_before_scanning(self) -> None:
        # #164.2: the preflight catches a directory destination and a
        # non-directory parent before any book is scanned.
        code, out, err = self.run_verb(["scan", "--json", str(self.tmp)])
        self.assertEqual(code, 2, out + err)
        self.assertIn("directory", err)
        parent = self.tmp / "parent.txt"
        parent.write_text("not a dir")
        code, out, err = self.run_verb(["scan", "--json", str(parent / "r.json")])
        self.assertEqual(code, 2, out + err)
        self.assertIn("not a directory", err)

    def test_a_malformed_format_path_is_reported_in_text_mode(self) -> None:
        # The #160 error bucket recorded the row but the text report hid it
        # and the summary omitted it (#221).
        with db_connect(self.scratch) as conn:
            conn.execute("UPDATE books SET path = '../escape' WHERE id = 1")
            conn.execute(
                "INSERT INTO data (book, format, uncompressed_size, name) "
                "VALUES (1, 'EPUB', 100, 'Fixture')"
            )
        code, out, err = self.run_verb(["scan"], capabilities=("read",))
        self.assertEqual(code, 0, err or out)
        self.assertIn("invalid catalogued format path", out)
        self.assertRegex(out, r"summary: .*1 error")


if __name__ == "__main__":
    unittest.main()
