"""Series previews and writes through the host over scratch books."""

import json
import shutil
from unittest import skipUnless

from tests._harness import PluginTestCase, verify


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

        from tests._harness import db_connect

        with db_connect(self.scratch) as connection:
            connection.execute("ALTER TABLE custom_columns ADD editable BOOL DEFAULT 1")
            connection.execute(
                "ALTER TABLE custom_columns ADD display TEXT DEFAULT '{}'"
            )
            connection.execute(
                "ALTER TABLE custom_columns ADD normalized BOOL DEFAULT 0"
            )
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
