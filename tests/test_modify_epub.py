"""Modify EPUB calls the pinned transform worker only on scratch copies."""

import contextlib
import errno
import io
import json
import os
import shutil
import xml.etree.ElementTree as ET
import unittest
import zipfile
from pathlib import Path
from subprocess import CompletedProcess
from tempfile import TemporaryDirectory
from unittest import TestCase, mock, skipUnless

from tests._harness import PluginTestCase, load_plugin, verify
from tests.test_extract_isbn import CONTAINER, _make_epub, _opf


class TestArchiveValidation(TestCase):
    def test_rejects_invalid_archives_before_running_a_worker(self):
        plugin = load_plugin("modify_epub")
        symlink = zipfile.ZipInfo("linked")
        symlink.external_attr = 0o120777 << 16
        container = "META-INF/container.xml"
        cases = (
            ([container, "../outside"], "unsafe EPUB archive member"),
            ([container, "/absolute"], "unsafe EPUB archive member"),
            ([container, r"folder\file"], "unsafe EPUB archive member"),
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

    def test_only_allows_declared_font_resources(self):
        plugin = load_plugin("modify_epub")
        algorithm = "http://www.idpf.org/2008/embedding"
        with TemporaryDirectory() as tmp:
            path = Path(tmp) / "font.epub"
            for target in ("type.otf", "doc1.xhtml", "missing.otf"):
                with self.subTest(target=target):
                    with zipfile.ZipFile(path, "w") as archive:
                        archive.writestr("META-INF/container.xml", CONTAINER)
                        archive.writestr(
                            "content.opf",
                            _opf(1)
                            .replace(
                                "<metadata/>",
                                '<metadata><dc:identifier xmlns:dc="http://purl.org/dc/elements/1.1/" id="id">urn:fixture:edition</dc:identifier></metadata>',
                            )
                            .replace(
                                "</manifest>",
                                '<item id="font" href="type.otf" media-type="font/otf"/></manifest>',
                            ),
                        )
                        archive.writestr("type.otf", b"Synthetic font resource.")
                        archive.writestr("doc1.xhtml", "<p>Fixture.</p>")
                        archive.writestr(
                            "META-INF/encryption.xml",
                            f'<encryption><EncryptedData><EncryptionMethod Algorithm="{algorithm}"/>'
                            f'<CipherData><CipherReference URI="{target}"/></CipherData>'
                            "</EncryptedData></encryption>",
                        )
                    if target == "type.otf":
                        self.assertEqual(set(plugin._safe_zip(path)), {target})
                    else:
                        with self.assertRaisesRegex(
                            ValueError, "does not name an embedded font"
                        ):
                            plugin._safe_zip(path)

    def test_refuses_signed_or_rights_managed_archives(self):
        plugin = load_plugin("modify_epub")
        with TemporaryDirectory() as tmp:
            path = Path(tmp) / "protected.epub"
            for member, message in (
                ("META-INF/Signatures.xml", "signed EPUB"),
                ("META-INF/rights.xml", "protected rights"),
                ("META-INF/encryption.xml", "encryption descriptor is malformed"),
            ):
                with self.subTest(member=member):
                    _make_epub(path, ["<p>Fixture.</p>"])
                    with zipfile.ZipFile(path, "a") as archive:
                        archive.writestr(member, "<")
                    with self.assertRaisesRegex(ValueError, message):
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

    @skipUnless(shutil.which("calibre-debug"), "Calibre CLI is unavailable")
    def test_native_jacket_placement_and_replacement(self):
        from cquarry.write import WritableCalibreDB

        ns = {"opf": "http://www.idpf.org/2007/opf"}
        jacket_id = "calibre_jacket"
        cases = (
            (
                "existing",
                ["opening", "titlepage-body", "old-jacket", "final"],
                ["opening", "titlepage-body", "old-jacket", "final"],
            ),
            (
                "guide",
                ["opening", "titlepage-body", "final"],
                ["opening", jacket_id, "titlepage-body", "final"],
            ),
            (
                "landmarks",
                ["opening", "titlepage-body", "final"],
                ["opening", jacket_id, "titlepage-body", "final"],
            ),
            (
                "no-cover",
                ["opening", "titlepage-body", "final"],
                [jacket_id, "opening", "titlepage-body", "final"],
            ),
            (
                "end",
                ["opening", "titlepage-body", "final"],
                ["opening", "titlepage-body", "final", jacket_id],
            ),
        )
        for case, original_spine, expected_spine in cases:
            with self.subTest(case=case):
                source = self.tmp / f"{case}.epub"
                version = "3.0" if case == "landmarks" else "2.0"
                manifest = [
                    f'<item id="{name}" href="{name}.xhtml" media-type="application/xhtml+xml"/>'
                    for name in original_spine
                ]
                if case == "landmarks":
                    manifest.append(
                        '<item id="nav" href="nav/landmarks.xhtml" media-type="application/xhtml+xml" properties="nav"/>'
                    )
                spine = "".join(f'<itemref idref="{name}"/>' for name in original_spine)
                guide = (
                    '<guide><reference type="cover" href="opening.xhtml"/></guide>'
                    if case == "guide"
                    else ""
                )
                opf = (
                    f'<package xmlns="{ns["opf"]}" version="{version}">'
                    '<metadata xmlns:dc="http://purl.org/dc/elements/1.1/">'
                    "<dc:title>Original title</dc:title><dc:language>en</dc:language></metadata>"
                    f"<manifest>{''.join(manifest)}</manifest><spine>{spine}</spine>{guide}</package>"
                )
                with zipfile.ZipFile(source, "w") as archive:
                    archive.writestr("mimetype", "application/epub+zip")
                    archive.writestr("META-INF/container.xml", CONTAINER)
                    archive.writestr("content.opf", opf)
                    for name in original_spine:
                        head = (
                            '<meta name="calibre-content" content="jacket"/>'
                            if name == "old-jacket"
                            else ""
                        )
                        archive.writestr(
                            f"{name}.xhtml",
                            '<html xmlns="http://www.w3.org/1999/xhtml">'
                            f"<head>{head}</head><body><p>Original {name}</p></body></html>",
                        )
                    if case == "landmarks":
                        archive.writestr(
                            "nav/landmarks.xhtml",
                            '<html xmlns="http://www.w3.org/1999/xhtml" xmlns:epub="http://www.idpf.org/2007/ops">'
                            '<body><nav epub:type="landmarks"><ol><li>'
                            '<a epub:type="cover" href="../opening.xhtml#top">Cover</a>'
                            "</li></ol></nav></body></html>",
                        )
                with WritableCalibreDB(str(self.scratch)) as writer:
                    bid = writer.add_book(
                        f"Catalogue {case}", ["Example"], formats=[source]
                    )
                args = [
                    "modify",
                    "--ids",
                    str(bid),
                    "--add-replace-jacket",
                    "--format",
                    "json",
                ]
                if case == "end":
                    args.append("--jacket-end-book")
                code, out, err = self.run_verb(args, apply=True)
                self.assertEqual(code, 0, out + err)
                with self.make_context() as context:
                    path = context.format_paths(bid)["EPUB"]
                with zipfile.ZipFile(path) as archive:
                    package = ET.fromstring(archive.read("content.opf"))
                    self.assertEqual(
                        [
                            ref.get("idref")
                            for ref in package.findall("opf:spine/opf:itemref", ns)
                        ],
                        expected_spine,
                    )
                    if case == "existing":
                        jacket = archive.read("old-jacket.xhtml")
                        self.assertIn(b"Catalogue existing", jacket)
                        self.assertNotIn(b"Original old-jacket", jacket)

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

    def test_invalid_standalone_invocations_do_not_save_presets(self):
        source = self.tmp / "source.epub"
        source.touch()
        existing = self.tmp / "existing.epub"
        existing.write_bytes(b"existing")
        preset = self.tmp / "preset.json"
        cases = (
            (source, ["--output", str(existing)], "new file"),
            (source, ["--output", str(source)], "new file"),
            (source, ["--update-metadata"], "need library metadata"),
            (self.scratch.parent / "library.epub", [], "use --ids"),
        )
        for epub, extra, expected in cases:
            with (
                self.subTest(epub=epub, extra=extra),
                mock.patch("shutil.which", return_value="/mock/calibre-debug"),
                mock.patch("subprocess.run") as worker,
                mock.patch(
                    "cquarry_cli.plugins.gates.PluginContext.open_output"
                ) as writer,
            ):
                rc, out, err = self.run_verb(
                    [
                        "modify",
                        "--file",
                        str(epub),
                        "--remove-os-artifacts",
                        "--save-preset",
                        str(preset),
                        *extra,
                    ]
                )
                self.assertEqual(rc, 2, out + err)
                self.assertIn(expected, err)
                worker.assert_not_called()
                writer.assert_not_called()
        self.assertFalse(preset.exists())

    def test_worker_failure_reports_stdout_with_stderr(self):
        source = self.tmp / "source.epub"
        _make_epub(source, ["<p>Fixture.</p>"])
        with (
            mock.patch("shutil.which", return_value="/mock/calibre-debug"),
            mock.patch(
                "subprocess.run",
                return_value=CompletedProcess(
                    [], 1, stdout="Calibre rejected the transform", stderr="Qt warning"
                ),
            ),
        ):
            rc, out, err = self.run_verb(
                ["modify", "--file", str(source), "--remove-os-artifacts"]
            )
        self.assertEqual((rc, out), (1, ""), err)
        self.assertIn("Calibre rejected the transform", err)
        self.assertIn("Qt warning", err)

    def test_standalone_install_failure_does_not_publish_a_success_report(self):
        source = self.tmp / "source.epub"
        _make_epub(source, ["<p>Fixture.</p>"])
        destination = self.tmp / "output.epub"
        report = self.tmp / "report.json"

        def worker(argv, **kwargs):
            Path(argv[-1]).write_text(json.dumps({"changed": True}))
            return CompletedProcess(argv, 0)

        with (
            mock.patch("shutil.which", return_value="/mock/calibre-debug"),
            mock.patch("subprocess.run", side_effect=worker),
            mock.patch(
                "os.link", side_effect=FileExistsError("destination already exists")
            ),
        ):
            rc, out, err = self.run_verb(
                [
                    "modify",
                    "--file",
                    str(source),
                    "--remove-os-artifacts",
                    "--output",
                    str(destination),
                    "--json",
                    str(report),
                    "--format",
                    "json",
                ],
                apply=True,
            )
        self.assertEqual(rc, 1, err)
        self.assertIn("destination already exists", err)
        self.assertEqual(out, "")
        self.assertFalse(report.exists())
        self.assertFalse(destination.exists())

    def test_single_and_batch_exports_work_without_hard_links(self):
        source = self.tmp / "source.epub"
        _make_epub(source, ["<p>Fixture.</p>"])
        single = self.tmp / "output.epub"
        batch = self.tmp / "batch"

        def worker(argv, **kwargs):
            Path(argv[-1]).write_text(json.dumps({"changed": True}))
            return CompletedProcess(argv, 0)

        with (
            mock.patch("shutil.which", return_value="/mock/calibre-debug"),
            mock.patch("subprocess.run", side_effect=worker),
            mock.patch("os.link", side_effect=OSError(errno.EOPNOTSUPP, "link")),
        ):
            for option, path in (("--output", single), ("--export-dir", batch)):
                with self.subTest(option=option):
                    rc, out, err = self.run_verb(
                        [
                            "modify",
                            "--file",
                            str(source),
                            "--remove-os-artifacts",
                            option,
                            str(path),
                        ],
                        apply=True,
                    )
                    self.assertEqual(rc, 0, out + err)
        self.assertEqual(single.read_bytes(), source.read_bytes())
        self.assertEqual((batch / source.name).read_bytes(), source.read_bytes())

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
        rows = json.loads(out)["books"]
        for row in rows:
            row.pop("verification", None)
            row.pop("structure", None)
        self.assertEqual(
            rows,
            [
                {"id": book_id, "changed": True},
                {"id": 9999, "error": "no catalogued EPUB"},
            ],
        )
        self.assertEqual(json.loads(out)["aborted"], True)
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

    def test_jacket_with_preset_override_stages_css_without_cover(self):
        book = self._catalogued_epub()
        preset = self.tmp / "preset.json"
        preset.write_text('{"insert_replace_cover": true, "add_replace_jacket": true}')
        css = self.tmp / "extra.css"
        css.write_text("body { color: black; }")

        def worker(argv, **kwargs):
            request = json.loads(Path(argv[-2]).read_text())
            self.assertIsNone(request["cover"])
            self.assertTrue(request["options"]["add_replace_jacket"])
            self.assertFalse(request["options"]["insert_replace_cover"])
            self.assertEqual(request["conversion"]["page_setup"]["margin_top"], 12)
            self.assertIn(
                "color: black", request["conversion"]["look_and_feel"]["extra_css"]
            )
            Path(argv[-1]).write_text('{"changed": false}')
            return CompletedProcess(argv, 0)

        with (
            mock.patch("shutil.which", return_value="/mock/calibre-debug"),
            mock.patch("subprocess.run", side_effect=worker),
        ):
            rc, out, err = self.run_verb(
                [
                    "modify",
                    "--id",
                    str(book),
                    "--preset",
                    str(preset),
                    "--no-insert-replace-cover",
                    "--extra-css",
                    str(css),
                    "--margin-top",
                    "12",
                    "--format",
                    "json",
                ]
            )
        self.assertEqual(rc, 0, out + err)
        self.assertFalse(json.loads(out)["books"][0]["changed"])
        for invalid in ('{"unknown": true}', '{"remove_cover": 1}'):
            preset.write_text(invalid)
            with self.assertRaises(SystemExit) as exc:
                self.run_verb(["modify", "--id", str(book), "--preset", str(preset)])
            self.assertEqual(exc.exception.code, 2)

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

    def test_batch_export_refuses_collisions_before_any_output(self):
        first = self.tmp / "first" / "book.epub"
        second = self.tmp / "second" / "book.epub"
        other = self.tmp / "other.epub"
        for path in (first, second, other):
            path.parent.mkdir(exist_ok=True)
            _make_epub(path, ["<p>Fixture.</p>"])
        export_dir = self.tmp / "exports"
        export_dir.mkdir()
        existing = export_dir / other.name
        existing.write_bytes(b"already here")
        preset = self.tmp / "options.json"
        report = self.tmp / "report.json"

        with (
            mock.patch("shutil.which", return_value="/mock/calibre-debug"),
            mock.patch("subprocess.run") as worker,
            mock.patch(
                "cquarry_cli.plugins.gates.PluginContext.open_output",
                side_effect=AssertionError("invalid batch opened an output"),
            ) as open_output,
        ):
            cases = (
                (second, preset, report, "duplicate export destination"),
                (other, preset, report, "export destination already exists"),
                (None, export_dir / first.name, report, "overlaps an EPUB export"),
                (None, preset, export_dir / first.name, "overlaps an EPUB export"),
                (None, preset, None, "use --ids"),
            )
            for second_input, preset_path, report_path, expected in cases:
                with self.subTest(expected=expected):
                    target = (
                        export_dir if report_path else self.scratch.parent / "exports"
                    )
                    args = [
                        "modify",
                        "--file",
                        str(first),
                        "--export-dir",
                        str(target),
                        "--remove-calibre-bookmarks",
                        "--save-preset",
                        str(preset_path),
                    ]
                    if second_input is not None:
                        args.extend(["--file", str(second_input)])
                    if report_path is not None:
                        args.extend(["--json", str(report_path)])
                    for apply in (False, True):
                        rc, out, err = self.run_verb(args, apply=apply)
                        self.assertEqual(rc, 2, out + err)
                        self.assertIn(expected, err)
            worker.assert_not_called()
            open_output.assert_not_called()

        self.assertEqual(list(export_dir.iterdir()), [existing])
        self.assertEqual(existing.read_bytes(), b"already here")
        self.assertFalse(preset.exists())
        self.assertFalse(report.exists())

    def test_batch_export_never_replaces_a_destination_created_after_planning(self):
        original = self.tmp / "book.epub"
        export_dir = self.tmp / "exports"
        export_dir.mkdir()
        _make_epub(original, ["<p>Fixture.</p>"])
        before = original.read_bytes()
        destination = export_dir / original.name

        def worker(argv, **kwargs):
            destination.write_bytes(b"newly created destination")
            Path(argv[-1]).write_text(json.dumps({"changed": True}))
            return CompletedProcess(argv, 0, stdout="", stderr="")

        with (
            mock.patch("shutil.which", return_value="/mock/calibre-debug"),
            mock.patch("subprocess.run", side_effect=worker),
        ):
            rc, out, err = self.run_verb(
                [
                    "modify",
                    "--file",
                    str(original),
                    "--export-dir",
                    str(export_dir),
                    "--remove-calibre-bookmarks",
                    "--format",
                    "json",
                ],
                apply=True,
            )
        self.assertEqual(rc, 1, out + err)
        self.assertEqual(json.loads(out)["files"][0]["status"], "failed")
        self.assertEqual(original.read_bytes(), before)
        self.assertEqual(destination.read_bytes(), b"newly created destination")

    @skipUnless(shutil.which("calibre-debug"), "Calibre CLI is unavailable")
    def test_standalone_batch_preview_and_partial_apply(self):
        first, bad, plain, last = (
            self.tmp / f"{name}.epub"
            for name in ("First book", "broken", "unchanged", "last")
        )
        artifact = "META-INF/calibre_bookmarks.txt"
        for path in (first, plain, last):
            _make_epub(
                path,
                [
                    "<html xmlns='http://www.w3.org/1999/xhtml'><body>Fixture.</body></html>"
                ],
            )
        for path in (first, last):
            with zipfile.ZipFile(path, "a") as archive:
                archive.writestr(artifact, "bookmark")
        bad.write_bytes(b"damaged EPUB fixture")
        files = (first, bad, plain, last)
        originals = {path: path.read_bytes() for path in files}
        export_dir = self.tmp / "batch exports"
        report_file = self.tmp / "batch report.json"
        args = [
            "modify",
            "--file",
            str(first),
            "--file",
            str(bad),
            "--file",
            str(plain),
            "--file",
            str(last),
            "--export-dir",
            str(export_dir),
            "--remove-calibre-bookmarks",
            "--format",
            "json",
            "--json",
            str(report_file),
        ]
        for apply, changed_status in ((False, "planned"), (True, "completed")):
            with self.subTest(apply=apply):
                rc, out, err = self.run_verb(args, apply=apply)
                self.assertEqual(rc, 1, out + err)
                payload = json.loads(out)
                self.assertEqual(payload, json.loads(report_file.read_text()))
                self.assertEqual(payload["dry_run"], not apply)
                rows = payload["files"]
                self.assertEqual(
                    [row["path"] for row in rows], [str(path) for path in files]
                )
                self.assertEqual(
                    [row["output"] for row in rows],
                    [str(export_dir / path.name) for path in files],
                )
                self.assertEqual(
                    [row["status"] for row in rows],
                    [changed_status, "failed", "skipped", changed_status],
                )
                self.assertTrue(rows[1]["error"])
                if not apply:
                    self.assertFalse(export_dir.exists())

        self.assertEqual(
            {p.name for p in export_dir.iterdir()}, {first.name, last.name}
        )
        for path in (first, last):
            with zipfile.ZipFile(export_dir / path.name) as archive:
                self.assertNotIn(artifact, archive.namelist())
        for path, before in originals.items():
            self.assertEqual(path.read_bytes(), before)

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

        rc, out, err = self.run_verb(
            [
                "modify",
                "--file",
                str(source),
                "--preset",
                str(preset),
                "--format",
                "json",
            ],
            apply=True,
        )
        self.assertEqual(rc, 0, out + err)
        payload = json.loads(out)
        payload.pop("verification", None)
        self.assertEqual(payload.pop("structure")["lost_total"], 0)
        self.assertEqual(
            payload,
            {
                "path": str(source),
                "output": str(source),
                "changed": True,
            },
        )
        with zipfile.ZipFile(source) as archive:
            self.assertNotIn(artifact, archive.namelist())


class TestModifyCorrectnessWave(PluginTestCase):
    """The v0.27.6 modify_epub wave (#161): the request carries display
    author spellings (never Calibre's pipe form), a malformed worker
    response is a per-book ValueError, and the catalogued report reflects
    the apply result because the WriteGate apply runs first."""

    PLUGIN_NAME = "modify_epub"

    def test_prepare_request_unpipes_authors(self) -> None:
        import tempfile

        from modify_epub.plugin import METADATA_FIELDS, _prepare

        book = {field: None for field in METADATA_FIELDS}
        book.update(
            {
                "title": "T",
                "authors": ["Last| First"],
                "tags": [],
                "series_index": 1.0,
                "custom": {},
            }
        )
        with tempfile.TemporaryDirectory() as td:
            original = Path(td) / "src.epub"
            _make_epub(original, ["<p>Fixture.</p>"])
            temp = Path(td) / "stage"

            def fake_worker(argv, **kwargs):
                Path(argv[-1]).write_text('{"changed": false}')
                return CompletedProcess(argv, 0)

            with mock.patch("subprocess.run", side_effect=fake_worker):
                _prepare(
                    "/mock/calibre-debug",
                    temp,
                    original,
                    book,
                    None,
                    {
                        "insert_replace_cover": False,
                        "update_metadata": True,
                        "add_replace_jacket": False,
                    },
                    None,
                )
            request = json.loads((temp / "request.json").read_text(encoding="utf-8"))
        self.assertEqual(request["book"]["authors"], ["Last, First"])

    def test_malformed_worker_response_is_a_value_error(self) -> None:
        source = self.tmp / "source.epub"
        _make_epub(source, ["<p>Fixture.</p>"])

        def worker(argv, **kwargs):
            Path(argv[-1]).write_text("{}")
            return CompletedProcess(argv, 0)

        with (
            mock.patch("shutil.which", return_value="/mock/calibre-debug"),
            mock.patch("subprocess.run", side_effect=worker),
        ):
            rc, out, err = self.run_verb(
                ["modify", "--file", str(source), "--remove-os-artifacts"]
            )
        self.assertEqual(rc, 1)
        self.assertNotIn("Traceback", err)
        self.assertIn("malformed Calibre worker response", err)


class TestModifyVerificationBridge(PluginTestCase):
    """#130 slice: a changed candidate carries content proof through the
    `bindery verify` CLI bridge; a loss verdict holds the install and an
    absent bindery degrades to an explicit unavailable label. The fake
    bindery stub exercises THIS plugin's wiring, not the verb itself."""

    PLUGIN_NAME = "modify_epub"

    def setUp(self):
        super().setUp()
        self.plugin = load_plugin("modify_epub")

    def _fake_bindery(self, verdict: str, digest: str | None = None) -> None:
        stub = self.tmp / "fake-bin" / "bindery"
        stub.parent.mkdir(parents=True, exist_ok=True)
        # The real candidate digest by default (the #130 digest binding
        # compares it at install time); an override simulates a stale
        # verification.
        stub.write_text(
            "#!/usr/bin/env python3\n"
            "import hashlib, json, sys\n"
            f"verdict = {verdict!r}\n"
            f"override = {digest!r}\n"
            "out = sys.argv[sys.argv.index('--json') + 1]\n"
            "candidate = sys.argv[3]\n"
            "real = hashlib.sha256(open(candidate, 'rb').read()).hexdigest()\n"
            "report = {\n"
            '    "tool": "bindery",\n'
            '    "report": {\n'
            '        "verdict": verdict,\n'
            '        "text": {"lost_total": 2, "added_total": 0, "restructured": 0, "reordered": 0,\n'
            '                 "lost": [{"doc": "c1", "index": 0, "kind": "block", "text": "gone text"}, {"doc": "c1", "index": 1, "kind": "block", "text": "more gone"}],\n'
            '                 "added": []},\n'
            '        "assets": {"missing_total": 0},\n'
            '        "candidate": {"sha256": override or real},\n'
            "    },\n"
            "}\n"
            "open(out, 'w', encoding='utf-8').write(json.dumps(report))\n",
            encoding="utf-8",
        )
        stub.chmod(0o755)
        patcher = mock.patch.dict(
            os.environ, {"PATH": f"{stub.parent}:{os.environ.get('PATH', '')}"}
        )
        patcher.start()
        self.addCleanup(patcher.stop)

    def test_bindery_missing_degrades_to_an_unavailable_label(self) -> None:
        with mock.patch.object(
            self.plugin, "shutil", mock.Mock(which=lambda name: None)
        ):
            self.assertEqual(
                self.plugin._bindery_report(Path("a.epub"), Path("b.epub")),
                "unavailable (bindery not on PATH)",
            )

    @skipUnless(shutil.which("calibre-debug"), "Calibre CLI is unavailable")
    def test_reviewed_loss_flag_installs_with_the_label(self) -> None:
        book = self.tmp / "book.epub"
        _make_epub(
            book,
            ["<html xmlns='http://www.w3.org/1999/xhtml'><body>Fixture.</body></html>"],
        )
        with zipfile.ZipFile(book, "a") as archive:
            archive.writestr("META-INF/calibre_bookmarks.txt", "bookmark")
        destination = self.tmp / "derived.epub"
        self._fake_bindery("loss")
        rc, out, err = self.run_verb(
            [
                "modify",
                "--file",
                str(book),
                "--output",
                str(destination),
                "--remove-calibre-bookmarks",
                "--allow-reviewed-loss",
                "--format",
                "json",
            ],
            apply=True,
        )
        self.assertEqual(rc, 0, out + err)
        payload = json.loads(out)
        self.assertEqual(
            payload["loss_review"]["operation"], "remove_calibre_bookmarks"
        )
        self.assertIn("by design", payload["loss_review"]["reason"])
        self.assertNotIn("held", payload)
        self.assertTrue(destination.exists(), "a reviewed-loss install still held")

    @skipUnless(shutil.which("calibre-debug"), "Calibre CLI is unavailable")
    def test_ambiguous_reviewed_ops_keep_the_hold(self) -> None:
        book = self.tmp / "book.epub"
        _make_epub(
            book,
            ["<html xmlns='http://www.w3.org/1999/xhtml'><body>Fixture.</body></html>"],
        )
        with zipfile.ZipFile(book, "a") as archive:
            archive.writestr("META-INF/calibre_bookmarks.txt", "bookmark")
        destination = self.tmp / "derived.epub"
        self._fake_bindery("loss")
        rc, out, err = self.run_verb(
            [
                "modify",
                "--file",
                str(book),
                "--output",
                str(destination),
                "--remove-calibre-bookmarks",
                "--smarten-punctuation",
                "--allow-reviewed-loss",
                "--format",
                "json",
            ],
            apply=True,
        )
        self.assertEqual(rc, 1, out + err)
        payload = json.loads(out)
        self.assertIn("held", payload)
        self.assertNotIn("loss_review", payload)
        self.assertFalse(
            destination.exists(), "an ambiguous attribution installed anyway"
        )

    @skipUnless(shutil.which("calibre-debug"), "Calibre CLI is unavailable")
    def test_loss_verdict_holds_the_standalone_install(self) -> None:
        book = self.tmp / "book.epub"
        _make_epub(
            book,
            ["<html xmlns='http://www.w3.org/1999/xhtml'><body>Fixture.</body></html>"],
        )
        with zipfile.ZipFile(book, "a") as archive:
            archive.writestr("META-INF/calibre_bookmarks.txt", "bookmark")
        destination = self.tmp / "derived.epub"
        self._fake_bindery("loss")
        rc, out, err = self.run_verb(
            [
                "modify",
                "--file",
                str(book),
                "--output",
                str(destination),
                "--remove-calibre-bookmarks",
                "--format",
                "json",
            ],
            apply=True,
        )
        self.assertEqual(rc, 1, out + err)
        payload = json.loads(out)
        self.assertEqual(payload["verification"]["verdict"], "loss")
        self.assertIn("held", payload)
        self.assertFalse(
            destination.exists(), "a loss-verdict candidate installed anyway"
        )

    @skipUnless(shutil.which("calibre-debug"), "Calibre CLI is unavailable")
    def test_stale_candidate_holds_the_install(self) -> None:
        # The issue's stale-candidate fixture: a verification whose
        # recorded digest no longer matches the bytes about to install
        # holds (#130).
        book = self.tmp / "book.epub"
        _make_epub(
            book,
            ["<html xmlns='http://www.w3.org/1999/xhtml'><body>Fixture.</body></html>"],
        )
        with zipfile.ZipFile(book, "a") as archive:
            archive.writestr("META-INF/calibre_bookmarks.txt", "bookmark")
        destination = self.tmp / "derived.epub"
        self._fake_bindery("changed", digest="0" * 64)
        rc, out, err = self.run_verb(
            [
                "modify",
                "--file",
                str(book),
                "--output",
                str(destination),
                "--remove-calibre-bookmarks",
                "--format",
                "json",
            ],
            apply=True,
        )
        self.assertEqual(rc, 1, out + err)
        payload = json.loads(out)
        self.assertIn("stale candidate", payload["held"])
        self.assertFalse(destination.exists(), "a stale candidate installed anyway")

    @skipUnless(shutil.which("calibre-debug"), "Calibre CLI is unavailable")
    def test_clean_verdict_installs_and_labels(self) -> None:
        book = self.tmp / "book.epub"
        _make_epub(
            book,
            ["<html xmlns='http://www.w3.org/1999/xhtml'><body>Fixture.</body></html>"],
        )
        with zipfile.ZipFile(book, "a") as archive:
            archive.writestr("META-INF/calibre_bookmarks.txt", "bookmark")
        destination = self.tmp / "derived.epub"
        self._fake_bindery("changed")
        rc, out, err = self.run_verb(
            [
                "modify",
                "--file",
                str(book),
                "--output",
                str(destination),
                "--remove-calibre-bookmarks",
                "--format",
                "json",
            ],
            apply=True,
        )
        self.assertEqual(rc, 0, out + err)
        payload = json.loads(out)
        self.assertEqual(payload["verification"]["verdict"], "changed")
        self.assertNotIn("held", payload)
        self.assertTrue(destination.exists())

    @skipUnless(shutil.which("calibre-debug"), "Calibre CLI is unavailable")
    def test_catalogued_loss_cancels_the_batch(self) -> None:
        from cquarry.write import WritableCalibreDB

        source = self.tmp / "catalogued.epub"
        _make_epub(
            source,
            ["<html xmlns='http://www.w3.org/1999/xhtml'><body>Fixture.</body></html>"],
        )
        with zipfile.ZipFile(source, "a") as archive:
            archive.writestr("META-INF/calibre_bookmarks.txt", "bookmark")
        with WritableCalibreDB(str(self.scratch)) as writer:
            book_id = writer.add_book("Bridge Fixture", ["Example"], formats=[source])
        self._fake_bindery("loss")
        rc, out, err = self.run_verb(
            [
                "modify",
                "--id",
                str(book_id),
                "--remove-calibre-bookmarks",
                "--format",
                "json",
            ],
            apply=True,
        )
        self.assertEqual(rc, 1, out + err)
        payload = json.loads(out)
        row = payload["books"][0]
        self.assertIn("held", row.get("error", ""))
        self.assertTrue(payload.get("aborted"))
        import sqlite3

        with sqlite3.connect(self.scratch) as con:
            relative = con.execute(
                "SELECT path FROM books WHERE id = ?", (book_id,)
            ).fetchone()[0]
            name = con.execute(
                "SELECT name FROM data WHERE book = ? AND format = 'EPUB'",
                (book_id,),
            ).fetchone()[0]
        installed = Path(self.scratch).parent / relative / f"{name}.epub"
        self.assertEqual(
            installed.read_bytes(),
            source.read_bytes(),
            "the catalogued EPUB was replaced despite the loss verdict",
        )

    @skipUnless(shutil.which("calibre-debug"), "Calibre CLI is unavailable")
    def test_replacement_shaped_loss_installs_with_a_label(self) -> None:
        # The net-shrink gate (decided 2026-12-28): a transform that
        # replaces text and adds at least as much as it lost -- Calibre's
        # jacket worker's real shape -- installs with the verification
        # label attached, never held.
        stub = self.tmp / "fake-bin2" / "bindery"
        stub.parent.mkdir(parents=True, exist_ok=True)
        stub.write_text(
            "#!/usr/bin/env python3\n"
            "import hashlib, json, sys\n"
            "out = sys.argv[sys.argv.index('--json') + 1]\n"
            "candidate = sys.argv[3]\n"
            "real = hashlib.sha256(open(candidate, 'rb').read()).hexdigest()\n"
            "report = {'tool': 'bindery', 'report': {'verdict': 'loss', 'text': "
            "{'lost_total': 1, 'added_total': 2, 'restructured': 0, 'reordered': 0, "
            "'lost': [{'doc': 'c1', 'index': 0, 'kind': 'block', 'text': 'old line'}], "
            "'added': [{'doc': 'jacket', 'index': 0, 'kind': 'block', 'text': 'jacket one'}, "
            "{'doc': 'jacket', 'index': 1, 'kind': 'block', 'text': 'jacket two'}]}, "
            "'assets': {'missing_total': 0}, 'candidate': {'sha256': real}}}\n"
            "open(out, 'w', encoding='utf-8').write(json.dumps(report))\n",
            encoding="utf-8",
        )
        stub.chmod(0o755)
        patcher = mock.patch.dict(
            os.environ, {"PATH": f"{stub.parent}:{os.environ.get('PATH', '')}"}
        )
        patcher.start()
        self.addCleanup(patcher.stop)
        book = self.tmp / "book.epub"
        _make_epub(
            book,
            ["<html xmlns='http://www.w3.org/1999/xhtml'><body>Fixture.</body></html>"],
        )
        with zipfile.ZipFile(book, "a") as archive:
            archive.writestr("META-INF/calibre_bookmarks.txt", "bookmark")
        destination = self.tmp / "derived.epub"
        rc, out, err = self.run_verb(
            [
                "modify",
                "--file",
                str(book),
                "--output",
                str(destination),
                "--remove-calibre-bookmarks",
                "--format",
                "json",
            ],
            apply=True,
        )
        self.assertEqual(rc, 0, out + err)
        payload = json.loads(out)
        self.assertEqual(payload["verification"]["verdict"], "loss")
        self.assertTrue(payload["verification"]["net_shrink"] is False)
        self.assertNotIn("held", payload)
        self.assertTrue(destination.exists())


PAGE = "<html xmlns='http://www.w3.org/1999/xhtml'><head>{head}</head><body>{body}</body></html>"
JACKET_HEAD = "<meta name='calibre-content' content='jacket'/>"


def _book(path, pages, *, manifest=None, extra=()):
    """Write an EPUB whose members are given by name. Only `manifest` names
    (every page by default) are declared in the package."""
    items = "".join(
        f'<item id="i{n}" href="{name}" media-type="application/xhtml+xml"/>'
        for n, name in enumerate(pages if manifest is None else manifest)
    )
    with zipfile.ZipFile(path, "w") as archive:
        archive.writestr("META-INF/container.xml", CONTAINER)
        archive.writestr(
            "content.opf",
            '<package xmlns="http://www.idpf.org/2007/opf"><manifest>'
            f"{items}</manifest><spine/></package>",
        )
        for name, body in pages.items():
            head, body = body if isinstance(body, tuple) else ("", body)
            archive.writestr(name, PAGE.format(head=head, body=body))
        for name, data in extra:
            archive.writestr(name, data)
    return path


class TestPreservation(TestCase):
    """#130: what the edit removed, judged against the enabled operations."""

    PAGES = {
        "one.xhtml": "<h1>One</h1><p>Text <a href='two.xhtml#t'>two</a></p>",
        "two.xhtml": "<h1 id='t'>Two</h1><p>Text <img src='pic.png'/></p>",
    }
    PICTURE = (("pic.png", b"picture"),)

    def setUp(self):
        self.plugin = load_plugin("modify_epub")
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.tmp = Path(tmp.name)

    def _losses(self, before, after, *operations, manifest=None, extra=PICTURE):
        report = self.plugin.compare_structure(
            _book(self.tmp / "a.epub", before, manifest=manifest, extra=extra),
            _book(self.tmp / "b.epub", after, extra=extra),
            dict.fromkeys(operations, True),
        )
        return [
            (row["kind"], row["source"], row["target"], row["expected"])
            for row in report["losses"]
        ]

    def test_an_unchanged_book_reports_nothing(self):
        self.assertEqual(self._losses(self.PAGES, self.PAGES, "unpretty"), [])

    def test_unexplained_losses(self):
        one, two = self.PAGES["one.xhtml"], self.PAGES["two.xhtml"]
        cases = (
            (
                "link",
                {"one.xhtml": one.replace("href='two.xhtml#t'", ""), "two.xhtml": two},
                [("link", "one.xhtml", "two.xhtml#t", None)],
            ),
            (
                "anchor",
                {"one.xhtml": one, "two.xhtml": two.replace(" id='t'", "")},
                [("anchor", "one.xhtml", "two.xhtml#t", None)],
            ),
            (
                "image",
                {
                    "one.xhtml": one,
                    "two.xhtml": two.replace("<img src='pic.png'/>", ""),
                },
                [("image", "two.xhtml", "pic.png", None)],
            ),
            (
                "document",
                {"one.xhtml": one},
                [
                    ("document", "two.xhtml", None, None),
                    ("link", "one.xhtml", "two.xhtml#t", None),
                ],
            ),
        )
        for name, after, expected in cases:
            with self.subTest(name):
                # Even the operations with by-design losses explain none of these.
                self.assertEqual(
                    self._losses(
                        self.PAGES, after, "remove_all_jackets", "remove_cover"
                    ),
                    expected,
                )

    def test_expected_losses_need_their_operation(self):
        contents = "<a href='one.xhtml'>1</a> <a href='gone.xhtml'>x</a>"
        before = {
            "one.xhtml": "<p>One</p>",
            "jacket.xhtml": (JACKET_HEAD, "<p>Jacket</p>"),
            "cover.xhtml": "<img src='pic.png'/>",
            "loose.xhtml": "<p>Loose</p>",
            "toc.xhtml": contents
            + "".join(f"<a href='{n}.xhtml'>{n}</a>" for n in ("jacket", "cover")),
        }
        manifest = [name for name in before if name != "loose.xhtml"]
        for page, operation, reason in (
            ("jacket.xhtml", "remove_all_jackets", "jacket"),
            ("cover.xhtml", "remove_cover", "cover page"),
            ("loose.xhtml", "remove_unmanifested_files", "unmanifested document"),
        ):
            after = {name: body for name, body in before.items() if name != page}
            after["toc.xhtml"] = before["toc.xhtml"].replace(
                f"<a href='{page}'>{page[:-6]}</a>", ""
            )
            for enabled, expected in ((operation, reason), ("unpretty", None)):
                with self.subTest(page=page, enabled=enabled):
                    rows = self._losses(before, after, enabled, manifest=manifest)
                    self.assertEqual(rows[0], ("document", page, None, expected))
                    self.assertEqual({row[3] for row in rows}, {expected})

        after = {**before, "toc.xhtml": before["toc.xhtml"].replace("gone", "one")}
        self.assertEqual(
            self._losses(before, after, "remove_broken_ncx_links"),
            [("link", "toc.xhtml", "gone.xhtml", "broken in the original")],
        )

    def test_a_link_left_dangling_counts_as_lost(self):
        after = {"one.xhtml": self.PAGES["one.xhtml"]}
        self.assertIn(
            ("link", "one.xhtml", "two.xhtml#t", None),
            self._losses(self.PAGES, after, "unpretty"),
        )

    def test_images_shown_only_through_css_or_media_count(self):
        for body in (
            "<div style='background:url(pic.png)'>x</div>",
            ('<style>p{background:url("pic.png")}</style>', "<p>x</p>"),
            "<video poster='pic.png'>x</video>",
            "<svg><image xlink:href='pic.png'/></svg>",
        ):
            with self.subTest(body=body):
                report = self.plugin.compare_structure(
                    _book(self.tmp / "a.epub", {"p.xhtml": body}, extra=self.PICTURE),
                    _book(self.tmp / "b.epub", {"p.xhtml": body}),
                    {"remove_unused_images": True},
                )
                self.assertEqual(
                    [(r["target"], r["expected"]) for r in report["losses"]],
                    [("pic.png", None)],
                )

    def test_an_unreadable_manifest_excuses_nothing(self):
        paths = self.tmp / "a.epub", self.tmp / "b.epub"
        for path, pages in zip(paths, (("one", "two"), ("one",))):
            with zipfile.ZipFile(path, "w") as archive:
                archive.writestr("META-INF/container.xml", CONTAINER)
                archive.writestr("content.opf", "<package")
                for page in pages:
                    archive.writestr(f"{page}.xhtml", "<p>Text</p>")
        report = self.plugin.compare_structure(
            *paths, {"remove_unmanifested_files": True}
        )
        self.assertEqual([row["expected"] for row in report["losses"]], [None])

    def test_reads_encoded_pages_and_percent_encoded_links(self):
        page = PAGE.format(head="", body="<a href='caf%C3%A9.xhtml'>caf\u00e9</a>")
        extra = (
            (
                "latin.xhtml",
                b'<?xml version="1.0" encoding="iso-8859-1"?>' + page.encode("latin-1"),
            ),
            ("wide.xhtml", page.encode("utf-16")),
            ("caf\u00e9.xhtml", "<p>Target</p>"),
        )
        report = self.plugin.compare_structure(
            _book(self.tmp / "a.epub", {}, extra=extra),
            _book(self.tmp / "b.epub", {}, extra=(extra[2],)),
            {},
        )
        self.assertEqual(report["links"], 2)
        self.assertEqual(
            {row["target"] for row in report["losses"] if row["kind"] == "link"}, set()
        )
        self.assertEqual(
            [row["source"] for row in report["losses"]], ["latin.xhtml", "wide.xhtml"]
        )


class TestCandidateVerdict(TestCase):
    """#130: how a verify report and epubcheck findings become a hold."""

    CLEAN = {
        "verdict": "identical",
        "text": {"lost_total": 0, "added_total": 0, "lost": [], "added": []},
        "assets": {"missing_total": 0},
        "markup": {"losses_total": 0, "losses": []},
        "metadata": {"source": {"title": "A"}, "candidate": {"title": "A"}},
    }

    def setUp(self):
        self.plugin = load_plugin("modify_epub")

    def _judge(self, *operations, jackets=(), reviewed=False, **sections):
        payload, holds = self.plugin._content_holds(
            {**self.CLEAN, "verdict": "loss", **sections},
            {"jackets": set(jackets)},
            dict.fromkeys(operations, True),
            reviewed,
        )
        return payload, "; ".join(holds)

    def test_formatting_loss_holds_outside_a_jacket(self):
        markup = {
            "losses_total": 1,
            "losses": [{"doc": "one.xhtml", "kinds": ["emphasis-lost"]}],
        }
        payload, held = self._judge("strip_spans", markup=markup)
        self.assertIn("formatting was lost in 1 passage(s) (emphasis-lost)", held)
        self.assertEqual(payload["verification"]["markup_losses"], 1)
        _, held = self._judge(
            "remove_all_jackets", jackets=["one.xhtml"], markup=markup
        )
        self.assertEqual(held, "")

    def test_formatting_rows_beyond_the_report_limit_still_hold(self):
        _, held = self._judge(markup={"losses_total": 3, "losses": []})
        self.assertIn("3 passage(s)", held)

    def test_an_older_bindery_is_labeled_not_compared(self):
        report = {
            key: value
            for key, value in self.CLEAN.items()
            if key not in ("markup", "metadata")
        }
        payload, holds = self.plugin._content_holds(
            report, {"jackets": set()}, {}, False
        )
        self.assertFalse(payload["verification"]["markup_compared"])
        self.assertEqual(holds, [])

    def test_missing_images_need_an_image_operation(self):
        assets = {"missing_total": 2}
        self.assertIn("2 image(s)", self._judge("strip_kobo", assets=assets)[1])
        self.assertEqual(self._judge("remove_unused_images", assets=assets)[1], "")

    def test_metadata_changes_need_the_metadata_operation(self):
        metadata = {"source": {"title": "A"}, "candidate": {"title": "B"}}
        self.assertIn("(title)", self._judge("unpretty", metadata=metadata)[1])
        self.assertEqual(self._judge("update_metadata", metadata=metadata)[1], "")

    def test_a_replaced_jacket_neither_holds_nor_hides_a_loss(self):
        def text(*lost):
            return {
                "lost_total": len(lost),
                "added_total": 1,
                "lost": [{"doc": doc, "text": "words lost here"} for doc in lost],
                "added": [{"doc": "jacket.xhtml", "text": "x" * 100}],
            }

        jackets = ["jacket.xhtml"]
        for lost, held in (
            (("jacket.xhtml",), False),
            (("jacket.xhtml", "one.xhtml"), True),
        ):
            with self.subTest(lost=lost):
                _, reason = self._judge(
                    "add_replace_jacket", jackets=jackets, text=text(*lost)
                )
                self.assertEqual("content loss" in reason, held)

    def test_reviewed_loss_reads_a_preset_and_excuses_only_text(self):
        text = {
            "lost_total": 1,
            "added_total": 0,
            "lost": [{"doc": "one.xhtml", "text": "gone"}],
            "added": [],
        }
        args = mock.Mock(allow_reviewed_loss=True, epubcheck=False)
        for assets, installs in (
            ({"missing_total": 0}, True),
            ({"missing_total": 1}, False),
        ):
            report = {**self.CLEAN, "verdict": "loss", "text": text, "assets": assets}
            structure = {"documents": 1, "links": 0, "losses": [], "jackets": set()}
            with (
                self.subTest(installs=installs),
                mock.patch.object(self.plugin, "_bindery_report", return_value=report),
                mock.patch.object(
                    self.plugin, "compare_structure", return_value=structure
                ),
                mock.patch.object(self.plugin, "_stale_candidate", return_value=None),
            ):
                # The operation comes from resolved options, as a preset sets it.
                payload, held = self.plugin._verify_candidate(
                    Path("a"), Path("b"), args, {"smarten_punctuation": True}
                )
                self.assertEqual(held is None, installs)
                self.assertEqual("loss_review" in payload, installs)

    def _epubcheck(self, before, after):
        reports = {"a.epub": before, "b.epub": after}

        def run(argv, **kwargs):
            messages = [
                {"severity": severity, "ID": code}
                for severity, code in reports[argv[-1]]
            ]
            Path(argv[2]).write_text(json.dumps({"messages": messages}))
            return CompletedProcess(argv, 1)

        with (
            mock.patch.object(
                self.plugin.shutil, "which", return_value="/mock/epubcheck"
            ),
            mock.patch.object(self.plugin.subprocess, "run", side_effect=run),
        ):
            return self.plugin._epubcheck_delta(Path("a.epub"), Path("b.epub"))

    def test_epubcheck_holds_only_errors_the_edit_introduced(self):
        old, new = ("ERROR", "RSC-005"), ("ERROR", "RSC-007")
        report, holds = self._epubcheck([old, old, ("WARNING", "X")], [old])
        self.assertEqual(
            (report, holds),
            ({"status": "compared", "new": {}, "fixed": {"RSC-005": 1}}, []),
        )
        report, holds = self._epubcheck([old], [old, new, new])
        self.assertEqual(report["new"], {"RSC-007": 2})
        self.assertEqual(holds, ["epubcheck found new errors (RSC-007 x2)"])

    def test_epubcheck_behind_a_fatal_error_is_inconclusive(self):
        fatal, error = ("FATAL", "RSC-016"), ("ERROR", "RSC-005")
        report, holds = self._epubcheck([fatal], [error])
        self.assertIn("inconclusive", report["status"])
        self.assertEqual(holds, [])
        self.assertTrue(self._epubcheck([fatal], [fatal, fatal])[1])

    def test_epubcheck_missing_or_broken_is_labeled(self):
        with mock.patch.object(self.plugin.shutil, "which", return_value=None):
            report, holds = self.plugin._epubcheck_delta(Path("a"), Path("b"))
        self.assertEqual(report["status"], "unavailable (epubcheck not on PATH)")
        self.assertEqual(holds, [])
        with (
            mock.patch.object(
                self.plugin.shutil, "which", return_value="/mock/epubcheck"
            ),
            mock.patch.object(
                self.plugin.subprocess, "run", return_value=CompletedProcess([], 1)
            ),
        ):
            report, holds = self.plugin._epubcheck_delta(Path("a"), Path("b"))
        self.assertIn("epubcheck failed", report["status"])
        self.assertEqual(holds, [])


class TestHeldEdits(PluginTestCase):
    """#130: every install path refuses a copy that lost a link, with or
    without bindery, and says so in preview."""

    PLUGIN_NAME = "modify_epub"

    def _worker(self, argv, **kwargs):
        epub = Path(json.loads(Path(argv[-2]).read_text())["epub"])
        with zipfile.ZipFile(epub) as archive:
            members = {name: archive.read(name) for name in archive.namelist()}
        with zipfile.ZipFile(epub, "w") as archive:
            for name, data in members.items():
                archive.writestr(name, data.replace(b"href='doc2.xhtml'", b""))
        Path(argv[-1]).write_text('{"changed": true}')
        return CompletedProcess(argv, 0, stdout="", stderr="")

    def _modify(self, *argv, apply):
        with (
            mock.patch(
                "shutil.which",
                side_effect=lambda name: (
                    "/mock/calibre-debug" if name == "calibre-debug" else None
                ),
            ),
            mock.patch("subprocess.run", side_effect=self._worker),
        ):
            return self.run_verb(
                ["modify", *map(str, argv), "--remove-calibre-bookmarks"], apply=apply
            )

    def _source(self, name="linked.epub"):
        path = self.tmp / name
        _make_epub(path, ["<p><a href='doc2.xhtml'>two</a></p>", "<p>Two</p>"])
        return path

    def test_standalone(self):
        source, output = self._source(), self.tmp / "out.epub"
        for apply in (False, True):
            with self.subTest(apply=apply):
                rc, out, err = self._modify(
                    "--file", source, "--output", output, apply=apply
                )
                self.assertEqual(rc, 1, out + err)
                self.assertIn("HELD (the edit removed 1 link(s)", out)
                self.assertIn("bindery not on PATH", out)
                self.assertFalse(output.exists())

    def test_batch_export(self):
        source, exports = self._source(), self.tmp / "exports"
        for apply in (False, True):
            with self.subTest(apply=apply):
                rc, out, err = self._modify(
                    "--file", source, "--export-dir", exports, "--quiet", apply=apply
                )
                self.assertEqual(rc, 1, out + err)
                self.assertIn(": held (the edit removed 1 link(s)", out)
                self.assertFalse((exports / source.name).exists())

    def test_catalogued(self):
        from cquarry.write import WritableCalibreDB

        source = self._source()
        with WritableCalibreDB(str(self.scratch)) as writer:
            book_id = writer.add_book("Linked", ["Example"], formats=[source])
        rc, out, err = self._modify("--id", book_id, "--format", "json", apply=True)
        self.assertEqual(rc, 1, out + err)
        payload = json.loads(out)
        row = payload["books"][0]
        self.assertTrue(payload["aborted"])
        self.assertIn("held: the edit removed 1 link(s)", row["error"])
        self.assertEqual(row["structure"]["lost"][0]["target"], "doc2.xhtml")


class TestAuditedPreflightAndParsing(unittest.TestCase):
    """#214: namespaced serializations parse, and style comments and
    script bodies hold nothing."""

    def test_page_parses_namespaced_tags_and_attributes(self):
        from modify_epub.preservation import _Page

        page = _Page()
        page.feed(
            "<html><body>"
            '<xhtml:a href="ch2.xhtml">next</xhtml:a>'
            '<svg:image ns0:href="pic.png"/>'
            '<ncx:content src="nav.ncx"/>'
            "</body></html>"
        )
        page.close()
        self.assertIn("ch2.xhtml", page.links)
        self.assertIn("pic.png", page.media)
        self.assertIn("nav.ncx", page.links)

    def test_style_comments_and_script_bodies_hold_nothing(self):
        from modify_epub.preservation import _Page

        page = _Page()
        page.feed(
            "<html><head>"
            "<style>/* url(commented.png) is gone */ p { color: red }</style>"
            "<script>var img = 'url(mentioned.png)';</script></head>"
            '<body style="/* url(inline-comment.png) */ background: white">text</body>'
            "</html>"
        )
        page.close()
        self.assertEqual(page.media, [])


class TestAuditedReportPreflight(TestModifyEPUB):
    """#214: a report destination that cannot be written refuses before
    the catalogued apply mutates the library."""

    PLUGIN_NAME = "modify_epub"

    def test_a_directory_json_destination_refuses_before_the_apply(self):
        book = self._catalogued_epub()
        target = self.tmp / "report-dir"
        target.mkdir()
        before = Path(self._catalogued_path(book)).read_bytes()
        with mock.patch(
            "cquarry_cli.plugins.gates.WriteGate.apply",
            side_effect=AssertionError("apply ran past the preflight"),
        ):
            code, out, err = self.run_verb(
                [
                    "modify",
                    "--id",
                    str(book),
                    "--remove-calibre-bookmarks",
                    "--json",
                    str(target),
                ],
                apply=True,
            )
        self.assertEqual((code, out), (2, ""))
        self.assertIn("directory", err)
        self.assertEqual(Path(self._catalogued_path(book)).read_bytes(), before)

    def _catalogued_path(self, book_id):
        from cquarry_cli.plugins.gates import PluginContext

        with PluginContext(
            plugin_name=self.PLUGIN_NAME,
            capabilities=("read",),
            db_path=str(self.scratch),
            dry_run=True,
            backup_dir=None,
        ) as context:
            return context.format_paths(book_id)["EPUB"]


if __name__ == "__main__":
    unittest.main()
