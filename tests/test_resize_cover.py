"""Cover resizing over scratch libraries, with real and stand-in backends."""

import json
import os
import shutil
import struct
import subprocess
import tempfile
import unittest
import zlib
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

from resize_cover import plugin
from tests._harness import PluginTestCase, verify

CALIBRE = shutil.which("calibre-debug")
MAGICK = shutil.which("magick") or shutil.which("convert")


def png(width, height, *, alpha=None):
    """A PNG with a red left half and a blue right half."""
    left, right = b"\xe0\x20\x20", b"\x20\x20\xe0"
    if alpha is not None:
        left, right = left + bytes([alpha]), right + bytes([alpha])
    line = b"\0" + left * (width // 2) + right * (width - width // 2)

    def chunk(kind, body):
        return (
            struct.pack(">I", len(body))
            + kind
            + body
            + struct.pack(">I", zlib.crc32(kind + body))
        )

    color = 2 if alpha is None else 6
    return (
        b"\x89PNG\r\n\x1a\n"
        + chunk(b"IHDR", struct.pack(">IIBBBBB", width, height, 8, color, 0, 0, 0))
        + chunk(b"IDAT", zlib.compress(line * height))
        + chunk(b"IEND", b"")
    )


def fake_jpeg(width, height):
    """Just enough JPEG for the engine's header reader."""
    frame = struct.pack(">BHHB", 8, height, width, 3) + b"\1\x11\0\2\x11\1\3\x11\1"
    return b"\xff\xd8\xff\xc0" + struct.pack(">H", len(frame) + 2) + frame + b"\xff\xd9"


def options(**changes):
    values = {
        "width": 450,
        "height": 680,
        "keep_aspect_ratio": False,
        "only_shrink": False,
        "if_width_below": None,
        "if_height_below": None,
        "if_width_above": None,
        "if_height_above": None,
    }
    return SimpleNamespace(**{**values, **changes})


class TestSizeRules(unittest.TestCase):
    def test_target_matches_qt_integer_arithmetic(self):
        # Expected sizes were read from QImage.scaled.
        for original, box, expected in (
            ((1000, 1501), (450, 680), (450, 675)),
            ((1000, 1501), (1200, 1800), (1199, 1800)),
            ((333, 777), (450, 680), (291, 680)),
            ((600, 800), (1200, 1800), (1200, 1600)),
            ((5000, 2), (100, 100), (100, 1)),
        ):
            with self.subTest(original=original, box=box):
                fit = options(width=box[0], height=box[1], keep_aspect_ratio=True)
                self.assertEqual(plugin._target(original, fit), expected)
                exact = options(width=box[0], height=box[1])
                self.assertEqual(plugin._target(original, exact), box)

    def test_only_shrink_needs_one_larger_side(self):
        args = options(only_shrink=True)
        for original, skipped in (
            ((400, 600), True),
            ((450, 680), True),
            ((451, 600), False),
            ((400, 681), False),
        ):
            with self.subTest(original=original):
                self.assertEqual(
                    plugin._skip_reason(original, args)
                    == "already within the target size",
                    skipped,
                )

    def test_any_matching_condition_is_enough(self):
        for changes, original, resized in (
            ({"if_width_below": 400}, (399, 900), True),
            ({"if_width_below": 400}, (400, 900), False),
            ({"if_height_below": 600}, (900, 599), True),
            ({"if_height_below": 600}, (900, 600), False),
            ({"if_width_above": 1000}, (1001, 10), True),
            ({"if_width_above": 1000}, (1000, 10), False),
            ({"if_height_above": 1000}, (10, 1001), True),
            ({"if_height_above": 1000}, (10, 1000), False),
            ({"if_width_below": 400, "if_height_above": 1000}, (500, 1001), True),
            ({"if_width_below": 400, "if_height_above": 1000}, (500, 999), False),
        ):
            with self.subTest(changes=changes, original=original):
                self.assertEqual(
                    plugin._skip_reason(original, options(**changes)) is None, resized
                )

    def test_a_cover_at_the_target_size_is_left_alone(self):
        self.assertEqual(
            plugin._skip_reason((450, 680), options()), "already the target size"
        )
        fitted = options(keep_aspect_ratio=True)
        self.assertIsNone(plugin._skip_reason((1000, 1501), fitted))
        self.assertIsNotNone(plugin._skip_reason((450, 675), fitted))

    def test_backend_falls_back_to_imagemagick(self):
        def only(*names):
            return mock.patch.object(
                plugin.shutil,
                "which",
                side_effect=lambda name: f"/bin/{name}" if name in names else None,
            )

        with only("calibre-debug", "magick"):
            self.assertEqual(plugin._backend("auto")[0], "calibre")
            self.assertEqual(plugin._backend("imagemagick")[1], "/bin/magick")
        with only("convert"):
            self.assertEqual(plugin._backend("auto"), ("imagemagick", "/bin/convert"))
            with self.assertRaisesRegex(ValueError, "calibre-debug is required"):
                plugin._backend("calibre")
        with only(), self.assertRaisesRegex(ValueError, "or ImageMagick"):
            plugin._backend("auto")


class ResizeCase(PluginTestCase):
    PLUGIN_NAME = "resize_cover"

    def add_cover(self, book_id, data):
        from cquarry.write import WritableCalibreDB

        with WritableCalibreDB(self.scratch) as db:
            db.set_cover(book_id, data)
        return self.cover(book_id)

    def cover(self, book_id):
        with self.make_context() as context:
            return Path(context.db.get_cover_path(book_id))

    def resize(self, *argv, apply=False):
        rc, out, err = self.run_verb(["resize", *argv, "--format", "json"], apply=apply)
        return rc, json.loads(out) if out else None, err

    def cover_backups(self):
        return sorted(self.backup_dir.glob("covers-*"))


class TestResizeCover(ResizeCase):
    """Everything around the backend, which is replaced by a stand-in."""

    SIZE = ("--width", "300", "--height", "450")

    def setUp(self):
        super().setUp()
        self.jobs = []

        def stand_in(_executable, jobs, _quality, _temp):
            self.jobs.append([Path(job["source"]) for job in jobs])
            for job in jobs:
                Path(job["output"]).write_bytes(fake_jpeg(job["width"], job["height"]))
            return [{} for _ in jobs]

        self.enterContext(
            mock.patch.object(plugin, "_backend", return_value=("calibre", "x"))
        )
        self.backend = self.enterContext(
            mock.patch.object(plugin, "_resize_with_calibre", side_effect=stand_in)
        )
        # The host loads its own copy of the module; run the patched one.
        self.enterContext(
            mock.patch(
                "cquarry_cli.plugins.verbs.load_plugin",
                return_value=(plugin, plugin.register, {"resize": plugin.resize}),
            )
        )

    def test_preview_reports_sizes_and_writes_nothing(self):
        path = self.add_cover(1, png(600, 900))
        before = path.read_bytes()
        rc, report, err = self.resize("--ids", "1,2", *self.SIZE)
        self.assertEqual(rc, 0, err)
        self.assertFalse(report["applied"])
        self.assertIsNone(report["originals"])
        first, second = report["covers"]
        self.assertEqual(
            first["original"], {"width": 600, "height": 900, "bytes": len(before)}
        )
        self.assertEqual(
            first["resized"],
            {"width": 300, "height": 450, "bytes": len(fake_jpeg(300, 450))},
        )
        self.assertEqual(
            (second["status"], second["reason"]), ("skipped", "no cover file")
        )
        self.assertEqual(path.read_bytes(), before)
        self.assertEqual(self.jobs, [[path]])

    def test_apply_saves_the_original_and_replaces_the_cover(self):
        path = self.add_cover(1, png(600, 900))
        before = path.read_bytes()
        rc, report, err = self.resize("--ids", "1", *self.SIZE, apply=True)
        self.assertEqual(rc, 0, err)
        self.assertTrue(report["applied"])
        self.assertEqual(report["counts"]["resized"], 1)
        self.assertEqual(path.read_bytes(), fake_jpeg(300, 450))
        (folder,) = self.cover_backups()
        self.assertEqual(report["originals"], str(folder))
        self.assertEqual((folder / "1.jpg").read_bytes(), before)
        # The resized pixels come from the very bytes that were saved.
        self.assertEqual(self.jobs, [[folder / "1.jpg"]])

        rc, report, err = self.resize("--ids", "1", *self.SIZE, apply=True)
        self.assertEqual(rc, 0, err)
        self.assertEqual(report["covers"][0]["reason"], "already the target size")
        self.assertEqual(self.cover_backups(), [folder])

    def test_one_unreadable_cover_cancels_the_batch(self):
        first = self.add_cover(1, png(600, 900))
        second = self.add_cover(2, png(600, 900))
        second.write_bytes(b"not an image")
        before = first.read_bytes()
        rc, report, _ = self.resize("--ids", "1,2", *self.SIZE, apply=True)
        self.assertEqual(rc, 1)
        self.assertFalse(report["applied"])
        self.assertIn("not a readable", report["covers"][1]["reason"])
        self.assertEqual(first.read_bytes(), before)
        self.assertEqual(self.jobs, [])
        self.assertEqual(self.cover_backups(), [])
        rc, out, err = self.run_verb(["resize", "--ids", "1,2", *self.SIZE], apply=True)
        self.assertEqual(rc, 1, err)
        self.assertIn("Batch cancelled", out)

    def test_a_wrong_backend_result_is_refused(self):
        path = self.add_cover(1, png(600, 900))
        before = path.read_bytes()

        def wrong_size(_executable, jobs, _quality, _temp):
            Path(jobs[0]["output"]).write_bytes(fake_jpeg(10, 10))
            return [{}]

        def no_file(*_args):
            return [{}]

        for backend in (wrong_size, no_file, lambda *_a: [{"error": "boom"}]):
            with self.subTest(backend=backend):
                self.backend.side_effect = backend
                rc, report, _ = self.resize("--ids", "1", *self.SIZE, apply=True)
                self.assertEqual(rc, 1)
                self.assertEqual(report["counts"]["error"], 1)
                self.assertEqual(path.read_bytes(), before)
                self.assertEqual(self.cover_backups(), [])

    def test_a_cover_changed_during_the_run_is_not_overwritten(self):
        path = self.add_cover(1, png(600, 900))

        def edited_meanwhile(_executable, jobs, _quality, _temp):
            path.write_bytes(png(700, 900))
            Path(jobs[0]["output"]).write_bytes(fake_jpeg(300, 450))
            return [{}]

        self.backend.side_effect = edited_meanwhile
        rc, _, err = self.resize("--ids", "1", *self.SIZE, apply=True)
        self.assertEqual(rc, 2)
        self.assertIn("changed during the run for book 1", err)
        self.assertEqual(path.read_bytes(), png(700, 900))
        self.assertEqual(self.cover_backups(), [])

    def test_a_failed_catalog_write_keeps_the_originals(self):
        self.add_cover(1, png(600, 900))
        with mock.patch("cquarry_cli.plugins.gates.WriteGate.apply", return_value=3):
            rc, report, err = self.resize("--ids", "1", *self.SIZE, apply=True)
        self.assertEqual((rc, report), (3, None))
        self.assertIn(str(self.cover_backups()[0]), err)

    def test_bad_input_is_a_usage_error(self):
        self.add_cover(1, png(600, 900))
        for argv in (
            ["--ids", "1", "--width", "0", "--height", "9"],
            ["--ids", "1", "--width", "9"],
            ["--ids", "99", *self.SIZE],
            ["--ids", ",", *self.SIZE],
            ["--ids", "x", *self.SIZE],
            ["--ids", "1", *self.SIZE, "--quality", "101"],
            ["--ids", "1", *self.SIZE, "--json", str(self.scratch.parent / "r.json")],
        ):
            with self.subTest(argv=argv):
                try:
                    rc, _, _ = self.run_verb(["resize", *argv], apply=True)
                except SystemExit as exc:
                    rc = exc.code
                self.assertEqual(rc, 2)
        self.assertEqual(self.jobs, [])
        self.assertEqual(self.cover_backups(), [])

    def test_text_quiet_and_file_reports(self):
        self.add_cover(1, png(600, 900))
        saved = self.tmp / "report.json"
        rc, out, _ = self.run_verb(
            ["resize", "--ids", "1,2", *self.SIZE, "--json", str(saved)]
        )
        self.assertEqual(rc, 0)
        self.assertIn("#1 Scratch One: 600x900 -> 300x450", out)
        self.assertIn("#2 Scratch Two: skipped: no cover file", out)
        self.assertIn("1 cover(s) to resize, 1 skipped, 0 error(s)", out)
        self.assertEqual(json.loads(saved.read_text())["counts"]["planned"], 1)
        rc, out, _ = self.run_verb(["resize", "--ids", "1", *self.SIZE, "--quiet"])
        self.assertEqual(out, "1 cover(s) to resize, 0 skipped, 0 error(s)\n")


class TestRealBackends(ResizeCase):
    def test_install_probe_runs_on_the_host_scratch_library(self):
        report, _, _ = verify(self.plugin_dir(), scratch_root=self.tmp / "verify")
        self.assertTrue(report.ok, report.text("Resize Cover verify"))

    def _end_to_end(self, backend):
        from cquarry.helpers import get_image_size

        path = self.add_cover(1, png(601, 900))
        before = path.read_bytes()
        argv = ["--ids", "1", "--width", "300", "--height", "300"]
        argv += ["--keep-aspect-ratio", "--backend", backend]
        rc, preview, err = self.resize(*argv)
        self.assertEqual(rc, 0, err)
        self.assertEqual(path.read_bytes(), before)
        rc, report, err = self.resize(*argv, apply=True)
        self.assertEqual(rc, 0, err)
        self.assertEqual(report["backend"], backend)
        self.assertEqual(
            preview["covers"][0]["resized"], report["covers"][0]["resized"]
        )
        self.assertEqual(get_image_size(str(path)), (200, 300))
        self.assertEqual(path.read_bytes()[:2], b"\xff\xd8")
        original = Path(report["originals"]) / "1.jpg"
        self.assertEqual(original.read_bytes(), before)
        # A damaged body behind a valid header is an error, not a new cover.
        path.write_bytes(before[:60])
        rc, report, _ = self.resize(*argv, apply=True)
        self.assertEqual((rc, report["counts"]["error"]), (1, 1))
        self.assertEqual(path.read_bytes(), before[:60])

    @unittest.skipUnless(CALIBRE, "Calibre CLI is unavailable")
    def test_calibre_end_to_end(self):
        self._end_to_end("calibre")

    @unittest.skipUnless(MAGICK, "ImageMagick is unavailable")
    def test_imagemagick_end_to_end(self):
        self._end_to_end("imagemagick")

    @unittest.skipUnless(CALIBRE, "Calibre CLI is unavailable")
    def test_calibre_output_is_identical_to_upstream(self):
        # Upstream's own call: QPixmap, scaled, then pixmap_to_data.
        script = self.tmp / "upstream.py"
        script.write_text(
            "import sys\n"
            "from qt.core import QGuiApplication, QPixmap, Qt\n"
            "from calibre.gui2 import pixmap_to_data\n"
            "app = QGuiApplication([])\n"
            "source, output, width, height = sys.argv[-4:]\n"
            "pixmap = QPixmap()\n"
            "pixmap.loadFromData(open(source, 'rb').read())\n"
            "pixmap = pixmap.scaled(int(width), int(height), Qt.KeepAspectRatio,"
            " Qt.SmoothTransformation)\n"
            "open(output, 'wb').write(pixmap_to_data(pixmap))\n"
        )
        for alpha in (None, 0, 128):
            with self.subTest(alpha=alpha), tempfile.TemporaryDirectory() as folder:
                source, theirs = Path(folder) / "s.png", Path(folder) / "t.jpg"
                source.write_bytes(png(601, 900, alpha=alpha))
                subprocess.run(
                    [CALIBRE, "-e", str(script), "--", str(source), str(theirs)]
                    + ["450", "450"],
                    check=True,
                    capture_output=True,
                    env={
                        **os.environ,
                        "QT_QPA_PLATFORM": "offscreen",
                        "CALIBRE_CONFIG_DIRECTORY": f"{folder}/config",
                    },
                )
                size = plugin._target(
                    (601, 900), options(width=450, height=450, keep_aspect_ratio=True)
                )
                job = {"source": str(source), "output": f"{folder}/o.jpg"}
                job.update(width=size[0], height=size[1])
                result = plugin._resize_with_calibre(CALIBRE, [job], 90, Path(folder))
                self.assertEqual(result, [{}])
                self.assertEqual(Path(job["output"]).read_bytes(), theirs.read_bytes())


class TestAuditedBackendReporting(ResizeCase):
    """#215: worker diagnostics prefer stdout, a truncated JPEG fails, and
    a cover that vanishes mid-run is a clean refusal."""

    SIZE = ("--width", "300", "--height", "450")

    def test_worker_stderr_noise_does_not_mask_the_stdout_error(self):
        result = mock.Mock(
            returncode=1,
            stdout=b"resize failed: bad jpeg\n",
            stderr=b"Qt: xcb warning noise\n",
        )
        with (
            tempfile.TemporaryDirectory() as td,
            mock.patch("subprocess.run", return_value=result),
        ):
            with self.assertRaises(ValueError) as caught:
                plugin._resize_with_calibre("x", [], 90, Path(td))
        self.assertIn("bad jpeg", str(caught.exception))

    def test_a_truncated_jpeg_fails_the_imagemagick_backend(self):
        if not MAGICK:
            self.skipTest("magick is not installed")
        plugin_module = plugin
        truncated = b"\xff\xd8\xff\xe0" + b"truncated" * 40
        source = self.tmp / "t.jpg"
        source.write_bytes(truncated)
        jobs = [
            {
                "source": str(source),
                "output": str(self.tmp / "o.jpg"),
                "width": 300,
                "height": 450,
            }
        ]
        results = plugin_module._resize_with_imagemagick("magick", jobs, 90, None)
        self.assertTrue(
            results[0].get("error"), "a truncated JPEG must not resize cleanly"
        )

    def test_a_cmyk_cover_lands_as_srgb(self):
        # The Qt backend converts to RGB; the ImageMagick backend must
        # match, so a CMYK source produces a 3-component sRGB JPEG (#225).
        if not MAGICK:
            self.skipTest("magick is not installed")
        import subprocess as sp

        source = self.tmp / "cmyk.jpg"
        sp.run(
            [
                "magick",
                "-size",
                "120x180",
                "xc:red",
                "-colorspace",
                "cmyk",
                "-quality",
                "90",
                str(source),
            ],
            check=True,
            capture_output=True,
        )
        jobs = [
            {
                "source": str(source),
                "output": str(self.tmp / "out.jpg"),
                "width": 60,
                "height": 90,
            }
        ]
        results = plugin._resize_with_imagemagick("magick", jobs, 90, None)
        self.assertEqual(results, [{}])
        colorspace = sp.run(
            [
                "magick",
                str(self.tmp / "out.jpg"),
                "-format",
                "%[colorspace]",
                "info:",
            ],
            capture_output=True,
            text=True,
            check=True,
        ).stdout
        self.assertEqual(colorspace.strip(), "sRGB")
        data = (self.tmp / "out.jpg").read_bytes()
        at = data.find(b"\xff\xc0")
        if at < 0:
            at = data.find(b"\xff\xc2")
        self.assertGreaterEqual(at, 0, "no SOF marker in the resized JPEG")
        self.assertEqual(data[at + 9], 3, "the JPEG is not a 3-component image")

    def test_a_cover_that_disappears_is_a_clean_refusal(self):
        # A cover removed between the measurement and the copy is a clean
        # ValueError from the verb's own handler, not a TypeError (#215).
        context = mock.Mock()
        context.db_path = str(self.scratch)
        context.backup_dir = str(self.backup_dir)
        context.db.get_cover_path.return_value = None
        with self.assertRaises(ValueError) as caught:
            plugin._save_originals(context, [{"id": 7}])
        self.assertIn("disappeared", str(caught.exception))


if __name__ == "__main__":
    unittest.main()
