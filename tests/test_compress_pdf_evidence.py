"""What compress_pdf compares before an export (#131). The object reader and
the comparisons run on hand-built PDFs. The end-to-end cases drive the real
Ghostscript and Poppler tools and skip where those are not installed."""

import json
import random
import shutil
import subprocess
import unittest
import zlib
from collections import Counter
from pathlib import Path
from unittest import mock

from tests._harness import PluginTestCase, load_plugin

plugin = load_plugin("compress_pdf")
evidence = plugin.evidence

TOOLS = "gs pdfinfo pdfsig pdfdetach pdftotext pdftoppm pdfimages pdftohtml".split()
HAVE_TOOLS = all(shutil.which(tool) for tool in TOOLS)

WORDS = (
    "harbour lantern copper meadow ribbon walnut thunder pebble orchard velvet "
    "saddle mirror candle winter bramble falcon garden hollow island jasmine"
).split()


def _stream(entries: bytes, data: bytes) -> bytes:
    packed = zlib.compress(data)
    return (
        b"<<%b/Filter/FlateDecode/Length %d>>\nstream\n" % (entries, len(packed))
        + packed
        + b"\nendstream"
    )


def _assemble(objects: list[bytes]) -> bytes:
    out, offsets = bytearray(b"%PDF-1.6\n"), []
    for number, body in enumerate(objects, 1):
        offsets.append(len(out))
        out += b"%d 0 obj\n%b\nendobj\n" % (number, body)
    start = len(out)
    out += b"xref\n0 %d\n0000000000 65535 f \n" % (len(objects) + 1)
    for offset in offsets:
        out += b"%010d 00000 n \n" % offset
    return bytes(out) + (
        b"trailer\n<</Size %d/Root 1 0 R>>\nstartxref\n%d\n%%%%EOF\n"
        % (len(objects) + 1, start)
    )


def build_pdf(
    order=(0, 1, 2), picture=True, extras=True, layers=False, sideways=False
) -> bytes:
    """Three pages of different text. Page 2 has a picture, page 1 has notes
    and links, and the outline names pages 1 and 3."""
    contents = []
    for page in range(3):
        words = random.Random(page)
        lines = b"".join(
            b"0 -14 Td (%b) Tj " % " ".join(words.choices(WORDS, k=7)).encode()
            for _ in range(20 + page * 4)
        )
        turn = b"0 1 -1 0 60 60 Tm " if sideways else b"60 740 Td "
        text = b"BT /F 11 Tf " + turn + lines + b"ET "
        if page == 1 and picture:
            text += b"q 300 0 0 150 150 60 cm /Im Do Q "
        contents.append(_stream(b"", text))
    annots = b"/Annots[12 0 R 13 0 R 14 0 R]" if extras else b""
    pages = [
        b"<</Type/Page/Parent 2 0 R/MediaBox[0 0 612 792]/Contents %d 0 R%b"
        b"/Resources<</Font<</F 3 0 R>>/XObject<</Im 15 0 R>>>>>>"
        % (4 + page, annots if page == 0 else b"")
        for page in order
    ]
    catalog = b"<</Type/Catalog/Pages 2 0 R"
    catalog += b"/Outlines 10 0 R" if extras else b""
    if layers:
        catalog += b"/OCProperties<</OCGs[16 0 R]/D<</ON[16 0 R]>>>>"
    pixels = bytes(
        value
        for y in range(300)
        for x in range(600)
        for value in (x % 256, y % 256, 90)
    )
    return _assemble(
        [
            catalog + b">>",
            b"<</Type/Pages/Count 3/Kids[7 0 R 8 0 R 9 0 R]>>",
            b"<</Type/Font/Subtype/Type1/BaseFont/Helvetica>>",
            *contents,
            *pages,
            b"<</Type/Outlines/First 11 0 R/Last 17 0 R/Count 2>>",
            b"<</Title(One)/Parent 10 0 R/Next 17 0 R/Dest[7 0 R/Fit]>>",
            b"<</Type/Annot/Subtype/Link/Rect[60 600 200 640]"
            b"/A<</S/URI/URI(https://example.org/x)>>>>",
            b"<</Type/Annot/Subtype/Text/Rect[500 700 520 720]/Contents(a [note])>>",
            b"<</Type/Annot/Subtype/Popup/Rect[500 600 600 700]/Parent 13 0 R>>",
            _stream(
                b"/Type/XObject/Subtype/Image/Width 600/Height 300"
                b"/ColorSpace/DeviceRGB/BitsPerComponent 8",
                pixels,
            ),
            b"<</Type/OCG/Name(Notes)>>",
            b"<</Title(Three)/Parent 10 0 R/Prev 11 0 R/Dest[9 0 R/Fit]>>",
        ]
    )


class TestPdfObjectReader(unittest.TestCase):
    def _read(self, data: bytes, pages: int):
        import tempfile

        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "file.pdf"
            path.write_bytes(data)
            return evidence._annotations_and_layers(path, pages)

    def test_annotations_and_layers_are_counted_through_the_page_tree(self):
        kinds, layers = self._read(build_pdf(layers=True), 3)
        # The popup belongs to the note, so it is not counted itself.
        self.assertEqual((kinds, layers), (Counter(Link=1, Text=1), 1))
        self.assertEqual(self._read(build_pdf(extras=False), 3), (Counter(), 0))

    def test_objects_packed_in_an_object_stream_are_read(self):
        packed = {
            1: b"<</Type/Catalog/Pages 2 0 R/OCProperties 6 0 R>>",
            2: b"<</Type/Pages/Count 1/Kids[3 0 R]>>",
            3: b"<</Type/Page/Parent 2 0 R/Annots 5 0 R>>",
            5: b"[<</Subtype/Highlight/QuadPoints[1 2]>><</Subtype/Link/Rect[0 0 1 1]>>]",
            6: b"<</OCGs[7 0 R 8 0 R]>>",
        }
        header, body = b"", b""
        for number, text in packed.items():
            header += b"%d %d " % (number, len(body))
            body += text + b" "
        entries = b"/Type/ObjStm/N %d/First %d" % (len(packed), len(header))
        data = (
            b"%PDF-1.6\n9 0 obj\n"
            + _stream(entries, header + body)
            + b"\nendobj\n10 0 obj\n"
            + _stream(b"/Type/XRef/Root 1 0 R", b"\0")
            + b"\nendobj\n"
        )
        self.assertEqual(self._read(data, 1), (Counter(Highlight=1, Link=1), 2))

    def test_a_later_revision_replaces_an_object(self):
        data = build_pdf() + b"7 0 obj\n<</Type/Page/Parent 2 0 R>>\nendobj\n"
        self.assertEqual(self._read(data, 3), (Counter(), 0))

    def test_an_unreadable_file_is_unavailable_not_empty(self):
        for data, pages in ((b"%PDF-1.4\nsmall", 1), (build_pdf(), 4)):
            with self.subTest(size=len(data)), self.assertRaises(evidence.Unavailable):
                self._read(data, pages)


class TestSignaturePreflight(unittest.TestCase):
    def _preflight(self, code, stdout, stderr):
        profile = "Pages: 1\nEncrypted: no\nForm: none\nJavaScript: no\nTagged: no\n"
        answers = {
            "pdfinfo": subprocess.CompletedProcess([], 0, profile, ""),
            "pdfsig": subprocess.CompletedProcess([], code, stdout, stderr),
            "pdfdetach": subprocess.CompletedProcess([], 0, "0 embedded files\n", ""),
        }
        with mock.patch.object(
            plugin, "_probe_pdf", side_effect=lambda tool, *_a, **_k: answers[tool]
        ):
            return plugin._reading_copy_preflight(Path("book.pdf"))

    def test_a_missing_certificate_store_is_not_a_signature(self):
        unsigned = "File 'book.pdf' does not contain any signatures\n"
        for message in (
            "NSS_Init failed: security library: bad database.\n",
            "Internal Error (0): couldn't find default Firefox Folder\n",
        ):
            with self.subTest(message=message):
                self.assertEqual(self._preflight(2, unsigned, message), (1, None))
        for code, stdout, stderr in (
            (2, unsigned, "Syntax Error: Couldn't read xref table\n"),
            (1, "", "NSS_Init failed: security library: bad database.\n"),
            (0, "Signature #1:\n", ""),
        ):
            with self.subTest(stdout=stdout, stderr=stderr):
                pages, reason = self._preflight(code, stdout, stderr)
                self.assertIsNone(pages)
                self.assertIn("signed or its signature status is unknown", reason)
        self.assertIn(
            "(Syntax Error: Couldn't read xref table)",
            self._preflight(2, unsigned, "Syntax Error: Couldn't read xref table")[1],
        )


class TestPageComparisons(unittest.TestCase):
    def test_changed_text_ignores_spacing_and_ligatures(self):
        first = "The office staff filed every form in the first drawer."
        second = "A quite different page about lighthouses and their keepers."
        self.assertEqual(
            evidence.changed_text_pages(
                [first, second, "", "ii"],
                [first.replace("ffi", "\ufb03").replace(" ", ""), second, "new", "ii"],
            ),
            [],
        )
        # Swapped pages of similar length used to pass.
        self.assertEqual(
            evidence.changed_text_pages([first, second, "ii"], [second, first, "iii"]),
            [1, 2],
        )
        self.assertEqual(evidence.changed_text_pages(["iv"], [""]), [1])

    def _page(self, *boxes):
        rows = [bytearray(b"\xff" * 300 * 3) for _ in range(384)]
        for left, top, size in boxes:
            for y in range(top, top + size):
                rows[y][left * 3 : (left + size) * 3] = b"\0" * size * 3
        return 300, 384, b"".join(rows)

    def _compare(self, before, after):
        renders = [before, after]
        with mock.patch.object(
            evidence, "_render", side_effect=lambda _e, path, *_a: renders[path]
        ):
            return evidence.compare_renders("pdftoppm", 0, 1, len(before), 1)

    def test_a_lost_picture_scores_over_the_limit_and_a_shift_does_not(self):
        page = self._page((30, 30, 60))
        differences, moved = self._compare(
            [page, page, page], [page, self._page((31, 30, 60)), self._page()]
        )
        self.assertEqual(differences[1], 0)
        self.assertLess(differences[2], evidence.DIFFERENCE_LIMIT)
        self.assertGreater(differences[3], evidence.DIFFERENCE_LIMIT)
        self.assertEqual(moved, [])

    def test_swapped_pages_are_named(self):
        a, b, c = (self._page((x, x, 90)) for x in (0, 90, 180))
        self.assertEqual(self._compare([a, b, c], [a, c, b])[1], [2, 3])


@unittest.skipUnless(HAVE_TOOLS, "needs Ghostscript and Poppler")
class TestCompressEvidence(PluginTestCase):
    PLUGIN_NAME = "compress_pdf"

    def _compress(self, source: bytes, *options, candidate=None, apply=False):
        folder = Path(self.tmp) / f"case-{len(list(self.tmp.iterdir()))}"
        folder.mkdir()
        path = folder / "book.pdf"
        # Padding keeps the source larger than any candidate.
        path.write_bytes(source + b"%" * 400_000)
        real_run = subprocess.run

        def run(argv, *args, **kwargs):
            result = real_run(argv, *args, **kwargs)
            if candidate is not None and Path(argv[0]).name == "gs":
                target = next(a for a in argv if a.startswith("-sOutputFile="))
                Path(target.partition("=")[2]).write_bytes(candidate)
            return result

        argv = ["compress", str(path), "--out-dir", str(folder / "out")]
        with mock.patch("subprocess.run", side_effect=run):
            code, out, err = self.run_verb(
                [*argv, "--format", "json", *options], apply=apply
            )
        self.exported = folder / "out" / "book.pdf"
        return code, json.loads(out), err

    def test_a_faithful_copy_reports_its_evidence(self):
        code, report, err = self._compress(build_pdf(), apply=True)
        self.assertEqual((code, report["status"]), (0, "exported"), err)
        self.assertEqual(report["verification"], "page_text_preserved")
        self.assertEqual(report["render"]["result"], "compared")
        self.assertLess(report["render"]["largest_difference_percent"], 5)
        self.assertEqual(report["structure"], {"lost": [], "not_checked": []})
        self.assertTrue(self.exported.is_file())

    def test_a_damaged_copy_is_held(self):
        blank = build_pdf(picture=False)
        for candidate, reason in (
            (blank, "looks different on page(s) [2]"),
            (build_pdf(order=(0, 2, 1)), "changed text on page(s) [2, 3]"),
            (build_pdf(extras=False), "2 of 2 bookmark(s)"),
            (build_pdf(extras=False), "1 of 1 web link(s)"),
            (build_pdf(extras=False), "1 of 1 Text annotation(s)"),
        ):
            with self.subTest(reason=reason):
                code, report, _err = self._compress(
                    build_pdf(), candidate=candidate, apply=True
                )
                self.assertEqual((code, report["status"]), (1, "held"))
                self.assertIn(reason, report["reason"])
                self.assertFalse(self.exported.exists())

    def test_reviewed_loss_covers_structure_only(self):
        source = build_pdf(layers=True)
        code, report, _err = self._compress(source, apply=True)
        self.assertEqual((code, report["status"]), (1, "held"))
        self.assertIn("1 of 1 layer(s)", report["reason"])
        code, report, err = self._compress(source, "--allow-reviewed-loss", apply=True)
        self.assertEqual((code, report["status"]), (0, "exported"))
        self.assertEqual(report["structure"]["lost"], ["1 of 1 layer(s)"])
        self.assertIn("Accepted: the candidate lost 1 of 1 layer(s)", err)
        code, report, _err = self._compress(
            source, "--allow-reviewed-loss", candidate=build_pdf(picture=False)
        )
        self.assertEqual((code, report["status"]), (1, "held"))
        self.assertIn("looks different on page(s) [2]", report["reason"])

    def test_reviewed_thresholds(self):
        blank = build_pdf(picture=False)
        code, report, err = self._compress(
            build_pdf(), "--max-page-difference", "100", candidate=blank
        )
        self.assertEqual((code, report["status"]), (0, "preview"), err)
        # The picture is 144 ppi, and the screen preset reduces it to 72.
        code, report, _err = self._compress(
            build_pdf(), "--preset", "screen", "--min-image-ppi", "140"
        )
        self.assertEqual((code, report["status"]), (1, "held"))
        self.assertIn("below 140 ppi on page(s) [2]", report["reason"])
        # Images already below the limit are not Ghostscript's doing.
        code, report, err = self._compress(build_pdf(), "--min-image-ppi", "600")
        self.assertEqual((code, report["status"]), (0, "preview"), err)

    def test_sideways_text_does_not_rotate_the_page(self):
        code, report, err = self._compress(build_pdf(sideways=True))
        self.assertEqual((code, report["status"]), (0, "preview"), err)

    def test_page_text_comes_from_the_real_tool(self):
        # The output used to go to a file, so two empty lists compared equal.
        path = self.tmp / "text.pdf"
        path.write_bytes(build_pdf())
        pages = plugin._page_texts(path)
        self.assertEqual(len(pages), 3)
        for page in pages:
            self.assertTrue(set(page.split()) <= set(WORDS))
            self.assertGreater(len(page.split()), 100)
        self.assertFalse(path.with_suffix(".txt").exists())

    def test_missing_renderer_is_reported_not_held(self):
        which = shutil.which
        with mock.patch(
            "shutil.which", side_effect=lambda n: None if n == "pdftoppm" else which(n)
        ):
            code, report, err = self._compress(build_pdf())
        self.assertEqual((code, report["status"]), (0, "preview"), err)
        self.assertEqual(report["render"]["result"], "unavailable (pdftoppm missing)")


class TestAuditedObjectParsing(unittest.TestCase):
    """#216: string-safe array scanning, mixed annotation arrays, and
    zero-sized renders."""

    @staticmethod
    def _pdf_with_annots(entries: list[bytes], inline: bytes = b"") -> bytes:
        """One page whose /Annots names objects 15 and 16, with `inline`
        carried inside the array itself."""
        annots = (
            b"/Annots[" + inline + b"15 0 R 16 0 R]"
            if inline
            else b"/Annots[15 0 R 16 0 R]"
        )
        page = (
            b"<</Type/Page/Parent 2 0 R/MediaBox[0 0 612 792]"
            b"/Contents 4 0 R%b/Resources<<>>>>" % annots
        )
        objects = [
            b"<</Type/Catalog/Pages 2 0 R>>",
            b"<</Type/Pages/Count 1/Kids[7 0 R]>>",
            b"<</Type/Font/Subtype/Type1/BaseFont/Helvetica>>",
            _stream(b"", b"BT ET "),
            b"placeholder",
            b"placeholder",
            page,
            b"placeholder",
            b"placeholder",
            b"placeholder",
            b"placeholder",
            b"placeholder",
            b"placeholder",
            b"placeholder",
            entries[0],
            entries[1],
        ]
        return _assemble(objects)

    def _read(self, data: bytes, pages: int):
        import tempfile

        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "file.pdf"
            path.write_bytes(data)
            return evidence._annotations_and_layers(path, pages)

    def test_a_bracket_in_a_string_does_not_truncate_the_array(self):
        # The second annotation's text holds a close bracket; the page's
        # array must keep reading past it (#216).
        data = self._pdf_with_annots(
            [
                b"<</Type/Annot/Subtype/FreeText/Rect[0 0 9 9]/Contents(see ] note)>>",
                b"<</Type/Annot/Subtype/Square/Rect[1 1 8 8]>>",
            ]
        )
        kinds, _layers = self._read(data, 1)
        self.assertEqual(kinds.get("FreeText"), 1)
        self.assertEqual(kinds.get("Square"), 1)

    def test_mixed_inline_and_indirect_annots_both_count(self):
        # The page array holds one inline dict and one indirect ref; the
        # old either/or branch dropped the inline one (#216).
        data = self._pdf_with_annots(
            [
                b"<</Type/Annot/Subtype/Square/Rect[1 1 8 8]>>",
                b"<</Type/Annot/Subtype/Text/Rect[0 0 9 9]>>",
            ],
            inline=b"<</Type/Annot/Subtype/Highlight/Rect[2 2 7 7]>>",
        )
        kinds, _layers = self._read(data, 1)
        self.assertEqual(kinds.get("Square"), 1)
        self.assertEqual(kinds.get("Text"), 1)
        self.assertEqual(kinds.get("Highlight"), 1)

    def test_a_zero_sized_render_is_unavailable(self):
        ppm = b"P6\n0\n5\n255\n" + b"\x00" * 15
        result = mock.Mock(returncode=0, stdout=ppm, stderr=b"")
        with mock.patch("subprocess.run", return_value=result):
            with self.assertRaises(evidence.Unavailable):
                evidence._render("pdftoppm", Path("/x.pdf"), 1, 1, 10)

    def test_the_moved_page_search_finds_a_swap_beyond_the_prefilter(self):
        import tempfile

        compare_renders = evidence.compare_renders
        width, height = 4, 4

        def page(color):
            return (width, height, bytes([color]) * (width * height * 3))

        with tempfile.TemporaryDirectory() as folder:
            original = Path(folder) / "a.pdf"
            candidate = Path(folder) / "b.pdf"
            original.write_bytes(b"%PDF-1.4\n")
            candidate.write_bytes(b"%PDF-1.4\n")
            renders = [
                [page(10), page(60), page(120)],
                [page(120), page(60), page(10)],
            ]

            def fake_render(_exe, _path, first, last, _timeout):
                return renders[0] if _path == original else renders[1]

            with (
                mock.patch.object(evidence, "RENDER_BATCH", 4),
                mock.patch.object(evidence, "_render", side_effect=fake_render),
            ):
                report = compare_renders("pdftoppm", original, candidate, 3, 10)
        differences, moved = report
        self.assertEqual(len(differences), 3)
        self.assertIn(1, moved)


if __name__ == "__main__":
    unittest.main()


class TestAuditedOptionBounds(PluginTestCase):
    """#223: the compress option bounds refuse nan and out-of-range values
    as usage errors before any run."""

    def test_nan_and_out_of_range_bounds_are_usage_errors(self):
        for argv in (
            ["--out-dir", str(self.tmp), "--max-page-difference", "nan"],
            ["--out-dir", str(self.tmp), "--max-page-difference", "120"],
            ["--out-dir", str(self.tmp), "--min-image-ppi", "-4"],
        ):
            with self.subTest(argv=argv):
                code, out, err = self.run_verb(
                    ["compress", "/nowrite.pdf", *argv],
                    plugin_name="compress_pdf",
                )
                self.assertEqual(code, 2)
                self.assertIn("takes a finite 0 to 100", err)


if __name__ == "__main__":
    unittest.main()
