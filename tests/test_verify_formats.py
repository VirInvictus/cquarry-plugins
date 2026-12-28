"""The verify_formats suite (#121): structural scan defects, the
baseline sidecar's state vocabulary, bitrot detection, and the
update-with-a-stated-diff contract. End to end through the host's
verb runner over scratch libraries seeded with real fixture files at
the engine's own derived layout paths."""

import json
import os
import unittest
from pathlib import Path

from tests._harness import (
    HOST_AVAILABLE,
    PluginTestCase,
    db_connect,
    load_plugin,
    write_epub_fixture,
)

PLUGIN_DIR_NAME = "verify_formats"
plugin = load_plugin(PLUGIN_DIR_NAME)


def _book_dir(scratch: Path, book_id: int) -> Path:
    """The engine's own layout: <library>/<books.path> (add_book mangling
    is the writer's business, never a test assumption)."""
    with db_connect(scratch) as conn:
        book_path = conn.execute(
            "SELECT path FROM books WHERE id = ?", (book_id,)
        ).fetchone()[0]
    return scratch.parent / book_path


def _healthy_pdf_bytes() -> bytes:
    return b"%PDF-1.4\n1 0 obj\n<<>>\nendobj\ntrailer\n<<>>\n%%EOF\n"


def _healthy_mobi_bytes() -> bytes:
    raw = bytearray(1024)
    raw[60:68] = b"BOOKMOBI"
    return bytes(raw)


def _install_format(
    scratch: Path, book_id: int, fmt: str, payload: bytes | None = None, writer=None
) -> Path:
    """Insert the data row and place the fixture at the engine's derived
    path (<library>/<books.path>/<name>.<fmt.lower()>); returns the path.
    A writer callable replaces the payload write (the real size is
    recorded either way)."""
    live = _book_dir(scratch, book_id) / f"fixture.{fmt.lower()}"
    live.parent.mkdir(parents=True, exist_ok=True)
    if writer is not None:
        writer(live)
    else:
        live.write_bytes(payload)
    with db_connect(scratch) as conn:
        conn.execute(
            "INSERT INTO data (book, format, name, uncompressed_size) "
            "VALUES (?, ?, 'fixture', ?)",
            (book_id, fmt, live.stat().st_size),
        )
    return live


class ScanTests(PluginTestCase):
    PLUGIN_NAME = PLUGIN_DIR_NAME

    def test_healthy_files_scan_clean(self):
        _install_format(
            self.scratch,
            1,
            "EPUB",
            writer=lambda p: write_epub_fixture(p, "healthy text"),
        )
        _install_format(self.scratch, 1, "PDF", _healthy_pdf_bytes())
        code, out, err = self.run_verb(["scan"], capabilities=("read",))
        self.assertEqual(code, 0, err or out)
        self.assertIn("0 defect(s)", out)

    def test_damaged_epub_reports_corrupt_member(self):
        _install_format(
            self.scratch,
            1,
            "EPUB",
            writer=lambda p: write_epub_fixture(p, "damaged", damaged=True),
        )
        code, out, err = self.run_verb(["scan"], capabilities=("read",))
        self.assertEqual(code, 1)
        self.assertIn("ZIP-CRC", out)

    def test_truncated_pdf_reports_missing_trailer(self):
        _install_format(self.scratch, 1, "PDF", b"%PDF-1.4\nno trailer here")
        code, out, err = self.run_verb(["scan"], capabilities=("read",))
        self.assertEqual(code, 1)
        self.assertIn("MAGIC", out)

    def test_wrong_magic_mobi_is_a_defect(self):
        _install_format(self.scratch, 1, "MOBI", b"NOTBOOKMOBI" + b"\x00" * 64)
        code, out, err = self.run_verb(["scan"], capabilities=("read",))
        self.assertEqual(code, 1)
        self.assertIn("MAGIC", out)

    def test_missing_file_and_zero_byte_are_defects(self):
        ghost = _install_format(self.scratch, 1, "EPUB", b"placeholder")
        ghost.unlink()
        _install_format(self.scratch, 2, "PDF", b"")
        code, out, err = self.run_verb(["scan"], capabilities=("read",))
        self.assertEqual(code, 1)
        self.assertIn("MISSING", out)
        self.assertIn("EMPTY", out)

    def test_catalogued_size_mismatch_is_a_defect(self):
        epub = _install_format(self.scratch, 1, "EPUB", b"real bytes")
        write_epub_fixture(epub, "mismatch")
        with db_connect(self.scratch) as conn:
            conn.execute(
                "UPDATE data SET uncompressed_size = uncompressed_size + 999 "
                "WHERE book = 1"
            )
        code, out, err = self.run_verb(["scan"], capabilities=("read",))
        self.assertEqual(code, 1)
        self.assertIn("SIZE-MISMATCH", out)

    def test_unknown_format_gets_existence_checks_only(self):
        _install_format(self.scratch, 1, "TXT", b"plain notes, not a known container")
        code, out, err = self.run_verb(["scan"], capabilities=("read",))
        self.assertEqual(code, 0, err or out)

    def test_unknown_book_id_refuses(self):
        code, out, err = self.run_verb(
            ["scan", "--ids", "9999"], capabilities=("read",)
        )
        self.assertEqual(code, 2)
        self.assertIn("not in this library", err)

    def test_json_report_lands_outside_the_library(self):
        _install_format(
            self.scratch,
            1,
            "EPUB",
            writer=lambda p: write_epub_fixture(p, "healthy"),
        )
        report = self.tmp / "scan-report.json"
        code, out, err = self.run_verb(
            ["scan", "--format", "json", "--json", str(report)],
            capabilities=("read",),
        )
        self.assertEqual(code, 0, err or out)
        payload = json.loads(report.read_text(encoding="utf-8"))
        self.assertEqual(payload["plugin"], "verify_formats")
        self.assertEqual(payload["verb"], "scan")
        self.assertIn("defects", payload)
        self.assertIn("validators_skipped", payload)


@unittest.skipUnless(HOST_AVAILABLE, "the calibrequarry host is not installed")
class BaselineTests(PluginTestCase):
    PLUGIN_NAME = PLUGIN_DIR_NAME

    def setUp(self):
        super().setUp()
        self.live_path = _install_format(self.scratch, 1, "EPUB", b"baseline text")
        self.report = self.tmp / "baseline-report.json"

    def _baseline(self, *argv) -> tuple[int, dict]:
        code, out, err = self.run_verb(
            ["baseline", *argv, "--format", "json", "--json", str(self.report)],
            capabilities=("read",),
        )
        payload = json.loads(self.report.read_text(encoding="utf-8"))
        return code, payload

    def _manifest(self) -> dict:
        import json as _json

        from cquarry_cli.plugins.gates import PluginContext

        with PluginContext(
            plugin_name=PLUGIN_DIR_NAME,
            capabilities=("read",),
            db_path=str(self.scratch),
            dry_run=True,
            backup_dir=None,
        ) as ctx:
            path = ctx.cache_dir() / f"integrity-{ctx.library_key()}.json"
            return _json.loads(path.read_text(encoding="utf-8"))

    def test_first_pass_records_new_and_update_writes_the_manifest(self):
        code, payload = self._baseline("--update")
        self.assertEqual(code, 0)
        self.assertEqual(payload["counts"]["new"], 1)
        self.assertEqual(payload["updated_manifest"], True)
        manifest = self._manifest()
        self.assertIn("1:EPUB", manifest["entries"])
        self.assertEqual(len(manifest["entries"]["1:EPUB"]["sha256"]), 64)

    def test_second_pass_without_rehash_is_recorded_coverage(self):
        self._baseline("--update")
        code, payload = self._baseline()
        self.assertEqual(code, 0)
        self.assertEqual(payload["counts"]["not_rehashed"], 1)
        self.assertEqual(payload["counts"]["unchanged"], 0)

    def test_bitrot_needs_verify_hashes_and_fails_the_run(self):
        self._baseline("--update")
        quiet_mtime = self.live_path.stat().st_mtime_ns
        flipped = bytearray(self.live_path.read_bytes())
        flipped[0] ^= 0xFF
        self.live_path.write_bytes(bytes(flipped))
        os.utime(self.live_path, ns=(quiet_mtime, quiet_mtime))

        # without --verify-hashes the stat match hides the corruption
        code, payload = self._baseline()
        self.assertEqual(code, 0)
        self.assertEqual(payload["counts"]["not_rehashed"], 1)

        # the sweep rehashes and names it
        code, payload = self._baseline("--verify-hashes")
        self.assertEqual(code, 1)
        self.assertEqual(payload["counts"]["bitrot"], 1)
        row = payload["rows"][0]
        self.assertEqual(row["status"], "BITROT")
        self.assertNotEqual(row["sha256"], row["baseline_sha256"])

    def test_changed_files_are_evolution_not_anomalies(self):
        self._baseline("--update")
        self.live_path.write_bytes(self.live_path.read_bytes() + b" appended")
        code, payload = self._baseline()
        self.assertEqual(code, 0)
        self.assertEqual(payload["counts"]["changed"], 1)

    def test_update_reports_its_diff_and_rewrites(self):
        self._baseline("--update")
        self.live_path.write_bytes(self.live_path.read_bytes() + b" appended")
        code, payload = self._baseline("--update")
        self.assertEqual(code, 0)
        self.assertEqual(payload["counts"]["changed"], 1)
        self.assertTrue(payload["updated_manifest"])
        manifest = self._manifest()
        self.assertEqual(
            manifest["entries"]["1:EPUB"]["size"], self.live_path.stat().st_size
        )

    def test_missing_file_fails_the_baseline(self):
        self._baseline("--update")
        self.live_path.unlink()
        code, payload = self._baseline()
        self.assertEqual(code, 1)
        self.assertEqual(payload["counts"]["missing"], 1)

    def test_manifest_lives_in_plugin_cache_never_the_library(self):
        self._baseline("--update")
        from cquarry_cli.plugins.gates import PluginContext

        with PluginContext(
            plugin_name=PLUGIN_DIR_NAME,
            capabilities=("read",),
            db_path=str(self.scratch),
            dry_run=True,
            backup_dir=None,
        ) as ctx:
            path = ctx.cache_dir() / f"integrity-{ctx.library_key()}.json"
        self.assertTrue(path.is_file())
        library = self.scratch.parent
        self.assertFalse(
            path.resolve().is_relative_to(library.resolve()),
            "the baseline manifest must never live inside the library",
        )

    def test_failed_scans_do_not_poison_later_passes(self):
        self.live_path.unlink()  # first pass sees the file missing
        code, payload = self._baseline("--update")
        self.assertEqual(code, 1)
        self.live_path.write_bytes(b"restored bytes")
        code, payload = self._baseline("--update")
        self.assertEqual(code, 0)
        self.assertEqual(payload["counts"]["new"], 1)


if __name__ == "__main__":
    unittest.main()
