"""Series previews and writes through the host over scratch books."""

import io
import json
import shutil
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from unittest import TestCase, mock, skipUnless

from manage_series import plugin
from tests._harness import (
    PluginTestCase,
    db_connect,
    ensure_custom_column_schema,
    verify,
)


class TestManageSeries(PluginTestCase):
    PLUGIN_NAME = "manage_series"

    def test_install_probe_runs_on_the_host_scratch_library(self):
        report, _, _ = verify(self.plugin_dir(), scratch_root=self.tmp / "verify")
        self.assertTrue(report.ok, report.text("Manage Series verify"))

    def test_existing_and_empty_books_keep_the_planned_order(self):
        plan = self.tmp / "plan.json"
        plan.write_text(
            json.dumps(
                [
                    {"id": 2, "lock": 3, "title": "Renamed"},
                    {"title": "Empty slot", "authors": ["Example"], "indent": 1},
                    {"id": 1, "indent": 0},
                ]
            ),
            encoding="utf-8",
        )
        args = [
            "renumber",
            "--plan",
            str(plan),
            "--series",
            "Cycle",
            "--format",
            "json",
        ]
        rc, out, err = self.run_verb(args)
        self.assertEqual(rc, 0, err)
        self.assertEqual(
            [row["index"] for row in json.loads(out)["books"]], [3, 3.1, 4]
        )
        with self.make_context() as context:
            self.assertNotIn(
                "Empty slot", [book["title"] for book in context.db.get_all_books()]
            )
        rc, out, err = self.run_verb(args, apply=True)
        self.assertEqual(rc, 0, out + err)
        self.assertEqual(json.loads(out)["series"], "Cycle")
        with self.make_context() as context:
            books = {row["title"]: row for row in context.db.get_all_books()}
            self.assertEqual(books["Renamed"]["series_index"], 3)
            self.assertEqual(books["Empty slot"]["series_index"], 3.1)
            self.assertEqual(books["Empty slot"]["formats"], [])
            self.assertEqual(books["Scratch One"]["series_index"], 4)

    def test_index_only_renumber_moves_indices_through_the_seam(self):
        # Books already in the target series move indices only, riding
        # plan_set_series_index instead of re-setting the whole series.
        with db_connect(self.scratch) as conn:
            conn.execute("INSERT INTO series (name) VALUES ('Cycle')")
            sid = conn.execute("SELECT id FROM series WHERE name = 'Cycle'").fetchone()[
                0
            ]
            for bid, idx in ((1, 1.0), (2, 2.0)):
                conn.execute(
                    "INSERT INTO books_series_link (book, series) VALUES (?, ?)",
                    (bid, sid),
                )
                conn.execute(
                    "UPDATE books SET series_index = ? WHERE id = ?", (idx, bid)
                )
        plan = self.tmp / "plan-idx.json"
        plan.write_text(
            json.dumps([{"id": 1, "indent": 0}, {"id": 2, "indent": 0}]),
            encoding="utf-8",
        )
        args = [
            "renumber",
            "--plan",
            str(plan),
            "--series",
            "Cycle",
            "--start",
            "3",
            "--format",
            "json",
        ]
        rc, out, err = self.run_verb(args)
        self.assertEqual(rc, 0, err)
        self.assertEqual(
            [(row["id"], row["index"]) for row in json.loads(out)["books"]],
            [(1, 3), (2, 4)],
        )
        rc, out, err = self.run_verb(args, apply=True)
        self.assertEqual(rc, 0, out + err)
        with self.make_context() as context:
            books = {row["title"]: row for row in context.db.get_all_books()}
            self.assertEqual(books["Scratch One"]["series"], "Cycle")
            self.assertEqual(books["Scratch One"]["series_index"], 3)
            self.assertEqual(books["Scratch Two"]["series_index"], 4)

    def test_noop_renumber_leaves_the_library_and_backups_untouched(self):
        with db_connect(self.scratch) as conn:
            conn.execute("INSERT INTO series (id, name) VALUES (17, 'Cycle')")
            conn.execute("INSERT INTO books_series_link (book, series) VALUES (1, 17)")
            conn.execute("UPDATE books SET series_index=2 WHERE id=1")
        original = self.scratch.read_bytes()
        rc, out, err = self.run_verb(
            [
                "renumber",
                "--ids",
                "1",
                "--series",
                "Cycle",
                "--start",
                "2",
                "--format",
                "json",
            ],
            apply=True,
        )
        self.assertEqual(rc, 0, out + err)
        self.assertEqual(self.scratch.read_bytes(), original)
        self.assertFalse(list(self.backup_dir.rglob("*.db")))

    def test_search_orders_only_selected_books(self):
        rc, out, err = self.run_verb(
            [
                "renumber",
                "--search",
                'title:"=Scratch Two"',
                "--series",
                "New cycle",
                "--order",
                "pubdate",
                "--start",
                "5",
                "--format",
                "json",
            ]
        )
        self.assertEqual(rc, 0, out + err)
        self.assertEqual(
            [(row["id"], row["index"]) for row in json.loads(out)["books"]], [(2, 5)]
        )

    def test_invalid_plan_row_is_a_usage_error(self):
        plan = self.tmp / "bad-plan.json"
        plan.write_text('[{"id": 1, "typo": 2}]', encoding="utf-8")
        rc, _, err = self.run_verb(
            ["renumber", "--plan", str(plan), "--series", "Cycle"]
        )
        self.assertEqual(rc, 2)
        self.assertIn("invalid plan row", err)

    def test_conflict_is_reported_without_apply(self):
        plan = self.tmp / "plan.json"
        plan.write_text(
            '[{"id": 1, "lock": 5}, {"id": 2, "lock": 4}]', encoding="utf-8"
        )
        rc, out, err = self.run_verb(
            [
                "renumber",
                "--plan",
                str(plan),
                "--series",
                "Conflict",
                "--format",
                "json",
            ],
            apply=True,
        )
        self.assertEqual(rc, 1, err)
        self.assertFalse(json.loads(out)["books"][1]["valid"])
        self.assertFalse(list(self.backup_dir.iterdir()))

    def test_custom_series_uses_its_own_name_and_index(self):
        from cquarry.write import WritableCalibreDB

        ensure_custom_column_schema(self.scratch)
        with WritableCalibreDB(str(self.scratch)) as writer:
            writer.create_custom_column(
                "cycle", "Cycle", "series", is_multiple=False, editable=True
            )
            writer.set_custom_column(1, "cycle", "Original cycle")
            writer.set_custom_series_index(1, "cycle", 7.25)
        plan = self.tmp / "custom-plan.json"
        plan.write_text(
            '[{"id":1,"lock":"original"},{"id":2,"indent":2}]', encoding="utf-8"
        )
        rc, out, err = self.run_verb(
            [
                "renumber",
                "--plan",
                str(plan),
                "--column",
                "cycle",
                "--series",
                "New cycle",
                "--format",
                "json",
            ],
            apply=True,
        )
        self.assertEqual(rc, 0, out + err)
        self.assertEqual(
            [row["index"] for row in json.loads(out)["books"]], [7.25, 7.26]
        )
        with self.make_context() as context:
            self.assertEqual(context.db.field(1, "#cycle"), "New cycle")
            self.assertEqual(context.db.field(1, "#cycle_index"), 7.25)
            self.assertEqual(context.db.field(2, "#cycle_index"), 7.26)
            self.assertFalse(context.db.get_book(1)["series"])

    @skipUnless(shutil.which("calibre-debug"), "Calibre CLI is unavailable")
    def test_title_order_uses_the_installed_calibre(self):
        rc, out, err = self.run_verb(
            [
                "renumber",
                "--ids",
                "2,1",
                "--series",
                "Cycle",
                "--order",
                "title",
                "--format",
                "json",
            ]
        )
        self.assertEqual(rc, 0, out + err)
        self.assertEqual([row["id"] for row in json.loads(out)["books"]], [1, 2])


class TestSeriesPlanning(TestCase):
    def test_outdent_advances_to_next_boundary(self):
        for start, indent, expected in [
            (2, 0, 3),
            (4, 0, 5),
            (2.3, 0, 3),
            (1.2, 1, 1.3),
            (1.25, 1, 1.3),
        ]:
            with self.subTest(start=start):
                rows = [
                    {"indent": indent + 1, "lock": start},
                    {"indent": indent, "lock": None},
                ]
                plugin._assign(rows, 1)
                self.assertEqual(rows[1]["index"], expected)
                self.assertTrue(rows[1]["valid"])

    def test_first_index(self):
        for original, options, expected in [
            (0, [], 0),
            (1.5, [], 1.5),
            (2.37, [], 2.37),
            (1.5, ["--start", "3"], 3.1),
        ]:
            with self.subTest(original=original, options=options):
                context = mock.Mock(dry_run=True)
                context.db.get_all_books.return_value = [
                    dict(id=1, title="First", series="Cycle", series_index=original)
                ]
                with redirect_stdout(io.StringIO()) as output:
                    rc = plugin.renumber(
                        context, ["--ids", "1", "--format", "json", *options]
                    )
                self.assertEqual(rc, 0)
                self.assertEqual(
                    json.loads(output.getvalue())["books"][0]["index"], expected
                )

    @mock.patch("shutil.which", return_value="calibre-debug")
    def test_title_order_ignores_console_noise(self, which):
        def worker(command, **kwargs):
            Path(kwargs["env"]["CALIBRE_CONFIG_DIRECTORY"], "order.json").write_text(
                "[1, 0]", encoding="utf-8"
            )
            return mock.Mock(returncode=0, stdout="startup warning")

        rows = [{"title": "Z"}, {"title": "A"}]
        with mock.patch("subprocess.run", side_effect=worker):
            self.assertEqual(plugin._ordered(rows, "title"), rows[::-1])

    @mock.patch("shutil.which", return_value="calibre-debug")
    def test_title_order_reports_worker_failure(self, which):
        result = mock.Mock(returncode=1, stderr="  ICU unavailable\n", stdout="")
        with mock.patch("subprocess.run", return_value=result):
            with self.assertRaisesRegex(ValueError, "ICU unavailable"):
                plugin._ordered([{"title": "A"}], "title")

    @mock.patch("shutil.which", return_value="calibre-debug")
    def test_title_order_reports_stdout_errors_too(self, which):
        # #165.3: calibre-debug can write the real error on stdout only.
        result = mock.Mock(returncode=1, stderr="", stdout="  no ICU\n")
        with mock.patch("subprocess.run", return_value=result):
            with self.assertRaisesRegex(ValueError, "no ICU"):
                plugin._ordered([{"title": "A"}], "title")


class TestIssue165VerbContracts(PluginTestCase):
    PLUGIN_NAME = "manage_series"

    def test_json_directory_and_plan_collision_refuse(self):
        # #165.2: a directory destination or a non-directory parent
        # refuses before anything runs; --json and --plan still collide.
        plan = self.tmp / "plan.json"
        plan.write_text("[]", encoding="utf-8")
        rc, out, err = self.run_verb(
            ["renumber", "--plan", str(plan), "--json", str(self.tmp)]
        )
        self.assertEqual(rc, 2, out + err)
        self.assertIn("directory", err)
        rc, out, err = self.run_verb(
            ["renumber", "--plan", str(plan), "--json", str(plan)]
        )
        self.assertEqual(rc, 2, out + err)
        self.assertIn("different paths", err)

    def test_failed_apply_publishes_no_report(self):
        # #165.1: under --apply, the JSON surfaces wait until the write
        # gate succeeds; a failed apply publishes nothing at all.
        plan = self.tmp / "plan.json"
        plan.write_text(
            json.dumps([{"id": 1, "lock": 1, "title": "One"}]),
            encoding="utf-8",
        )
        out_path = self.tmp / "out.json"
        args = [
            "renumber",
            "--plan",
            str(plan),
            "--series",
            "Cycle",
            "--format",
            "json",
            "--json",
            str(out_path),
        ]
        from cquarry_cli.plugins.gates import WriteGate

        with mock.patch.object(WriteGate, "apply", return_value=1):
            rc, out, err = self.run_verb(args, apply=True)
        self.assertEqual(rc, 1, out + err)
        self.assertEqual(out, "", "stdout JSON published despite a failed apply")
        self.assertFalse(
            out_path.exists(), "--json FILE written despite a failed apply"
        )


if __name__ == "__main__":
    unittest.main()
