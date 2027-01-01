"""The verify_formats suite (#121): structural scan defects, the
baseline sidecar's state vocabulary, bitrot detection, and the
update-with-a-stated-diff contract. End to end through the host's
verb runner over scratch libraries seeded with real fixture files at
the engine's own derived layout paths."""

import contextlib
import hashlib
import io
import json
import os
import sys
import unittest
import zipfile
from pathlib import Path
from unittest import mock

from tests._harness import (
    HOST_AVAILABLE,
    PluginTestCase,
    db_connect,
    load_plugin,
    run_plugin_verb,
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

    def test_a_password_protected_archive_does_not_stop_the_scan(self):
        packed = io.BytesIO()
        with zipfile.ZipFile(packed, "w") as archive:
            archive.writestr("page.jpg", b"image")
        data = bytearray(packed.getvalue())
        # Set the encryption flag in the local and the central header.
        data[6] |= 1
        data[data.index(b"PK\x01\x02") + 8] |= 1
        _install_format(self.scratch, 1, "CBZ", bytes(data))
        _install_format(self.scratch, 2, "PDF", b"not a pdf at all, just some text")
        code, out, _err = self.run_verb(
            ["scan", "--format", "json"], capabilities=("read",)
        )
        payload = json.loads(out)
        self.assertEqual(code, 1)
        self.assertEqual(
            [(d["check"], d["detail"]) for d in payload["defects"]],
            [("ZIP-CRC", "unreadable (RuntimeError)"), ("MAGIC", "no %PDF- magic")],
        )

    def test_an_unusable_report_path_is_refused_before_the_pass(self):
        with mock.patch("zipfile.ZipFile.testzip") as read:
            code, out, err = self.run_verb(
                ["scan", "--json", str(self.tmp)], capabilities=("read",)
            )
        self.assertEqual((code, out), (2, ""))
        self.assertIn("got directory", err)
        read.assert_not_called()

    def test_selectors_narrow_the_scan(self):
        for argv, scoped in (
            (["--search", 'title:"=Scratch One"'], 1),
            (["--search", "title:=Nothing"], 0),
            (["--id", "1", "--ids", "2,1"], 2),
        ):
            with self.subTest(argv=argv):
                code, out, err = self.run_verb(
                    ["scan", *argv, "--format", "json"], capabilities=("read",)
                )
                self.assertEqual(code, 0, err)
                self.assertEqual(json.loads(out)["books_scoped"], scoped)

    def test_unusable_selectors_are_errors_not_a_clean_scan(self):
        for verb in ("scan", "baseline"):
            for argv, message in (
                (["--ids", "abc"], "invalid --ids"),
                (["--ids", "1,abc"], "invalid --ids"),
                (["--ids", ""], "--ids may not be blank"),
                (["--search", " "], "--search may not be blank"),
                (["--search", "nosuchfield:("], "invalid --search"),
            ):
                with self.subTest(verb=verb, argv=argv):
                    code, out, err = self.run_verb(
                        [verb, *argv], capabilities=("read",)
                    )
                    self.assertEqual((code, out), (2, ""))
                    self.assertIn(message, err)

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
        self.assertEqual(json.loads(out), payload)
        self.assertIn("defects", payload)
        self.assertIn("validators_skipped", payload)

    def test_a_damaged_catalogue_row_never_stops_the_sweep(self):
        _install_format(self.scratch, 1, "EPUB", b"placeholder")
        _install_format(self.scratch, 2, "PDF", _healthy_pdf_bytes())
        with db_connect(self.scratch) as conn:
            conn.execute("UPDATE books SET path = '../escape' WHERE id = 1")
        code, out, err = self.run_verb(
            ["scan", "--format", "json"], capabilities=("read",)
        )
        payload = json.loads(out)
        self.assertEqual(code, 1, err or out)
        catalogue = [d for d in payload["defects"] if d["check"] == "CATALOGUE"]
        self.assertEqual([(d["book_id"], d["format"]) for d in catalogue], [(1, "")])
        self.assertEqual([d for d in payload["defects"] if d["book_id"] == 2], [])

    def test_a_stored_size_that_is_not_a_number_is_a_defect(self):
        # Text there used to end the whole scan without a report (#241).
        _install_format(self.scratch, 1, "PDF", _healthy_pdf_bytes())
        _install_format(self.scratch, 2, "PDF", b"not a pdf at all")
        with db_connect(self.scratch) as conn:
            conn.execute("UPDATE data SET uncompressed_size = 'big' WHERE book = 1")
        code, out, err = self.run_verb(
            ["scan", "--format", "json"], capabilities=("read",)
        )
        self.assertEqual(code, 1, err)
        payload = json.loads(out)
        self.assertEqual(payload["files_scanned"], 2)
        self.assertEqual(
            [(d["book_id"], d["check"]) for d in payload["defects"]],
            [(1, "SIZE-MISMATCH"), (2, "MAGIC")],
        )
        self.assertIn("'big' is not a number", payload["defects"][0]["detail"])

    def test_a_tiny_file_gets_a_real_magic_verdict(self):
        # A file smaller than the tail window still reports its magic, not
        # a seek error (#212).
        _install_format(self.scratch, 1, "PDF", b"not a pdf")
        code, out, _err = self.run_verb(
            ["scan", "--format", "json"], capabilities=("read",)
        )
        payload = json.loads(out)
        self.assertEqual(code, 1)
        self.assertEqual(
            [(d["check"], d["detail"]) for d in payload["defects"]],
            [("MAGIC", "no %PDF- magic")],
        )

    def test_an_unwritable_report_parent_refuses_before_the_pass(self):
        if os.geteuid() == 0:
            self.skipTest("root writes anywhere; the refusal is untestable")
        _install_format(
            self.scratch,
            1,
            "EPUB",
            writer=lambda p: write_epub_fixture(p, "healthy"),
        )
        locked = self.tmp / "locked"
        locked.mkdir()
        locked.chmod(0o500)
        self.addCleanup(locked.chmod, 0o700)
        with mock.patch("zipfile.ZipFile.testzip") as read:
            code, out, err = self.run_verb(
                ["scan", "--json", str(locked / "report.json")],
                capabilities=("read",),
            )
        self.assertEqual((code, out), (2, ""))
        self.assertIn("not writable", err)
        read.assert_not_called()

    def test_a_regular_file_ancestor_refuses_the_report(self):
        blocker = self.tmp / "blocker.txt"
        blocker.write_text("a file, not a directory")
        code, out, err = self.run_verb(
            ["scan", "--json", str(blocker / "report.json")],
            capabilities=("read",),
        )
        self.assertEqual((code, out), (2, ""))
        self.assertIn("not a directory", err)

    def test_a_symlink_in_the_library_refuses_the_report(self):
        planted = self.scratch.parent / "planted-report.json"
        planted.symlink_to(self.tmp / "outside.json")
        code, out, err = self.run_verb(
            ["scan", "--json", str(planted)], capabilities=("read",)
        )
        self.assertEqual((code, out), (2, ""))
        self.assertIn("inside the library", err)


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

    def _manifest_path(self) -> Path:
        from cquarry_cli.plugins.gates import PluginContext

        with PluginContext(
            plugin_name=PLUGIN_DIR_NAME,
            capabilities=("read",),
            db_path=str(self.scratch),
            dry_run=True,
            backup_dir=None,
        ) as ctx:
            return ctx.cache_dir() / f"integrity-{ctx.library_key()}.json"

    def _manifest(self) -> dict:
        import json as _json

        return _json.loads(self._manifest_path().read_text(encoding="utf-8"))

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

    def test_an_update_never_blesses_damage(self):
        self._baseline("--update")
        trusted = self._manifest()["entries"]["1:EPUB"]["sha256"]
        stat, good = self.live_path.stat(), self.live_path.read_bytes()
        self.live_path.write_bytes(b"X" + good[1:])
        os.utime(self.live_path, ns=(stat.st_atime_ns, stat.st_mtime_ns))
        for _ in range(2):
            code, payload = self._baseline("--update")
            self.assertEqual((code, payload["counts"]["bitrot"]), (1, 1))
        self.live_path.unlink()
        code, payload = self._baseline("--update")
        self.assertEqual((code, payload["counts"]["missing"]), (1, 1))
        self.assertEqual(self._manifest()["entries"]["1:EPUB"]["sha256"], trusted)
        # A new modification time marks a deliberate change, which is accepted.
        self.live_path.write_bytes(b"X" + good[1:])
        os.utime(self.live_path, ns=(stat.st_atime_ns, stat.st_mtime_ns + 10**9))
        self.assertEqual(self._baseline("--update")[0], 0)
        self.assertNotEqual(self._manifest()["entries"]["1:EPUB"]["sha256"], trusted)

    def test_a_report_can_go_to_a_device(self):
        code, _out, err = self.run_verb(
            ["baseline", "--json", "/dev/null"], capabilities=("read",)
        )
        self.assertEqual(code, 0, err)

    def test_a_scoped_update_keeps_the_rest_of_the_baseline(self):
        _install_format(self.scratch, 1, "PDF", _healthy_pdf_bytes())
        other = _install_format(self.scratch, 2, "EPUB", b"second book")
        self._baseline("--update")
        before = self._manifest()["entries"]
        self.assertEqual(set(before), {"1:EPUB", "1:PDF", "2:EPUB"})
        self.live_path.write_bytes(b"baseline text, revised")
        for scope in (
            ["--ids", "1", "--formats", "EPUB"],
            ["--search", 'title:"=Scratch One"'],
            ["--formats", "epub"],
        ):
            with self.subTest(scope=scope):
                _code, payload = self._baseline("--update", *scope)
                after = self._manifest()["entries"]
                self.assertEqual(set(after), set(before))
                self.assertEqual(after["2:EPUB"]["sha256"], before["2:EPUB"]["sha256"])
                self.assertNotEqual(
                    after["1:EPUB"]["sha256"], before["1:EPUB"]["sha256"]
                )
                self.assertEqual(payload["removed_from_scope"], [])
        # A format that left the catalogue is still dropped by a full pass.
        other.unlink()
        with db_connect(self.scratch) as conn:
            conn.execute("DELETE FROM data WHERE book = 2")
        _code, payload = self._baseline("--update")
        self.assertEqual(payload["removed_from_scope"], ["2:EPUB"])
        self.assertEqual(set(self._manifest()["entries"]), {"1:EPUB", "1:PDF"})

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

    def test_a_damaged_catalogue_row_is_unreadable_not_fatal(self):
        with db_connect(self.scratch) as conn:
            conn.execute("UPDATE books SET path = '../escape' WHERE id = 1")
        code, payload = self._baseline()
        self.assertEqual(code, 1)
        self.assertEqual(payload["counts"]["unreadable"], 1)
        row = payload["rows"][0]
        self.assertEqual((row["book_id"], row["status"]), (1, "UNREADABLE"))

    def test_an_update_preserves_a_damaged_books_entries(self):
        self._baseline("--update")
        before = self._manifest()["entries"]
        with db_connect(self.scratch) as conn:
            conn.execute("UPDATE books SET path = '../escape' WHERE id = 1")
        code, payload = self._baseline("--update")
        self.assertEqual(code, 1)
        self.assertEqual(payload["counts"]["unreadable"], 1)
        self.assertEqual(self._manifest()["entries"], before)

    def test_a_corrupt_manifest_refuses_and_is_never_reset(self):
        self._baseline("--update")
        manifest = self._manifest_path()
        manifest.write_text("{not json", encoding="utf-8")
        code, _out, err = self.run_verb(["baseline"], capabilities=("read",))
        self.assertEqual(code, 2)
        self.assertIn("corrupt", err)
        code, _out, err = self.run_verb(
            ["baseline", "--update", "--format", "json", "--json", str(self.report)],
            capabilities=("read",),
        )
        self.assertEqual(code, 2)
        self.assertEqual(manifest.read_text(encoding="utf-8"), "{not json")

    def test_a_non_mapping_entries_manifest_refuses(self):
        self._baseline("--update")
        self._manifest_path().write_text(
            json.dumps({"manifest_schema_version": 1, "entries": ["1:EPUB"]}),
            encoding="utf-8",
        )
        code, _out, err = self.run_verb(["baseline"], capabilities=("read",))
        self.assertEqual(code, 2)
        self.assertIn("entries", err)


if __name__ == "__main__":
    unittest.main()


@unittest.skipUnless(HOST_AVAILABLE, "the calibrequarry host is not installed")
class ReconcileTests(PluginTestCase):
    """#132: replica reconciliation over the shipped baseline -- byte
    verification, the state vocabulary, domain flags, and the read-only
    plan."""

    PLUGIN_NAME = PLUGIN_DIR_NAME

    def setUp(self):
        super().setUp()
        self.live_path = _install_format(self.scratch, 1, "EPUB", b"replica payload")
        self.report = self.tmp / "reconcile-report.json"
        code, out, err = self.run_verb(["baseline", "--update"], capabilities=("read",))
        assert code == 0, err or out

    def _replica_root(self, label: str, payload: bytes | None = None) -> Path:
        """A replica dir mirroring the engine's ACTUAL layout (the live
        file's relative path), with the EPUB copied in."""
        root = self.tmp / f"replica-{label}"
        relative = self.live_path.resolve().relative_to(self.scratch.parent.resolve())
        mirror = root / relative.parent
        mirror.mkdir(parents=True, exist_ok=True)
        (mirror / relative.name).write_bytes(
            self.live_path.read_bytes() if payload is None else payload
        )
        return root

    def _replica_file(self, root: Path) -> Path:
        """The mirrored EPUB inside a replica root, at the engine's own
        relative path."""
        relative = self.live_path.resolve().relative_to(self.scratch.parent.resolve())
        return root / relative

    def _reconcile(self, *argv) -> tuple[int, dict]:
        code, out, err = self.run_verb(
            ["reconcile", *argv, "--format", "json", "--json", str(self.report)],
            capabilities=("read",),
        )
        payload = json.loads(self.report.read_text(encoding="utf-8"))
        self.assertEqual(json.loads(out), payload)
        return code, payload

    def test_no_replica_refuses(self):
        code, out, err = self.run_verb(["reconcile"], capabilities=("read",))
        self.assertEqual(code, 2)
        self.assertIn("--replica", err)

    def test_no_baseline_refuses_cleanly(self):
        import shutil

        from cquarry_cli.plugins.gates import PluginContext

        with PluginContext(
            plugin_name=PLUGIN_DIR_NAME,
            capabilities=("read",),
            db_path=str(self.scratch),
            dry_run=True,
            backup_dir=None,
        ) as ctx:
            shutil.rmtree(ctx.cache_dir())
        root = self._replica_root("a")
        code, out, err = self.run_verb(
            ["reconcile", "--replica", f"a={root}"], capabilities=("read",)
        )
        self.assertEqual(code, 2)
        self.assertIn("baseline", err)

    def test_matching_replica_confirms_byte_by_byte(self):
        root = self._replica_root("a")
        code, payload = self._reconcile(
            "--replica", f"a={root}", "--domain", "a=nas-shelf"
        )
        self.assertEqual(code, 0, json.dumps(payload["flags"]))
        self.assertEqual(payload["counts"]["confirmed"], 1)
        row = payload["rows"][0]
        self.assertEqual(row["status"], "CONFIRMED-UNCHANGED")
        self.assertEqual(row["domain"], "nas-shelf")

    def test_same_size_bitrot_is_unexpected_change(self):
        root = self._replica_root("a")
        mirror = self._replica_file(root)
        flipped = bytearray(mirror.read_bytes())
        flipped[0] ^= 0xFF
        mirror.write_bytes(bytes(flipped))
        code, payload = self._reconcile("--replica", f"a={root}")
        self.assertEqual(code, 1)
        self.assertEqual(payload["counts"]["unexpected_change"], 1)
        row = payload["rows"][0]
        self.assertNotEqual(row["sha256"], row["baseline_sha256"])

    def test_matching_corrupt_replicas_are_flagged(self):
        corrupt = bytes(b"corrupt identical bytes")
        root_a = self._replica_root("a", payload=corrupt)
        root_b = self._replica_root("b", payload=corrupt)
        code, payload = self._reconcile(
            "--replica",
            f"a={root_a}",
            "--replica",
            f"b={root_b}",
        )
        self.assertEqual(code, 1)
        self.assertTrue(any(f.startswith("match-corrupt") for f in payload["flags"]))

    def test_moved_replica_reports_missing(self):
        # an existing but payload-less replica dir: the mirrored file is
        # simply not there
        moved = self.tmp / "moved-replica"
        moved.mkdir()
        code, payload = self._reconcile("--replica", f"a={moved}")
        self.assertEqual(code, 1)
        self.assertEqual(payload["counts"]["missing_on_replica"], 1)

    def test_unreadable_replica_file_is_unknown(self):
        root = self._replica_root("a")
        mirror = self._replica_file(root)
        mirror.chmod(0o000)
        try:
            if os.geteuid() == 0:
                self.skipTest("root reads anything; the unknown state is untestable")
            code, payload = self._reconcile("--replica", f"a={root}")
            self.assertEqual(code, 1)
            self.assertEqual(payload["counts"]["unknown"], 1)
        finally:
            mirror.chmod(0o644)

    def test_unverified_new_payloads_are_recorded_not_blessed(self):
        root = self._replica_root("a")
        extra = root / "stray.txt"
        extra.write_text("a file the baseline never saw")
        code, payload = self._reconcile("--replica", f"a={root}")
        self.assertEqual(code, 0)
        self.assertEqual(payload["counts"]["unverified_new"], 1)
        statuses = {row["status"] for row in payload["rows"]}
        self.assertIn("UNVERIFIED-NEW", statuses)

    def test_unknown_domain_is_flagged(self):
        root = self._replica_root("a")
        code, payload = self._reconcile("--replica", f"a={root}")
        self.assertTrue(any("unknown-domain" in f for f in payload["flags"]))

    def test_single_domain_exposure_is_flagged(self):
        root = self._replica_root("a")
        root2 = self._replica_root("b")
        code, payload = self._reconcile(
            "--replica",
            f"a={root}",
            "--replica",
            f"b={root2}",
            "--domain",
            "a=one-usb-stick",
            "--domain",
            "b=one-usb-stick",
        )
        self.assertTrue(any("single-domain" in f for f in payload["flags"]))

    def test_baseline_drift_is_reported(self):
        self.live_path.write_bytes(b"library bytes moved on")
        root = self._replica_root("a")
        code, payload = self._reconcile("--replica", f"a={root}")
        self.assertEqual(code, 1)
        self.assertEqual(payload["counts"]["baseline_drift"], 1)

    def test_plan_names_known_good_candidates_and_never_acts(self):
        root = self._replica_root("a")
        code, payload = self._reconcile(
            "--replica", f"a={root}", "--domain", "a=nas-shelf"
        )
        self.assertEqual(payload["counts"]["confirmed"], 1)
        self.assertTrue(
            any("1:EPUB" in line and "known-good" in line for line in payload["plan"])
        )
        self.assertTrue(all("human decision" in line for line in payload["plan"]))
        self.assertEqual(payload["counts"]["unexpected_change"], 0)

    def _reconcile_via(self, db_path: Path, *argv) -> tuple[int, dict, str]:
        """One reconcile against a db path this harness does not own, so a
        symlinked library root can be exercised end to end."""
        from cquarry_cli.plugins.gates import PluginContext

        out, err = io.StringIO(), io.StringIO()
        report = self.tmp / f"reconcile-{db_path.parent.name}.json"
        with (
            PluginContext(
                plugin_name=PLUGIN_DIR_NAME,
                capabilities=("read",),
                db_path=str(db_path),
                dry_run=True,
                backup_dir=None,
            ) as _ctx,
            contextlib.redirect_stdout(out),
            contextlib.redirect_stderr(err),
        ):
            code = run_plugin_verb(
                self.manifest(),
                _ctx,
                ["reconcile", *argv, "--format", "json", "--json", str(report)],
            )
        payload = (
            json.loads(report.read_text(encoding="utf-8")) if report.exists() else {}
        )
        return code, payload, err.getvalue()

    def test_a_damaged_catalogue_row_never_stops_reconcile(self):
        root = self._replica_root("a")
        with db_connect(self.scratch) as conn:
            conn.execute("UPDATE books SET path = '../escape' WHERE id = 1")
        code, payload = self._reconcile("--replica", f"a={root}")
        self.assertEqual(code, 1)
        self.assertEqual(payload["counts"]["unknown"], 1)
        row = payload["rows"][0]
        self.assertEqual((row["book_id"], row["status"]), (1, "UNKNOWN"))

    def test_reconcile_survives_a_symlinked_library_path(self):
        link = self.tmp / "symlib"
        link.symlink_to(self.scratch.parent, target_is_directory=True)
        root = self._replica_root("a")
        code, payload, err = self._reconcile_via(
            link / self.scratch.name, "--replica", f"a={root}", "--domain", "a=nas"
        )
        self.assertEqual(code, 0, err or json.dumps(payload.get("flags")))
        self.assertEqual(payload["counts"]["confirmed"], 1)

    def test_a_single_disagreeing_replica_is_not_match_corrupt(self):
        root = self._replica_root("a", payload=b"corrupt identical bytes")
        code, payload = self._reconcile("--replica", f"a={root}")
        self.assertEqual(code, 1)
        self.assertEqual(payload["counts"]["unexpected_change"], 1)
        self.assertFalse([f for f in payload["flags"] if f.startswith("match-corrupt")])

    def test_a_bad_receipts_path_spares_the_checkpoint(self):
        # An interrupted reconcile leaves a resumable checkpoint; an invalid
        # --receipts must not destroy it (#212).
        root = self._replica_root("a")
        checkpoint_mod = sys.modules[plugin.Checkpoint.__module__]
        real_sha = checkpoint_mod.sha256_file
        read = []

        def counting(path):
            read.append(path.name)
            if len(read) > 1:
                raise KeyboardInterrupt
            return real_sha(path)

        out, err = io.StringIO(), io.StringIO()
        with (
            self.make_context(capabilities=("read",)) as context,
            mock.patch.object(checkpoint_mod, "sha256_file", counting),
            contextlib.redirect_stdout(out),
            contextlib.redirect_stderr(err),
        ):
            self.cache = context.cache_dir()
            with contextlib.suppress(KeyboardInterrupt):
                plugin.register(context)["reconcile"](
                    context, ["--replica", f"a={root}", "--format", "json"]
                )
        progress = next(self.cache.glob("progress-reconcile-*"))
        lines_before = progress.read_text(encoding="utf-8").splitlines()
        self.assertGreaterEqual(len(lines_before), 2)
        code, _out, err = self.run_verb(
            [
                "reconcile",
                "--replica",
                f"a={root}",
                "--receipts",
                str(self.tmp / "absent.jsonl"),
            ],
            capabilities=("read",),
        )
        self.assertEqual(code, 2)
        self.assertIn("--receipts", err)
        self.assertEqual(
            progress.read_text(encoding="utf-8").splitlines(), lines_before
        )


class ResumeTests(PluginTestCase):
    """An interrupted pass continues from its recorded progress (#132)."""

    PLUGIN_NAME = PLUGIN_DIR_NAME

    def setUp(self):
        super().setUp()
        self.files = [
            _install_format(self.scratch, 1, "EPUB", b"first"),
            _install_format(self.scratch, 1, "PDF", _healthy_pdf_bytes()),
            _install_format(self.scratch, 2, "EPUB", b"third"),
        ]

    def _pass(self, *argv, stop_after=None) -> tuple[int | None, dict, list[str], str]:
        """Run one verb, optionally stopping it as Ctrl-C would. Returns the
        exit code, the report, the files read and stderr."""
        read = []
        checkpoint = sys.modules[plugin.Checkpoint.__module__]
        real = {"sha256": checkpoint.sha256_file, "content": plugin._check_content}

        def measured(kind):
            def run(path, *rest):
                if stop_after is not None and len(read) >= stop_after:
                    raise KeyboardInterrupt
                read.append(path.name)
                return real[kind](path, *rest)

            return run

        out, err, code = io.StringIO(), io.StringIO(), None
        with (
            self.make_context(capabilities=("read",)) as context,
            mock.patch.object(checkpoint, "sha256_file", measured("sha256")),
            mock.patch.object(plugin, "_check_content", measured("content")),
            contextlib.redirect_stdout(out),
            contextlib.redirect_stderr(err),
        ):
            self.cache = context.cache_dir()
            with contextlib.suppress(KeyboardInterrupt):
                code = plugin.register(context)[argv[0]](
                    context, [*argv[1:], "--format", "json"]
                )
        report = json.loads(out.getvalue()) if out.getvalue() else {}
        return code, report, read, err.getvalue()

    def _progress_files(self):
        return list(self.cache.glob("progress-*"))

    def test_a_stopped_update_leaves_the_baseline_and_resumes(self):
        self.assertEqual(self._pass("baseline", "--update")[0], 0)
        manifest = next(self.cache.glob("integrity-*.json"))
        before = manifest.read_bytes()
        code, _report, read, err = self._pass("baseline", "--update", stop_after=2)
        self.assertEqual((code, len(read)), (None, 2))
        self.assertIn("Add --resume", err)
        self.assertEqual(manifest.read_bytes(), before)
        code, report, read, _err = self._pass("baseline", "--update", "--resume")
        self.assertEqual((code, len(read)), (0, 1))
        self.assertEqual(report["progress"]["files_reused"], 2)
        self.assertEqual(report["counts"]["unchanged"], 3)
        self.assertEqual(self._progress_files(), [])

    def test_resume_reads_a_changed_file_and_survives_a_torn_line(self):
        self._pass("baseline", stop_after=2)
        self.files[0].write_bytes(b"first, edited")
        progress = self._progress_files()[0]
        with progress.open("a", encoding="utf-8") as stream:
            stream.write('["/torn')
        code, _report, read, _err = self._pass("baseline", "--resume", stop_after=1)
        self.assertEqual((code, read), (None, ["fixture.epub"]))
        # What the second pass added after the torn line is still usable.
        code, report, read, _err = self._pass("baseline", "--update", "--resume")
        self.assertEqual((code, len(read)), (0, 1))
        self.assertEqual(report["progress"]["files_reused"], 2)
        manifest = json.loads(next(self.cache.glob("integrity-*.json")).read_text())
        self.assertEqual(
            manifest["entries"]["1:EPUB"]["sha256"],
            hashlib.sha256(b"first, edited").hexdigest(),
        )

    def test_a_resumed_scan_keeps_earlier_defects(self):
        code, whole, _read, _err = self._pass("scan")
        self.assertEqual(code, 1)
        self._pass("scan", stop_after=2)
        code, report, read, _err = self._pass("scan", "--resume")
        self.assertEqual((code, len(read)), (1, 1))
        self.assertEqual(report["defects"], whole["defects"])
        self._pass("scan", stop_after=2)
        code, _report, read, err = self._pass("scan", "--resume", "--deep")
        self.assertEqual((code, read), (2, []))
        self.assertIn("used other options", err)

    def test_without_resume_every_file_is_read_again(self):
        self._pass("baseline", stop_after=2)
        self.assertEqual(len(self._pass("baseline")[2]), 3)
        _code, _report, read, err = self._pass("baseline", "--resume")
        self.assertEqual(len(read), 3)
        self.assertIn("Nothing to resume", err)

    def test_an_unreadable_file_does_not_stop_the_pass(self):
        self._pass("baseline", "--update")
        checkpoint = sys.modules[plugin.Checkpoint.__module__]
        real = checkpoint.sha256_file

        def flaky(path):
            if path == self.files[0]:
                raise PermissionError(path)
            return real(path)

        out = io.StringIO()
        with (
            self.make_context(capabilities=("read",)) as context,
            mock.patch.object(checkpoint, "sha256_file", flaky),
            contextlib.redirect_stdout(out),
        ):
            code = plugin.register(context)["baseline"](
                context, ["--update", "--format", "json"]
            )
        report = json.loads(out.getvalue())
        self.assertEqual((code, report["counts"]["unreadable"]), (1, 1))
        manifest = json.loads(next(self.cache.glob("integrity-*.json")).read_text())
        self.assertEqual(
            manifest["entries"]["1:EPUB"]["sha256"],
            hashlib.sha256(b"first").hexdigest(),
        )


class RestorationRequestTests(PluginTestCase):
    """Reviewed restoration requests: explicit, guarded, never acted on."""

    PLUGIN_NAME = PLUGIN_DIR_NAME

    def setUp(self):
        super().setUp()
        self.live = _install_format(self.scratch, 1, "EPUB", b"trusted bytes")
        self.other = _install_format(self.scratch, 2, "EPUB", b"second book")
        self.run_verb(["baseline", "--update"], capabilities=("read",))
        for label in "ab":
            for path in (self.live, self.other):
                copy = self._copy(label, path)
                copy.parent.mkdir(parents=True)
                copy.write_bytes(path.read_bytes())
        self.request = self.tmp / "request.json"

    def _copy(self, label, path):
        return self.tmp / label / path.relative_to(self.scratch.parent)

    def _reconcile(self, *argv, replicas="ab"):
        copies = [v for r in replicas for v in ("--replica", f"{r}={self.tmp / r}")]
        code, out, err = self.run_verb(
            ["reconcile", *copies, "--format", "json", *argv], capabilities=("read",)
        )
        return code, json.loads(out) if out else {}, err

    def _ask(self, *selections, replicas="ab"):
        chosen = [v for s in selections for v in ("--restore", s)]
        return self._reconcile(
            *chosen, "--restore-request", str(self.request), replicas=replicas
        )

    def test_a_missing_file_can_be_requested(self):
        trusted = hashlib.sha256(b"trusted bytes").hexdigest()
        self.live.unlink()
        code, report, err = self._ask("1:epub=b")
        self.assertEqual(code, 1, err)
        self.assertEqual(report["counts"]["missing_in_library"], 1)
        self.assertTrue(report["restore_request"]["written"])
        text = self.request.read_text(encoding="utf-8")
        request = json.loads(text)
        self.assertEqual(
            (request["request_type"], request["schema_version"]),
            ("verify_formats.restoration-request", 1),
        )
        (item,) = request["items"]
        self.assertEqual(
            [item[k] for k in ("book_id", "format", "library_state", "replica")],
            [1, "EPUB", "missing", "b"],
        )
        self.assertEqual((item["restore_sha256"], item["restore_size"]), (trusted, 13))
        self.assertTrue(item["book_uuid"])
        self.assertNotIn(str(self.tmp), text)
        self.assertFalse(self.live.exists())

    def test_guards_refuse_and_write_nothing(self):
        self.live.write_bytes(b"damaged bytes")
        self._copy("a", self.live).write_bytes(b"also  damaged")
        for selections, message in (
            (["1:EPUB=a"], "no copy on replica 'a' matches the baseline"),
            (["2:EPUB=a"], "the library file already matches the baseline"),
            (["2:EPUB"], "name one replica, a or b"),
            (["1:EPUB=b", "2:EPUB=a"], "already matches"),
        ):
            with self.subTest(selections=selections):
                code, report, err = self._ask(*selections)
                self.assertEqual(code, 1)
                self.assertIn(message, err)
                self.assertFalse(report["restore_request"]["written"])
                self.assertFalse(self.request.exists())
        code, report, err = self._ask("1:EPUB")
        self.assertTrue(report["restore_request"]["written"], err)
        self.assertEqual(self.live.read_bytes(), b"damaged bytes")

    def test_unusable_requests_are_refused_before_the_pass(self):
        existing = self.tmp / "existing.json"
        existing.write_text("keep", encoding="utf-8")
        ask = ["--restore", "1:EPUB", "--restore-request"]
        for argv, message in (
            (["--restore", "1:EPUB"], "go together"),
            (["--restore-request", str(self.request)], "go together"),
            (["--restore", "EPUB", *ask[2:], str(self.request)], "BOOKID:FORMAT"),
            (["--restore", "1:PDF", *ask[2:], str(self.request)], "not in the base"),
            (["--restore", "1:EPUB=z", *ask[2:], str(self.request)], "undeclared"),
            ([*ask, str(existing)], "new file"),
            ([*ask, str(self.scratch.parent / "r.json")], "inside the library"),
            ([*ask, str(self.tmp / "a" / "r.json")], "inside a replica"),
        ):
            with self.subTest(argv=argv):
                code, report, err = self._reconcile(*argv)
                self.assertEqual((code, report), (2, {}))
                self.assertIn(message, err)
        self.assertEqual(existing.read_text(encoding="utf-8"), "keep")

    def test_a_broken_symlink_request_refuses_before_the_pass(self):
        # lexists, not exists: a dangling link is not a new file (#212).
        dangling = self.tmp / "dangling-request.json"
        dangling.symlink_to(self.tmp / "nowhere.json")
        code, report, err = self._reconcile(
            "--restore",
            "1:EPUB",
            "--restore-request",
            str(dangling),
        )
        self.assertEqual((code, report), (2, {}))
        self.assertIn("new file", err)
        self.assertFalse(dangling.exists())
        self.assertFalse((self.tmp / "nowhere.json").exists())

    def test_a_scoped_pass_leaves_other_books_alone(self):
        _code, report, _err = self._reconcile("--ids", "1")
        self.assertEqual(report["counts"]["unverified_new"], 0)
        self.assertEqual(report["counts"]["confirmed"], 2)

    def test_the_library_is_not_its_own_replica(self):
        code, out, err = self.run_verb(
            ["reconcile", "--replica", f"x={self.scratch.parent}"],
            capabilities=("read",),
        )
        self.assertEqual((code, out), (2, ""))
        self.assertIn("is the library itself", err)
        copy = self._copy("a", self.live)
        copy.unlink()
        copy.symlink_to(self.live)
        _code, report, _err = self._reconcile("--ids", "1", replicas="a")
        self.assertEqual(report["counts"]["confirmed"], 0)
        self.assertEqual(report["counts"]["unknown"], 1)


class ReconcileReceiptTests(ReconcileTests):
    """The #304 receipt-linked EXPECTED-CHANGE slice: a replica whose
    changed bytes a receipt records (measured provenance, predecessor
    chain reaching the baseline digest) classifies expected instead of
    a defect; everything else stays unexpected."""

    def _book_uuid(self) -> str:
        with db_connect(self.scratch) as conn:
            return conn.execute("SELECT uuid FROM books WHERE id = 1").fetchone()[0]

    def _library_uuid(self) -> str:
        """The scratch library's own UUID: receipts from any other library
        are foreign lines, never links (#210)."""
        from cquarry_cli.plugins.gates import PluginContext

        with PluginContext(
            plugin_name=PLUGIN_DIR_NAME,
            capabilities=("read",),
            db_path=str(self.scratch),
            dry_run=True,
            backup_dir=None,
        ) as ctx:
            uuid = ctx.db.get_library_uuid()
        assert uuid
        return uuid

    def _ledger(
        self,
        baseline_digest: str,
        new_digest: str,
        *,
        new_provenance: str = "derived",
        chain: bool = True,
        outcome: str = "completed",
        library_uuid: str | None = None,
    ) -> Path:
        from cquarry.preservation import EventObject, PreservationStore, make_receipt

        uuid = self._book_uuid()
        owner = library_uuid if library_uuid is not None else self._library_uuid()
        store = PreservationStore(str(self.tmp / "receipts.jsonl"))
        first = make_receipt(
            library_uuid=owner,
            record_uuid=uuid,
            action="format_created",
            outcome="completed",
            completed="2026-12-28T00:00:00+00:00",
            objects=(
                EventObject(
                    object_id=f"{uuid}:EPUB",
                    digest=baseline_digest,
                    provenance="verified",
                ),
            ),
        )
        store.append(first)
        second = make_receipt(
            library_uuid=owner,
            record_uuid=uuid,
            action="repair",
            outcome=outcome,
            completed="2026-12-28T00:01:00+00:00",
            predecessors=(first.event_id,) if chain else (),
            objects=(
                EventObject(
                    object_id=f"{uuid}:EPUB",
                    digest=new_digest,
                    provenance=new_provenance,
                ),
            ),
        )
        store.append(second)
        return self.tmp / "receipts.jsonl"

    def _changed_replica(self, payload: bytes = b"reviewed new bytes"):
        root = self._replica_root("a", payload)
        import hashlib

        return root, hashlib.sha256(payload).hexdigest()

    def test_receipted_change_classifies_expected_and_exits_zero(self):
        from cquarry.preservation import EventObject, PreservationStore, make_receipt

        root, new_digest = self._changed_replica()
        baseline_digest = _sha_of(self.live_path)
        uuid = self._book_uuid()
        store = PreservationStore(str(self.tmp / "receipts.jsonl"))
        first = make_receipt(
            library_uuid=self._library_uuid(),
            record_uuid=uuid,
            action="format_created",
            outcome="completed",
            completed="2026-12-28T00:00:00+00:00",
            objects=(
                EventObject(
                    object_id=f"{uuid}:EPUB",
                    digest=baseline_digest,
                    provenance="verified",
                ),
            ),
        )
        store.append(first)
        second = make_receipt(
            library_uuid=self._library_uuid(),
            record_uuid=uuid,
            action="repair",
            outcome="completed",
            completed="2026-12-28T00:01:00+00:00",
            predecessors=(first.event_id,),
            objects=(
                EventObject(
                    object_id=f"{uuid}:EPUB",
                    digest=new_digest,
                    provenance="derived",
                ),
            ),
        )
        store.append(second)
        code, payload = self._reconcile(
            "--replica", f"a={root}", "--receipts", str(self.tmp / "receipts.jsonl")
        )
        self.assertEqual(code, 0, json.dumps(payload["flags"]))
        self.assertEqual(payload["counts"]["expected_change"], 1)
        self.assertEqual(payload["counts"]["unexpected_change"], 0)
        row = next(r for r in payload["rows"] if r["status"] == "EXPECTED-CHANGE")
        self.assertEqual(row["receipt"]["action"], "repair")
        self.assertEqual(row["baseline_sha256"], baseline_digest)
        self.assertIsNotNone(payload["receipts"])
        self.assertEqual(payload["receipts"]["receipts_read"], 2)
        self.assertEqual(payload["receipts"]["foreign_lines"], 0)
        self.assertFalse([f for f in payload["flags"] if f.startswith("match-corrupt")])

    def test_a_receipted_library_change_is_not_undone(self):
        root = self._replica_root("a")
        baseline_digest = _sha_of(self.live_path)
        self.live_path.write_bytes(b"reviewed new bytes")
        ledger = self._ledger(baseline_digest, _sha_of(self.live_path))
        request = self.tmp / "request.json"
        argv = ["--replica", f"a={root}", "--restore", "1:EPUB"]
        argv += ["--restore-request", str(request)]
        code, payload = self._reconcile(*argv, "--receipts", str(ledger))
        self.assertEqual(code, 1)
        self.assertIn(
            "a receipt records the library's change",
            payload["restore_request"]["refused"][0],
        )
        self.assertFalse(request.exists())
        # Without the ledger the request says that receipts were not checked.
        self._reconcile(*argv)
        written = json.loads(request.read_text(encoding="utf-8"))
        self.assertFalse(written["receipts_checked"])

    def test_without_the_flag_every_change_stays_unexpected(self):
        root, _digest = self._changed_replica()
        code, payload = self._reconcile("--replica", f"a={root}")
        self.assertEqual(code, 1)
        self.assertEqual(payload["counts"]["unexpected_change"], 1)
        self.assertIsNone(payload["receipts"])

    def test_missing_ledger_refuses(self):
        root, _digest = self._changed_replica()
        code, out, err = self.run_verb(
            [
                "reconcile",
                "--replica",
                f"a={root}",
                "--receipts",
                str(self.tmp / "absent.jsonl"),
            ],
            capabilities=("read",),
        )
        self.assertEqual(code, 2)
        self.assertIn("--receipts", err)

    def test_planned_provenance_never_links(self):
        root, new_digest = self._changed_replica()
        baseline_digest = _sha_of(self.live_path)
        ledger = self._ledger(baseline_digest, new_digest, new_provenance="planned")
        code, payload = self._reconcile(
            "--replica", f"a={root}", "--receipts", str(ledger)
        )
        self.assertEqual(code, 1)
        self.assertEqual(payload["counts"]["unexpected_change"], 1)

    def test_unlinked_chain_stays_unexpected(self):
        root, new_digest = self._changed_replica()
        baseline_digest = _sha_of(self.live_path)
        ledger = self._ledger(baseline_digest, new_digest, chain=False)
        code, payload = self._reconcile(
            "--replica", f"a={root}", "--receipts", str(ledger)
        )
        self.assertEqual(code, 1)
        self.assertEqual(payload["counts"]["unexpected_change"], 1)

    def test_torn_ledger_line_flags_and_never_links(self):
        root, new_digest = self._changed_replica()
        baseline_digest = _sha_of(self.live_path)
        ledger = self._ledger(baseline_digest, new_digest)
        with ledger.open("ab") as handle:
            handle.write(b'{"schema_version": 1, "event_id": "torn"')
        code, payload = self._reconcile(
            "--replica", f"a={root}", "--receipts", str(ledger)
        )
        self.assertEqual(code, 0, json.dumps(payload["flags"]))
        self.assertTrue(any("torn ledger line" in f for f in payload["flags"]))

    def test_foreign_library_receipts_never_link(self):
        root, new_digest = self._changed_replica()
        ledger = self._ledger(
            _sha_of(self.live_path), new_digest, library_uuid="another-library"
        )
        code, payload = self._reconcile(
            "--replica", f"a={root}", "--receipts", str(ledger)
        )
        self.assertEqual(code, 1)
        self.assertEqual(payload["counts"]["unexpected_change"], 1)
        self.assertEqual(payload["counts"]["expected_change"], 0)
        self.assertEqual(payload["receipts"]["foreign_lines"], 2)
        self.assertTrue(any("foreign-library" in f for f in payload["flags"]))

    def test_a_failed_receipt_never_links(self):
        root, new_digest = self._changed_replica()
        ledger = self._ledger(_sha_of(self.live_path), new_digest, outcome="failed")
        code, payload = self._reconcile(
            "--replica", f"a={root}", "--receipts", str(ledger)
        )
        self.assertEqual(code, 1)
        self.assertEqual(payload["counts"]["unexpected_change"], 1)
        self.assertEqual(payload["counts"]["expected_change"], 0)

    def test_a_matching_corrupt_pair_still_flags_beside_a_receipt(self):
        reviewed = b"reviewed new bytes"
        root_r = self._replica_root("r", payload=reviewed)
        corrupt = b"corrupt identical bytes"
        root_a = self._replica_root("a", payload=corrupt)
        root_b = self._replica_root("b", payload=corrupt)
        ledger = self._ledger(
            _sha_of(self.live_path), hashlib.sha256(reviewed).hexdigest()
        )
        code, payload = self._reconcile(
            "--replica",
            f"r={root_r}",
            "--replica",
            f"a={root_a}",
            "--replica",
            f"b={root_b}",
            "--receipts",
            str(ledger),
        )
        self.assertEqual(code, 1)
        self.assertEqual(payload["counts"]["expected_change"], 1)
        self.assertEqual(payload["counts"]["unexpected_change"], 2)
        flag = next(f for f in payload["flags"] if f.startswith("match-corrupt"))
        self.assertIn("(a, b)", flag)


def _sha_of(path: Path) -> str:
    import hashlib

    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


if __name__ == "__main__":
    unittest.main()


def _sha_of(path: Path) -> str:
    import hashlib

    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


if __name__ == "__main__":
    unittest.main()


class TestAuditedScanEfficiency(PluginTestCase):
    """#224: one open per EPUB, skip dedup, and the stat race."""

    PLUGIN_NAME = PLUGIN_DIR_NAME

    def test_an_epub_is_opened_once_per_scan(self):
        opens = []
        real_open = zipfile.ZipFile

        class CountingZipFile(real_open):
            def __init__(self, *args, **kwargs):
                opens.append(args)
                super().__init__(*args, **kwargs)

        _install_format(
            self.scratch,
            1,
            "EPUB",
            writer=lambda p: write_epub_fixture(p, "healthy"),
        )
        with mock.patch("zipfile.ZipFile", CountingZipFile):
            code, out, err = self.run_verb(["scan"], capabilities=("read",))
        self.assertEqual(code, 0, err or out)
        self.assertEqual(len(opens), 1, f"the EPUB was opened {len(opens)} times")

    def test_a_missing_validator_is_reported_once(self):
        _install_format(self.scratch, 1, "PDF", _healthy_pdf_bytes())
        _install_format(self.scratch, 2, "PDF", _healthy_pdf_bytes())
        # pdfinfo is present on some machines; hide every validator so the
        # skip is deterministic, then count.
        with mock.patch("shutil.which", return_value=None):
            code, out, err = self.run_verb(
                ["scan", "--deep", "--format", "json"], capabilities=("read",)
            )
        self.assertEqual(code, 0, err or out)
        skipped = json.loads(out)["validators_skipped"]
        self.assertEqual(skipped, ["pdfinfo not on PATH"])

    def test_a_file_unlinked_mid_scan_is_missing_not_fatal(self):
        # A file unlinked between is_file() and the size read is a MISSING
        # defect, not a whole-sweep exit 2 (#224).
        epub = _install_format(
            self.scratch,
            1,
            "EPUB",
            writer=lambda p: write_epub_fixture(p, "healthy"),
        )
        pdf = _install_format(self.scratch, 2, "PDF", _healthy_pdf_bytes())
        real_stat = Path.stat
        stats = {"count": 0}

        def racing_stat(self, *args, **kwargs):
            result = real_stat(self, *args, **kwargs)
            if self == epub:
                # The sweep stats twice (is_file caches the first); the
                # file vanishes before the size read.
                stats["count"] += 1
                if stats["count"] >= 2:
                    epub.unlink()
            return result

        with mock.patch.object(Path, "stat", racing_stat):
            code, out, err = self.run_verb(
                ["scan", "--format", "json"], capabilities=("read",)
            )
        payload = json.loads(out)
        self.assertEqual(code, 1)
        self.assertIn(
            ("MISSING", "no file on disk"),
            [(d["check"], d["detail"]) for d in payload["defects"]],
        )
        self.assertTrue(pdf.is_file())


if __name__ == "__main__":
    unittest.main()


class TestAuditedMagicCoverage(PluginTestCase):
    """#223: DjVu magic and quiet mode."""

    PLUGIN_NAME = PLUGIN_DIR_NAME

    def test_a_djvu_file_gets_its_magic_check(self):
        _install_format(self.scratch, 1, "DJVU", b"AT&TFORM\x00\x00\x00\x30DJVM")
        _install_format(self.scratch, 2, "DJVU", b"not a djvu at all, just text")
        code, out, err = self.run_verb(
            ["scan", "--format", "json"], capabilities=("read",)
        )
        payload = json.loads(out)
        self.assertEqual(code, 1)
        checks = {(d["book_id"], d["check"]) for d in payload["defects"]}
        self.assertNotIn((1, "MAGIC"), checks)
        self.assertIn((2, "MAGIC"), checks)

    def test_quiet_scan_suppresses_detail_but_keeps_the_exit_code(self):
        _install_format(self.scratch, 1, "PDF", b"not a pdf at all, just text")
        code, out, err = self.run_verb(["scan", "--quiet"], capabilities=("read",))
        self.assertEqual(code, 1)
        self.assertEqual(out, "")
