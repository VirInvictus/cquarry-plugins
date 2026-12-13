"""Modify EPUB calls the pinned transform worker only on scratch copies."""

import errno
import json
import shutil
import zipfile
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase, mock, skipUnless

from tests._harness import PluginTestCase, load_plugin
from tests.test_extract_isbn import _make_epub


class TestArchiveValidation(TestCase):
    def test_rejects_invalid_archives_before_running_a_worker(self):
        plugin = load_plugin("modify_epub")
        symlink = zipfile.ZipInfo("linked")
        symlink.external_attr = 0o120777 << 16
        container = "META-INF/container.xml"
        cases = (
            ([container, "../outside"], "unsafe EPUB archive member"),
            ([container, "/absolute"], "unsafe EPUB archive member"),
            ([container, symlink], "unsafe EPUB archive member"),
            ([container, "./" + container], "unsafe EPUB archive member"),
            (["x.xhtml"], "no META-INF/container.xml"),
        )
        with TemporaryDirectory() as tmp:
            path = Path(tmp) / "invalid.epub"
            for members, message in cases:
                with self.subTest(members=members):
                    with zipfile.ZipFile(path, "w") as output:
                        for member in members:
                            output.writestr(member, "")
                    with self.assertRaisesRegex(ValueError, message):
                        plugin._safe_zip(path)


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
        preset = self.tmp / "options.json"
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
        rc, out, err = self.run_verb([*args, "--save-preset", str(preset)])
        self.assertEqual(
            json.loads(preset.read_text()),
            {
                name: name == "remove_calibre_bookmarks"
                for name in load_plugin("modify_epub").OPERATIONS
            },
        )
        self.assertEqual(rc, 0, out + err)
        self.assertTrue(json.loads(out)["changed"])
        self.assertFalse(output.exists())
        args.remove("--remove-calibre-bookmarks")
        rc, out, err = self.run_verb([*args, "--preset", str(preset)], apply=True)
        self.assertEqual(rc, 0, out + err)
        self.assertEqual(source.read_bytes(), before)
        with zipfile.ZipFile(output) as archive:
            self.assertNotIn(artifact, archive.namelist())
