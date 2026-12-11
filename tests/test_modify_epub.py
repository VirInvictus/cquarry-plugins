"""Modify EPUB calls the pinned transform worker only on scratch copies."""

import errno
import json
import shutil
import zipfile
from unittest import mock, skipUnless

from tests._harness import PluginTestCase
from tests.test_extract_isbn import _make_epub


class TestModifyEPUB(PluginTestCase):
    PLUGIN_NAME = "modify_epub"

    @skipUnless(shutil.which("calibre-debug"), "Calibre CLI is unavailable")
    def test_preview_and_apply_bookmark_removal(self):
        from cquarry.write import WritableCalibreDB

        source = self.tmp / "source.epub"
        _make_epub(
            source,
            ["<html xmlns='http://www.w3.org/1999/xhtml'><body>Fixture.</body></html>"],
        )
        artifact = "META-INF/calibre_bookmarks.txt"
        with zipfile.ZipFile(source, "a") as archive:
            archive.writestr(artifact, "bookmark")
        with WritableCalibreDB(str(self.scratch)) as writer:
            book_id = writer.add_book("Scratch EPUB", ["Example"], formats=[source])
        with self.make_context() as context:
            target = context.format_paths(book_id)["EPUB"]
        args = [
            "modify",
            "--ids",
            str(book_id),
            "--remove-calibre-bookmarks",
            "--format",
            "json",
        ]
        for apply in (False, True):
            with mock.patch("os.link", side_effect=OSError(errno.EOPNOTSUPP, "link")):
                rc, out, err = self.run_verb(args, apply=apply)
            self.assertEqual(rc, 0, out + err)
            self.assertEqual(json.loads(out)["planned_actions"], 1)
            with zipfile.ZipFile(target) as archive:
                self.assertEqual(artifact in archive.namelist(), not apply)
        with self.make_context() as context:
            original = context.format_paths(book_id)["ORIGINAL_EPUB"]
            self.assertEqual(original.read_bytes(), source.read_bytes())

    @skipUnless(shutil.which("calibre-debug"), "Calibre CLI is unavailable")
    def test_standalone_export_leaves_input_untouched(self):
        source = self.tmp / "standalone.epub"
        output = self.tmp / "exported.epub"
        _make_epub(
            source,
            ["<html xmlns='http://www.w3.org/1999/xhtml'><body>Fixture.</body></html>"],
        )
        artifact = "META-INF/calibre_bookmarks.txt"
        with zipfile.ZipFile(source, "a") as archive:
            archive.writestr(artifact, "bookmark")
        before = source.read_bytes()
        args = [
            "modify",
            "--file",
            str(source),
            "--output",
            str(output),
            "--remove-calibre-bookmarks",
            "--format",
            "json",
        ]
        rc, out, err = self.run_verb(args)
        self.assertEqual(rc, 0, out + err)
        self.assertTrue(json.loads(out)["changed"])
        self.assertFalse(output.exists())
        rc, out, err = self.run_verb(args, apply=True)
        self.assertEqual(rc, 0, out + err)
        self.assertEqual(source.read_bytes(), before)
        with zipfile.ZipFile(output) as archive:
            self.assertNotIn(artifact, archive.namelist())
