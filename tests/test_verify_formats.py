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


class ReconcileReceiptTests(ReconcileTests):
    """The #304 receipt-linked EXPECTED-CHANGE slice: a replica whose
    changed bytes a receipt records (measured provenance, predecessor
    chain reaching the baseline digest) classifies expected instead of
    a defect; everything else stays unexpected."""

    def _book_uuid(self) -> str:
        with db_connect(self.scratch) as conn:
            return conn.execute("SELECT uuid FROM books WHERE id = 1").fetchone()[0]

    def _ledger(
        self,
        baseline_digest: str,
        new_digest: str,
        *,
        new_provenance: str = "derived",
        chain: bool = True,
    ) -> Path:
        from cquarry.preservation import EventObject, PreservationStore, make_receipt

        uuid = self._book_uuid()
        store = PreservationStore(str(self.tmp / "receipts.jsonl"))
        first = make_receipt(
            library_uuid="scratch-lib",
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
            library_uuid="scratch-lib",
            record_uuid=uuid,
            action="repair",
            outcome="completed",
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
            library_uuid="scratch-lib",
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
            library_uuid="scratch-lib",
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


def _sha_of(path: Path) -> str:
    import hashlib

    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


if __name__ == "__main__":
    unittest.main()
