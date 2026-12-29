"""Host-loaded coverage for the companion curation tools."""

import contextlib
import datetime
import io
import json
import shlex
import unittest
import zipfile
from pathlib import Path
from struct import pack
from base64 import b64decode
from subprocess import CompletedProcess
from unittest import mock

from tests._harness import (
    PluginTestCase,
    build_authentic_scratch,
    db_connect,
    load_plugin,
    offline_network,
    write_epub_fixture,
)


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
        return path

    def test_cover_aspect_reports_a_square_cover(self):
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
        rc, out, err = self.run_scan("audit_cover_aspect", "--ids", "1", "--quiet")
        self.assertEqual((rc, out), (1, "1\n"), err)

        cover.write_bytes(b"\x89PNG\r\n\x1a\n" + pack(">I4sII", 13, b"IHDR", 0, 100))
        rc, out, err = self.run_scan(
            "audit_cover_aspect", "--ids", "1", "--format", "json"
        )
        self.assertEqual(rc, 0, err)
        self.assertEqual(json.loads(out), {"findings": [], "checked": 0, "skipped": 1})
        rc, out, err = self.run_scan("audit_cover_aspect", "--ids", "1", "--quiet")
        self.assertEqual((rc, out), (0, ""), err)

    def test_cover_aspect_skips_invalid_and_pathless_catalogued_covers(self):
        from cquarry.write import WritableCalibreDB

        with WritableCalibreDB(str(self.scratch)) as writer:
            pathless = writer.add_book("Pathless", ["Example"])
        cover_bytes = b"\x89PNG\r\n\x1a\n" + pack(">I4sII", 13, b"IHDR", 100, 100)
        library = self.scratch.parent
        with db_connect(self.scratch) as conn:
            valid = conn.execute("SELECT path FROM books WHERE id = 1").fetchone()[0]
            conn.execute(
                "UPDATE books SET has_cover = 1 WHERE id IN (1, 2, ?)", (pathless,)
            )
            conn.execute("UPDATE books SET path = '../other' WHERE id = 2")
            conn.execute("UPDATE books SET path = '' WHERE id = ?", (pathless,))
        for directory in (library / valid, library, self.tmp / "other"):
            directory.mkdir(parents=True, exist_ok=True)
            (directory / "cover.jpg").write_bytes(cover_bytes)

        rc, out, err = self.run_scan(
            "audit_cover_aspect", "--ids", f"1,2,{pathless}", "--format", "json"
        )
        self.assertEqual(rc, 1, out + err)
        report = json.loads(out)
        self.assertEqual((report["checked"], report["skipped"]), (1, 2))
        self.assertEqual([finding["book"] for finding in report["findings"]], [1])

    def test_jpeg_cover_checks_skip_an_image_after_a_premature_end_marker(self):
        # A valid 12 × 6 grayscale JPEG, generated for this fixture.
        jpeg = b64decode(
            "/9j/4AAQSkZJRgABAQAAAQABAAD/2wBDAAoHBwgHBgoICAgLCgoLDhgQDg0NDh0VFhEYIx8l"
            "JCIfIiEmKzcvJik0KSEiMEExNDk7Pj4+JS5ESUM8SDc9Pjv/wAALCAAGAAwBAREA/8QAFQAB"
            "AQAAAAAAAAAAAAAAAAAAAAf/xAAUEAEAAAAAAAAAAAAAAAAAAAAA/9oACAEBAAA/ALMP/9k="
        )
        premature_end = b"\xff\xd8\xff\xd9"
        with db_connect(self.scratch) as conn:
            conn.execute("UPDATE books SET has_cover = 1 WHERE id IN (1, 2)")
            paths = [
                row[0]
                for row in conn.execute(
                    "SELECT path FROM books WHERE id IN (1, 2) ORDER BY id"
                )
            ]
        for relative, cover in zip(paths, (jpeg, premature_end + jpeg), strict=True):
            directory = self.scratch.parent / relative
            directory.mkdir(parents=True, exist_ok=True)
            (directory / "cover.jpg").write_bytes(cover)

        with self.subTest(plugin="audit_cover_aspect"):
            rc, out, err = self.run_scan("audit_cover_aspect", "--format", "json")
            self.assertEqual(rc, 1, out + err)
            aspect = json.loads(out)
            self.assertEqual((aspect["checked"], aspect["skipped"]), (1, 1))
            self.assertEqual(
                [
                    (row["book"], row["width"], row["height"])
                    for row in aspect["findings"]
                ],
                [(1, 12, 6)],
            )

        with self.subTest(plugin="quality_check"):
            rc, out, err = self.run_verb(
                [
                    "check",
                    "--family",
                    "covers",
                    "--cover-mode",
                    "dimensions",
                    "--cover-op",
                    "eq",
                    "--cover-width",
                    "12",
                    "--cover-height",
                    "6",
                    "--format",
                    "json",
                ],
                plugin_name="quality_check",
                capabilities=("read",),
            )
            self.assertEqual(rc, 1, out + err)
            self.assertEqual(json.loads(out)["results"]["check_cover_dimensions"], [1])

    def test_cover_empty_selection_emits_json(self):
        rc, out, err = self.run_scan(
            "audit_cover_aspect", "--search", "id:999999", "--format", "json"
        )
        self.assertEqual(rc, 0, err)
        self.assertEqual(json.loads(out), {"findings": [], "checked": 0, "skipped": 0})

    def test_conversion_profiles_report_the_blob_size(self):
        with db_connect(self.scratch) as con:
            con.execute(
                "CREATE TABLE IF NOT EXISTS conversion_options (book INTEGER, format TEXT, data BLOB)"
            )
            con.executemany(
                "INSERT INTO conversion_options(format, book, data) VALUES (?, ?, ?)",
                [("PIPE", 2, b"recipe"), ("PIPE", 1, b"recipe"), ("PDF", 1, b"recipe")],
            )
        rc, out, err = self.run_scan("conversion_overrides", "--quiet")
        self.assertEqual(rc, 1, err)
        self.assertEqual(out, "1\n2\n")
        rc, out, err = self.run_scan("conversion_overrides")
        self.assertEqual(rc, 1, err)
        self.assertIn("6 bytes", out)
        self.assertIn("2 book(s), 3 override row(s)", out)

    def test_comments_census_detects_defects_and_guards_report_path(self):
        with db_connect(self.scratch) as con:
            con.execute("INSERT INTO comments(book, text) VALUES (1, '<p>**bad**</p>')")
        report = self.tmp / "comments.json"
        rc, out, err = self.run_scan("comments_census", "--id", "1,", "--json", report)
        self.assertEqual(rc, 1, err)
        self.assertIn("markdown_bold", out)
        self.assertEqual(json.loads(report.read_text())["books_with_findings"], 1)
        before = self.scratch.read_bytes()
        rc, out, err = self.run_scan("comments_census", "--json", self.scratch)
        self.assertEqual(rc, 2, err)
        self.assertEqual(out, "")
        self.assertEqual(self.scratch.read_bytes(), before)

    def test_comments_census_checks_prose_and_publishes_one_json_format(self):
        plugin = load_plugin("comments_census")
        text = '<p><!-- hidden -- text --><a href="https://example.test/a--b" title="a - b">Café</a></p>'
        prose_checks = {"double_hyphen", "spaced_hyphen_dash"}
        self.assertFalse(
            prose_checks & {row["kind"] for row in plugin.sweep_text(text)}
        )
        finding = "<p>Café -- a - b</p>"
        self.assertTrue(
            prose_checks <= {row["kind"] for row in plugin.sweep_text(finding)}
        )
        with db_connect(self.scratch) as con:
            con.execute("INSERT INTO comments(book, text) VALUES (1, ?)", (finding,))
        report = self.tmp / "report.json"
        rc, out, err = self.run_scan(
            "comments_census", "--format", "json", "--json", report
        )
        self.assertEqual(rc, 1, err)
        self.assertEqual(out.encode(), report.read_bytes())
        self.assertIn("Café", out)
        rc, out, err = self.run_scan("comments_census", "--json", self.tmp)
        self.assertEqual(rc, 2, err)
        self.assertEqual(out, "")

    def test_curation_machine_output_accepts_compatible_selectors(self):
        with db_connect(self.scratch) as conn:
            conn.execute(
                "INSERT INTO comments(book, text) VALUES (1, '<p>**bad**</p>'), (2, '<p>Good.</p>')"
            )
            conn.execute(
                "CREATE TABLE IF NOT EXISTS conversion_options (book INTEGER, format TEXT, data BLOB)"
            )
            conn.executemany(
                "INSERT INTO conversion_options (book, format, data) VALUES (?, 'PIPE', ?)",
                [(1, b"one"), (2, b"two")],
            )
        file = self.tmp / "report.json"
        code, out, err = self.run_scan(
            "comments_census",
            "--search",
            "id:1",
            "--quiet",
            "--format",
            "json",
            "--json",
            file,
        )
        self.assertEqual(code, 1, out + err)
        payload = json.loads(out)
        self.assertEqual(payload["scanned"], 1)
        self.assertEqual(payload["books"][0]["id"], 1)
        self.assertEqual(payload, json.loads(file.read_text()))
        code, out, err = self.run_scan(
            "comments_census", "--ids", "2", "--format", "json"
        )
        self.assertEqual(code, 0, out + err)
        self.assertEqual(json.loads(out)["scanned"], 1)
        code, out, err = self.run_scan(
            "conversion_overrides", "--search", "id:2", "--format", "json"
        )
        self.assertEqual(code, 1, out + err)
        self.assertEqual(
            json.loads(out)["overrides"],
            [{"book": 2, "format": "PIPE", "data_size": 3}],
        )
        self.assertEqual(json.loads(out)["book_count"], 1)
        code, out, err = self.run_scan("audit_isbns", "--ids", "1", "--format", "json")
        self.assertEqual(code, 0, out + err)
        self.assertEqual([row["id"] for row in json.loads(out)], [1])

    def test_census_distinguishes_prose_from_html_attributes(self):
        sweep_text = load_plugin("comments_census").sweep_text
        for text in (
            "<p>Published in SÃO PAULO.</p>",
            '<p class="desc">Clean.</p>',
            '<p><a href="https://example.com/a?b=1">Link</a></p>',
        ):
            with self.subTest(text=text):
                self.assertEqual(sweep_text(text), [])
        for text in ("Ã©", "â€™", "Â©", "�"):
            with self.subTest(text=text):
                self.assertEqual(sweep_text(f"<p>{text}</p>")[0]["kind"], "mojibake")
        self.assertEqual(sweep_text("<p>pro?le</p>")[0]["kind"], "lost_ligature")

    def test_audits_reject_invalid_thresholds(self):
        for name, args in (
            ("audit_cover_aspect", ("--low", "nan")),
            ("audit_cover_aspect", ("--low", "1", "--high", "0.5")),
            ("audit_cover_aspect", ("--high", "inf")),
            ("audit_truncation", ("--tolerance", "-0.1")),
            ("audit_truncation", ("--tolerance", "nan")),
        ):
            with self.subTest(name=name, args=args):
                rc, out, err = self.run_scan(name, *args)
                self.assertEqual((rc, out), (2, ""), err)

    def test_content_compare_reports_directional_omnibus_segment_coverage(self):
        from tests.test_extract_isbn import CONTAINER, _opf

        chapter = {
            name: " ".join(f"{name}word{i}" for i in range(300))
            for name in ("alpha", "beta", "missing", "bonus")
        }

        def build(path, names):
            with zipfile.ZipFile(path, "w") as archive:
                archive.writestr("META-INF/container.xml", CONTAINER)
                archive.writestr("content.opf", _opf(len(names)))
                for i, name in enumerate(names, 1):
                    archive.writestr(f"doc{i}.xhtml", f"<p>{chapter[name]}</p>")

        loose = self.tmp / "loose.epub"
        build(loose, ("alpha", "beta", "missing"))
        held = self.put_format(
            1, "epub", lambda path: build(path, ("beta", "alpha", "bonus"))
        )
        report = self.tmp / "compare.json"
        before = (loose.read_bytes(), held.read_bytes(), self.scratch.read_bytes())
        with offline_network():
            rc, out, err = self.run_verb(
                [
                    "compare",
                    "--file",
                    str(loose),
                    "--held",
                    "1:EPUB",
                    "--format",
                    "json",
                    "--json",
                    str(report),
                ],
                plugin_name="content_duplicates",
                capabilities=("read",),
            )
        self.assertEqual(rc, 0, err)
        self.assertEqual(report.read_text(), out)
        payload = json.loads(out)
        self.assertEqual(payload["inputs"][1]["book_id"], 1)
        self.assertEqual(payload["inputs"][0]["segments"][0]["member"], "doc1.xhtml")
        self.assertEqual({row["coverage"] for row in payload["inputs"]}, {"complete"})
        self.assertNotEqual(
            payload["inputs"][0]["sha256"], payload["inputs"][1]["sha256"]
        )
        (pair,) = payload["comparisons"]
        self.assertFalse(pair["exact_bytes"])
        self.assertAlmostEqual(pair["overlap"]["left_in_right"], 2 / 3, places=3)
        self.assertEqual(pair["missing_from_right"], [3])
        self.assertEqual(pair["extra_in_right"], [3])
        self.assertEqual(pair["reordered"], [{"left": 2, "right": 1}])
        self.assertEqual(
            [(item["left"], item["right"]) for item in pair["segments"]],
            [(1, 2), (2, 1)],
        )
        self.assertTrue(all(item["exact_normalized_text"] for item in pair["segments"]))
        self.assertEqual(
            (loose.read_bytes(), held.read_bytes(), self.scratch.read_bytes()), before
        )

    def test_content_compare_distinguishes_exact_bytes_translation_and_unknown(self):
        loose = self.tmp / "source.txt"
        same = self.tmp / "same.txt"
        translation = self.tmp / "other.txt"
        corrupt = self.tmp / "bad.epub"
        short = self.tmp / "short.txt"
        loose.write_text(" ".join(f"english{i}" for i in range(80)))
        same.write_bytes(loose.read_bytes())
        translation.write_text(" ".join(f"traducción{i}" for i in range(80)))
        corrupt.write_bytes(b"broken ZIP")
        short.write_text("a short string")
        args = ["compare", "--format", "json"]
        for item in (loose, same, translation, corrupt, short):
            args += ["--file", str(item)]
        rc, out, err = self.run_verb(
            args, plugin_name="content_duplicates", capabilities=("read",)
        )
        self.assertEqual(rc, 0, err)
        payload = json.loads(out)
        pairs = {(pair["left"], pair["right"]): pair for pair in payload["comparisons"]}
        self.assertTrue(pairs[1, 2]["exact_bytes"])
        self.assertEqual(pairs[1, 3]["overlap"]["left_in_right"], 0.0)
        self.assertEqual(pairs[1, 4]["coverage"], "unknown")
        self.assertEqual(pairs[1, 5]["left_unverified"], [1])
        self.assertEqual(pairs[1, 5]["missing_from_right"], [])

        alias = self.tmp / "alias.txt"
        alias.hardlink_to(loose)
        for opts in (
            [],
            ["--held", "1:"],
            ["--file", str(alias), "--file", str(loose)],
            ["--file", str(loose), "--file", str(same), "--json", str(alias)],
        ):
            with self.subTest(opts=opts):
                rc, _, err = self.run_verb(
                    ["compare", *opts],
                    plugin_name="content_duplicates",
                    capabilities=("read",),
                )
                self.assertEqual(rc, 2, err)
        self.assertEqual(alias.read_bytes(), loose.read_bytes())

    def test_content_compare_with_real_pdf_pages(self):
        import shutil
        from tests.test_extract_isbn import _make_pdf, _make_epub

        if not shutil.which("pdftotext"):
            self.skipTest("Poppler text extraction is unavailable")
        text = " ".join(f"{a}{b}" for a in "abc" for b in "abcdefgh")
        pdf = self.tmp / "input.pdf"
        epub = self.tmp / "input.epub"
        _make_pdf(pdf, 1, {1: text})
        _make_epub(epub, [f"<p>{text}</p>"])
        code, out, err = self.run_verb(
            ["compare", "--file", str(pdf), "--file", str(epub), "--format", "json"],
            plugin_name="content_duplicates",
            capabilities=("read",),
        )
        self.assertEqual(code, 0, err)
        report = json.loads(out)
        self.assertEqual(report["inputs"][0]["segments"][0]["page"], 1)
        self.assertTrue(
            report["comparisons"][0]["segments"][0]["exact_normalized_text"]
        )

    def run_compare(self, *args):
        return self.run_verb(
            ["compare", *map(str, args)],
            plugin_name="content_duplicates",
            capabilities=("read",),
        )

    def test_content_compare_text_output_and_quiet(self):
        left, right = self.tmp / "left.txt", self.tmp / "right.txt"
        for path in (left, right):
            path.write_text(" ".join(f"word{i}" for i in range(60)))
        rc, out, err = self.run_compare("--file", left, "--file", right)
        self.assertEqual(rc, 0, err)
        sources, summary = out.splitlines()[:2], out.splitlines()[2:]
        self.assertEqual(sources[0], f"1: {left} (TXT, complete)")
        self.assertEqual(sources[1], f"2: {right} (TXT, complete)")
        self.assertEqual(
            summary,
            [
                "1 vs 2: complete, byte-identical: True, left in right: 1.0, "
                "right in left: 1.0, 0 reordered"
            ],
        )
        rc, quiet, err = self.run_compare("--file", left, "--file", right, "--quiet")
        self.assertEqual((rc, quiet.splitlines()), (0, summary), err)

    def test_content_compare_refuses_unusable_selections(self):
        body = " ".join(f"word{i}" for i in range(60))
        held = self.put_format(1, "txt", lambda path: path.write_text(body))
        files = []
        for number in range(9):
            path = self.tmp / f"input{number}.txt"
            path.write_text(f"{body} {number}")
            files += ["--file", path]
        loose = files[:2]
        for args, reason in (
            (files, "select two through 8"),
            ((*loose, "--file", held), "use --held ID:FORMAT"),
            ((*loose, "--held", "1-TXT"), "--held requires"),
            ((*loose, "--held", "0:TXT"), "--held requires"),
            ((*loose, "--held", "1:DOCX"), "--held requires"),
            ((*loose, "--held", "1:EPUB"), "no catalogued EPUB path"),
        ):
            with self.subTest(reason=reason, args=args[2:]):
                rc, out, err = self.run_compare(*args)
                self.assertEqual((rc, out), (2, ""), err)
                self.assertIn(reason, err)

        # The engine refuses a linked format itself on newer versions; the
        # plugin's own containment check covers the rest.
        outside = self.tmp / "outside.pdf"
        outside.write_bytes(b"%PDF-1.4")
        self.put_format(2, "pdf", lambda path: path.symlink_to(outside))
        rc, out, err = self.run_compare(*loose, "--held", "2:PDF")
        self.assertEqual((rc, out), (2, ""), err)
        self.assertRegex(err, "Linked path is not allowed|outside the library")

    def test_content_compare_drops_an_input_that_changes_while_it_is_read(self):
        import sys

        plugin = load_plugin("content_duplicates")
        with self.make_context(plugin_name="content_duplicates") as context:
            plugin.register(context)
        compare = sys.modules[f"{plugin.__name__}.compare"]
        source = self.tmp / "moving.txt"
        source.write_text(" ".join(f"word{i}" for i in range(60)))
        read = compare._read_text

        def read_then_change(path):
            result = read(path)
            path.write_text("replaced")
            return result

        with mock.patch.object(compare, "_read_text", side_effect=read_then_change):
            report, data = compare._source(source, "TXT", {"kind": "loose"})
        self.assertIsNone(report["sha256"])
        self.assertEqual((report["coverage"], report["segments"]), ("unknown", []))
        self.assertIn("changed during comparison", report["reason"])
        self.assertEqual(data, [])

    def test_content_compare_reports_ambiguous_segment_matches(self):
        from tests.test_extract_isbn import _make_epub

        chapter = f"<p>{' '.join(f'word{i}' for i in range(60))}</p>"
        single, repeated = self.tmp / "single.epub", self.tmp / "repeated.epub"
        _make_epub(single, [chapter])
        _make_epub(repeated, [chapter, chapter])
        rc, out, err = self.run_compare(
            "--file", single, "--file", repeated, "--format", "json"
        )
        self.assertEqual(rc, 0, err)
        (pair,) = json.loads(out)["comparisons"]
        self.assertEqual((pair["ambiguous_left"], pair["ambiguous_right"]), ([1], []))
        rc, out, err = self.run_compare(
            "--file", repeated, "--file", single, "--format", "json"
        )
        self.assertEqual(rc, 0, err)
        (pair,) = json.loads(out)["comparisons"]
        self.assertEqual((pair["ambiguous_left"], pair["ambiguous_right"]), ([], [1]))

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

    def test_banded_simhash_candidates_match_brute_force(self):
        import random

        plugin = load_plugin("content_duplicates")
        randomizer = random.Random(526)
        values = [0, 0, (1 << 64) - 1]
        for _ in range(20):
            fingerprint = randomizer.getrandbits(64)
            values.append(fingerprint)
            for distance in (1, 3, 6, 15, 16):
                flips = sum(1 << bit for bit in randomizer.sample(range(64), distance))
                values.append(fingerprint ^ flips)
        fingerprints = dict(enumerate(values))
        for threshold in (*range(17), 64):
            with self.subTest(threshold=threshold):
                expected = {
                    (i, j)
                    for i, a in enumerate(values)
                    for j, b in enumerate(values)
                    if i < j and (a ^ b).bit_count() <= threshold
                }
                self.assertEqual(
                    plugin.hamming_candidates(fingerprints, threshold), expected
                )

    def test_content_omnibus_overlap_and_short_book(self):
        component = " ".join(f"component{i}" for i in range(900))
        bonus = " ".join(f"bonus{i}" for i in range(900))
        self.put_format(1, "txt", lambda path: path.write_text(component))
        self.put_format(2, "txt", lambda path: path.write_text(bonus + " " + component))
        code, out, err = self.run_scan(
            "content_duplicates", "--threshold", "0", "--format", "json"
        )
        self.assertEqual(code, 1, err)
        group = json.loads(out)["clusters"][0]
        self.assertEqual(
            (group["class"], group["containment"]), ("omnibus_overlap", 1.0)
        )
        plugin = load_plugin("content_duplicates")
        self.assertIsNone(plugin.simhash("very short extract")[0])

    def test_comment_census_defect_types_and_exact_duplicates(self):
        plugin = load_plugin("comments_census")
        defects = {
            row["kind"]
            for row in plugin.sweep_text("<p>foo</p> <div>word\u00adhere\u200b</div>")
        }
        self.assertTrue(
            {"body_shape", "soft_hyphen", "zero_width", "tag_debris"} <= defects
        )
        self.assertEqual(
            plugin.find_duplicates({1: "abc", 2: "abc", 3: "ABC"}), [[1, 2]]
        )

    def test_spot_check_distinguishes_missing_and_suspect_evidence(self):
        from subprocess import CompletedProcess, TimeoutExpired

        plugin = load_plugin("spot_check")
        self.assertIn("TITLE_WHITESPACE", plugin.lint_title(" padded "))
        self.assertEqual(plugin.lint_authors([]), ["AUTHOR_MISSING"])
        self.assertEqual(plugin.lint_comment("<p></p>"), ["COMMENT_MISSING"])
        pdf = self.tmp / "page.pdf"
        self.assertEqual(plugin.check_pdf(pdf), ["PDF_UNREADABLE:FileNotFoundError"])
        pdf.write_bytes(b"damaged")
        with (
            mock.patch("shutil.which", return_value="/mock/exiftool"),
            mock.patch("subprocess.run", side_effect=TimeoutExpired("exiftool", 1)),
        ):
            self.assertEqual(
                plugin.check_pdf(pdf),
                ["PDF_BAD_HEADER", "PDF_NO_EOF", "PDF_TOOL_TIMEOUT"],
            )
        with (
            mock.patch("shutil.which", return_value="/mock/djvused"),
            mock.patch(
                "subprocess.run", return_value=CompletedProcess([], 0, stdout="1")
            ),
        ):
            self.assertEqual(
                plugin.check_djvu(self.tmp / "page.djvu"), ["DJVU_SUSPECT_PAGES:1"]
            )

    def test_isbn_evidence_reports_binding_location_digest_and_dates(self):
        from hashlib import sha256
        from tests.test_extract_isbn import CONTAINER, _opf

        def build(path):
            with zipfile.ZipFile(path, "w") as archive:
                archive.writestr("META-INF/container.xml", CONTAINER)
                archive.writestr("content.opf", _opf(2))
                archive.writestr(
                    "doc1.xhtml",
                    "Copyright 2001. All rights reserved.\n"
                    "Paperback ISBN 978-0-14-044568-8\n"
                    "Ebook ISBN 978-0-7653-3117-5\n"
                    "First published 1999.\n",
                )
                archive.writestr(
                    "doc2.xhtml", "<p>For bibliography see ISBN 9780195019193.</p>"
                )
                archive.writestr(
                    "extras.xhtml", "<p>Publisher appendix. ISBN 9780140445689.</p>"
                )

        source = self.put_format(1, "epub", build)
        code, out, err = self.run_scan(
            "audit_isbns", "--id", "1", "--evidence", "--format", "json"
        )
        self.assertIn(code, (0, 1), err)
        evidence = json.loads(out)[0]["evidence"]
        self.assertEqual(evidence["sha256"], sha256(source.read_bytes()).hexdigest())
        self.assertEqual(evidence["coverage"], "complete")
        candidates = {row["raw"]: row for row in evidence["candidates"]}
        self.assertEqual(candidates["978-0-14-044568-8"]["edition_evidence"], "print")
        self.assertEqual(candidates["978-0-7653-3117-5"]["edition_evidence"], "ebook")
        self.assertEqual(
            candidates["9780195019193"]["edition_evidence"], "possible_citation"
        )
        invalid = candidates["9780140445689"]
        self.assertFalse(invalid["checksum_valid"])
        self.assertEqual(invalid["locator"]["member"], "extras.xhtml")
        self.assertIsNone(invalid["locator"]["spine_position"])
        self.assertEqual(
            {(row["kind"], row["year"]) for row in evidence["dates"]},
            {("copyright", 2001), ("publication", 1999)},
        )

    def test_isbn_evidence_partial_or_unreadable_pages_do_not_certify_identity(self):
        plugin = load_plugin("audit_isbns")
        source = self.tmp / "scan.pdf"
        source.write_bytes(b"synthetic PDF")
        with mock.patch.object(
            plugin, "_located_units", return_value=([({"page": 1}, "")], 3, False)
        ):
            report = plugin._collect_evidence(source, "pdf", "9780140445688")
        self.assertEqual(report["coverage"], "unknown")
        self.assertEqual(report["available_units"], 3)
        self.assertEqual(report["edition_identity"], "no_verified_isbn")
        with (
            mock.patch.object(plugin, "pdf_page_count", return_value=2),
            mock.patch.object(
                plugin, "_run", return_value="Intro\fISBN 9780140445688\f"
            ),
        ):
            pages, total, complete = plugin._located_units(source, "pdf")
        self.assertEqual((total, complete), (2, True))
        self.assertEqual(pages[1], ({"page": 2}, "ISBN 9780140445688"))

    def test_isbn_evidence_text_survives_quiet(self):
        self.put_format(
            1,
            "epub",
            lambda path: write_epub_fixture(
                path, "Copyright 2026. Paperback ISBN 9780140445688"
            ),
        )
        expected = (
            "  #1 evidence: complete, 1 unit(s)\n"
            "    9780140445688 [print] Text/front matter\n"
            "    copyright 2026 ["
        )
        for flags in ((), ("--quiet",)):
            with self.subTest(flags=flags):
                rc, out, err = self.run_scan(
                    "audit_isbns", "--id", "1", "--evidence", *flags
                )
                self.assertEqual(rc, 0, out + err)
                self.assertIn(expected, out)
                self.assertEqual("Summary" in out, not flags)

    def test_isbn_evidence_reports_its_item_limit(self):
        plugin = load_plugin("audit_isbns")
        source = self.tmp / "many.epub"
        write_epub_fixture(source, "ISBN 9780140445688\n" * 3)
        report = plugin._collect_evidence(source, "epub", "9780140445688")
        self.assertEqual(
            (len(report["candidates"]), report["report_limited"], report["coverage"]),
            (3, False, "complete"),
        )
        with mock.patch.object(plugin, "_MAX_EVIDENCE_ITEMS", 2):
            report = plugin._collect_evidence(source, "epub", "9780140445688")
        self.assertEqual(
            (len(report["candidates"]), report["report_limited"], report["coverage"]),
            (2, True, "partial"),
        )

    def test_isbn_evidence_is_dropped_when_the_format_changes_mid_read(self):
        plugin = load_plugin("audit_isbns")
        source = self.tmp / "moving.epub"
        write_epub_fixture(source, "Copyright 2026. ISBN 9780140445688")
        read = plugin._located_units

        def read_then_change(path, fmt):
            result = read(path, fmt)
            with path.open("ab") as stream:
                stream.write(b"changed")
            return result

        with mock.patch.object(plugin, "_located_units", side_effect=read_then_change):
            report = plugin._evidence_report(source, "epub", "9780140445688")
        self.assertIsNone(report["sha256"])
        self.assertEqual((report["coverage"], report["candidates"]), ("unknown", []))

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

    def test_isbn_audit_uses_declared_package_for_extensionless_pages(self):
        for auxiliary in (False, True):
            with self.subTest(auxiliary=auxiliary):

                def build(path, auxiliary=auxiliary):
                    with zipfile.ZipFile(path, "w") as book:
                        if auxiliary:
                            book.writestr("auxiliary.opf", "<package/>")
                        book.writestr(
                            "META-INF/container.xml",
                            '<container xmlns="urn:oasis:names:tc:opendocument:xmlns:container">'
                            '<rootfiles><rootfile full-path="Primary/book.opf"/></rootfiles></container>',
                        )
                        book.writestr(
                            "Primary/book.opf",
                            '<package><manifest><item href="copyright" '
                            'media-type="application/xhtml+xml"/></manifest></package>',
                        )
                        book.writestr(
                            "Primary/copyright",
                            "<p>Copyright 2026. ISBN 9780140445688</p>",
                        )

                with db_connect(self.scratch) as con:
                    con.execute("DELETE FROM data WHERE book = 1 AND format = 'EPUB'")
                self.put_format(1, "epub", build)
                rc, out, err = self.run_scan(
                    "audit_isbns", "--id", "1", "--format", "json"
                )
                self.assertEqual(rc, 0, out + err)
                self.assertEqual(json.loads(out)[0]["verdict"], "CONFIRMED")

    def test_isbn_audit_scans_each_extracted_window_once(self):
        self.put_format(
            1,
            "epub",
            lambda path: write_epub_fixture(path, "Copyright 2026. ISBN 9780140445688"),
        )
        plugin = load_plugin("audit_isbns")
        with (
            self.make_context(
                plugin_name="audit_isbns", capabilities=("read",)
            ) as context,
            mock.patch.object(plugin, "_scan", wraps=plugin._scan) as scan,
            contextlib.redirect_stdout(io.StringIO()) as stdout,
            contextlib.redirect_stderr(io.StringIO()),
        ):
            code = plugin.scan(context, ["--ids", "1", "--format", "json"])
        self.assertEqual(code, 0, stdout.getvalue())
        self.assertEqual(json.loads(stdout.getvalue())[0]["verdict"], "CONFIRMED")
        scan.assert_called_once()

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

    def test_isbn_ocr_separators_preserve_checksum_and_line_boundaries(self):
        plugin = load_plugin("audit_isbns")
        rights = "Copyright 2024. All rights reserved. "
        first, second = "9780765331175", "9780140445688"
        for text, printed, claimed in (
            (
                rights + "ISBN 978- 0- 7653- 3117- 5\n978 – 0 – 1404 – 4568 – 8",
                [second, first],
                [second, first],
            ),
            (rights + "ISBN 978- 0- 7653- 3117- 6", [], []),
            (rights + "ISBN 978- 0- 7653-\n3117- 5", [], []),
            (rights + "ISBN 97807653311755 and 39780765331175", [], []),
            ("A cited paperback, ISBN 978- 0- 7653- 3117- 5", [first], []),
        ):
            with self.subTest(text=text):
                found, corroborated = plugin._scan(text)
                self.assertEqual(sorted(found), printed)
                self.assertEqual(sorted(corroborated), claimed)

    def test_audit_isbn_rescan_keeps_copyright_years_in_the_original_window(self):
        plugin = load_plugin("audit_isbns")
        for notice in (
            "Copyright, Designs and Patents Act, 1988",
            "Copyright, Designs and Patents Act of 1988",
            "U.S. Copyright Act of 1976",
        ):
            self.assertEqual(
                plugin._copyright_years(f"{notice}\nCopyright © 2024"), [2024]
            )
        with (
            self.make_context(
                plugin_name="audit_isbns", capabilities=("read",)
            ) as context,
            mock.patch.object(
                plugin,
                "book_text",
                side_effect=[
                    ("Copyright © 2024. All rights reserved.", "epub"),
                    (
                        "Copyright © 2024.\nA fictional copyright assignment from 1976.",
                        "epub",
                    ),
                ],
            ) as extract,
            contextlib.redirect_stdout(io.StringIO()) as stdout,
        ):
            rc = plugin.scan(context, ["--ids", "1", "--format", "json", "--quiet"])
        self.assertEqual(rc, 0, stdout.getvalue())
        self.assertEqual(json.loads(stdout.getvalue())[0]["copyright_year"], 2024)
        self.assertEqual(extract.call_count, 2)

    def test_audit_isbn_skips_empty_book_path_and_preserves_raw_tsv_text(self):
        plugin = load_plugin("audit_isbns")
        with db_connect(self.scratch) as con:
            con.execute(
                "UPDATE books SET path = '', title = ? WHERE id = 1",
                ("Title\twith\nbreaks",),
            )
            con.execute(
                "UPDATE identifiers SET val = ? WHERE book = 1 AND type = 'isbn'",
                ("invalid\tISBN",),
            )
        with (
            self.make_context(
                plugin_name="audit_isbns", capabilities=("read",)
            ) as context,
            mock.patch.object(
                plugin, "book_text", side_effect=AssertionError("unresolved book read")
            ) as extract,
            contextlib.redirect_stdout(io.StringIO()) as stdout,
        ):
            rc = plugin.scan(context, ["--ids", "1", "--format", "tsv", "--quiet"])
        self.assertEqual(rc, 0, stdout.getvalue())
        self.assertEqual(
            stdout.getvalue().splitlines()[1].split("\t"),
            ["1", "SKIPPED", "invalid ISBN", "", "", "Title with breaks"],
        )
        extract.assert_not_called()

    def test_audit_isbn_validates_limits_and_reports_an_empty_selection(self):
        for flag in ("--sample", "--limit", "--max-printed"):
            for value in ("0", "-1"):
                with self.subTest(flag=flag, value=value):
                    rc, out, err = self.run_scan("audit_isbns", flag, value)
                    self.assertEqual(rc, 2, out + err)
                    self.assertEqual(out, "")
                    self.assertIn("must be positive", err)
        report = self.tmp / "empty.json"
        rc, out, err = self.run_scan(
            "audit_isbns", "--search", "id:0", "--format", "json", "--json", report
        )
        self.assertEqual(rc, 0, out + err)
        self.assertEqual(json.loads(out), [])
        self.assertEqual(report.read_text(), out)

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
                "(book, pages, format, format_size, timestamp, needs_scan) VALUES (1, 12, 'PDF', 8, '2100-01-01 00:00:00', 1)"
            )
        result = CompletedProcess(["pdfinfo"], 0, stdout="Pages: 4\n")
        # The tool-present scenario (#167's contract): which() must point
        # at a real pdfinfo or the new setup refusal fires first.
        with mock.patch("shutil.which", return_value="/usr/bin/pdfinfo"):
            with mock.patch("subprocess.run", return_value=result) as run:
                rc, out, err = self.run_scan("audit_truncation", "--format", "json")
        self.assertEqual(rc, 1, err)
        self.assertEqual(run.call_args.args[0][0], "pdfinfo")
        self.assertEqual(
            [finding["class"] for finding in json.loads(out)["findings"]],
            ["page_count_mismatch", "stale_plugin_data"],
        )
        with (
            mock.patch("shutil.which", return_value="/usr/bin/pdfinfo"),
            mock.patch("subprocess.run", return_value=result),
        ):
            rc, out, err = self.run_scan("audit_truncation", "--quiet")
        self.assertEqual((rc, out), (1, "1\n"), err)

        failure = CompletedProcess(["pdfinfo"], 1, stdout="")
        with (
            mock.patch("shutil.which", return_value="/usr/bin/pdfinfo"),
            mock.patch("subprocess.run", return_value=failure),
        ):
            rc, out, err = self.run_scan("audit_truncation", "--format", "json")
        self.assertEqual(rc, 0, err)
        self.assertEqual(json.loads(out), {"findings": [], "checked": 0, "skipped": 1})

        with db_connect(self.scratch) as con:
            con.execute("UPDATE books_pages_link SET pages = 0, format_size = 0")
        with (
            mock.patch("shutil.which", return_value="/usr/bin/pdfinfo"),
            mock.patch("subprocess.run", return_value=result),
        ):
            rc, out, err = self.run_scan("audit_truncation", "--format", "json")
        self.assertEqual(rc, 1, err)
        self.assertTrue(
            any("format_size 0" in row["detail"] for row in json.loads(out)["findings"])
        )
        self.assertIn(
            {
                "book": 1,
                "class": "page_count_mismatch",
                "detail": "claimed 0, real 4 (100% off)",
            },
            json.loads(out)["findings"],
        )

    def test_truncation_counts_unresolvable_catalog_rows_as_skips(self):
        # A PDF catalog row the engine's bulk read cannot resolve (an
        # empty data name) counts as a skip rather than vanishing from
        # the scan; the per-book read used to raise here instead.
        with db_connect(self.scratch) as con:
            con.execute(
                "INSERT INTO data(book, format, name, uncompressed_size)"
                " VALUES (1, 'PDF', '', 10)"
            )
            con.execute(
                "CREATE TABLE IF NOT EXISTS books_pages_link "
                "(book INTEGER PRIMARY KEY, pages INTEGER, algorithm TEXT,"
                " format TEXT, format_size INTEGER, timestamp TEXT, needs_scan INTEGER)"
            )
            con.execute(
                "INSERT OR REPLACE INTO books_pages_link "
                "(book, pages, format, format_size, needs_scan) VALUES (1, 4, 'PDF', 10, 0)"
            )
        with mock.patch("subprocess.run") as run:
            rc, out, err = self.run_scan("audit_truncation", "--format", "json")
        self.assertEqual(rc, 0, err)
        run.assert_not_called()
        self.assertEqual(json.loads(out), {"findings": [], "checked": 0, "skipped": 1})

    def test_audit_isbn_flags_damaged_epub_and_checks_report_path_first(self):
        self.put_format(
            1, "epub", lambda p: write_epub_fixture(p, "damaged", damaged=True)
        )
        self.put_format(
            2,
            "epub",
            lambda p: write_epub_fixture(p, "Copyright 1996. ISBN 9780140445688"),
        )
        with db_connect(self.scratch) as con:
            con.execute("UPDATE books SET pubdate = '0101-01-01' WHERE id = 2")
            con.execute(
                "UPDATE identifiers SET val = 'invalid' WHERE book = 1 AND type = 'isbn'"
            )
            con.execute(
                "INSERT OR REPLACE INTO identifiers(book, type, val) VALUES (2, 'isbn', '9780140445688')"
            )
        rc, out, err = self.run_scan("audit_isbns", "--format", "json")
        self.assertEqual(rc, 1, out + err)
        rows = {row["id"]: row for row in json.loads(out)}
        self.assertEqual(rows[1]["verdict"], "UNREADABLE")
        self.assertEqual(rows[2]["verdict"], "CONFIRMED")
        self.assertIsNone(rows[2]["pub_year"])
        self.assertFalse(rows[2]["year_mismatch"])
        rc, out, err = self.run_scan(
            "audit_isbns", "--json", self.scratch.parent / "report.json"
        )
        self.assertEqual(rc, 2, err)
        self.assertEqual(out, "")
        plugin = load_plugin("audit_isbns")
        self.assertEqual(plugin.classify(None, ["9780140445688"], 2), "MISMATCH")
        self.assertEqual(plugin._copyright_years("Some text Copyright"), [])

    def test_content_duplicates_resolves_encoded_extensionless_spine_and_skips_damage(
        self,
    ):
        self.put_format(
            1, "epub", lambda p: write_epub_fixture(p, "damaged", damaged=True)
        )
        body = " ".join(f"word{i} separator" for i in range(300))
        self.put_format(2, "epub", lambda p: write_epub_fixture(p, body))
        rc, out, err = self.run_scan("content_duplicates", "--format", "json")
        self.assertEqual(rc, 0, out + err)
        self.assertEqual(json.loads(out), {"clusters": [], "scanned": 1, "skipped": 1})
        rc, out, err = self.run_scan("content_duplicates", "--quiet")
        self.assertEqual((rc, out), (0, ""), err)

    def test_content_duplicates_rejects_empty_scope_and_invalid_distances(self):
        with mock.patch(
            "cquarry_cli.plugins.gates.PluginContext.db",
            new_callable=mock.PropertyMock,
            side_effect=AssertionError("library opened for invalid scope"),
        ):
            for option, value in (
                ("--search", ""),
                ("--search", "  "),
                ("--ids", ""),
                ("--threshold", "-1"),
                ("--threshold", "65"),
            ):
                with self.subTest(option=option, value=value):
                    rc, _, err = self.run_scan("content_duplicates", option, value)
                    self.assertEqual(rc, 2, err)

    def test_content_duplicates_keeps_zero_fingerprint_and_uses_prose(self):
        plugin = load_plugin("content_duplicates")
        self.assertEqual(plugin.simhash("short document"), (None, {}))
        text = " ".join(f"word{i} separator" for i in range(300))
        book = self.put_format(
            1,
            "epub",
            lambda path: write_epub_fixture(
                path,
                f"<style>hidden css</style><script>hidden script</script>Caf&eacute; {text}",
            ),
        )
        extracted = plugin.epub_text(book)
        self.assertIn("Café", extracted)
        self.assertNotIn("hidden", extracted)
        with (
            self.make_context(capabilities=("read",)) as context,
            mock.patch.object(plugin, "_h64", return_value=0),
            contextlib.redirect_stdout(io.StringIO()) as stdout,
        ):
            self.assertEqual(
                plugin.scan(context, ["--ids", "1", "--format", "json"]), 0
            )
        self.assertEqual(
            json.loads(stdout.getvalue()), {"clusters": [], "scanned": 1, "skipped": 0}
        )

    def test_spot_check_preflights_outputs_and_continues_after_file_errors(self):
        self.put_format(
            1, "epub", lambda p: write_epub_fixture(p, "damaged", damaged=True)
        )
        with db_connect(self.scratch) as con:
            con.execute(
                "UPDATE books SET title = ? WHERE id = 1", ("Broken\tTitle\nline",)
            )
        report = self.tmp / "report.tsv"
        bundle = self.tmp / "bundle.txt"
        args = ["--report", report, "--bundle", bundle]
        rc, _, err = self.run_scan(
            "spot_check",
            *args,
            "--review",
            "--review-prefix",
            self.scratch.parent / "review",
        )
        self.assertEqual(rc, 2, err)
        self.assertFalse(report.exists())
        self.assertFalse(bundle.exists())
        rc, out, err = self.run_scan("spot_check", *args)
        self.assertEqual(rc, 1, out + err)
        bid, flags, title = report.read_text().splitlines()[1].split("\t")
        self.assertEqual((bid, title), ("1", "Broken Title line"))
        self.assertIn("EPUB_BADZIP:error", flags.split(";"))
        self.assertIn("Scratch Two", bundle.read_text())
        plugin = load_plugin("spot_check")
        with mock.patch("builtins.open", side_effect=PermissionError):
            self.assertEqual(
                plugin.check_pdf(self.tmp / "private.pdf"),
                ["PDF_UNREADABLE:PermissionError"],
            )
        ledger = self.tmp / "ledger.tsv"
        ledger.write_bytes(b"1\tBAD\tOK\tOK\tnote\t2026-12-13\r\n")
        self.assertEqual(plugin.load_ledger(ledger)[1]["reviewed"], "2026-12-13")

    def test_spot_check_keeps_mobi_file_existence_check(self):
        plugin = load_plugin("spot_check")
        for fmt in ("MOBI", "AZW3"):
            with self.subTest(format=fmt):
                path = self.tmp / fmt.lower()
                self.assertEqual(plugin.check_file(fmt, path), [f"FILE_MISSING:{fmt}"])
                path.write_bytes(b"fixture")
                self.assertEqual(plugin.check_file(fmt, path), [])

    def test_spot_check_requires_a_separate_ledger_file(self):
        ids = self.tmp / "chunk.ids"
        verdicts = self.tmp / "verdicts.tsv"
        ids.write_text("1\n")
        verdicts.write_text("1\tOK\tOK\tOK\n")
        for path in (ids, verdicts, self.scratch.parent / "ledger.tsv"):
            with (
                self.subTest(path=path),
                mock.patch(
                    "cquarry_cli.plugins.gates.PluginContext.open_output",
                    side_effect=AssertionError("invalid ledger opened"),
                ) as output,
            ):
                rc, _, err = self.run_scan(
                    "spot_check",
                    "--record",
                    verdicts,
                    "--against",
                    ids,
                    "--ledger",
                    path,
                )
                self.assertEqual(rc, 2, err)
                output.assert_not_called()
        rc, _, err = self.run_scan("spot_check", "--worklist", "--ledger", self.tmp)
        self.assertEqual(rc, 2, err)
        rc, out, err = self.run_scan(
            "spot_check", "--worklist", "--ledger", self.tmp / "missing.tsv"
        )
        self.assertEqual(rc, 0, err)
        self.assertIn("0 book(s) reviewed", out)

    def test_spot_check_rejects_duplicates_and_round_trips_ledger_notes(self):
        ledger = self.tmp / "ledger.tsv"
        legacy = "1\tBAD\tOK\tOK\tlegacy note\t2025-01-01\n"
        ledger.write_text(legacy)
        against = self.tmp / "chunk.ids"
        against.write_text("2\n")
        verdicts = self.tmp / "verdicts.tsv"
        args = ("--record", verdicts, "--against", against, "--ledger", ledger)
        for second in ("OK", "BAD"):
            with self.subTest(second=second):
                verdicts.write_text(f"2\tBAD\tOK\tOK\n2\t{second}\tOK\tOK\n")
                rc, _, err = self.run_scan("spot_check", *args)
                self.assertEqual(rc, 1, err)
                self.assertIn("line 2: duplicate book id 2", err)
                self.assertEqual(ledger.read_text(), legacy)

        verdicts.write_text("2\tBAD\tOK\tOK\tFirst word\tsecond word\t\n")
        rc, _, err = self.run_scan("spot_check", *args)
        self.assertEqual(rc, 0, err)
        plugin = load_plugin("spot_check")
        loaded = plugin.load_ledger(ledger)
        self.assertEqual(loaded[1]["note"], "legacy note")
        self.assertEqual(loaded[1]["reviewed"], "2025-01-01")
        self.assertEqual(loaded[2]["note"], "First word\tsecond word\t")
        self.assertEqual(loaded[2]["reviewed"], datetime.date.today().isoformat())
        rc, out, err = self.run_scan("spot_check", "--worklist", "--ledger", ledger)
        self.assertEqual(rc, 0, err)
        self.assertIn("First word\tsecond word", out)

        verdicts.write_text("2,BAD,OK,OK,another,note\n")
        rc, _, err = self.run_scan("spot_check", *args)
        self.assertEqual(rc, 0, err)
        self.assertEqual(plugin.load_ledger(ledger)[2]["note"], "another,note")

    def test_spot_check_prints_a_scoped_import_command_for_every_chunk(self):
        self.scratch = build_authentic_scratch(self.tmp / "selected library")
        output = self.tmp / "reviewer's directory"
        output.mkdir()
        ledger = output / "my ledger.tsv"
        prefix = output / "review chunk"
        rc, out, err = self.run_scan(
            "spot_check",
            "--n",
            2,
            "--review",
            "--batch",
            1,
            "--report",
            output / "scan.tsv",
            "--bundle",
            output / "bundle.txt",
            "--review-prefix",
            prefix,
            "--ledger",
            ledger,
        )
        self.assertEqual(rc, 0, err)
        commands = [
            shlex.split(line.strip())
            for line in out.splitlines()
            if line.strip().startswith("cquarry plugin run ")
        ]
        self.assertEqual(len(commands), 2, out)
        for number, command in enumerate(commands, 1):
            ids = prefix.with_name(f"{prefix.name}.{number:03d}.ids")
            self.assertEqual(
                command[:7],
                [
                    "cquarry",
                    "plugin",
                    "run",
                    "--library",
                    str(self.scratch),
                    "spot_check",
                    "scan",
                ],
            )
            self.assertEqual(
                command[7:],
                [
                    "--record",
                    "VERDICTS_FILE",
                    "--against",
                    str(ids),
                    "--ledger",
                    str(ledger),
                ],
            )
            verdicts = self.tmp / f"verdicts {number}.tsv"
            verdicts.write_text(f"{ids.read_text().strip()},OK,OK,OK\n")
            command[8] = str(verdicts)
            rc, _, err = self.run_scan("spot_check", *command[7:])
            self.assertEqual(rc, 0, err)
        self.assertEqual(set(load_plugin("spot_check").load_ledger(ledger)), {1, 2})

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


class TestAuditCorrectnessWave(PluginTestCase):
    """The v0.27.5 audit-correctness wave (#153 + #155): an ISBN-10 X
    splits only where a check digit can be, a truncated evidence payload
    never reports complete coverage, a usable --json target is probed
    before any book runs, and a short-but-clean cover page no longer
    downgrades compare coverage to partial."""

    PLUGIN_NAME = "audit_isbns"

    def _seed_author(self, name) -> int:
        with db_connect(self.scratch) as conn:
            conn.execute(
                "INSERT INTO books (title, path, uuid) VALUES ('B', 'p', 'u1')"
            )
            bid = conn.execute("SELECT last_insert_rowid()").fetchone()[0]
            conn.execute("INSERT INTO authors (name) VALUES (?)", (name,))
            aid = conn.execute("SELECT last_insert_rowid()").fetchone()[0]
            conn.execute(
                "INSERT INTO books_authors_link (book, author) VALUES (?, ?)",
                (bid, aid),
            )
        return bid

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
        return path

    def test_edition_class_ignores_x_inside_words(self) -> None:
        from audit_isbns.plugin import _edition_class

        text = "Paperback (export edition) ISBN 978-0-14-044568-8 more text"
        start = text.index("978-")
        end = start + len("978-0-14-044568-8")
        self.assertEqual(_edition_class(text, start, end, corroborated=True), "print")

    def test_compare_short_cover_page_keeps_coverage_complete(self) -> None:
        from tests.test_extract_isbn import CONTAINER, _opf

        def build(path, names, with_cover):
            with zipfile.ZipFile(path, "w") as archive:
                archive.writestr("META-INF/container.xml", CONTAINER)
                archive.writestr(
                    "content.opf", _opf(len(names) + (1 if with_cover else 0))
                )
                n = 1
                if with_cover:
                    archive.writestr(f"doc{n}.xhtml", "<p>Cover</p>")
                    n += 1
                for name in names:
                    archive.writestr(
                        f"doc{n}.xhtml",
                        "<p>" + " ".join(f"{name}w{i}" for i in range(300)) + "</p>",
                    )
                    n += 1

        loose = self.tmp / "loose.epub"
        build(loose, ("alpha", "beta"), with_cover=True)
        self.put_format(
            1, "epub", lambda path: build(path, ("beta", "alpha"), with_cover=True)
        )
        report = self.tmp / "compare.json"
        with offline_network():
            rc, out, err = self.run_verb(
                [
                    "compare",
                    "--file",
                    str(loose),
                    "--held",
                    "1:EPUB",
                    "--format",
                    "json",
                    "--json",
                    str(report),
                ],
                plugin_name="content_duplicates",
            )
        self.assertEqual(rc, 0, err)
        payload = json.loads(out)
        self.assertEqual({row["coverage"] for row in payload["inputs"]}, {"complete"})
        (pair,) = payload["comparisons"]
        self.assertEqual(pair["coverage"], "complete")
        self.assertEqual(pair["missing_from_right"], [])
        self.assertEqual(pair["extra_in_right"], [])

    def test_audit_truncation_refuses_missing_pdfinfo(self) -> None:
        # Issue #167: a library with real PDFs and no pdfinfo on PATH is
        # a setup refusal (exit 2), never a silent "everything matches".
        self.put_format(1, "pdf", lambda path: path.write_bytes(b"%PDF-1.4 fixture"))
        # audit_truncation compares claimed pages (books_pages_link, the
        # plugin's own table) against real pdfinfo output: give book 1 a
        # claim so the scan has something to audit.
        with db_connect(self.scratch) as con:
            con.execute(
                "CREATE TABLE IF NOT EXISTS books_pages_link "
                "(book INTEGER PRIMARY KEY, pages INTEGER, algorithm INTEGER, "
                " format TEXT, format_size INTEGER, timestamp TEXT, needs_scan INTEGER)"
            )
            con.execute(
                "INSERT OR REPLACE INTO books_pages_link "
                "(book, pages, algorithm, format, format_size) "
                "VALUES (1, 42, -1, 'PDF', 20)"
            )
        with mock.patch("shutil.which", return_value=None):
            code, _out, err = self.run_verb(
                ["scan", "--id", "1"], plugin_name="audit_truncation"
            )
        self.assertEqual(code, 2)
        self.assertIn("pdfinfo", err)

    def test_comments_census_tag_abutting_hyphen_no_finding(self) -> None:
        # Issue #166: an inline tag directly abutting a hyphen must not
        # fabricate a spaced_hyphen_dash finding.
        from comments_census.plugin import sweep_text

        findings = sweep_text("<p><b>multi</b>-word title</p>")
        self.assertEqual([f for f in findings if f["kind"] == "spaced_hyphen_dash"], [])
        # Real spaced-hyphen prose still reports.
        findings = sweep_text("<p>value - value</p>")
        self.assertTrue(any(f["kind"] == "spaced_hyphen_dash" for f in findings))

    def test_symlinked_format_row_errors_per_book_not_crash(self) -> None:
        # Issue #160: cquarry's format_paths raises ValueError on a
        # symlinked or malformed row; the plugins report the book instead
        # of crashing with a traceback.
        import os

        bid = self._seed_author("Symlink Author")
        # Point the book at a directory whose EPUB is a symlink out of
        # the library: cquarry's containment check refuses it.
        relative = "Symlink Author/Symlink Book (1)"
        (self.scratch.parent / relative).mkdir(parents=True, exist_ok=True)
        outside = self.scratch.parent / "outside.epub"
        outside.write_bytes(b"epub-ish")
        os.symlink(outside, self.scratch.parent / relative / "fixture.epub")
        with db_connect(self.scratch) as con:
            con.execute(
                "INSERT INTO data(book, format, name, uncompressed_size) "
                "VALUES (?, 'EPUB', 'fixture', 8)",
                (bid,),
            )
        for plugin, argv in (
            ("count_pages", ["estimate", "--ids", f"{bid}", "--native-pages"]),
            ("audit_isbns", ["scan", "--ids", f"{bid}"]),
        ):
            with self.subTest(plugin=plugin):
                code, out, err = self.run_verb(
                    argv, plugin_name=plugin, capabilities=("read",)
                )
                self.assertNotIn("Traceback", err + out, (plugin, err[:400]))
                self.assertNotIn("invalid catalogued format path", err, plugin)

    def test_audit_isbns_refuses_a_directory_json_before_any_book(self) -> None:
        outdir = self.tmp / "outdir"
        outdir.mkdir(parents=True, exist_ok=True)
        code, _out, err = self.run_verb(
            ["scan", "--id", "1", "--json", str(outdir)],
            plugin_name="audit_isbns",
        )
        self.assertEqual(code, 2)
        self.assertIn("needs a report file path", err)


class TestIssue168Regressions(PluginTestCase):
    """#168: URL-encoded container declarations resolve; --against tokens
    are strict; --review validates the ledger path like every report
    destination."""

    PLUGIN_NAME = "spot_check"

    def run_scan(self, name, *args):
        return self.run_verb(
            ["scan", *map(str, args)], plugin_name=name, capabilities=("read",)
        )

    def test_check_epub_resolves_encoded_and_relative_full_paths(self):
        import zipfile

        from spot_check import plugin

        opf = (
            '<?xml version="1.0"?><package xmlns="http://www.idpf.org/2007/opf" '
            'version="2.0" unique-identifier="id"><metadata/><manifest>'
            '<item id="c1" href="c1.xhtml" media-type="application/xhtml+xml"/>'
            '</manifest><spine><itemref idref="c1"/></spine></package>'
        )
        for full_path, member, doc in (
            ("./OEBPS/book.opf", "OEBPS/book.opf", "OEBPS/c1.xhtml"),
            ("My%20Dir/book.opf", "My Dir/book.opf", "My Dir/c1.xhtml"),
        ):
            path = self.tmp / "book.epub"
            with zipfile.ZipFile(path, "w") as z:
                z.writestr(
                    "META-INF/container.xml",
                    '<container xmlns="urn:oasis:names:tc:opendocument:xmlns:container">'
                    f"<rootfiles><rootfile full-path='{full_path}'/></rootfiles></container>",
                )
                z.writestr(member, opf)
                z.writestr(
                    doc,
                    "<html><head><title>t</title></head><body><p>"
                    + ("wordy prose paragraph. " * 1400)
                    + "</p></body></html>",
                )
            flags = plugin.check_epub(path)
            self.assertEqual(flags, [], f"{full_path}: {flags}")

    def test_against_refuses_non_integer_tokens(self):
        ids = self.tmp / "ids.txt"
        ids.write_text("1 2 sup\u00b2\n", encoding="utf-8")
        verdicts = self.tmp / "verdicts.tsv"
        verdicts.write_text("1\tOK\tOK\tOK\n2\tOK\tOK\tOK\n", encoding="utf-8")
        ledger = self.tmp / "ledger.tsv"
        rc, out, err = self.run_scan(
            "spot_check",
            "--record",
            verdicts,
            "--against",
            ids,
            "--ledger",
            ledger,
        )
        self.assertEqual(rc, 1, out + err)
        self.assertIn("non-integer", err)
        self.assertFalse(ledger.exists())

    def test_review_ledger_inside_library_or_broken_symlink_refuses(self):
        inside = self.scratch.parent / "ledger.tsv"
        broken = self.tmp / "broken.tsv"
        broken.symlink_to(self.tmp / "missing-target.tsv")
        for bad in (inside, broken):
            rc, out, err = self.run_scan(
                "spot_check",
                "--n",
                1,
                "--seed",
                0,
                "--review",
                "--report",
                self.tmp / "report.tsv",
                "--bundle",
                self.tmp / "bundle.txt",
                "--review-prefix",
                self.tmp / "chunk",
                "--ledger",
                bad,
            )
            self.assertEqual(rc, 2, out + err)


class TestAuditedRemainders(PluginTestCase):
    """#220: the unshipped #153/#155 remainders."""

    PLUGIN_NAME = "audit_isbns"

    def test_epub_text_decodes_entities(self):
        # The verdict path unescapes HTML entities; the shared epub_text
        # must read the same bytes the same way, so an entity-encoded
        # ISBN is found in both (#220).
        import zipfile

        source = self.tmp / "entities.epub"
        with zipfile.ZipFile(source, "w") as archive:
            archive.writestr(
                "META-INF/container.xml",
                '<container xmlns="urn:oasis:names:tc:opendocument:xmlns:container">'
                "<rootfiles><rootfile full-path='content.opf'/></rootfiles></container>",
            )
            archive.writestr("content.opf", "<package/>")
            archive.writestr(
                "text.xhtml",
                "<p>Copyright &copy; 2019. ISBN 978&#8209;0&#8209;14&#8209;"
                "044568&#8209;8.</p>",
            )
        plugin = load_plugin("audit_isbns")
        text = plugin.epub_text(str(source))
        self.assertIsNotNone(text)
        # The entities are decoded, so the scanners see what a reader sees.
        self.assertIn("\u00a9", text)
        self.assertNotIn("&#", text)

    def test_pdf_evidence_covers_the_tail_window(self):
        # The verdict's pdf_text reads the last PDF_TAIL_PAGES pages; the
        # evidence units must cover the same windows (#220).
        plugin = load_plugin("audit_isbns")
        pages = {n: f"page {n} filler" for n in range(1, 101)}
        pages[99] = "Copyright 2019. ISBN 9780140445688."

        def fake_run(cmd):
            first, last = int(cmd[2]), int(cmd[4])
            return "".join(pages[n] + "\f" for n in range(first, last + 1))

        with (
            mock.patch.object(plugin, "pdf_page_count", return_value=100),
            mock.patch.object(plugin, "_run", side_effect=fake_run),
        ):
            units, total, complete = plugin._located_units(Path("/nowrite.pdf"), "pdf")
        covered = [unit[0]["page"] for unit in units]
        self.assertEqual(covered[:3], [1, 2, 3])
        self.assertEqual(covered[-3:], [98, 99, 100])
        self.assertFalse(complete)

    def test_content_duplicates_json_preflight_refuses_a_directory(self):
        # The fingerprinting pass must not run for a destination that
        # cannot be written (#220).
        target = self.tmp / "report-dir"
        target.mkdir()
        rc, out, err = self.run_verb(
            ["scan", "--json", str(target)], plugin_name="content_duplicates"
        )
        self.assertEqual((rc, out), (2, ""))
        self.assertIn("directory", err)

    def test_scan_to_a_device_still_scans(self):
        # The preflight's device branch must not end the verb: a report to
        # /dev/null still runs the fingerprinting pass (#220).
        rc, out, err = self.run_verb(
            ["scan", "--json", "/dev/null", "--id", "1"],
            plugin_name="content_duplicates",
        )
        self.assertEqual(rc, 0, err)
        self.assertIn("No content duplicates", out)

    def test_compare_text_names_the_reason(self):
        # A failed extraction used to print a bare coverage label; the
        # reason explains it (#220).
        empty = self.tmp / "empty.txt"
        empty.write_text("x")
        other = self.tmp / "other.txt"
        other.write_text(" ".join(f"word{i}" for i in range(40)))
        rc, out, err = self.run_verb(
            ["compare", "--file", str(empty), "--file", str(other)],
            plugin_name="content_duplicates",
        )
        self.assertIn(";", out)


if __name__ == "__main__":
    unittest.main()
