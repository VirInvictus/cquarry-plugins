"""Host-gated tests for the optional network and PDF tools."""

import contextlib
import errno
import io
import json
import unittest
from subprocess import CompletedProcess
from unittest import mock

from tests._harness import (
    PluginTestCase,
    db_connect,
    load_plugin,
    offline_network,
    verify,
)

SRU_RESPONSE = b"""<searchRetrieveResponse xmlns="http://www.loc.gov/zing/srw/">
  <records><record><recordIdentifier>9912345678</recordIdentifier><recordData><mods xmlns="http://www.loc.gov/mods/v3">
    <identifier type="isbn">9780140445688</identifier>
    <identifier type="lccn">9912345678</identifier>
    <classification authority="lcc">PR6023.A93</classification>
    <classification authority="ddc">823.912</classification>
  </mods></recordData></record></records>
</searchRetrieveResponse>"""


class TestLibraryCodes(PluginTestCase):
    PLUGIN_NAME = "library_codes"

    def test_refresh_bypasses_local_cache_and_validates_code_shapes(self):
        plugin = load_plugin("library_codes")
        self.assertTrue(plugin.valid_lcc("PR6023.A93"))
        self.assertTrue(plugin.valid_ddc("823.912"))
        for code in ("MLCM 2024/1", "MLCS 2024/1", "ACQUISITION IN PROCESS", ""):
            self.assertFalse(plugin.valid_lcc(code))
        for code in ("[Fic]", "fiction", ""):
            self.assertFalse(plugin.valid_ddc(code))
        cache = self.tmp / "response-cache.json"
        args = ["scan", "--id", "1", "--cache", str(cache), "--format", "json"]
        with (
            offline_network(),
            mock.patch(
                "urllib.request.OpenerDirector.open",
                side_effect=lambda *a, **kw: io.BytesIO(SRU_RESPONSE),
            ) as request,
        ):
            for i, options in enumerate(([], [], ["--refresh"])):
                rc, out, err = self.run_verb(
                    [*args, *options], capabilities=("read", "write", "network")
                )
                self.assertEqual(rc, 0, out + err)
                self.assertEqual(request.call_count, (1, 1, 2)[i])
                self.assertEqual(json.loads(out)["writes"][0]["value"], "PR6023.A93")

    def test_classification_reports_record_conflicts_and_explicit_choice(self):
        first = SRU_RESPONSE.partition(b"<records>")[2].partition(b"</records>")[0]
        second = (
            first.replace(b"9912345678", b"9912345679")
            .replace(b"PR6023.A93", b"QA76")
            .replace(b'<classification authority="ddc">823.912</classification>', b"")
        )
        response = SRU_RESPONSE.replace(first, first + second)
        cache = self.tmp / "record-cache.json"
        args = [
            "scan",
            "--id",
            "1",
            "--cache",
            str(cache),
            "--format",
            "json",
            "--delay",
            "0",
        ]
        with (
            offline_network(),
            mock.patch(
                "urllib.request.OpenerDirector.open",
                side_effect=lambda *a, **kw: io.BytesIO(response),
            ) as transport,
        ):
            code, out, err = self.run_verb(
                args, capabilities=("read", "write", "network")
            )
            self.assertEqual(code, 0, out + err)
            report = json.loads(out)
            decision = report["books"][0]["classification"]
            self.assertEqual(decision["status"], "review_required")
            self.assertEqual(set(decision["conflicts"]["lcc"]), {"QA76", "PR6023.A93"})
            self.assertEqual(report["writes"], [])
            self.assertEqual(
                decision["selected"]["ddc"]["records"][0]["record_url"],
                "https://lccn.loc.gov/9912345678",
            )
            self.assertEqual(decision["source"], "live")
            self.assertEqual(len(decision["response_sha256"]), 64)
            code, out, err = self.run_verb(
                [*args, "--record-id", "9912345679"],
                capabilities=("read", "write", "network"),
            )
            self.assertEqual(code, 0, out + err)
            report = json.loads(out)
            self.assertEqual(
                report["writes"], [{"book": 1, "type": "lcc", "value": "QA76"}]
            )
            self.assertEqual(report["books"][0]["classification"]["source"], "cache")
            self.assertEqual(transport.call_count, 1)

    def test_reviewed_record_choice_applies_through_the_write_gate(self):
        first = SRU_RESPONSE.partition(b"<records>")[2].partition(b"</records>")[0]
        second = first.replace(b"9912345678", b"9912345679").replace(
            b"PR6023.A93", b"QA76"
        )
        response = SRU_RESPONSE.replace(first, first + second)
        args = ["scan", "--id", "1", "--no-cache", "--delay", "0", "--format", "json"]

        def stored():
            with db_connect(self.scratch) as connection:
                return connection.execute(
                    "SELECT val FROM identifiers WHERE book = 1 AND type = 'lcc'"
                ).fetchall()

        with (
            offline_network(),
            mock.patch(
                "urllib.request.OpenerDirector.open",
                side_effect=lambda *a, **kw: io.BytesIO(response),
            ),
        ):
            for choice, expected in (
                ([], []),
                (["--record-id", "9900000000"], []),
                (["--record-id", " 9912345679 "], [("QA76",)]),
            ):
                with self.subTest(choice=choice):
                    code, out, err = self.run_verb(
                        [*args, *choice],
                        apply=True,
                        capabilities=("read", "write", "network"),
                    )
                    self.assertEqual(code, 0, out + err)
                    self.assertEqual(json.loads(out)["applied"], bool(expected))
                    self.assertEqual(stored(), expected)
        self.assertTrue(list(self.backup_dir.rglob("*.db")))

    def test_multi_isbn_and_work_level_records_are_classified_by_evidence(self):
        plugin = load_plugin("library_codes")
        target = {
            "isbn": "9780140445688",
            "title": "Atlas",
            "authors": ["Alex Rivera"],
        }
        evidence = plugin._record_evidence(
            SRU_RESPONSE.replace(
                b'<identifier type="lccn">',
                b'<identifier type="isbn">9780195019193</identifier>'
                b'<identifier type="lccn">',
            ),
            "sample",
            "https://example.invalid",
        )
        codes, decision = plugin._select_classifications(
            evidence, target, "isbn", None, False
        )
        self.assertEqual((codes, decision["status"]), ({}, "review_required"))
        self.assertEqual(
            (decision["records"][0]["match"], decision["records"][0]["reason"]),
            ("ambiguous", "catalogue record lists several distinct ISBNs"),
        )
        codes, decision = plugin._select_classifications(
            evidence, target, "isbn", "9912345678", False
        )
        self.assertEqual(codes["lcc"], "PR6023.A93")
        self.assertEqual(decision["reviewed_record_id"], "9912345678")

        named = SRU_RESPONSE.replace(
            b"<classification",
            b"<titleInfo><title>Atlas</title></titleInfo><name>"
            b'<namePart type="family">Rivera</namePart>'
            b'<namePart type="given">Alex</namePart></name><classification',
            1,
        ).replace(b'<identifier type="isbn">9780140445688</identifier>', b"")
        work = plugin._record_evidence(named, "sample", "https://example.invalid")
        for via, status, match in (
            ("work", "matched", "work"),
            ("isbn", "review_required", "ambiguous"),
        ):
            with self.subTest(via=via):
                codes, decision = plugin._select_classifications(
                    work, target, via, None, False
                )
                self.assertEqual(decision["status"], status)
                self.assertEqual(decision["records"][0]["match"], match)
                self.assertEqual(bool(codes), status == "matched")

    def test_classification_unverified_legacy_cache_and_edition_conflict_are_held(self):
        plugin = load_plugin("library_codes")
        target = {
            "isbn": "9780195019193",
            "title": "Example",
            "authors": ["John Smith"],
        }
        codes, decision = plugin._select_classifications(
            {"lcc": "QA76"}, target, "isbn", None, True
        )
        self.assertEqual(codes, {})
        self.assertEqual(decision["source"], "legacy_cache")
        response = plugin._record_evidence(
            SRU_RESPONSE, "sample", "https://example.invalid"
        )
        codes, decision = plugin._select_classifications(
            response, target, "isbn", "9912345678", False
        )
        self.assertEqual(codes, {})
        self.assertEqual(decision["status"], "review_required")
        self.assertEqual(decision["records"][0]["reason"], "catalogue ISBN differs")

    def test_host_approval_probe_with_empty_selection(self):
        with offline_network():
            report, _, _ = verify(self.plugin_dir(), scratch_root=self.tmp / "verify")
        self.assertTrue(report.ok, report.lines)
        self.assertTrue(
            any("probe 'scan --id 999999' exited 0" in line for line in report.lines)
        )

    def test_preview_then_apply_through_the_host(self):
        from io import BytesIO

        with (
            offline_network(),
            mock.patch(
                "urllib.request.OpenerDirector.open",
                side_effect=lambda *a, **kw: BytesIO(SRU_RESPONSE),
            ) as request,
        ):
            for apply in (False, True):
                rc, output, err = self.run_verb(
                    ["scan", "--id", "1", "--write-ddc", "--no-cache", "--delay", "0"],
                    apply=apply,
                    capabilities=("read", "write", "network"),
                )
                self.assertEqual(rc, 0, err)
                self.assertIn("2 identifier(s)", output)
                with db_connect(self.scratch) as connection:
                    identifiers = dict(
                        connection.execute(
                            "SELECT type, val FROM identifiers WHERE book = 1 AND type IN ('lcc', 'ddc')"
                        )
                    )
                if apply:
                    self.assertEqual(
                        identifiers, {"lcc": "PR6023.A93", "ddc": "823.912"}
                    )
                else:
                    self.assertEqual(identifiers, {})
        self.assertEqual(request.call_count, 2)
        self.assertTrue(list(self.backup_dir.rglob("*.db")))

    def test_json_search_and_quiet_do_not_start_progress_or_sleep_after_final_lookup(
        self,
    ):
        with (
            offline_network(),
            mock.patch(
                "urllib.request.OpenerDirector.open",
                side_effect=lambda *a, **kw: io.BytesIO(SRU_RESPONSE),
            ) as request,
            mock.patch("time.sleep") as sleep,
            mock.patch("vir_tui.core.print_header") as banner,
            mock.patch("vir_tui.core.tqdm") as progress,
        ):
            for selector in ("--ids", "--search"):
                with self.subTest(selector=selector):
                    value = "1" if selector == "--ids" else "id:1"
                    code, out, err = self.run_verb(
                        [
                            "scan",
                            selector,
                            value,
                            "--quiet",
                            "--no-cache",
                            "--format",
                            "json",
                        ],
                        capabilities=("read", "write", "network"),
                    )
                    self.assertEqual(code, 0, out + err)
                    result = json.loads(out)
                    self.assertEqual([row["id"] for row in result["books"]], [1])
                    self.assertEqual(
                        result["writes"],
                        [{"book": 1, "type": "lcc", "value": "PR6023.A93"}],
                    )
                    self.assertTrue(result["dry_run"])
                    self.assertFalse(result["applied"])
            banner.assert_not_called()
            progress.assert_not_called()
            sleep.assert_not_called()
            self.assertEqual(request.call_count, 2)

    def test_ddc_scan_keeps_curated_lcc_and_skips_its_worklist_entry(self):
        for response in (
            SRU_RESPONSE,
            SRU_RESPONSE.replace(
                b'<classification authority="lcc">PR6023.A93</classification>', b""
            ),
        ):
            with db_connect(self.scratch) as db:
                db.execute(
                    "DELETE FROM identifiers WHERE book=1 AND type IN ('lcc', 'ddc')"
                )
                db.execute(
                    "INSERT INTO identifiers(book, type, val) VALUES (1, 'lcc', 'QA76')"
                )
            with (
                self.subTest(has_lcc=b"PR6023.A93" in response),
                offline_network(),
                mock.patch(
                    "urllib.request.OpenerDirector.open",
                    return_value=io.BytesIO(response),
                ),
            ):
                worklist = self.tmp / "misses.tsv"
                rc, output, err = self.run_verb(
                    [
                        "scan",
                        "--id",
                        "1",
                        "--write-ddc",
                        "--no-cache",
                        "--delay",
                        "0",
                        "--misses-file",
                        str(worklist),
                    ],
                    apply=True,
                    capabilities=("read", "write", "network"),
                )
                self.assertEqual(rc, 0, err)
                self.assertIn("1 identifier(s)", output)
                self.assertFalse(worklist.exists())
                with db_connect(self.scratch) as db:
                    codes = dict(
                        db.execute(
                            "SELECT type, val FROM identifiers WHERE book=1 AND type IN ('lcc', 'ddc')"
                        )
                    )
                    self.assertEqual(codes, {"lcc": "QA76", "ddc": "823.912"})

    def test_sru_quotes_isbns_and_matches_piped_authors(self):
        from urllib.parse import parse_qs, urlsplit

        plugin = load_plugin("library_codes")
        query = plugin.isbn_query("978 0140445688")
        self.assertEqual(query, 'bath.isbn="978 0140445688"')
        url = plugin.sru_url(plugin.isbn_query("identifier/part"))
        self.assertIn("%2F", urlsplit(url).query)
        self.assertEqual(
            parse_qs(urlsplit(url).query)["query"], ['bath.isbn="identifier/part"']
        )
        self.assertEqual(plugin.author_surname("Smith| John"), "smith")
        response = SRU_RESPONSE.replace(
            b"<classification",
            b"<titleInfo><title>Example</title></titleInfo><name><namePart>Smith, John</namePart></name><classification",
            1,
        )
        self.assertEqual(
            plugin.parse_mods_for_author(response, "Smith| John", "Example")["lcc"],
            "PR6023.A93",
        )

    def test_work_fallback_requires_compatible_author_and_full_title(self):
        plugin = load_plugin("library_codes")
        response = SRU_RESPONSE.replace(
            b"<classification",
            b"""<titleInfo><title>Atlas</title><subTitle>Second Volume</subTitle></titleInfo>
            <name><namePart type="family">Rivera</namePart><namePart type="given">Alex</namePart></name>
            <classification""",
            1,
        )
        self.assertEqual(
            plugin.parse_mods_for_author(
                response, "Jamie Rivera", "Atlas: Second Volume"
            ),
            {},
        )
        self.assertEqual(
            plugin.parse_mods_for_author(response, "A. Rivera", "Atlas: First Volume"),
            {},
        )
        self.assertEqual(
            plugin.parse_mods_for_author(response, "A. Rivera", "Atlas: Second Volume")[
                "lcc"
            ],
            "PR6023.A93",
        )
        self.assertNotEqual(
            plugin.work_cache_key("Atlas: First Volume", "Alex Rivera"),
            plugin.work_cache_key("Atlas: Second Volume", "Alex Rivera"),
        )
        self.assertNotEqual(
            plugin.work_cache_key("Atlas: First Volume", "Alex Rivera"),
            plugin.work_cache_key("Atlas: First Volume", "Jamie Rivera"),
        )

    def test_sru_query_escaping_and_the_first_valid_classification(self):
        plugin = load_plugin("library_codes")
        self.assertEqual(plugin.work_query("Path\\"), 'bath.title="Path\\\\"')
        response = SRU_RESPONSE.replace(
            b'<classification authority="lcc">',
            b'<classification authority="lcc">IN PROCESS</classification><classification authority="lcc">',
            1,
        )
        self.assertEqual(plugin.parse_mods(response)["lcc"], "PR6023.A93")

    def test_sru_fallback_keeps_colon_titled_works_in_separate_cache_slots(self):
        with db_connect(self.scratch) as db:
            db.execute("UPDATE books SET title = 'Atlas: First Volume' WHERE id = 1")
            db.execute("UPDATE books SET title = 'Atlas: Second Volume' WHERE id = 2")
            db.execute(
                "INSERT INTO identifiers(book, type, val) VALUES (2, 'isbn', '9780195019193')"
            )
            db.execute("DELETE FROM books_authors_link WHERE book = 2")
            db.execute(
                "INSERT INTO books_authors_link(book, author) "
                "SELECT 2, author FROM books_authors_link WHERE book = 1"
            )
            author = db.execute(
                "SELECT name FROM authors JOIN books_authors_link ON authors.id = author "
                "WHERE book = 1"
            ).fetchone()[0]
        from xml.sax.saxutils import escape

        heading = escape(author.replace("|", ","))
        records = "".join(
            f'<record><recordData><mods xmlns="http://www.loc.gov/mods/v3">'
            f"<titleInfo><title>Atlas</title><subTitle>{subtitle}</subTitle></titleInfo>"
            f"<name><namePart>{heading}</namePart></name>"
            f'<classification authority="lcc">{code}</classification>'
            f"</mods></recordData></record>"
            for subtitle, code in (("First Volume", "QA76"), ("Second Volume", "QB76"))
        )
        response = (
            '<searchRetrieveResponse xmlns="http://www.loc.gov/zing/srw/">'
            f"<records>{records}</records></searchRetrieveResponse>"
        ).encode()
        miss = b'<searchRetrieveResponse xmlns="http://www.loc.gov/zing/srw/"/>'
        cache = self.tmp / "work-cache.json"
        args = [
            "scan",
            "--ids",
            "1,2",
            "--sru-fallback",
            "--delay",
            "0",
            "--cache",
            str(cache),
            "--format",
            "json",
        ]
        with (
            offline_network(),
            mock.patch(
                "urllib.request.OpenerDirector.open",
                side_effect=[
                    io.BytesIO(body) for body in (miss, response, miss, response)
                ],
            ) as transport,
        ):
            rc, out, err = self.run_verb(args, capabilities=("read", "network"))
        self.assertEqual(rc, 0, out + err)
        self.assertEqual(
            [(row["lcc"], row["via"]) for row in json.loads(out)["books"]],
            [("QA76", "work"), ("QB76", "work")],
        )
        self.assertEqual(transport.call_count, 4)
        self.assertEqual(
            sum(key.startswith("work:v2:") for key in json.loads(cache.read_text())), 2
        )

    def test_library_codes_preflights_output_paths_even_on_empty_selection(self):
        for flag in ("--cache", "--misses-file"):
            for destination in (self.scratch.parent / "invalid.txt", self.tmp):
                with (
                    self.subTest(flag=flag, destination=destination),
                    offline_network(),
                ):
                    rc, out, err = self.run_verb(
                        [
                            "scan",
                            "--search",
                            "id:0",
                            flag,
                            str(destination),
                            "--format",
                            "json",
                        ],
                        capabilities=("read", "network"),
                    )
                    self.assertEqual(rc, 2, out + err)
                    self.assertEqual(out, "")

    def test_cache_reuses_valid_lookup_and_does_not_cache_invalid_responses(self):
        from io import BytesIO

        cache = self.tmp / "lookup.json"
        args = ["scan", "--id", "1", "--cache", str(cache), "--delay", "0"]
        diagnostic = (
            b'<searchRetrieveResponse xmlns="http://www.loc.gov/zing/srw/">'
            b"<diagnostics>"
            b'<diagnostic xmlns="http://www.loc.gov/zing/srw/diagnostic/">'
            b"<message>refused</message></diagnostic>"
            b"</diagnostics></searchRetrieveResponse>"
        )
        with (
            offline_network(),
            mock.patch("time.sleep"),
            mock.patch("urllib.request.OpenerDirector.open") as request,
        ):
            for bad in (b"<html>Unavailable</html>", diagnostic):
                request.side_effect = lambda *a, **kw: BytesIO(bad)
                self.run_verb(args, capabilities=("read", "write", "network"))
                self.assertEqual(json.loads(cache.read_text()), {})
            request.reset_mock()
            request.side_effect = lambda *a, **kw: BytesIO(SRU_RESPONSE)
            for _ in range(2):
                code, _, err = self.run_verb(
                    args, capabilities=("read", "write", "network")
                )
                self.assertEqual(code, 0, err)
            request.assert_called_once()
            self.assertEqual(
                json.loads(cache.read_text())["9780140445688"]["lcc"], "PR6023.A93"
            )
            self.assertEqual(
                load_plugin("library_codes").sanitize_codes(
                    {"lcc": "IN PROCESS", "ddc": "[Fic]"}
                ),
                {},
            )

    def test_corrupt_cache_recovers_on_scan(self):
        cache = self.tmp / "cache.json"
        cache.write_bytes(b"\xff")
        with (
            offline_network(),
            mock.patch(
                "urllib.request.OpenerDirector.open",
                return_value=io.BytesIO(SRU_RESPONSE),
            ),
        ):
            code, output, err = self.run_verb(
                ["scan", "--id", "1", "--cache", str(cache), "--delay", "0"],
                capabilities=("read", "network"),
            )
        self.assertEqual(code, 0, err)
        self.assertIn("1 identifier(s)", output)
        self.assertTrue(json.loads(cache.read_text()))

    def test_report_paths_are_checked_against_resolved_library_root(self):
        plugin = load_plugin("library_codes")
        alias = self.tmp / "alias"
        alias.symlink_to(self.scratch.parent, target_is_directory=True)
        for flag in ("--cache", "--misses-file"):
            with (
                self.subTest(flag=flag),
                self.make_context(capabilities=("read", "network")) as context,
                mock.patch.object(
                    type(context),
                    "library_dir",
                    new_callable=mock.PropertyMock,
                    return_value=alias,
                ),
                mock.patch.object(
                    plugin,
                    "fetch_codes",
                    side_effect=AssertionError("lookup after invalid path"),
                ),
                offline_network(),
                contextlib.redirect_stdout(io.StringIO()),
                contextlib.redirect_stderr(io.StringIO()) as stderr,
            ):
                code = plugin.scan(
                    context,
                    ["--id", "1", flag, str(self.scratch.parent / "report")],
                )
                self.assertEqual(code, 2)
                self.assertIn("destination is inside the library", stderr.getvalue())

    def test_interrupted_lookup_cancels_apply_and_preserves_enabled_cache(self):
        with db_connect(self.scratch) as db:
            db.execute(
                "INSERT INTO identifiers(book, type, val) VALUES (2, 'isbn', '9780140328721')"
            )
        cache = self.tmp / "responses.json"
        args = ["scan", "--ids", "1,2", "--format", "json", "--delay", "0"]
        capabilities = ("read", "write", "network")
        for cache_args in (["--no-cache"], ["--cache", str(cache)]):
            with (
                self.subTest(cache_args=cache_args),
                offline_network(),
                mock.patch("time.sleep"),
                mock.patch(
                    "urllib.request.OpenerDirector.open",
                    side_effect=[io.BytesIO(SRU_RESPONSE), KeyboardInterrupt()],
                ),
                mock.patch(
                    "cquarry_cli.plugins.gates.WriteGate.apply",
                    side_effect=AssertionError("interrupted lookup reached apply"),
                ) as write,
            ):
                rc, out, err = self.run_verb(
                    [*args, *cache_args], apply=True, capabilities=capabilities
                )
                self.assertEqual(rc, 130, err)
                result = json.loads(out)
                self.assertTrue(result["interrupted"])
                self.assertTrue(result["aborted"])
                self.assertFalse(result["applied"])
                self.assertEqual([row["book"] for row in result["writes"]], [1])
                self.assertEqual("cached" in err, cache_args[0] == "--cache")
                write.assert_not_called()
        self.assertEqual(list(self.backup_dir.iterdir()), [])
        with db_connect(self.scratch) as db:
            self.assertFalse(
                db.execute("SELECT 1 FROM identifiers WHERE type = 'lcc'").fetchall()
            )
        with (
            offline_network(),
            mock.patch(
                "urllib.request.OpenerDirector.open",
                return_value=io.BytesIO(SRU_RESPONSE),
            ) as request,
        ):
            rc, out, err = self.run_verb(
                [*args, "--cache", str(cache)], apply=True, capabilities=capabilities
            )
            self.assertEqual(rc, 0, err)
            self.assertTrue(json.loads(out)["applied"])
            request.assert_called_once()

    def test_transport_failure_limit_stops_isbn_and_fallback_queries(self):
        plugin = load_plugin("library_codes")
        threshold = plugin.ABORT_AFTER_CONSECUTIVE_FAILURES
        targets = [
            dict(
                id=book_id,
                title=f"Book {book_id}",
                isbn=str(book_id),
                authors=["John Smith"],
                tag="",
                has_lcc=False,
                has_ddc=False,
            )
            for book_id in range(1, threshold + 2)
        ]
        for fallback in (False, True):
            with self.subTest(fallback=fallback):
                cache = self.tmp / "responses.json"
                cache.write_text(json.dumps({row["isbn"]: {} for row in targets}))
                cache_args = (
                    ["--cache", str(cache), "--sru-fallback"]
                    if fallback
                    else ["--no-cache"]
                )
                with (
                    self.make_context(capabilities=("read", "network")) as context,
                    offline_network(),
                    mock.patch.object(plugin, "load_targets", return_value=targets),
                    mock.patch("time.sleep"),
                    mock.patch(
                        "urllib.request.OpenerDirector.open",
                        side_effect=OSError("offline"),
                    ) as request,
                    contextlib.redirect_stdout(io.StringIO()) as out,
                    contextlib.redirect_stderr(io.StringIO()) as err,
                ):
                    rc = plugin.scan(
                        context,
                        ["--format", "json", "--delay", "0", *cache_args],
                    )
                self.assertEqual(rc, 1, err.getvalue())
                self.assertTrue(json.loads(out.getvalue())["aborted"])
                self.assertIn(
                    f"STOPPING: {threshold} consecutive failures", err.getvalue()
                )
                self.assertEqual(request.call_count, threshold * 3)

    def test_checkpoint_includes_fallback_queries(self):
        plugin = load_plugin("library_codes")
        targets = [
            dict(
                id=i,
                title=f"Book {i}",
                isbn=str(i),
                authors=["John Smith"],
                tag="",
                has_lcc=False,
                has_ddc=False,
            )
            for i in range(1, 14)
        ]
        cache = self.tmp / "cache.json"
        cache.write_text('{"1": {}}')
        with (
            self.make_context(capabilities=("read", "network")) as context,
            offline_network(),
            mock.patch.object(plugin, "load_targets", return_value=targets),
            mock.patch.object(plugin, "fetch_codes", return_value={}) as fetch,
            mock.patch.object(plugin, "save_cache", wraps=plugin.save_cache) as save,
            contextlib.redirect_stdout(io.StringIO()),
        ):
            rc = plugin.scan(
                context,
                [
                    "--cache",
                    str(cache),
                    "--misses-file",
                    str(self.tmp / "misses.tsv"),
                    "--sru-fallback",
                    "--delay",
                    "0",
                    "--quiet",
                ],
            )
        self.assertEqual(rc, 0)
        self.assertEqual(fetch.call_count, 25)
        self.assertEqual(save.call_count, 2)


class TestCompressPDF(PluginTestCase):
    PLUGIN_NAME = "compress_pdf"

    def test_inspect_never_selects_an_existing_pdf_as_its_report(self):
        folder = self.tmp / "documents"
        folder.mkdir()
        pdf = folder / "small.PDF"
        pdf.write_bytes(b"%PDF-1.4")
        with (
            mock.patch("subprocess.check_output") as probe,
            mock.patch("cquarry_cli.plugins.gates.PluginContext.open_output") as writer,
        ):
            rc, _, err = self.run_verb(
                ["inspect", str(folder), "--min-size-mb", "50", "--json", str(pdf)]
            )
            self.assertEqual(rc, 2, err)
            probe.assert_not_called()
            writer.assert_not_called()
        self.assertEqual(pdf.read_bytes(), b"%PDF-1.4")

    def test_export_preflights_directory_in_preview_and_apply(self):
        pdf = self.tmp / "file.pdf"
        pdf.write_bytes(b"%PDF-1.4")
        non_directory = self.tmp / "out"
        non_directory.touch()
        with mock.patch(
            "subprocess.run", side_effect=AssertionError("started worker")
        ) as worker:
            for apply in (False, True):
                for out_dir in (non_directory, non_directory / "nested"):
                    with self.subTest(apply=apply, out_dir=out_dir):
                        rc, _, err = self.run_verb(
                            ["compress", str(pdf), "--out-dir", str(out_dir)],
                            apply=apply,
                        )
                        self.assertEqual(rc, 2, err)
                        self.assertIn("non-directory", err)
            worker.assert_not_called()

    def test_uncatalogued_pdf_needs_export_directory_in_preview_and_apply(self):
        pdf = self.tmp / "standalone.pdf"
        pdf.write_bytes(b"%PDF-1.4")
        with (
            mock.patch("shutil.which", return_value="/mock/gs"),
            mock.patch("subprocess.check_output") as probe,
            mock.patch("subprocess.run") as worker,
        ):
            for apply in (False, True):
                with self.subTest(apply=apply):
                    rc, _, err = self.run_verb(["compress", str(pdf)], apply=apply)
                    self.assertEqual(rc, 2)
                    self.assertIn("use --out-dir", err)
            probe.assert_not_called()
            worker.assert_not_called()

    def test_preview_requires_unused_export_filename(self):
        pdf = self.tmp / "standalone.pdf"
        pdf.write_bytes(b"%PDF-1.4")
        output = self.tmp / "outputs"
        output.mkdir()
        destination = output / pdf.name
        destination.symlink_to(output / "unused.pdf")
        with (
            mock.patch("shutil.which", return_value="/mock/gs"),
            mock.patch("subprocess.check_output") as probe,
            mock.patch("subprocess.run") as worker,
        ):
            rc, _, err = self.run_verb(["compress", str(pdf), "--out-dir", str(output)])
        self.assertEqual(rc, 2)
        self.assertIn("unused path", err)
        probe.assert_not_called()
        worker.assert_not_called()

    def test_pdf_probes_handle_missing_files_and_bad_output(self):
        plugin = load_plugin("compress_pdf")
        pdf = self.tmp / "missing.pdf"
        with mock.patch("shutil.which", return_value=None):
            self.assertIsNone(plugin.pdf_features(pdf)["pages"])

        pdf.write_bytes(b"%PDF-1.4")
        with (
            mock.patch("shutil.which", return_value="/mock/probe"),
            mock.patch(
                "subprocess.run",
                return_value=CompletedProcess([], 0, stdout="Pages: unknown\n"),
            ),
        ):
            self.assertIsNone(plugin.page_count(pdf))
            self.assertIsNone(plugin.pdf_features(pdf)["pages"])
        with (
            mock.patch("shutil.which", return_value="/mock/probe"),
            mock.patch("subprocess.run", side_effect=FileNotFoundError),
        ):
            self.assertIsNone(plugin.page_count(pdf))
            self.assertIsNone(plugin.pdf_features(pdf)["pages"])

    def test_pdfinfo_supplies_page_count_and_structural_fields(self):
        plugin = load_plugin("compress_pdf")
        pdf = self.tmp / "document.pdf"
        pdf.write_bytes(b"%PDF-1.4")
        with (
            mock.patch(
                "shutil.which",
                side_effect=lambda tool: "/mock/pdfinfo" if tool == "pdfinfo" else None,
            ),
            mock.patch(
                "subprocess.run",
                return_value=CompletedProcess(
                    [],
                    0,
                    stdout="Pages: 9\nForm: AcroForm\nOptimized: yes\nTagged: no\n",
                ),
            ) as probe,
        ):
            self.assertEqual(plugin.page_count(pdf), 9)
            fields = plugin.pdf_features(pdf)
        self.assertEqual(
            (fields["pages"], fields["form"], fields["optimized"], fields["tagged"]),
            (9, "AcroForm", True, False),
        )
        self.assertEqual(probe.call_count, 2)

    def test_inspect_finds_uppercase_pdf_extensions(self):
        folder = self.tmp / "documents"
        folder.mkdir()
        (folder / "example.PDF").write_bytes(b"%PDF-1.4")
        with mock.patch("shutil.which", return_value=None):
            rc, out, err = self.run_verb(["inspect", str(folder), "--min-size-mb", "0"])
        self.assertEqual(rc, 0, err)
        self.assertIn("example.PDF", out)
        with mock.patch("shutil.which", return_value=None):
            rc, out, err = self.run_verb(
                ["inspect", str(folder), "--min-size-mb", "0", "--format", "json"]
            )
        self.assertEqual(rc, 0, err)
        self.assertEqual(
            json.loads(out)["files"][0]["path"], str(folder / "example.PDF")
        )

    def test_catalogued_replacement_is_held_and_export_preserves_original(self):
        from pathlib import Path
        from subprocess import CompletedProcess

        from cquarry.write import WritableCalibreDB

        source = self.tmp / "source.pdf"
        source.write_bytes(b"%PDF-1.4\n" + b"x" * 200)
        new_pdf = b"%PDF-1.4\nsmall"
        with WritableCalibreDB(str(self.scratch)) as writer:
            book_id = writer.add_book("PDF fixture", ["Example"], formats=[source])
        with self.make_context() as context:
            pdf = context.format_paths(book_id)["PDF"]

        replacement = new_pdf
        input_profile = (
            "Pages: 1\nEncrypted: no\nForm: none\nJavaScript: no\nTagged: no\n"
        )
        signed = False
        output_pages = 1

        def run_worker(argv, **kwargs):
            tool = Path(argv[0]).name
            if tool == "pdfinfo":
                stdout = (
                    input_profile
                    if Path(argv[-1]).name == "source.pdf"
                    else f"Pages: {output_pages}\n"
                )
                return CompletedProcess(argv, 0, stdout=stdout, stderr="")
            if tool == "pdfsig":
                text = (
                    "Signature #1:"
                    if signed
                    else "File 'a' does not contain any signatures"
                )
                return CompletedProcess(
                    argv, 0 if signed else 2, stdout=text, stderr=""
                )
            if tool == "pdfdetach":
                return CompletedProcess(argv, 0, stdout="0 embedded files\n", stderr="")
            if tool == "pdftotext":
                self.assertEqual(argv[-1], "-")
                return CompletedProcess(argv, 0, stdout="sample body\f", stderr="")
            if tool in ("pdftoppm", "pdfimages", "pdftohtml"):
                return CompletedProcess(argv, 1, stdout="", stderr="")
            self.assertEqual(tool, "gs")
            destination = next(
                arg.removeprefix("-sOutputFile=")
                for arg in argv
                if arg.startswith("-sOutputFile=")
            )
            Path(destination).write_bytes(replacement)
            return CompletedProcess(argv, 0)

        export_dir = self.tmp / "exports"
        export_args = [
            "compress",
            str(pdf),
            "--out-dir",
            str(export_dir),
            "--format",
            "json",
        ]
        exported = export_dir / pdf.name
        with (
            mock.patch("shutil.which", side_effect=lambda name: "/mock/" + name),
            mock.patch("subprocess.run", side_effect=run_worker) as worker,
        ):
            for apply in (False, True):
                rc, out, err = self.run_verb(
                    ["compress", str(pdf), "--format", "json"], apply=apply
                )
                self.assertEqual(rc, 1, out + err)
                self.assertEqual(json.loads(out)["status"], "held")
            worker.assert_not_called()

            signed = True
            rc, out, err = self.run_verb(export_args, apply=True)
            self.assertEqual(rc, 1, out + err)
            self.assertIn("signed", json.loads(out)["reason"])
            self.assertFalse(
                any(call.args[0][0].endswith("/gs") for call in worker.call_args_list)
            )
            signed = False

            output_pages = 2
            rc, out, err = self.run_verb(export_args, apply=True)
            self.assertEqual(rc, 1, out + err)
            self.assertIn("page count", json.loads(out)["reason"])
            output_pages = 1

            replacement = pdf.read_bytes()
            rc, out, err = self.run_verb(export_args, apply=True)
            self.assertEqual(rc, 1, out + err)
            self.assertEqual(json.loads(out)["status"], "no_reduction")
            self.assertFalse(exported.exists())

            replacement = new_pdf
            rc, out, err = self.run_verb(export_args)
            self.assertEqual(rc, 0, out + err)
            self.assertEqual(json.loads(out)["status"], "preview")
            self.assertFalse(exported.exists())
            with mock.patch("os.link", side_effect=OSError(errno.EOPNOTSUPP, "link")):
                rc, out, err = self.run_verb(export_args, apply=True)
                refused, _, refusal = self.run_verb(export_args, apply=True)
            self.assertEqual(refused, 2, refusal)
            self.assertEqual(rc, 0, out + err)
            report = json.loads(out)
            self.assertEqual(report["status"], "exported")
            self.assertEqual(report["output"], str(exported))
            self.assertEqual(report["kind"], "derived_reading_copy")
            self.assertEqual(report["verification"], "page_text_preserved")
            self.assertEqual(exported.read_bytes(), new_pdf)
        self.assertEqual(pdf.read_bytes(), source.read_bytes())
        with self.make_context() as context:
            self.assertEqual(set(context.format_paths(book_id)), {"PDF"})

    def test_text_loss_and_image_only_verification_labels(self) -> None:
        # Issue #131: a candidate losing page text is held; a textless
        # (image-only) candidate exports with an explicit unavailable
        # label, never a preservation claim.
        from pathlib import Path
        from subprocess import CompletedProcess

        source = self.tmp / "scan.pdf"
        source.write_bytes(b"%PDF-1.4\n" + b"x" * 200)
        export_dir = self.tmp / "exports-text-loss"
        export_args = [
            "compress",
            str(source),
            "--out-dir",
            str(export_dir),
            "--format",
            "json",
        ]
        pages = {"source.pdf": "body one\fbody two", "compressed.pdf": "body one\f\f"}

        def run_worker(argv, **kwargs):
            tool = Path(argv[0]).name
            if tool == "pdfinfo":
                return CompletedProcess(
                    argv,
                    0,
                    stdout="Pages: 2\nEncrypted: no\nForm: none\nJavaScript: no\nTagged: no\n",
                    stderr="",
                )
            if tool == "pdfsig":
                return CompletedProcess(
                    argv, 2, stdout="File does not contain any signatures", stderr=""
                )
            if tool == "pdfdetach":
                return CompletedProcess(argv, 0, stdout="0 embedded files\n", stderr="")
            if tool == "pdftotext":
                self.assertEqual(argv[-1], "-")
                name = Path(argv[-2]).name
                return CompletedProcess(argv, 0, stdout=pages[name], stderr="")
            if tool == "gs":
                destination = next(
                    arg.removeprefix("-sOutputFile=")
                    for arg in argv
                    if arg.startswith("-sOutputFile=")
                )
                Path(destination).write_bytes(b"%PDF-1.4\n" + b"c" * 100)
                return CompletedProcess(argv, 0)
            if tool in ("pdftoppm", "pdfimages", "pdftohtml"):
                return CompletedProcess(argv, 1, stdout="", stderr="")
            raise AssertionError(f"unexpected tool {tool}")

        with (
            mock.patch("shutil.which", side_effect=lambda name: "/mock/" + name),
            mock.patch("subprocess.run", side_effect=run_worker),
        ):
            rc, out, err = self.run_verb(export_args, apply=True)
        self.assertEqual(rc, 1, out + err)
        self.assertIn("lost or changed text on page(s) [2]", json.loads(out)["reason"])
        self.assertFalse((export_dir / "scan.pdf").exists())

        # Image-only scan: the ORIGINAL is textless too (a born-image
        # scan), so no text was lost — the export proceeds but carries
        # the explicit unavailable label, never a preservation claim.
        pages["source.pdf"] = "\f\f"
        pages["compressed.pdf"] = "\f\f"
        with (
            mock.patch("shutil.which", side_effect=lambda name: "/mock/" + name),
            mock.patch("subprocess.run", side_effect=run_worker),
        ):
            rc, out, err = self.run_verb(export_args, apply=True)
        self.assertEqual(rc, 0, f"{out}\nSTDERR: {err}")
        report = json.loads(out)
        self.assertEqual(report["status"], "exported")
        self.assertEqual(
            report["verification"],
            "unavailable (image-only pages carry no text evidence)",
        )

        # A missing pdftotext also labels verification unavailable.
        def no_pdftotext(name):
            return None if name == "pdftotext" else "/mock/" + name

        export_dir = self.tmp / "exports-no-pdftotext"
        export_args = [
            "compress",
            str(source),
            "--out-dir",
            str(export_dir),
            "--format",
            "json",
        ]
        pages["compressed.pdf"] = "body one\fbody two"
        with (
            mock.patch("shutil.which", side_effect=no_pdftotext),
            mock.patch("subprocess.run", side_effect=run_worker),
        ):
            rc, out, err = self.run_verb(export_args, apply=True)
        self.assertEqual(rc, 0, out + err)
        self.assertEqual(
            json.loads(out)["verification"],
            "unavailable (pdftotext missing or failed)",
        )

    def test_export_refusal_names_the_path_and_nothing_else(self):
        pdf = self.tmp / "standalone.pdf"
        pdf.write_bytes(b"%PDF-1.4")
        taken = self.tmp / "taken"
        taken.mkdir()
        (taken / pdf.name).write_bytes(b"existing")
        (taken / "private-notes.txt").touch()
        library = self.scratch.parent
        for out_dir in (taken, library, library / "not-created"):
            with (
                self.subTest(out_dir=out_dir),
                mock.patch("shutil.which", return_value="/mock/gs"),
            ):
                rc, out, err = self.run_verb(
                    ["compress", str(pdf), "--out-dir", str(out_dir)]
                )
                self.assertEqual((rc, out), (2, ""))
                self.assertEqual(
                    err,
                    "ERROR: export requires an unused path outside the library: "
                    f"{out_dir.resolve() / pdf.name}\n",
                )
        self.assertFalse((library / "not-created").exists())

    def test_active_tagged_or_attached_pdfs_and_bad_workers_do_not_export(self):
        from pathlib import Path
        from subprocess import CompletedProcess

        source = self.tmp / "source.pdf"
        source.write_bytes(b"%PDF-1.4\n" + b"x" * 200)
        output = self.tmp / "out"
        args = ["compress", str(source), "--out-dir", str(output), "--format", "json"]
        clean = {"Encrypted": "no", "Form": "none", "JavaScript": "no", "Tagged": "no"}

        def worker(profile, attachments, candidate):
            def run(argv, **kwargs):
                tool = Path(argv[0]).name
                if tool == "gs":
                    target = next(a for a in argv if a.startswith("-sOutputFile="))
                    Path(target.removeprefix("-sOutputFile=")).write_bytes(candidate)
                    return CompletedProcess(argv, 0)
                stdout = {
                    "pdfinfo": "Pages: 1\n"
                    + "".join(f"{key}: {value}\n" for key, value in profile.items()),
                    "pdfsig": "File 'a' does not contain any signatures",
                    "pdfdetach": attachments,
                }[tool]
                return CompletedProcess(
                    argv, 2 if tool == "pdfsig" else 0, stdout=stdout, stderr=""
                )

            return run

        for profile, attachments, reason in (
            ({**clean, "JavaScript": "yes"}, "0 embedded files\n", "JavaScript"),
            ({**clean, "Tagged": "yes"}, "0 embedded files\n", "Tagged"),
            (clean, "1 embedded files\n1: notes.txt\n", "attachments"),
        ):
            with (
                self.subTest(reason=reason),
                mock.patch("shutil.which", side_effect=lambda name: "/mock/" + name),
                mock.patch(
                    "subprocess.run", side_effect=worker(profile, attachments, b"")
                ) as run,
            ):
                rc, out, err = self.run_verb(args, apply=True)
                self.assertEqual(rc, 1, out + err)
                report = json.loads(out)
                self.assertEqual(report["status"], "held")
                self.assertIn(reason, report["reason"])
                self.assertFalse(
                    any(call.args[0][0].endswith("/gs") for call in run.call_args_list)
                )

        with mock.patch("shutil.which", return_value=None):
            rc, out, err = self.run_verb(args, apply=True)
        self.assertEqual((rc, out), (2, ""), err)
        self.assertIn("Ghostscript (gs) is required", err)

        with (
            mock.patch("shutil.which", side_effect=lambda name: "/mock/" + name),
            mock.patch(
                "subprocess.run",
                side_effect=worker(clean, "0 embedded files\n", b"not a PDF"),
            ),
        ):
            rc, out, err = self.run_verb(args, apply=True)
        self.assertEqual(rc, 1, out + err)
        self.assertIn("did not have a PDF header", err)
        self.assertFalse(output.exists())

    def test_missing_or_protected_pdf_profile_holds_export(self):
        from subprocess import CompletedProcess

        source = self.tmp / "source.pdf"
        source.write_bytes(b"%PDF-1.4\n")
        output = self.tmp / "out"
        args = ["compress", str(source), "--out-dir", str(output), "--format", "json"]
        for fields, reason in (
            (None, "pdfinfo"),
            ("Pages: 1\nEncrypted: yes\n", "Encrypted"),
            ("Pages: 1\nEncrypted: no\nForm: AcroForm\n", "Form"),
        ):
            with (
                self.subTest(fields=fields),
                mock.patch(
                    "shutil.which",
                    side_effect=lambda name: (
                        "/mock/" + name if name == "gs" or fields else None
                    ),
                ),
                mock.patch(
                    "subprocess.run",
                    return_value=CompletedProcess([], 0, stdout=fields, stderr=""),
                ) as probe,
            ):
                rc, out, err = self.run_verb(args, apply=True)
                self.assertEqual(rc, 1, out + err)
                self.assertIn(reason, json.loads(out)["reason"])
                self.assertEqual(probe.call_count, int(fields is not None))
                self.assertFalse(output.exists())


class TestLibraryCodesCorrectnessWave(PluginTestCase):
    """The v0.27.3 library_codes wave (#152 + #154): the "Unknown"
    placeholder carries no contributor evidence, a reviewed record id
    keeps the work fallback reachable, and usage errors neither clobber
    --json nor print to stdout."""

    PLUGIN_NAME = "library_codes"

    def test_unknown_author_does_not_conflict_on_exact_isbn(self) -> None:
        record = {
            "titles": ["Scratch Two"],
            "authors": ["Smith, Alice"],
            "identifiers": [{"type": "isbn", "value": "9780140445688"}],
        }
        target = {
            "id": 2,
            "title": "Scratch Two",
            "isbn": "9780140445688",
            "authors": ["Unknown"],
        }
        match, reason = load_plugin("library_codes")._match_record(
            record, target, "isbn"
        )
        self.assertEqual(match, "edition")
        self.assertIsNone(reason)

    def test_usage_error_neither_clobbers_json_nor_prints_it(self) -> None:
        existing = self.tmp / "existing.json"
        existing.write_text('{"keep": true}')
        code, out, err = self.run_verb(
            [
                "scan",
                "--id",
                "notanint",
                "--format",
                "json",
                "--json",
                str(existing),
            ],
            apply=False,
        )
        self.assertEqual(code, 2)
        self.assertIn("ERROR", err)
        self.assertNotIn("{", out)
        self.assertEqual(existing.read_text(), '{"keep": true}')


def _mods(title, author, lcc):
    return (
        '<record><recordData><mods xmlns="http://www.loc.gov/mods/v3">'
        f"<titleInfo><title>{title}</title></titleInfo>"
        f"<name><namePart>{author}</namePart></name>"
        f'<classification authority="lcc">{lcc}</classification>'
        "</mods></recordData></record>"
    )


class TestLibraryCodesTitleAuthor(PluginTestCase):
    """--title-author: books without an ISBN are looked up by title and first
    author, and only when asked (#237)."""

    PLUGIN_NAME = "library_codes"

    def setUp(self):
        super().setUp()
        with db_connect(self.scratch) as db:
            db.execute("DELETE FROM identifiers WHERE book = 2")
            db.execute("UPDATE books SET title = 'Silent Harbor' WHERE id = 2")
            db.execute("DELETE FROM books_authors_link WHERE book = 2")
            db.execute(
                "INSERT INTO authors(id, name, sort) VALUES (90, 'Jane Q. Smith', 'x')"
            )
            db.execute("INSERT INTO books_authors_link(book, author) VALUES (2, 90)")
        self.misses = self.tmp / "misses.tsv"

    def scan(self, *records, options=("--title-author",), error=None, text=False):
        body = (
            '<searchRetrieveResponse xmlns="http://www.loc.gov/zing/srw/"><records>'
            f"{''.join(records)}</records></searchRetrieveResponse>"
        ).encode()
        argv = ["scan", "--id", "2", "--delay", "0", "--misses-file", str(self.misses)]
        argv += ["--cache", str(self.tmp / "cache.json"), *options]
        with (
            offline_network(),
            mock.patch("time.sleep"),
            mock.patch(
                "urllib.request.OpenerDirector.open",
                side_effect=error or (lambda *a, **kw: io.BytesIO(body)),
            ) as request,
        ):
            code, out, err = self.run_verb(
                argv if text else [*argv, "--format", "json"],
                capabilities=("read", "write", "network"),
            )
        self.requests = request.call_count
        self.assertEqual(code, 0, out + err)
        return out if text else json.loads(out)

    def test_books_without_an_isbn_are_skipped_by_default(self):
        self.assertEqual(self.scan(options=())["books"], [])
        self.assertEqual(self.requests, 0)
        out = self.scan(options=(), text=True)
        self.assertIn("1 book(s) without an ISBN skipped; --title-author", out)

    def test_an_exact_title_and_author_match_is_planned_as_work_level(self):
        record = _mods("Silent Harbor", "Smith, Jane Q., 1950-", "PS3569 .M5")
        for source in ("live", "cache"):
            report = self.scan(record)
            self.assertEqual(
                report["writes"], [{"book": 2, "type": "lcc", "value": "PS3569 .M5"}]
            )
            (book,) = report["books"]
            self.assertEqual((book["isbn"], book["via"]), (None, "work"))
            self.assertEqual(book["classification"]["status"], "matched")
            self.assertEqual(book["classification"]["source"], source)
            self.assertEqual(self.requests, int(source == "live"))

    def test_editions_with_different_codes_are_held(self):
        records = [
            _mods("Silent Harbor", "Smith, Jane Q.", f"PS3569 .M5 {year}")
            for year in (1990, 2004)
        ]
        report = self.scan(*records)
        self.assertEqual(report["writes"], [])
        decision = report["books"][0]["classification"]
        self.assertEqual(decision["status"], "review_required")
        self.assertEqual(len(decision["conflicts"]["lcc"]), 2)
        self.assertIn("2\t\t\tSilent Harbor\n", self.misses.read_text())
        self.assertIn("1 book(s) held for review", self.scan(*records, text=True))

    def test_near_matches_are_never_written(self):
        # Another title by the author, or a bare surname, is worth a review.
        # Another author's book is not.
        for title, author, status in (
            ("Silent Harbor Lights", "Smith, Jane Q.", "review_required"),
            ("Silent Harbor", "Smith", "review_required"),
            ("Silent Harbor", "Smith, John", "miss"),
            ("Silent Harbor", "Jones, Jane Q.", "miss"),
        ):
            with self.subTest(title=title, author=author):
                report = self.scan(
                    _mods(title, author, "PS1"),
                    options=("--title-author", "--no-cache"),
                )
                self.assertEqual(report["writes"], [])
                decision = report["books"][0]["classification"]
                self.assertEqual(decision["status"], status)

    def test_a_book_without_a_named_author_is_a_miss_without_a_request(self):
        with db_connect(self.scratch) as db:
            db.execute(
                "UPDATE books_authors_link SET author = "
                "(SELECT id FROM authors WHERE name = 'Unknown') WHERE book = 2"
            )
        report = self.scan()
        self.assertEqual(self.requests, 0)
        self.assertEqual(report["books"][0]["classification"]["status"], "miss")
        self.assertEqual(report["misses_written"], 1)

    def test_a_failed_lookup_is_reported_as_failed_and_not_cached(self):
        report = self.scan(error=OSError("offline"))
        self.assertEqual(report["failed_ids"], [2])
        self.assertEqual(report["books"][0]["classification"]["status"], "failed")
        self.scan(_mods("Silent Harbor", "Smith, Jane Q.", "PS3569 .M5"))
        self.assertEqual(self.requests, 1)


if __name__ == "__main__":
    unittest.main()
