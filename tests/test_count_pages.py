"""Public Count Pages verbs over scratch data and a fixture network response."""

import contextlib
import io
import json
import shutil
import socket
import unittest
import zipfile
from http.client import BadStatusLine, IncompleteRead
from pathlib import Path
from subprocess import CompletedProcess
from unittest import mock, skipUnless

from tests._harness import (
    PluginTestCase,
    db_connect,
    ensure_custom_column_schema,
    load_plugin,
    offline_network,
)


class TestCountPages(PluginTestCase):
    PLUGIN_NAME = "count_pages"

    def setUp(self):
        super().setUp()
        ensure_custom_column_schema(self.scratch)

    def test_download_can_apply_to_native_pages(self):
        with db_connect(self.scratch) as db:
            db.execute(
                "CREATE TABLE IF NOT EXISTS books_pages_link "
                "(book INTEGER PRIMARY KEY, pages INTEGER, algorithm INTEGER, "
                " format TEXT, format_size INTEGER, timestamp TEXT, needs_scan INTEGER)"
            )
            db.execute(
                "INSERT INTO identifiers(book, type, val) VALUES (1, 'goodreads', '123')"
            )
        with (
            offline_network(),
            mock.patch(
                "cquarry_cli.plugins.gates.PluginContext.format_paths",
                side_effect=AssertionError("download-only format lookup"),
            ),
            mock.patch(
                "urllib.request.OpenerDirector.open",
                side_effect=lambda *a, **kw: io.BytesIO(b'{"numPages":144}'),
            ) as request,
        ):
            rc, output, err = self.run_verb(
                ["download", "--ids", "1", "--native-pages", "--format", "json"],
                apply=True,
                capabilities=("read", "write", "network"),
            )
        self.assertEqual(rc, 0, err)
        self.assertEqual(json.loads(output)["books"][0]["metrics"], {"pages": 144})
        request.assert_called_once()
        with db_connect(self.scratch) as db:
            algorithm, format_code = db.execute(
                "SELECT algorithm, format FROM books_pages_link WHERE book = 1"
            ).fetchone()
        self.assertEqual((algorithm, format_code), (-1, ""))
        rc, output, err = self.run_verb(
            ["totals", "--native-pages", "--format", "json"]
        )
        self.assertEqual(rc, 0, err)
        self.assertEqual(json.loads(output)["metrics"]["pages"]["total"], 144)

    def test_an_https_connection_failure_is_a_row_error(self):
        # The other download tests replace the opener, which hid a crash in
        # the host's https handler (#242). This one runs the real handler.
        with db_connect(self.scratch) as db:
            db.execute(
                "INSERT INTO identifiers(book, type, val) VALUES (1, 'goodreads', '123')"
            )
        address = (socket.AF_INET, socket.SOCK_STREAM, 6, "", ("93.184.215.14", 443))
        refused = ConnectionRefusedError("refused by the fixture")
        with (
            mock.patch.object(socket, "getaddrinfo", return_value=[address]),
            mock.patch.object(socket.socket, "connect", side_effect=refused) as connect,
        ):
            rc, output, err = self.run_verb(
                ["download", "--ids", "1", "--native-pages", "--format", "json"],
                capabilities=("read", "write", "network"),
            )
        connect.assert_called()
        self.assertEqual(rc, 1, err)
        self.assertIn("refused by the fixture", output)

    def test_download_keeps_counts_after_http_failure_and_missing_local_format(self):
        with db_connect(self.scratch) as db:
            db.executemany(
                "INSERT INTO identifiers(book, type, val) VALUES (?, ?, ?)",
                [
                    (1, "goodreads", "123"),
                    (1, "babelio_id", "Fixture/456"),
                    (2, "goodreads", "789"),
                ],
            )
        with (
            offline_network(),
            mock.patch("shutil.which", return_value="/mock/calibre-debug"),
            mock.patch(
                "urllib.request.OpenerDirector.open",
                side_effect=[
                    IncompleteRead(b"partial"),
                    io.BytesIO(b'<div class="livre_refs">144 pages</div>'),
                    BadStatusLine("fixture malformed response"),
                ],
            ) as request,
        ):
            code, out, err = self.run_verb(
                [
                    "download",
                    "--ids",
                    "1,2",
                    "--source",
                    "goodreads",
                    "--source",
                    "babelio.com",
                    "--metrics",
                    "pages,words",
                    "--native-pages",
                    "--format",
                    "json",
                ],
                apply=True,
                capabilities=("read", "write", "network"),
            )
        self.assertEqual(code, 1, err)
        rows = json.loads(out)
        self.assertEqual(rows["planned_actions"], 0)
        self.assertEqual(rows["books"][0]["metrics"], {"pages": 144})
        self.assertIn("IncompleteRead", rows["books"][0]["source_errors"][0])
        self.assertIn("no supported format available", rows["books"][0]["error"])
        self.assertIn("fixture malformed response", rows["books"][1]["error"])
        self.assertEqual(request.call_count, 3)

    def test_missing_pdf_page_metric_and_worker_error_are_reported(self):
        from cquarry.write import WritableCalibreDB

        source = self.tmp / "fixture.pdf"
        source.write_bytes(b"%PDF-1.4")
        with WritableCalibreDB(str(self.scratch)) as writer:
            book = writer.add_book("Fixture", ["Example"], formats=[source])

        def worker(argv, **kwargs):
            Path(argv[-1]).write_text('[{"metrics": {"pages": null}}]')
            return CompletedProcess(argv, 0, stdout="", stderr="")

        args = ["estimate", "--ids", str(book), "--native-pages", "--format", "json"]
        for effect, expected in (
            (worker, "PDF did not provide requested metrics: pages"),
            (
                lambda argv, **_: CompletedProcess(
                    argv, 1, stdout="invalid PDF", stderr="Qt warning"
                ),
                "invalid PDF",
            ),
        ):
            with (
                self.subTest(expected=expected),
                mock.patch("shutil.which", return_value="/mock/calibre-debug"),
                mock.patch("subprocess.run", side_effect=effect),
            ):
                code, out, err = self.run_verb(args, apply=True)
                self.assertEqual(code, 1, err)
                payload = json.loads(out)
                self.assertIn(expected, payload["books"][0]["error"])
                self.assertEqual(payload["planned_actions"], 0)

    def test_bad_selection_and_column_arguments_return_usage_error(self):
        from cquarry.write import WritableCalibreDB

        with WritableCalibreDB(str(self.scratch)) as writer:
            writer.create_custom_column("locked", "Locked", "int", editable=False)
        for verb, flag, value, message in (
            ("estimate", "--column", "invalid", "--column"),
            ("download", "--ids", "abc", "--ids"),
            ("totals", "--search", " ", "--search"),
            ("totals", "--column", "pages=missing", "#missing"),
            ("estimate", "--column", "pages=locked", "#locked"),
            (
                "estimate",
                "--readability-model",
                str(self.tmp / "missing-model"),
                "--readability-model",
            ),
        ):
            with self.subTest(verb=verb, flag=flag, value=value):
                args = [verb, flag, value]
                if flag == "--readability-model":
                    args.extend(["--metrics", "ease"])
                rc, _, err = self.run_verb(args)
                self.assertEqual(rc, 2)
                self.assertIn(message, err)

    def test_measurement_rejects_non_numeric_targets_before_work(self):
        from cquarry.write import WritableCalibreDB

        with WritableCalibreDB(str(self.scratch)) as writer:
            writer.create_custom_column("flag", "Flag", "bool")
            writer.create_custom_column("words", "Text", "text")
        with (
            offline_network(),
            mock.patch(
                "cquarry_cli.plugins.gates.PluginContext.format_paths",
                side_effect=AssertionError(
                    "format lookups before validating the column"
                ),
            ),
        ):
            for verb in ("estimate", "download"):
                for label in ("flag", "words"):
                    for apply in (False, True):
                        with self.subTest(verb=verb, label=label, apply=apply):
                            rc, _, err = self.run_verb(
                                [verb, "--id", "1", "--column", f"pages={label}"],
                                apply=apply,
                                capabilities=("read", "write", "network"),
                            )
                            self.assertEqual(rc, 2, err)
                            self.assertIn(f"#{label} must be integer or float", err)
        with self.make_context() as context:
            self.assertIsNone(context.db.field(1, "#flag"))
            self.assertIsNone(context.db.field(1, "#words"))
        self.assertEqual(list(self.backup_dir.iterdir()), [])

    def test_totals_excludes_boolean_custom_column_values(self):
        from cquarry.write import WritableCalibreDB

        with WritableCalibreDB(str(self.scratch)) as writer:
            writer.create_custom_column("flag", "Flag", "bool")
            writer.set_custom_column(1, "flag", True)
        rc, output, err = self.run_verb(
            ["totals", "--column", "pages=flag", "--format", "json"]
        )
        self.assertEqual(rc, 0, err)
        self.assertEqual(json.loads(output)["metrics"]["pages"]["count"], 0)

    def test_totals_quiet_is_one_line_and_keeps_json(self):
        from cquarry.write import WritableCalibreDB

        with WritableCalibreDB(str(self.scratch)) as writer:
            writer.create_custom_column("pages", "Pages", "int")
            writer.set_custom_column(1, "pages", 45)
        base = ["totals", "--id", "1", "--column", "pages=pages"]
        code, text, err = self.run_verb([*base, "--quiet"])
        self.assertEqual(code, 0, err)
        self.assertEqual(len(text.splitlines()), 1)
        self.assertIn("Selected: 1", text)
        self.assertIn("total 45", text)
        code, quiet, err = self.run_verb([*base, "--quiet", "--format", "json"])
        self.assertEqual(code, 0, err)
        code, normal, err = self.run_verb([*base, "--format", "json"])
        self.assertEqual(code, 0, err)
        self.assertEqual(quiet, normal)

    def test_format_priority_and_overwrite_controls(self):
        from cquarry.write import WritableCalibreDB

        plugin = load_plugin("count_pages")
        epub, pdf = self.tmp / "a.epub", self.tmp / "a.pdf"
        epub.write_bytes(b"ebook")
        pdf.write_bytes(b"%PDF-1.4")
        with WritableCalibreDB(str(self.scratch)) as writer:
            writer.create_custom_column("pages", "Pages", "int")
            book = writer.add_book("Example", ["Writer"], formats=[epub, pdf])
            writer.set_custom_column(book, "pages", 19)
        base = [
            "--id",
            str(book),
            "--column",
            "pages=pages",
            "--format",
            "json",
        ]
        for flags, fmt, count in (
            (["--input-order", "PDF,EPUB", "--no-overwrite"], "PDF", 0),
            (["--input-order", "PDF,EPUB", "--preferred-format", "EPUB"], "EPUB", 0),
            (["--update-if-unchanged"], "EPUB", 1),
        ):
            with (
                self.subTest(flags=flags),
                self.make_context() as context,
                mock.patch("shutil.which", return_value="/mock/calibre-debug"),
                mock.patch.object(
                    plugin,
                    "_local_statistics",
                    return_value=[{"metrics": {"pages": 19}}],
                ) as worker,
                contextlib.redirect_stdout(io.StringIO()) as stdout,
            ):
                self.assertEqual(plugin.estimate(context, [*base, *flags]), 0)
                self.assertEqual(worker.call_args.args[0][0]["format"], fmt)
                self.assertEqual(
                    json.loads(stdout.getvalue())["planned_actions"], count
                )

    def test_native_page_no_overwrite_and_refresh(self):
        from cquarry.write import WritableCalibreDB

        plugin = load_plugin("count_pages")
        with db_connect(self.scratch) as db:
            db.execute(
                "CREATE TABLE IF NOT EXISTS books_pages_link "
                "(book INTEGER PRIMARY KEY, pages INTEGER, algorithm INTEGER, "
                " format TEXT, format_size INTEGER, timestamp TEXT, needs_scan INTEGER)"
            )
        with WritableCalibreDB(str(self.scratch)) as writer:
            writer.set_pages(1, 42, algorithm=-1, format="", format_size=0)
        for flags, expected in (
            ([], 0),
            (["--no-overwrite"], 0),
            (["--update-if-unchanged"], 1),
        ):
            with (
                self.subTest(flags=flags),
                self.make_context(capabilities=("read", "write", "network")) as context,
                offline_network(),
                mock.patch.object(
                    plugin, "_download_pages", return_value=(42, "goodreads", [])
                ),
                contextlib.redirect_stdout(io.StringIO()) as stdout,
            ):
                self.assertEqual(
                    plugin.download(
                        context,
                        ["--id", "1", "--native-pages", "--format", "json", *flags],
                    ),
                    0,
                )
                self.assertEqual(
                    json.loads(stdout.getvalue())["planned_actions"], expected
                )

    def test_offline_provider_shapes_and_fallback(self):
        plugin = load_plugin("count_pages")
        cases = (
            (
                "lubimyczytac.pl",
                "lubimyczytac",
                "12",
                "ksiazka/12/ksiazka",
                b'<span class="book-pages">92',
            ),
            ("skoob", "skoob", "45", "livro/45", b"ginas: 92"),
            (
                "databazeknih.cz",
                "databazeknih",
                "book-name-56",
                "book-detail-more-info/56",
                b'<span itemprop="numberOfPages">92',
            ),
            ("cbdb.cz", "cbdb", "78", "kniha-78", b'<span itemprop="numberOfPages">92'),
        )
        with offline_network():
            for provider, key, identity, suffix, body in cases:
                with self.subTest(provider=provider):
                    context = mock.Mock()
                    context.network.fetch_bytes.side_effect = [
                        TimeoutError("sample timeout"),
                        b"ginas: 0",
                        body,
                    ]
                    book = {
                        "identifiers": {"goodreads": "9", "skoob": "2", key: identity}
                    }
                    self.assertEqual(
                        plugin._download_pages(
                            context, book, ["goodreads", "skoob", provider]
                        ),
                        (92, provider, ["goodreads: sample timeout"]),
                    )
                    self.assertTrue(
                        context.network.fetch_bytes.call_args.args[0].endswith(suffix)
                    )

    def test_readability_model_rejected_before_deserialization_and_loaded_once(self):
        from count_pages import calibre_worker

        model = self.tmp / "model.pickle"
        model.write_bytes(b"invalid model data")
        statistics = mock.Mock()
        statistics.get_pdf_page_count.return_value = 12
        jobs = [
            {"path": "test.epub", "format": "EPUB", "metrics": ["ease"]},
            {"path": "other.epub", "format": "EPUB", "metrics": ["grade"]},
            {"path": "untouched.pdf", "format": "PDF", "metrics": ["pages"]},
        ]
        request = {"model": str(model), "jobs": jobs}
        with mock.patch.object(
            calibre_worker,
            "_readability_analyzer",
            wraps=calibre_worker._readability_analyzer,
        ) as loader:
            outcomes = calibre_worker.measure_batch(statistics, request)
        loader.assert_called_once()
        statistics.TextAnalyzer.assert_not_called()
        self.assertIn("pinned", outcomes[0]["error"])
        self.assertEqual(outcomes[0], outcomes[1])
        self.assertEqual(outcomes[2], {"metrics": {"pages": 12}})
        statistics.get_text_analysis.side_effect = lambda *args: (mock.MagicMock(), {})
        statistics.get_flesch_reading_ease.return_value = 44
        statistics.get_flesch_kincaid_grade_level.return_value = 8
        analyzer = object()
        with mock.patch.object(
            calibre_worker, "_readability_analyzer", return_value=analyzer
        ) as loader:
            outcomes = calibre_worker.measure_batch(statistics, request)
        loader.assert_called_once()
        self.assertEqual(
            outcomes[:2], [{"metrics": {"ease": 44}}, {"metrics": {"grade": 8}}]
        )
        self.assertEqual(
            [call.args[-1] for call in statistics.get_text_analysis.call_args_list],
            [analyzer, analyzer],
        )

    def test_zero_readability_is_written(self):
        from cquarry.write import WritableCalibreDB

        plugin = load_plugin("count_pages")
        source = self.tmp / "book.txt"
        source.write_text("A fixture with readable words.")
        model = self.tmp / "model"
        model.touch()
        with WritableCalibreDB(str(self.scratch)) as writer:
            writer.create_custom_column("ease", "Ease", "float")
            book = writer.add_book("Fixture", ["Example"], formats=[source])
        with (
            self.make_context(apply=True) as context,
            mock.patch("shutil.which", return_value="/mock/calibre-debug"),
            mock.patch.object(
                plugin, "_local_statistics", return_value=[{"metrics": {"ease": 0.0}}]
            ),
            contextlib.redirect_stdout(io.StringIO()) as stdout,
        ):
            code = plugin.estimate(
                context,
                [
                    "--ids",
                    str(book),
                    "--metrics",
                    "ease",
                    "--column",
                    "ease=ease",
                    "--readability-model",
                    str(model),
                    "--format",
                    "json",
                ],
            )
        self.assertEqual(code, 0)
        self.assertEqual(json.loads(stdout.getvalue())["planned_actions"], 1)
        with self.make_context() as context:
            self.assertEqual(context.db.field(book, "#ease"), 0.0)

    def test_any_row_error_prevents_all_writes(self):
        from cquarry.write import WritableCalibreDB

        plugin = load_plugin("count_pages")
        source = self.tmp / "book.txt"
        source.write_text("A fixture with words.")
        with WritableCalibreDB(str(self.scratch)) as writer:
            writer.create_custom_column("words", "Words", "int")
            book = writer.add_book("Fixture", ["Example"], formats=[source])
        for options in (
            ["--ids", f"{book},99999", "--metrics", "words"],
            ["--ids", str(book), "--metrics", "pages,words", "--algorithm", "ade"],
        ):
            with (
                self.subTest(options=options),
                self.make_context(apply=True) as context,
                mock.patch("shutil.which", return_value="/mock/calibre-debug"),
                mock.patch.object(
                    plugin,
                    "_local_statistics",
                    return_value=[{"metrics": {"words": 4}}],
                ),
                contextlib.redirect_stdout(io.StringIO()) as stdout,
            ):
                code = plugin.estimate(
                    context, [*options, "--column", "words=words", "--format", "json"]
                )
                self.assertEqual(code, 1)
                self.assertEqual(json.loads(stdout.getvalue())["planned_actions"], 0)
            with self.make_context() as context:
                self.assertIsNone(context.db.field(book, "#words"))
        self.assertFalse(list(self.backup_dir.rglob("*.db")))

    def test_a_failed_apply_reports_the_plan_and_the_exit_code(self):
        from cquarry.write import WritableCalibreDB

        plugin = load_plugin("count_pages")
        source = self.tmp / "book.txt"
        source.write_text("A fixture with words.")
        with WritableCalibreDB(str(self.scratch)) as writer:
            writer.create_custom_column("words", "Words", "int")
            book = writer.add_book("Fixture", ["Example"], formats=[source])
        with (
            self.make_context(apply=True) as context,
            mock.patch("shutil.which", return_value="/mock/calibre-debug"),
            mock.patch.object(
                plugin,
                "_local_statistics",
                return_value=[{"metrics": {"words": 100}}],
            ),
            mock.patch("cquarry_cli.plugins.gates.WriteGate.apply", return_value=2),
            contextlib.redirect_stdout(io.StringIO()) as stdout,
        ):
            code = plugin.estimate(
                context,
                [
                    "--ids",
                    str(book),
                    "--metrics",
                    "words",
                    "--column",
                    "words=words",
                    "--format",
                    "json",
                ],
            )
        payload = json.loads(stdout.getvalue())
        self.assertEqual(code, 2)
        self.assertEqual(payload["planned_actions"], 1)
        self.assertFalse(payload["applied"])
        self.assertEqual(payload["exit_code"], 2)

    def test_a_directory_json_destination_refuses_before_any_download(self):
        plugin = load_plugin("count_pages")
        target = self.tmp / "report-dir"
        target.mkdir()
        with db_connect(self.scratch) as db:
            before = db.execute("SELECT COUNT(*) FROM books_pages_link").fetchone()[0]
        with (
            self.make_context(apply=True) as context,
            mock.patch.object(
                plugin,
                "_download_pages",
                side_effect=AssertionError("download ran past the preflight"),
            ),
            contextlib.redirect_stderr(io.StringIO()) as stderr,
        ):
            code = plugin.download(
                context,
                ["--ids", "1", "--native-pages", "--json", str(target)],
            )
        self.assertEqual(code, 2)
        self.assertIn("directory", stderr.getvalue())
        with db_connect(self.scratch) as db:
            after = db.execute("SELECT COUNT(*) FROM books_pages_link").fetchone()[0]
        self.assertEqual(after, before)

    def test_a_missing_worker_refuses_before_the_downloads(self):
        plugin = load_plugin("count_pages")
        with (
            self.make_context() as context,
            mock.patch("shutil.which", return_value=None),
            mock.patch.object(
                plugin,
                "_download_pages",
                side_effect=AssertionError("download ran before the worker check"),
            ),
            contextlib.redirect_stderr(io.StringIO()) as stderr,
        ):
            code = plugin.download(
                context,
                ["--ids", "1", "--metrics", "pages,words"],
            )
        self.assertEqual(code, 2)
        self.assertIn("calibre-debug", stderr.getvalue())

    def test_provider_preserves_path_segments_and_reports_failures(self):
        with db_connect(self.scratch) as db:
            db.execute(
                "INSERT INTO identifiers(book, type, val) VALUES (1, 'babelio_id', 'Author-Title/12345')"
            )
        args = ["download", "--ids", "1", "--source", "babelio.com", "--format", "json"]
        with (
            offline_network(),
            mock.patch(
                "urllib.request.OpenerDirector.open",
                return_value=io.BytesIO(b'<div class="livre_refs">345 pages</div>'),
            ) as request,
        ):
            rc, output, err = self.run_verb(args, capabilities=("read", "network"))
        self.assertEqual(rc, 0, err)
        self.assertEqual(
            request.call_args.args[0],
            "https://www.babelio.com/livres/Author-Title/12345",
        )
        self.assertEqual(json.loads(output)["books"][0]["metrics"]["pages"], 345)
        with (
            offline_network(),
            mock.patch(
                "urllib.request.OpenerDirector.open",
                side_effect=TimeoutError("fixture timeout"),
            ),
        ):
            rc, output, err = self.run_verb(args, capabilities=("read", "network"))
        self.assertEqual(rc, 1, err)
        error = json.loads(output)["books"][0]["error"]
        self.assertIn("babelio.com", error)
        self.assertIn("fixture timeout", error)

    def test_estimate_batches_one_worker_and_isolates_a_book_error(self):
        from cquarry.write import WritableCalibreDB

        ids = []
        with WritableCalibreDB(str(self.scratch)) as writer:
            for i in range(3):
                source = self.tmp / f"fixture-{i}.cbz"
                with zipfile.ZipFile(source, "w") as archive:
                    archive.writestr("0001.png", f"page {i}".encode())
                ids.append(
                    writer.add_book(f"Volume {i}", ["Example"], formats=[source])
                )

        def worker(argv, **kwargs):
            request = json.loads(Path(argv[-2]).read_text())
            self.assertEqual(len(request["jobs"]), 3)
            self.assertTrue(
                all(
                    job["format"] == "CBZ" and job["metrics"] == ["pages"]
                    for job in request["jobs"]
                )
            )
            Path(argv[-1]).write_text(
                json.dumps(
                    [
                        {"metrics": {"pages": 1}},
                        {"error": "bad comic"},
                        {"metrics": {"pages": 3}},
                    ]
                )
            )
            return CompletedProcess(argv, 0, stdout="", stderr="")

        with (
            mock.patch("shutil.which", return_value="/mock/calibre-debug"),
            mock.patch("subprocess.run", side_effect=worker) as run,
        ):
            code, out, err = self.run_verb(
                [
                    "estimate",
                    "--ids",
                    ",".join(map(str, ids)),
                    "--native-pages",
                    "--format",
                    "json",
                ],
                apply=True,
            )
        run.assert_called_once()
        self.assertEqual(code, 1, out + err)
        payload = json.loads(out)
        self.assertEqual(payload["planned_actions"], 0)
        self.assertEqual(payload["books"][0]["metrics"], {"pages": 1})
        self.assertEqual(payload["books"][1]["error"], "bad comic")
        self.assertEqual(payload["books"][2]["metrics"], {"pages": 3})
        self.assertFalse(list(self.backup_dir.rglob("*.db")))

    @skipUnless(shutil.which("calibre-debug"), "Calibre CLI is unavailable")
    def test_real_calibre_worker_reads_comic_pages(self):
        from cquarry.write import WritableCalibreDB

        source = self.tmp / "comic.cbz"
        with zipfile.ZipFile(source, "w") as archive:
            archive.writestr("0001.png", b"page")
            archive.writestr("0002.jpg", b"page")
            archive.writestr("__MACOSX/icon.png", b"metadata")
        broken = self.tmp / "broken.cbz"
        broken.write_text("not a comic archive", encoding="utf-8")
        with WritableCalibreDB(str(self.scratch)) as writer:
            book = writer.add_book("Scratch comic", ["Example"], formats=[source])
            damaged = writer.add_book("Broken comic", ["Example"], formats=[broken])
        rc, output, err = self.run_verb(
            ["estimate", "--ids", f"{book},{damaged}", "--format", "json"]
        )
        self.assertEqual(rc, 1, output + err)
        self.assertIn("error", json.loads(output)["books"][1])
        self.assertEqual(json.loads(output)["books"][0]["metrics"], {"pages": 2})

    @skipUnless(shutil.which("calibre-debug"), "Calibre CLI is unavailable")
    def test_real_calibre_worker_marks_missing_comic_metrics_as_row_errors(self):
        from cquarry.write import WritableCalibreDB

        comic = self.tmp / "comic.cbz"
        with zipfile.ZipFile(comic, "w") as archive:
            archive.writestr("0001.png", b"page")
        text = self.tmp / "book.txt"
        text.write_text("This is a text-capable book with measurable words.")
        with WritableCalibreDB(str(self.scratch)) as writer:
            writer.create_custom_column("pages", "Pages", "int")
            comic_id = writer.add_book("Comic", ["Example"], formats=[comic])
            text_id = writer.add_book("Text", ["Example"], formats=[text])

        for metrics, expected in (("words", {}), ("pages,words", {"pages": 1})):
            with self.subTest(metrics=metrics):
                rc, out, err = self.run_verb(
                    [
                        "estimate",
                        "--ids",
                        str(comic_id),
                        "--metrics",
                        metrics,
                        "--column",
                        "pages=pages",
                        "--format",
                        "json",
                    ],
                    apply=True,
                )
                self.assertEqual(rc, 1, out + err)
                report = json.loads(out)
                self.assertEqual(report["planned_actions"], 0)
                self.assertEqual(report["books"][0]["metrics"], expected)
                self.assertIn(
                    "CBZ did not provide requested metrics: words",
                    report["books"][0]["error"],
                )
        self.assertEqual(list(self.backup_dir.iterdir()), [])
        with self.make_context() as context:
            self.assertIsNone(context.db.field(comic_id, "#pages"))

        rc, out, err = self.run_verb(
            [
                "estimate",
                "--ids",
                str(comic_id),
                "--column",
                "pages=pages",
                "--format",
                "json",
            ],
            apply=True,
        )
        self.assertEqual(rc, 0, out + err)
        with self.make_context() as context:
            self.assertEqual(context.db.field(comic_id, "#pages"), 1)
        rc, out, err = self.run_verb(
            [
                "estimate",
                "--ids",
                str(text_id),
                "--metrics",
                "words",
                "--format",
                "json",
            ],
        )
        self.assertEqual(rc, 0, out + err)
        self.assertGreater(json.loads(out)["books"][0]["metrics"]["words"], 0)


if __name__ == "__main__":
    unittest.main()
