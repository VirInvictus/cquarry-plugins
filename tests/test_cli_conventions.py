"""Shared CLI flags through the host's per-plugin loader."""

import json
import unittest
from unittest import mock

from tests._harness import PluginTestCase, build_scratch, db_connect, offline_network


class TestCLIConventions(PluginTestCase):
    def test_mixed_id_aliases_and_json_file_keep_the_quiet_report(self):
        with db_connect(self.scratch) as conn:
            conn.execute(
                "CREATE TABLE IF NOT EXISTS conversion_options (book INTEGER, format TEXT, data BLOB)"
            )
            conn.executemany(
                "INSERT INTO conversion_options (book, format, data) VALUES (?, 'PIPE', 'fixture')",
                [(1,), (2,)],
            )
        report = self.tmp / "conversion.json"
        rc, out, err = self.run_verb(
            ["scan", "--id", "2", "--ids", "1,2", "--quiet", "--json", str(report)],
            plugin_name="conversion_overrides",
            capabilities=("read",),
        )
        self.assertEqual((rc, out), (1, "1\n2\n"), err)
        self.assertEqual(json.loads(report.read_text())["book_count"], 2)

    def test_isbn_audit_search_filters_before_reading_any_book(self):
        rc, out, err = self.run_verb(
            ["scan", "--search", "id:1", "--format", "json"],
            plugin_name="audit_isbns",
            capabilities=("read",),
        )
        self.assertIn(rc, (0, 1), err)
        self.assertEqual([row["id"] for row in json.loads(out)], [1])

    def test_malformed_search_is_a_usage_error(self):
        cases = (
            ("content_duplicates", ["scan"]),
            ("count_pages", ["estimate"]),
            ("count_pages", ["download"]),
            ("count_pages", ["totals"]),
            ("manage_series", ["renumber", "--series", "Example"]),
            ("modify_epub", ["modify", "--remove-os-artifacts"]),
            ("resize_cover", ["resize", "--width", "9", "--height", "9"]),
            ("verify_formats", ["scan"]),
            ("verify_formats", ["baseline"]),
            (
                "find_duplicates",
                ["rename", "--kind", "authors", "--from", "A", "--to", "B"],
            ),
        )
        with offline_network(), mock.patch("shutil.which", return_value=None):
            for plugin, argv in cases:
                with self.subTest(plugin=plugin, verb=argv[0]):
                    rc, _, err = self.run_verb(
                        [*argv, "--search", "("],
                        plugin_name=plugin,
                    )
                    self.assertEqual(rc, 2, err)
                    self.assertIn("search", err)
                    self.assertNotIn("Traceback", err)

    def test_write_selectors_refuse_blank_search_without_querying(self):
        cases = (
            ("find_duplicates", ["delete"]),
            ("find_duplicates", ["remove-duplicate-formats"]),
            (
                "find_duplicates",
                ["rename", "--kind", "authors", "--from", "A", "--to", "B"],
            ),
            ("quality_check", ["fix", "--key", "fix_swap_author_names"]),
            ("extract_isbn", ["scan"]),
            ("library_codes", ["scan"]),
            ("count_pages", ["estimate"]),
            ("count_pages", ["download"]),
            ("manage_series", ["renumber", "--series", "Example"]),
            ("modify_epub", ["modify", "--remove-os-artifacts"]),
            ("resize_cover", ["resize", "--width", "9", "--height", "9"]),
        )
        with (
            offline_network(),
            mock.patch(
                "cquarry.db.CalibreDB.search",
                side_effect=AssertionError("blank search reached the engine"),
            ) as search,
            mock.patch(
                "cquarry_cli.plugins.gates.WriteGate.apply",
                side_effect=AssertionError("invalid selection reached apply"),
            ) as write,
        ):
            for plugin, argv in cases:
                for apply in (False, True):
                    for blank in ("", " \t "):
                        with self.subTest(
                            plugin=plugin, argv=argv, apply=apply, blank=blank
                        ):
                            rc, _, err = self.run_verb(
                                [*argv, "--search", blank],
                                plugin_name=plugin,
                                apply=apply,
                                capabilities=("read", "write", "network"),
                            )
                            self.assertEqual(rc, 2, err)
                            self.assertIn("--search", err)
            search.assert_not_called()
            write.assert_not_called()
        self.assertEqual(list(self.backup_dir.iterdir()), [])

    def test_read_selectors_reject_blank_search_before_querying(self):
        cases = (
            ("audit_cover_aspect", ["scan"]),
            ("audit_isbns", ["scan"]),
            ("audit_truncation", ["scan"]),
            ("comments_census", ["scan"]),
            ("content_duplicates", ["scan"]),
            ("conversion_overrides", ["scan"]),
            ("count_pages", ["totals"]),
            ("find_duplicates", ["search"]),
            ("quality_check", ["check"]),
            ("quality_check", ["search-epub", "--pattern", "x"]),
            ("verify_formats", ["scan"]),
            ("verify_formats", ["baseline"]),
        )
        with mock.patch(
            "cquarry.db.CalibreDB.search",
            side_effect=AssertionError("blank selection queried"),
        ):
            for plugin, args in cases:
                for blank in ("", "  "):
                    with self.subTest(plugin=plugin, blank=blank):
                        rc, _, err = self.run_verb(
                            [*args, "--search", blank], plugin_name=plugin
                        )
                        self.assertEqual(rc, 2, err)

    def test_id_selectors_reject_blank_ids_before_querying(self):
        # A blank --id/--ids from a wrapper's empty variable must refuse,
        # never widen to the whole library or report a clean empty scan (#217).
        cases = (
            ("audit_cover_aspect", ["scan"], "--ids must not be blank"),
            ("audit_isbns", ["scan"], None),
            ("audit_truncation", ["scan"], "--ids must not be blank"),
            ("comments_census", ["scan"], "--id must not be blank"),
            ("content_duplicates", ["scan"], None),
            ("conversion_overrides", ["scan"], "--ids must not be blank"),
            ("count_pages", ["totals"], None),
            ("extract_isbn", ["scan"], None),
            ("find_duplicates", ["search"], None),
            ("library_codes", ["scan"], "--id may not be blank"),
            ("manage_series", ["renumber", "--series", "Example"], None),
            ("modify_epub", ["modify", "--remove-os-artifacts"], None),
            ("quality_check", ["check"], None),
            ("resize_cover", ["resize", "--width", "9", "--height", "9"], None),
            ("verify_formats", ["baseline"], "--ids may not be blank"),
            ("verify_formats", ["scan"], "--ids may not be blank"),
        )
        with (
            offline_network(),
            mock.patch(
                "cquarry.db.CalibreDB.search",
                side_effect=AssertionError("blank ID selection queried"),
            ) as search,
            mock.patch(
                "cquarry_cli.plugins.gates.WriteGate.apply",
                side_effect=AssertionError("blank selection reached apply"),
            ) as write,
        ):
            for plugin, args, message in cases:
                for flag in ("--id", "--ids"):
                    for blank in ("", " , "):
                        with self.subTest(plugin=plugin, flag=flag, blank=blank):
                            rc, _, err = self.run_verb(
                                [*args, flag, blank], plugin_name=plugin
                            )
                            self.assertEqual(rc, 2, err)
                            self.assertNotIn("Traceback", err)
                            if message is not None:
                                self.assertIn(message, err)
            search.assert_not_called()
            write.assert_not_called()
        self.assertEqual(list(self.backup_dir.iterdir()), [])

    def test_write_id_selectors_reject_blank_ids_before_the_write_gate(self):
        cases = (
            ("count_pages", ["download"]),
            ("count_pages", ["estimate"]),
            ("extract_isbn", ["scan"]),
            ("find_duplicates", ["delete"]),
            ("find_duplicates", ["merge", "--keeper", "1"]),
            ("find_duplicates", ["remove-duplicate-formats"]),
            (
                "find_duplicates",
                ["rename", "--kind", "authors", "--from", "A", "--to", "B"],
            ),
            ("library_codes", ["scan"]),
            ("manage_series", ["renumber", "--series", "Example"]),
            ("modify_epub", ["modify", "--remove-os-artifacts"]),
            ("quality_check", ["fix", "--key", "fix_swap_author_names"]),
            ("resize_cover", ["resize", "--width", "9", "--height", "9"]),
        )
        with (
            offline_network(),
            mock.patch(
                "cquarry_cli.plugins.gates.WriteGate.apply",
                side_effect=AssertionError("blank selection reached apply"),
            ) as write,
        ):
            for plugin, args in cases:
                for apply in (False, True):
                    for flag in ("--id", "--ids"):
                        for blank in ("", " , "):
                            with self.subTest(
                                plugin=plugin, apply=apply, flag=flag, blank=blank
                            ):
                                rc, _, err = self.run_verb(
                                    [*args, flag, blank],
                                    plugin_name=plugin,
                                    apply=apply,
                                    capabilities=("read", "write", "network"),
                                )
                                self.assertEqual(rc, 2, err)
                                self.assertNotIn("Traceback", err)
            write.assert_not_called()
        self.assertEqual(list(self.backup_dir.iterdir()), [])

    def test_comma_separated_and_repeated_ids_are_coalesced(self):
        cases = (
            ("audit_isbns", ["scan"], lambda payload: [row["id"] for row in payload]),
            ("count_pages", ["totals"], lambda payload: payload["selected"]),
            (
                "manage_series",
                ["renumber", "--series", "Fixture"],
                lambda payload: [row["id"] for row in payload["books"]],
            ),
            (
                "modify_epub",
                ["modify", "--remove-os-artifacts"],
                lambda payload: [row["id"] for row in payload["books"]],
            ),
        )
        with mock.patch("shutil.which", return_value="/mock/calibre-debug"):
            for plugin, args, selected in cases:
                with self.subTest(plugin=plugin):
                    rc, out, err = self.run_verb(
                        [*args, "--ids", "1,", "--id", "1", "--format", "json"],
                        plugin_name=plugin,
                    )
                    self.assertIn(rc, (0, 1), err)
                    self.assertEqual(
                        selected(json.loads(out)), 1 if plugin == "count_pages" else [1]
                    )

    def test_a_multi_digit_id_selector_stays_whole(self):
        # The find_duplicates shared parser pre-joins --ids into one string;
        # joining it again splits 12 into 1 and 2. Book 12 does not exist in
        # the scratch library, so a whole 12 matches nothing.
        rc, out, err = self.run_verb(
            ["search", "--ids", "12", "--format", "json"],
            plugin_name="find_duplicates",
        )
        self.assertEqual(rc, 0, err)
        self.assertEqual(json.loads(out)["books_for_group"], {})

    def test_epub_readers_resolve_declared_encoded_spine_members(self):
        import zipfile

        from tests._harness import load_plugin
        from tests.test_extract_isbn import CONTAINER, _opf

        source = self.tmp / "spine.epub"
        isbn_text = "<p>Copyright 2010. ISBN 9780140445688.</p>"
        with zipfile.ZipFile(source, "w") as archive:
            archive.writestr(
                "META-INF/container.xml",
                CONTAINER.replace("content.opf", "OPS/content.opf"),
            )
            archive.writestr(
                "OPS/content.opf",
                _opf(1).replace("doc1.xhtml", "chapter%20one.xhtml#start"),
            )
            archive.writestr(
                "OPS/chapter one.xhtml", isbn_text + "<p>fixture body text</p>" * 1500
            )
        extractor = load_plugin("extract_isbn")
        self.assertEqual(extractor._spine_paths(source), ["OPS/chapter one.xhtml"])
        self.assertIn(
            "9780140445688", load_plugin("audit_isbns").epub_text(str(source))
        )
        self.assertIn(
            "9780140445688", load_plugin("content_duplicates").epub_text(source)
        )
        self.assertEqual(load_plugin("spot_check").check_epub(source), [])

    def test_epub_readers_resolve_an_encoded_container_opf_path(self):
        # The container's full-path is percent-encoded; the archive member is
        # not. A raw lookup misses the member (or a decoy .opf rescues the
        # miss), so every reader must decode before it looks (#218).
        import zipfile

        from tests._harness import load_plugin
        from tests.test_extract_isbn import _opf

        source = self.tmp / "encoded-opf.epub"
        isbn_text = "<p>Copyright 2010. ISBN 9780140445688.</p>"
        with zipfile.ZipFile(source, "w") as archive:
            archive.writestr(
                "META-INF/container.xml",
                '<container xmlns="urn:oasis:names:tc:opendocument:xmlns:container">'
                "<rootfiles><rootfile full-path='OPS/content%20one.opf'/>"
                "</rootfiles></container>",
            )
            archive.writestr("OPS/a decoy.opf", "<package/>")
            archive.writestr("OPS/content one.opf", _opf(1))
            archive.writestr(
                "OPS/doc1.xhtml", isbn_text + "<p>fixture body text</p>" * 1500
            )
        self.assertEqual(load_plugin("verify_formats")._check_zip(source), [])
        self.assertEqual(
            load_plugin("quality_check").checks_epub.EpubBook(source).opf_name,
            "OPS/content one.opf",
        )
        self.assertIn(
            "9780140445688", load_plugin("audit_isbns").epub_text(str(source))
        )
        self.assertIn(
            "9780140445688", load_plugin("content_duplicates").epub_text(source)
        )
        # A rootfile without a full-path attribute is skipped, not a crash;
        # the next declared rootfile still resolves.
        guard = self.tmp / "guard.epub"
        with zipfile.ZipFile(guard, "w") as archive:
            archive.writestr(
                "META-INF/container.xml",
                '<container xmlns="urn:oasis:names:tc:opendocument:xmlns:container">'
                "<rootfiles><rootfile media-type='application/oebps-package+xml'/>"
                "<rootfile full-path='OPS/content%20one.opf'/></rootfiles></container>",
            )
            archive.writestr("OPS/content one.opf", _opf(1))
            archive.writestr("OPS/doc1.xhtml", isbn_text + "<p>body</p>" * 1500)
        self.assertIn("9780140445688", load_plugin("audit_isbns").epub_text(str(guard)))

    def test_report_verbs_use_the_same_json_for_file_and_stdout(self):
        pdf = self.tmp / "fixture.pdf"
        pdf.write_bytes(b"%PDF-1.4")
        report = self.tmp / "report.json"
        against = build_scratch(self.tmp / "comparison")
        texts = [self.tmp / name for name in ("left.txt", "right.txt")]
        for text in texts:
            text.write_text(" ".join(f"word{i}" for i in range(40)))
        rules = self.tmp / "rules.toml"
        rules.write_text(
            '[[rule]]\nfield = "tags"\npattern = "zzz"\naction = "drop"\n',
            encoding="utf-8",
        )
        book_list = self.tmp / "list.csv"
        book_list.write_text(
            "Title,Author\nScratch One,Scratch, Author\n", encoding="utf-8"
        )
        cases = [
            ("audit_cover_aspect", ["scan", "--id", "1"]),
            ("audit_isbns", ["scan", "--id", "1"]),
            ("audit_isbns", ["scan", "--id", "1", "--evidence"]),
            ("audit_truncation", ["scan", "--id", "1"]),
            ("comments_census", ["scan", "--id", "1"]),
            ("compress_pdf", ["inspect", str(pdf)]),
            ("compress_pdf", ["compress", str(self.tmp / "missing.pdf")]),
            ("content_duplicates", ["scan", "--id", "1"]),
            (
                "content_duplicates",
                ["compare", "--file", str(texts[0]), "--file", str(texts[1])],
            ),
            ("conversion_overrides", ["scan", "--id", "1"]),
            ("count_pages", ["estimate", "--search", "id:0"]),
            ("count_pages", ["download", "--search", "id:0"]),
            ("count_pages", ["totals", "--id", "1", "--ids", "2"]),
            ("extract_isbn", ["scan", "--id", "1"]),
            ("find_duplicates", ["search", "--id", "1", "--ids", "2"]),
            ("find_duplicates", ["search", "--id", "1", "--against", str(against)]),
            ("find_duplicates", ["exempt", "--list"]),
            ("find_duplicates", ["merge", "--keeper", "1", "--id", "2"]),
            (
                "find_duplicates",
                ["remove-duplicate-formats", "--id", "1", "--format", "EPUB"],
            ),
            ("find_duplicates", ["delete", "--id", "2"]),
            ("find_duplicates", ["variations"]),
            (
                "find_duplicates",
                ["rename", "--kind", "authors", "--from", "A", "--to", "B"],
            ),
            ("library_codes", ["scan", "--search", "id:0"]),
            ("tag_mapper", ["apply", "--rules", str(rules), "--id", "1"]),
            ("import_list", ["match", "--input", str(book_list)]),
            (
                "import_list",
                ["sync", "--input", str(book_list), "--update", "authors"],
            ),
            (
                "manage_series",
                ["renumber", "--id", "1", "--ids", "2", "--series", "Example"],
            ),
            (
                "modify_epub",
                ["modify", "--search", "id:0", "--remove-calibre-bookmarks"],
            ),
            ("quality_check", ["check", "--id", "1", "--family", "metadata"]),
            ("quality_check", ["fix", "--id", "1", "--key", "fix_author_sort"]),
            ("quality_check", ["search-epub", "--history"]),
            ("quality_check", ["exclude", "--list"]),
            ("verify_formats", ["scan", "--ids", "1"]),
            ("verify_formats", ["baseline", "--ids", "1"]),
        ]
        with offline_network(), mock.patch("shutil.which", return_value=None):
            for plugin, argv in cases:
                with self.subTest(plugin=plugin, verb=argv[0]):
                    report.unlink(missing_ok=True)
                    if plugin == "compress_pdf" and argv[0] == "compress":
                        # #156: a setup-refused compress (this case's
                        # input is missing) exits 2 writing no report and
                        # no stdout payload, by design.
                        flag = (
                            "--output-format"
                            if argv[0] == "remove-duplicate-formats"
                            else "--format"
                        )
                        out_code, stdout, err = self.run_verb(
                            [*argv, "--quiet", flag, "json"], plugin_name=plugin
                        )
                        self.assertEqual(out_code, 2)
                        self.assertIn("expected a readable PDF", err)
                        self.assertNotIn("{", stdout)
                        file_code, _t, _e = self.run_verb(
                            [*argv, "--quiet", "--json", str(report)],
                            plugin_name=plugin,
                        )
                        self.assertEqual(file_code, 2)
                        self.assertFalse(report.is_file())
                        continue
                    flag = (
                        "--output-format"
                        if argv[0] == "remove-duplicate-formats"
                        else "--format"
                    )
                    out_code, stdout, err = self.run_verb(
                        [*argv, "--quiet", flag, "json"], plugin_name=plugin
                    )
                    self.assertTrue(stdout.strip(), err)
                    file_code, text, err = self.run_verb(
                        [*argv, "--quiet", "--json", str(report)], plugin_name=plugin
                    )
                    self.assertEqual(file_code, out_code, text + err)
                    self.assertTrue(report.is_file(), text + err)
                    expected = json.loads(stdout)
                    found = json.loads(report.read_text())
                    if plugin == "find_duplicates" and argv[0] == "search":
                        self.assertTrue(expected.pop("timestamp"))
                        self.assertTrue(found.pop("timestamp"))
                    # The two runs may straddle a second boundary; per-run
                    # timestamps are not part of the parity contract.
                    for payload in (expected, found):
                        if not isinstance(payload, dict):
                            continue
                        progress = payload.get("progress")
                        if isinstance(progress, dict):
                            progress.pop("pass_started", None)
                    self.assertEqual(found, expected)

    def test_report_guard_refuses_a_link_in_the_library_before_apply(self):
        marker = self.tmp / "report.json"
        marker.write_text("prior report")
        link = self.scratch.parent / "report.json"
        link.symlink_to(marker)
        for plugin, args in (
            ("find_duplicates", ["delete", "--id", "1"]),
            ("modify_epub", ["modify", "--id", "1", "--remove-os-artifacts"]),
            ("count_pages", ["totals", "--id", "1"]),
            ("quality_check", ["check", "--id", "1"]),
            ("audit_isbns", ["scan", "--id", "1"]),
            ("conversion_overrides", ["scan", "--id", "1"]),
            ("comments_census", ["scan", "--id", "1"]),
            ("resize_cover", ["resize", "--id", "1", "--width", "9", "--height", "9"]),
            ("library_codes", ["scan", "--id", "1"]),
            ("verify_formats", ["scan", "--id", "1"]),
            ("verify_formats", ["baseline", "--id", "1"]),
        ):
            with self.subTest(plugin=plugin):
                rc, out, err = self.run_verb(
                    [*args, "--json", str(link)], plugin_name=plugin, apply=True
                )
                self.assertEqual((rc, out), (2, ""), err)
                self.assertIn("inside the library", err)
        self.assertTrue(link.is_symlink())
        self.assertEqual(marker.read_text(), "prior report")
        with db_connect(self.scratch) as conn:
            self.assertIsNotNone(
                conn.execute("SELECT id FROM books WHERE id = 1").fetchone()
            )
        self.assertEqual(list(self.backup_dir.iterdir()), [])

    def test_spot_check_quiet_keeps_summary_and_reports(self):
        report, bundle = self.tmp / "spot.tsv", self.tmp / "spot.txt"
        rc, out, err = self.run_verb(
            [
                "scan",
                "--n",
                "0",
                "--report",
                str(report),
                "--bundle",
                str(bundle),
                "--quiet",
            ],
            plugin_name="spot_check",
            capabilities=("read",),
        )
        self.assertEqual(rc, 0, err)
        self.assertNotIn("Sampling", out)
        self.assertIn("flagged: 0/0", out)
        self.assertTrue(report.is_file())
        self.assertTrue(bundle.is_file())

    def test_pdf_report_cannot_overwrite_its_input(self):
        source = self.tmp / "fixture.pdf"
        original = b"%PDF-1.4"
        source.write_bytes(original)
        for verb in ("inspect", "compress"):
            with self.subTest(verb=verb):
                rc, out, err = self.run_verb(
                    [verb, str(source), "--json", str(source)],
                    plugin_name="compress_pdf",
                )
                self.assertEqual((rc, out), (2, ""), err)
                self.assertIn("different paths", err)
                self.assertEqual(source.read_bytes(), original)


class TestDryRunDeprecation(PluginTestCase):
    """#228: the legacy --dry-run shadow is hidden from help, warns on
    use, and still honors its meaning."""

    def test_help_hides_the_flag(self):
        for plugin, verb in (
            ("extract_isbn", "scan"),
            ("find_duplicates", "delete"),
            ("quality_check", "fix"),
        ):
            with self.subTest(plugin=plugin, verb=verb):
                rc, out, err = self.run_verb([verb, "--help"], plugin_name=plugin)
                self.assertEqual(rc, 0, err or out)
                self.assertNotIn("--dry-run", out + err)

    def test_the_flag_still_works_and_warns(self):
        code, out, err = self.run_verb(
            ["delete", "--ids", "1", "--dry-run", "--format", "json"],
            plugin_name="find_duplicates",
            capabilities=("read", "write"),
        )
        self.assertEqual(code, 0, err or out)
        self.assertIn("WARNING: --dry-run is deprecated", err)
        self.assertIn('"dry_run": true', out)


if __name__ == "__main__":
    unittest.main()
