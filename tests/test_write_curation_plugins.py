"""Host-gated tests for the optional network and PDF tools."""

import errno
from unittest import mock

from tests._harness import PluginTestCase, db_connect, load_plugin, offline_network

SRU_RESPONSE = b"""<searchRetrieveResponse xmlns="http://www.loc.gov/zing/srw/">
  <records><record><recordData><mods xmlns="http://www.loc.gov/mods/v3">
    <classification authority="lcc">PR6023.A93</classification>
    <classification authority="ddc">823.912</classification>
  </mods></recordData></record></records>
</searchRetrieveResponse>"""


class TestLibraryCodes(PluginTestCase):
    PLUGIN_NAME = "library_codes"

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
                    ["scan", "--id", "1", "--all-codes", "--no-cache", "--delay", "0"],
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


class TestCompressPDF(PluginTestCase):
    PLUGIN_NAME = "compress_pdf"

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
            mock.patch("subprocess.check_output", return_value="Pages: unknown\n"),
        ):
            self.assertIsNone(plugin.page_count(pdf))
            self.assertIsNone(plugin.pdf_features(pdf)["pages"])
        with (
            mock.patch("shutil.which", return_value="/mock/probe"),
            mock.patch("subprocess.check_output", side_effect=FileNotFoundError),
        ):
            self.assertIsNone(plugin.page_count(pdf))
            self.assertIsNone(plugin.pdf_features(pdf)["pages"])

    def test_inspect_finds_uppercase_pdf_extensions(self):
        folder = self.tmp / "documents"
        folder.mkdir()
        (folder / "example.PDF").write_bytes(b"%PDF-1.4")
        with mock.patch("shutil.which", return_value=None):
            rc, out, err = self.run_verb(["inspect", str(folder), "--min-size-mb", "0"])
        self.assertEqual(rc, 0, err)
        self.assertIn("example.PDF", out)

    def test_preview_then_apply_preserves_the_original_and_syncs_size(self):
        from pathlib import Path

        from cquarry.write import WritableCalibreDB

        source = self.tmp / "source.pdf"
        source.write_bytes(b"%PDF-1.4\n" + b"x" * 200)
        new_pdf = b"%PDF-1.4\nsmall"
        with WritableCalibreDB(str(self.scratch)) as writer:
            book_id = writer.add_book("PDF fixture", ["Example"], formats=[source])
        with self.make_context() as context:
            pdf = context.format_paths(book_id)["PDF"]

        def run_ghostscript(argv, **kwargs):
            from subprocess import CompletedProcess

            if argv[0].endswith("pdfinfo"):
                return CompletedProcess(argv, 0, stdout="Pages: 1\n")
            self.assertTrue(argv[0].endswith("gs"))
            destination = next(
                arg[13:] for arg in argv if arg.startswith("-sOutputFile=")
            )
            Path(destination).write_bytes(new_pdf)
            return CompletedProcess(argv, 0)

        with (
            mock.patch("shutil.which", side_effect=lambda name: "/mock/" + name),
            mock.patch("subprocess.run", side_effect=run_ghostscript),
        ):
            rc, _, err = self.run_verb(["compress", str(pdf)])
            self.assertEqual(rc, 0, err)
            self.assertEqual(pdf.read_bytes(), source.read_bytes())
            with self.make_context() as context:
                self.assertEqual(set(context.format_paths(book_id)), {"PDF"})
            with mock.patch("os.link", side_effect=OSError(errno.EOPNOTSUPP, "link")):
                rc, _, err = self.run_verb(["compress", str(pdf)], apply=True)
            self.assertEqual(rc, 0, err)
        self.assertEqual(pdf.read_bytes(), new_pdf)
        with self.make_context() as context:
            self.assertEqual(
                context.format_paths(book_id)["ORIGINAL_PDF"].read_bytes(),
                source.read_bytes(),
            )
            self.assertEqual(
                context.db.get_formats(book_id)["PDF"]["size_bytes"], len(new_pdf)
            )
