"""Host-loaded coverage for the companion curation tools."""

import json
import zipfile
from subprocess import CompletedProcess
from unittest import mock

from tests._harness import PluginTestCase, db_connect, load_plugin


class TestCurationPlugins(PluginTestCase):
    def run_scan(self, name, *args):
        return self.run_verb(
            ["scan", *map(str, args)], plugin_name=name, capabilities=("read",)
        )

    def put_format(self, book_id, extension, build):
        with db_connect(self.scratch) as con:
            relative = con.execute(
                "SELECT path FROM books WHERE id = ?", (book_id,)
            ).fetchone()[0]
            path = self.scratch.parent / relative / f"fixture.{extension}"
            path.parent.mkdir(parents=True, exist_ok=True)
            build(path)
            con.execute(
                "INSERT INTO data(book, format, name, uncompressed_size) VALUES (?, ?, ?, ?)",
                (book_id, extension.upper(), "fixture", path.stat().st_size),
            )

    def test_cover_aspect_reports_a_square_cover(self):
        from struct import pack

        with db_connect(self.scratch) as con:
            con.execute("UPDATE books SET has_cover = 1 WHERE id = 1")
            relative = con.execute("SELECT path FROM books WHERE id = 1").fetchone()[0]
        cover = self.scratch.parent / relative / "cover.jpg"
        cover.parent.mkdir(parents=True, exist_ok=True)
        cover.write_bytes(b"\x89PNG\r\n\x1a\n" + pack(">I4sII", 13, b"IHDR", 100, 100))
        rc, out, err = self.run_scan(
            "audit_cover_aspect", "--ids", "1", "--format", "json"
        )
        self.assertEqual(rc, 1, err)
        self.assertEqual(json.loads(out)["findings"][0]["class"], "cover_aspect_wide")

    def test_cover_empty_selection_emits_json(self):
        rc, out, err = self.run_scan(
            "audit_cover_aspect", "--search", "id:999999", "--format", "json"
        )
        self.assertEqual(rc, 0, err)
        self.assertEqual(json.loads(out), {"findings": [], "checked": 0, "skipped": 0})

    def test_conversion_profiles_report_the_blob_size(self):
        with db_connect(self.scratch) as con:
            con.execute(
                "CREATE TABLE conversion_options (book INTEGER, format TEXT, data BLOB)"
            )
            con.execute(
                "INSERT INTO conversion_options(format, book, data) VALUES ('PIPE', 1, ?)",
                (b"recipe",),
            )
        rc, out, err = self.run_scan("conversion_overrides", "--quiet")
        self.assertEqual(rc, 1, err)
        self.assertEqual(out.strip(), "1")
        rc, out, err = self.run_scan("conversion_overrides")
        self.assertEqual(rc, 1, err)
        self.assertIn("6 bytes", out)

    def test_comments_census_detects_defects_and_guards_report_path(self):
        with db_connect(self.scratch) as con:
            con.execute("INSERT INTO comments(book, text) VALUES (1, '<p>**bad**</p>')")
        report = self.tmp / "comments.json"
        rc, out, err = self.run_scan("comments_census", "--id", "1", "--json", report)
        self.assertEqual(rc, 1, err)
        self.assertIn("markdown_bold", out)
        self.assertEqual(json.loads(report.read_text())["books_with_findings"], 1)
        before = self.scratch.read_bytes()
        rc, _, err = self.run_scan("comments_census", "--json", self.scratch)
        self.assertEqual(rc, 2, err)
        self.assertEqual(self.scratch.read_bytes(), before)

    def test_content_duplicates_fingerprints_claimed_formats(self):
        text = " ".join(f"word{number}" for number in range(600))
        for book in (1, 2):
            self.put_format(
                book, "txt", lambda path: path.write_text(text, encoding="utf-8")
            )
        rc, out, err = self.run_scan("content_duplicates", "--format", "json")
        self.assertEqual(rc, 1, err)
        report = json.loads(out)
        self.assertEqual(report["scanned"], 2)
        self.assertEqual(report["clusters"][0]["class"], "near_duplicate")

    def test_audit_isbn_reads_an_epub_body(self):
        def build(path):
            with zipfile.ZipFile(path, "w") as book:
                book.writestr("text.xhtml", "<p>ISBN: 978-0-14-044568-8</p>")

        self.put_format(1, "epub", build)
        with db_connect(self.scratch) as con:
            con.execute(
                "INSERT OR REPLACE INTO identifiers(book, type, val) VALUES (1, 'isbn', '9780140445688')"
            )
        rc, out, err = self.run_scan("audit_isbns", "--id", "1", "--format", "json")
        self.assertEqual(rc, 0, err)
        self.assertEqual(json.loads(out)[0]["verdict"], "CONFIRMED")

    def test_isbn_audit_distinguishes_claims_from_citations(self):
        classify = load_plugin("audit_isbns").classify
        stored, other, third = "9780140445688", "9780195019193", "9780804429573"
        for printed, claimed, expected in (
            ([stored], [], "CONFIRMED"),
            ([other], [], "NO_ISBN_PRINTED"),
            ([other], [other], "MISMATCH"),
            ([other, third], [other, third], "AMBIGUOUS"),
        ):
            with self.subTest(printed=printed, claimed=claimed):
                self.assertEqual(classify(stored, printed, 2, claimed), expected)

    def test_truncation_without_a_page_row_is_clean(self):
        rc, out, err = self.run_scan("audit_truncation", "--format", "json")
        self.assertEqual(rc, 0, err)
        self.assertEqual(json.loads(out), {"findings": [], "checked": 0, "skipped": 0})

    def test_truncation_cross_checks_pdf_and_stale_page_metadata(self):
        self.put_format(1, "pdf", lambda path: path.write_bytes(b"%PDF-1.4"))
        with db_connect(self.scratch) as con:
            con.execute(
                "CREATE TABLE IF NOT EXISTS books_pages_link "
                "(book INTEGER PRIMARY KEY, pages INTEGER, algorithm TEXT,"
                " format TEXT, format_size INTEGER, timestamp TEXT, needs_scan INTEGER)"
            )
            con.execute(
                "INSERT OR REPLACE INTO books_pages_link "
                "(book, pages, format, format_size, needs_scan) VALUES (1, 12, 'PDF', 8, 1)"
            )
        result = CompletedProcess(["pdfinfo"], 0, stdout="Pages: 4\n")
        with mock.patch("subprocess.run", return_value=result) as run:
            rc, out, err = self.run_scan("audit_truncation", "--format", "json")
        self.assertEqual(rc, 1, err)
        self.assertEqual(run.call_args.args[0][0], "pdfinfo")
        self.assertEqual(
            [finding["class"] for finding in json.loads(out)["findings"]],
            ["page_count_mismatch", "stale_plugin_data"],
        )

    def test_spot_check_writes_reports_and_review_ids(self):
        report = self.tmp / "report.tsv"
        bundle = self.tmp / "bundle.txt"
        prefix = self.tmp / "review"
        rc, out, err = self.run_scan(
            "spot_check",
            "--n",
            1,
            "--seed",
            0,
            "--review",
            "--report",
            report,
            "--bundle",
            bundle,
            "--review-prefix",
            prefix,
        )
        self.assertEqual(rc, 0, err)
        self.assertTrue(report.read_text().startswith("id\tflags\ttitle\n"))
        self.assertIn("Scratch", bundle.read_text())
        self.assertIn((self.tmp / "review.001.ids").read_text().strip(), {"1", "2"})
        before = self.scratch.read_bytes()
        rc, _, err = self.run_scan(
            "spot_check", "--n", 0, "--report", self.scratch, "--bundle", bundle
        )
        self.assertEqual(rc, 2, err)
        self.assertEqual(self.scratch.read_bytes(), before)
