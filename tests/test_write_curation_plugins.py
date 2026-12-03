"""Host-gated tests for the optional network and PDF tools."""

from unittest import mock

from tests._harness import PluginTestCase, db_connect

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

        with mock.patch(
            "urllib.request.urlopen", side_effect=lambda *a, **kw: BytesIO(SRU_RESPONSE)
        ) as request:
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
