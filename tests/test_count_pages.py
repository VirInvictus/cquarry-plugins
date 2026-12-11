"""Public Count Pages verbs over scratch data and a fixture network response."""

import io
import json
import shutil
import zipfile
from unittest import mock, skipUnless

from tests._harness import PluginTestCase, db_connect, offline_network


class TestCountPages(PluginTestCase):
    PLUGIN_NAME = "count_pages"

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
        rc, output, err = self.run_verb(
            ["totals", "--native-pages", "--format", "json"]
        )
        self.assertEqual(rc, 0, err)
        self.assertEqual(json.loads(output)["metrics"]["pages"]["total"], 144)

    @skipUnless(shutil.which("calibre-debug"), "Calibre CLI is unavailable")
    def test_real_calibre_worker_reads_comic_pages(self):
        from cquarry.write import WritableCalibreDB

        source = self.tmp / "comic.cbz"
        with zipfile.ZipFile(source, "w") as archive:
            archive.writestr("0001.png", b"page")
            archive.writestr("0002.jpg", b"page")
            archive.writestr("__MACOSX/icon.png", b"metadata")
        with WritableCalibreDB(str(self.scratch)) as writer:
            book = writer.add_book("Scratch comic", ["Example"], formats=[source])
        rc, output, err = self.run_verb(
            ["estimate", "--ids", str(book), "--format", "json"]
        )
        self.assertEqual(rc, 0, output + err)
        self.assertEqual(json.loads(output)["books"][0]["metrics"], {"pages": 2})
