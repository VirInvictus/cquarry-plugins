"""Modify EPUB calls the pinned transform worker only on scratch copies."""

import contextlib
import errno
import io
import json
import shutil
import zipfile
from pathlib import Path
from subprocess import CompletedProcess
from tempfile import TemporaryDirectory
from unittest import TestCase, mock, skipUnless

from tests._harness import PluginTestCase, load_plugin, verify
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

    def test_allows_font_obfuscation_metadata(self):
        plugin = load_plugin("modify_epub")
        with TemporaryDirectory() as tmp:
            path = Path(tmp) / "font.epub"
            _make_epub(path, ["<p>Fixture.</p>"])
            with zipfile.ZipFile(path, "a") as archive:
                archive.writestr(
                    "META-INF/encryption.xml",
                    '<encryption><EncryptionMethod Algorithm="http://www.idpf.org/2008/embedding"/></encryption>',
                )
            plugin._safe_zip(path)


class TestModifyEPUB(PluginTestCase):
    PLUGIN_NAME = "modify_epub"

    def _catalogued_epub(self, *, encryption_algorithm=None):
        from cquarry.write import WritableCalibreDB

        source = self.tmp / "fixture.epub"
        _make_epub(source, ["<p>Fixture.</p>"])
        if encryption_algorithm is not None:
            with zipfile.ZipFile(source, "a") as archive:
                archive.writestr(
                    "META-INF/encryption.xml",
                    f'<encryption><EncryptionMethod Algorithm="{encryption_algorithm}"/></encryption>',
                )
        with WritableCalibreDB(str(self.scratch)) as writer:
            return writer.add_book("Catalogued EPUB", ["Example"], formats=[source])

    def test_verify_probe_runs_without_an_external_worker(self):
        with mock.patch("shutil.which", return_value=None):
            report, _, _ = verify(self.plugin_dir(), scratch_root=self.tmp / "verify")
        self.assertTrue(report.ok, report.lines)
        self.assertTrue(
            any("probe 'modify --search id:0" in line for line in report.lines)
        )

    def test_saved_preset_must_have_its_own_path(self):
        epub = self.tmp / "source.epub"
        _make_epub(epub, ["<p>Fixture.</p>"])
        original = epub.read_bytes()
        alias = self.tmp / "alias.json"
        alias.hardlink_to(epub)
        args = ["modify", "--file", str(epub), "--remove-os-artifacts"]
        with mock.patch(
            "cquarry_cli.plugins.gates.PluginContext.open_output",
            side_effect=AssertionError("colliding preset opened for writing"),
        ) as open_output:
            for apply in (False, True):
                for destination in (epub, alias):
                    with self.subTest(apply=apply, destination=destination):
                        rc, _, err = self.run_verb(
                            [*args, "--save-preset", str(destination)],
                            apply=apply,
                        )
                        self.assertEqual(rc, 2, err)
                        self.assertIn("preset output needs a separate path", err)
            open_output.assert_not_called()

        preset = self.tmp / "preset.json"
        # An empty catalogued selection can save options without a worker.
        rc, _, err = self.run_verb(
            [
                "modify",
                "--search",
                "id:0",
                "--remove-os-artifacts",
                "--save-preset",
                str(preset),
            ],
        )
        self.assertEqual(rc, 0, err)
        self.assertTrue(json.loads(preset.read_text())["remove_os_artifacts"])
        self.assertEqual(epub.read_bytes(), original)

    def test_missing_cover_and_drm_report_per_book_failures(self):
        book_id = self._catalogued_epub(encryption_algorithm="urn:example:drm")
        with (
            mock.patch("shutil.which", return_value="/mock/calibre-debug"),
            mock.patch("subprocess.run") as worker,
        ):
            for operation, expected in (
                ("--insert-replace-cover", "no cover"),
                ("--remove-calibre-bookmarks", "DRM encrypted"),
            ):
                rc, out, err = self.run_verb(
                    ["modify", "--ids", str(book_id), operation, "--format", "json"]
                )
                self.assertEqual(rc, 1, out + err)
                payload = json.loads(out)
                self.assertTrue(payload["aborted"])
                self.assertEqual(payload["planned_actions"], 0)
                self.assertIn(expected, payload["books"][0]["error"])
            worker.assert_not_called()

    def test_cover_replacement_applies_the_staged_epub_and_preserves_original(self):
        book_id = self._catalogued_epub()
        with self.make_context() as context:
            original = context.format_paths(book_id)["EPUB"]
        original_bytes = original.read_bytes()
        cover = original.parent / "cover.jpg"
        cover_bytes = b"catalogued cover bytes"
        cover.write_bytes(cover_bytes)

        def worker(argv, **kwargs):
            request = json.loads(Path(argv[-2]).read_text())
            staged = Path(request["epub"])
            self.assertNotEqual(staged, original)
            self.assertTrue(request["options"]["insert_replace_cover"])
            self.assertEqual(Path(request["cover"]).read_bytes(), cover_bytes)
            with zipfile.ZipFile(staged, "a") as archive:
                archive.writestr("fixture-cover.jpg", cover_bytes)
            Path(argv[-1]).write_text('{"changed": true}')
            return CompletedProcess(argv, 0)

        args = [
            "modify",
            "--ids",
            str(book_id),
            "--insert-replace-cover",
            "--format",
            "json",
        ]
        with (
            mock.patch("shutil.which", return_value="/mock/calibre-debug"),
            mock.patch("subprocess.run", side_effect=worker),
        ):
            rc, out, err = self.run_verb(args, apply=True)
        self.assertEqual(rc, 0, out + err)
        self.assertEqual(json.loads(out)["planned_actions"], 1)
        with self.make_context() as updated:
            formats = updated.format_paths(book_id)
            self.assertEqual(formats["ORIGINAL_EPUB"].read_bytes(), original_bytes)
            with zipfile.ZipFile(formats["EPUB"]) as archive:
                self.assertEqual(archive.read("fixture-cover.jpg"), cover_bytes)
        self.assertEqual(cover.read_bytes(), cover_bytes)
        self.assertTrue(list(self.backup_dir.glob("metadata-*.db")))

    def test_mixed_batch_discards_replacement_plans(self):
        from cquarry_cli.plugins.gates import WriteGate

        book_id = self._catalogued_epub()
        args = [
            "modify",
            "--ids",
            f"{book_id},9999",
            "--remove-calibre-bookmarks",
            "--format",
            "json",
        ]

        def worker(argv, **kwargs):
            Path(argv[-1]).write_text('{"changed": true}')
            return CompletedProcess(argv, 0)

        with (
            mock.patch("shutil.which", return_value="/mock/calibre-debug"),
            mock.patch("subprocess.run", side_effect=worker),
            mock.patch.object(WriteGate, "apply") as apply,
        ):
            rc, out, err = self.run_verb(args, apply=True)
        self.assertEqual(rc, 1, out + err)
        self.assertEqual(
            json.loads(out),
            {
                "books": [
                    {"id": book_id, "changed": True},
                    {"id": 9999, "error": "no catalogued EPUB"},
                ],
                "planned_actions": 0,
                "aborted": True,
            },
        )
        apply.assert_not_called()

    def test_bookmark_preview_does_not_load_cover_or_custom_metadata(self):
        book_id = self._catalogued_epub()
        plugin = load_plugin("modify_epub")

        def worker(argv, **kwargs):
            request = json.loads(Path(argv[-2]).read_text())
            self.assertIsNone(request["cover"])
            self.assertEqual(request["custom"], {})
            Path(argv[-1]).write_text('{"changed": false}')
            return CompletedProcess(argv, 0)

        with (
            mock.patch("shutil.which", return_value="/mock/calibre-debug"),
            mock.patch("subprocess.run", side_effect=worker),
            mock.patch(
                "cquarry.db.CalibreDB.get_cover_path",
                side_effect=AssertionError("unused cover lookup"),
            ),
            mock.patch.object(
                plugin,
                "_custom_metadata",
                side_effect=AssertionError("unused custom metadata lookup"),
            ),
            self.make_context() as context,
            contextlib.redirect_stdout(io.StringIO()) as stdout,
        ):
            rc = plugin.modify(
                context,
                [
                    "--ids",
                    str(book_id),
                    "--remove-calibre-bookmarks",
                    "--format",
                    "json",
                ],
            )
        self.assertEqual(rc, 0)
        self.assertEqual(
            json.loads(stdout.getvalue())["books"], [{"id": book_id, "changed": False}]
        )

    def test_nonfinite_margins_are_usage_errors(self):
        for flag, value in (("--margin-top", "nan"), ("--margin-right", "inf")):
            with self.subTest(flag=flag):
                rc, out, err = self.run_verb(
                    ["modify", "--ids", "1", "--rewrite-css-margins", flag, value]
                )
                self.assertEqual((rc, out), (2, ""), err)
                self.assertIn(flag, err)

    @skipUnless(shutil.which("calibre-debug"), "Calibre CLI is unavailable")
    def test_preview_and_apply_bookmark_removal(self):
        from cquarry.write import WritableCalibreDB
        from cquarry_cli.plugins.gates import WriteGate

        write = WriteGate.apply

        def noisy_apply(gate, *args, **kwargs):
            print("WriteGate status")
            return write(gate, *args, **kwargs)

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
            with (
                mock.patch("os.link", side_effect=OSError(errno.EOPNOTSUPP, "link")),
                mock.patch.object(WriteGate, "apply", noisy_apply),
            ):
                rc, out, err = self.run_verb(args, apply=apply)
            self.assertEqual(rc, 0, out + err)
            if apply:
                self.assertIn("WriteGate status", err)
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
        rc, out, err = self.run_verb(
            [*args, "--no-save-original", "--save-preset", str(preset)]
        )
        self.assertIn("only to catalogued books", err)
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
