"""Rule files, and their preview compared with what the engine really stores."""

import json
import os
import random
import tempfile
import unittest
from pathlib import Path

from tag_mapper import rules as rule_module
from tests._harness import PluginTestCase, db_connect, verify

# Set to another "FIRST-LAST" range to search more random cases.
FIRST, _, LAST = os.environ.get("TAG_MAPPER_SEEDS", "0-60").partition("-")


def rule(field, pattern, action, value=None, match="exact"):
    """One [[rule]] table; JSON strings are valid TOML strings."""
    row = {"field": field, "match": match, "pattern": pattern, "action": action}
    if value is not None:
        row["value"] = value
    lines = [f"{key} = {json.dumps(text)}" for key, text in row.items()]
    return "\n".join(["[[rule]]", *lines, ""])


class TestRuleFiles(unittest.TestCase):
    def load(self, *tables):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "rules.toml"
            path.write_text("\n".join(tables), encoding="utf-8")
            return rule_module.load(path)

    def outcome(self, value, *tables):
        rules, problems = self.load(*tables)
        self.assertEqual(problems, [])
        return rule_module.transform(rules, value)[0]

    def test_problems_are_named(self):
        for expected, *tables in (
            ("Expected", "[[rule"),
            ("needs [[rule]] tables", "other = 1"),
            ("needs [[rule]] tables", ""),
            ("rule 1: needs action", '[[rule]]\nfield = "tags"\npattern = "x"'),
            ("rule 1: unknown key colour", rule("tags", "x", "drop") + 'colour = "r"'),
            ("rule 1: value must be a string", '[[rule]]\nvalue = 3\nfield = "tags"'),
            (
                "rule 2: unknown field",
                rule("tags", "x", "drop"),
                rule("title", "x", "drop"),
            ),
            ("rule 1: unknown match", rule("tags", "x", "drop", match="glob")),
            ("rule 1: unknown action", rule("tags", "x", "merge", "y")),
            ("rule 1: replace needs a value", rule("tags", "x", "replace")),
            ("rule 1: drop takes no value", rule("tags", "x", "drop", "y")),
            ("rule 1: value must not be blank", rule("tags", "x", "replace", " ")),
            ("rule 1: pattern must not be blank", rule("tags", " ", "drop")),
            ("rule 1: split needs a field", rule("series", "x", "split", ",")),
            ("rule 1: add needs a field", rule("publishers", "x", "add", "y")),
            ("invalid regular", rule("tags", "(", "drop", match="regex")),
            ("invalid regular", rule("tags", "(a)", "replace", r"\2", match="regex")),
            (
                "rules 1 and 2 both handle",
                rule("tags", "x", "drop"),
                rule("tags", "X", "replace", "y"),
            ),
            (
                "rules 1, 2 form a cycle",
                rule("tags", "a", "replace", "b"),
                rule("tags", "B", "replace", "A"),
            ),
            # Rule 1 has already run when rule 2 produces its pattern.
            (
                "which rule 1 would change again",
                rule("tags", "b", "replace", "c"),
                rule("tags", "a", "replace", "b"),
            ),
            (
                "which rule 1 would change again",
                rule("tags", "SF", "replace", "SF.New", match="prefix"),
            ),
            (
                "which rule 1 would change again",
                rule("tags", "b", "drop"),
                rule("tags", "a", "replace", "b"),
            ),
            ("contains ','", rule("tags", "a", "replace", "b, c")),
            ("contains '&'", rule("authors", "a", "replace", "b & c")),
        ):
            with self.subTest(expected=expected, tables=tables):
                _, problems = self.load(*tables)
                self.assertTrue(problems)
                self.assertIn(expected, "\n".join(problems))

    def test_every_problem_is_reported_at_once(self):
        _, problems = self.load(
            rule("title", "x", "drop"), rule("tags", "x", "drop", "y")
        )
        self.assertEqual(len(problems), 2)

    def test_actions(self):
        for value, expected, *tables in (
            (
                "SCI-FI",
                ["Fiction.SciFi"],
                rule("tags", "sci-fi", "replace", "Fiction.SciFi"),
            ),
            (
                "hist.rome",
                ["History.rome"],
                rule("tags", "Hist.", "replace", "History.", "prefix"),
            ),
            (
                "Tor Books, Inc.",
                ["Tor"],
                rule("publishers", r"^(\w+) books.*", "replace", r"\1", "regex"),
            ),
            (
                "War / Peace/ war",
                ["War", "Peace"],
                rule("tags", "/", "split", "/", "regex"),
            ),
            ("General", [], rule("tags", "general", "drop")),
            ("Dune", ["Dune", "Arrakis"], rule("tags", "dune", "add", "Arrakis")),
            ("Other", ["Other"], rule("tags", "general", "drop")),
            # Later rules see the parts an earlier one made.
            (
                "a/b",
                ["B2"],
                rule("tags", "/", "split", "/", "regex"),
                rule("tags", "a", "drop"),
                rule("tags", "b", "replace", "B2"),
            ),
        ):
            with self.subTest(value=value):
                self.assertEqual(self.outcome(value, *tables), expected)

    def test_a_replacement_that_leaves_nothing_is_refused(self):
        rules, _ = self.load(rule("tags", "^x+$", "replace", "", match="regex"))
        with self.assertRaisesRegex(rule_module.RuleError, 'use action = "drop"'):
            rule_module.transform(rules, "xx")


class TestTagMapper(PluginTestCase):
    PLUGIN_NAME = "tag_mapper"
    CLEAR_SCRATCH = True

    def setUp(self):
        super().setUp()
        self.rules = self.tmp / "rules.toml"

    def library(self, books, *, columns=()):
        from cquarry.write import WritableCalibreDB

        with WritableCalibreDB(self.scratch) as db:
            for label, options in columns:
                db.create_custom_column(label, label.title(), "text", **options)
        with WritableCalibreDB(self.scratch) as db, db.batch():
            ids = []
            for number, book in enumerate(books):
                custom = {k: v for k, v in book.items() if k.startswith("#")}
                plain = {k: v for k, v in book.items() if not k.startswith("#")}
                authors = plain.pop("authors", ["Someone"])
                series = plain.pop("series", None)
                tags = plain.pop("tags", [])
                publisher = plain.pop("publisher", None)
                book_id = db.add_book(f"Book {number}", authors)
                db.set_tags(book_id, tags)
                if publisher:
                    db.set_publisher(book_id, publisher)
                if series:
                    db.set_series(book_id, *series)
                for label, value in custom.items():
                    db.set_custom_column(book_id, label, value)
                ids.append(book_id)
        return ids

    def state(self, columns=()):
        with self.make_context() as context:
            return {
                book["id"]: {
                    "tags": sorted(book["tags"]),
                    "authors": [name.replace("|", ",") for name in book["authors"]],
                    "publishers": [book["publisher"]] if book["publisher"] else [],
                    "series": [book["series"]] if book["series"] else [],
                    "index": book["series_index"] if book["series"] else None,
                    **{
                        label: self._listed(context.db.field(book["id"], label))
                        for label in columns
                    },
                }
                for book in context.db.get_all_books()
            }

    @staticmethod
    def _listed(value):
        if not value:
            return []
        return [value] if isinstance(value, str) else sorted(value)

    def map(self, *argv, apply=False):
        rc, out, err = self.run_verb(
            ["apply", "--rules", str(self.rules), *argv, "--format", "json"],
            apply=apply,
        )
        return rc, json.loads(out) if out else None, err

    def write_rules(self, *tables):
        self.rules.write_text("\n".join(tables), encoding="utf-8")

    def test_example_is_valid_and_the_probe_passes(self):
        rc, out, _ = self.run_verb(["example"])
        self.assertEqual(rc, 0)
        self.rules.write_text(out, encoding="utf-8")
        rc, out, err = self.run_verb(["validate", "--rules", str(self.rules)])
        self.assertEqual((rc, err), (0, ""))
        self.assertIn("5 valid rule(s) for publishers, tags", out)
        report, _, _ = verify(self.plugin_dir(), scratch_root=self.tmp / "verify")
        self.assertTrue(report.ok, report.text("Tag Mapper verify"))

    def test_preview_writes_nothing_and_apply_is_repeatable(self):
        one, two, three = self.library(
            [
                {"tags": ["sci-fi", "General"], "publisher": "Tor Books"},
                {"tags": ["Science Fiction"], "publisher": "Tor"},
                {"tags": ["Poetry"]},
            ]
        )
        self.write_rules(
            rule("tags", "sci-fi", "replace", "Fiction.SciFi"),
            rule("tags", "Science Fiction", "replace", "Fiction.SciFi"),
            rule("tags", "General", "drop"),
            rule("publishers", "Tor Books", "replace", "Tor"),
        )
        before = self.state()
        rc, preview, err = self.map()
        self.assertEqual(rc, 0, err)
        self.assertEqual(self.state(), before)
        self.assertFalse(preview["applied"])
        self.assertEqual(preview["counts"], {"selected": 3, "books": 2, "changes": 3})
        first = preview["changes"][0]
        self.assertEqual((first["id"], first["field"]), (one, "tags"))
        self.assertEqual(first["after"], ["Fiction.SciFi"])
        self.assertEqual(first["rules"], [1, 3])
        self.assertIn({"from": "General", "to": []}, first["steps"])

        rc, report, err = self.map(apply=True)
        self.assertEqual(rc, 0, err)
        self.assertEqual(report["changes"], preview["changes"])
        after = self.state()
        self.assertEqual(after[one]["tags"], ["Fiction.SciFi"])
        self.assertEqual(after[two]["tags"], ["Fiction.SciFi"])
        self.assertEqual(after[one]["publishers"], ["Tor"])
        self.assertEqual(after[three], before[three])
        rc, report, _ = self.map(apply=True)
        self.assertEqual((rc, report["changes"], report["applied"]), (0, [], False))

    def test_joining_an_existing_series_keeps_the_book_numbers(self):
        self.library(
            [
                {"series": ("The Wheel of Time", 1.0)},
                {"series": ("Wheel of Time", 2.0)},
                {"series": ("Wheel of Time", 3.5)},
            ]
        )
        self.write_rules(
            rule("series", "Wheel of Time", "replace", "The Wheel of Time")
        )
        rc, _, err = self.map(apply=True)
        self.assertEqual(rc, 0, err)
        rows = list(self.state().values())
        self.assertEqual({row["series"][0] for row in rows}, {"The Wheel of Time"})
        self.assertEqual([row["index"] for row in rows], [1.0, 2.0, 3.5])

    def test_author_order_survives_a_merge(self):
        (book,) = self.library([{"authors": ["J Smith", "Ann Lee", "John Smith"]}])
        self.write_rules(rule("authors", "J Smith", "replace", "John Smith"))
        rc, report, err = self.map(apply=True)
        self.assertEqual(rc, 0, err)
        self.assertEqual(report["changes"][0]["after"], ["John Smith", "Ann Lee"])
        self.assertEqual(self.state()[book]["authors"], ["John Smith", "Ann Lee"])

    def test_adding_a_present_value_changes_nothing(self):
        self.library(
            [
                {"authors": ["Ann", "Bob", "Cy"], "tags": ["a", "m", "z"]},
                {"authors": ["Ann", "Bob"], "tags": ["a", "m"]},
            ]
        )
        self.write_rules(
            rule("authors", "Ann", "add", "cy"), rule("tags", "a", "add", "Z")
        )
        rc, report, err = self.map(apply=True)
        self.assertEqual(rc, 0, err)
        self.assertEqual(
            [change["after"] for change in report["changes"]],
            [["Ann", "Bob", "Cy"], ["a", "m", "z"]],
        )
        only = max(self.state())
        self.assertEqual({change["id"] for change in report["changes"]}, {only})

    def test_a_comma_inside_an_author_name(self):
        one, two = self.library(
            [{"authors": ["Herbert, Frank"]}, {"authors": ["Frank Herbert"]}]
        )
        self.write_rules(rule("authors", "Herbert, Frank", "replace", "Frank Herbert"))
        rc, out, err = self.run_verb(
            ["apply", "--rules", str(self.rules), "--quiet"], apply=True
        )
        self.assertEqual(rc, 0, err)
        self.assertEqual(out, "1 change(s) in 1 of 2 book(s) written\n")
        state = self.state()
        self.assertEqual(state[one]["authors"], ["Frank Herbert"])
        self.write_rules(rule("authors", "Frank Herbert", "replace", "Herbert, Frank"))
        rc, _, err = self.map("--ids", str(two), apply=True)
        self.assertEqual(rc, 0, err)
        state = self.state()
        self.assertEqual(state[two]["authors"], ["Herbert, Frank"])
        self.assertEqual(self.map("--ids", str(two))[1]["changes"], [])

    def test_the_last_author_cannot_be_dropped(self):
        self.library([{"authors": ["Unknown Person"]}])
        self.write_rules(rule("authors", "Unknown Person", "drop"))
        rc, _, err = self.map(apply=True)
        self.assertEqual(rc, 2)
        self.assertIn("without an author", err)

    def test_scope_never_touches_other_books(self):
        one, two = self.library([{"tags": ["sci-fi"]}, {"tags": ["sci-fi"]}])
        self.write_rules(rule("tags", "sci-fi", "replace", "Fiction.SciFi"))
        rc, report, err = self.map("--ids", str(one), apply=True)
        self.assertEqual(rc, 0, err)
        self.assertEqual(report["counts"]["selected"], 1)
        state = self.state()
        self.assertEqual(state[one]["tags"], ["Fiction.SciFi"])
        self.assertEqual(state[two]["tags"], ["sci-fi"])

    def test_capitals_are_shared_by_every_book(self):
        one, two = self.library([{"tags": ["sci-fi"]}, {"tags": ["sci-fi", "Old"]}])
        self.write_rules(
            rule("tags", "sci-fi", "replace", "Sci-Fi"),
            rule("tags", "Old", "replace", "Sci-Fi"),
        )
        rc, report, err = self.map("--ids", str(one), apply=True)
        self.assertEqual((rc, report["changes"]), (0, []), err)
        self.assertIn("1 book(s) outside the selection", report["notes"][0])
        self.assertEqual(self.state()[one]["tags"], ["sci-fi"])
        rc, _, err = self.map(apply=True)
        self.assertEqual(rc, 0, err)
        state = self.state()
        self.assertEqual((state[one]["tags"], state[two]["tags"]), (["Sci-Fi"],) * 2)

    def test_an_existing_spelling_wins(self):
        one, _ = self.library([{"tags": ["SF"]}, {"tags": ["science fiction"]}])
        self.write_rules(rule("tags", "SF", "replace", "Science Fiction"))
        rc, report, _ = self.map(apply=True)
        self.assertEqual(rc, 0)
        self.assertEqual(report["changes"][0]["after"], ["science fiction"])
        self.assertEqual(self.state()[one]["tags"], ["science fiction"])

    def test_custom_columns(self):
        columns = [
            ("moods", {"is_multiple": True}),
            ("shelf", {}),
            ("fixed", {"editable": False}),
        ]
        (book,) = self.library(
            [{"#moods": ["dark/grim", "x"], "#shelf": "Tbr"}], columns=columns
        )
        self.write_rules(
            rule("#moods", "/", "split", "/", match="regex"),
            rule("#moods", "x", "drop"),
            rule("#shelf", "tbr", "replace", "To read"),
        )
        rc, _, err = self.map(apply=True)
        self.assertEqual(rc, 0, err)
        state = self.state(["#moods", "#shelf"])[book]
        self.assertEqual(state["#moods"], ["dark", "grim"])
        self.assertEqual(state["#shelf"], ["To read"])
        for expected, table in (
            ("#fixed is not an editable", rule("#fixed", "x", "drop")),
            ("#nope is not an editable", rule("#nope", "x", "drop")),
            ("several values, not #shelf", rule("#shelf", "x", "add", "y")),
        ):
            self.write_rules(table)
            rc, _, err = self.run_verb(["validate", "--rules", str(self.rules)])
            self.assertEqual(rc, 2)
            self.assertIn(expected, err)

    def test_a_regex_that_never_settles_is_refused_before_writing(self):
        self.library([{"tags": ["ab"]}])
        self.write_rules(rule("tags", "^a", "replace", "aa", match="regex"))
        rc, _, err = self.map(apply=True)
        self.assertEqual(rc, 2)
        self.assertIn("would change again", err)
        self.assertEqual(list(self.backup_dir.iterdir()), [])

    def test_field_filter_text_output_and_usage_errors(self):
        self.library([{"tags": ["a"], "publisher": "P"}])
        self.write_rules(
            rule("tags", "a", "replace", "b"), rule("publishers", "P", "drop")
        )
        base = ["apply", "--rules", str(self.rules)]
        rc, out, _ = self.run_verb([*base, "--field", "publishers"])
        self.assertEqual(rc, 0)
        self.assertIn("publishers: 'P' -> dropped (rule 2)", out)
        self.assertNotIn("tags", out)
        self.assertIn("1 change(s) in 1 of 1 book(s) planned", out)
        rc, out, _ = self.run_verb([*base, "--quiet"])
        self.assertEqual(out, "2 change(s) in 1 of 1 book(s) planned\n")
        missing = str(self.tmp / "none.toml")
        for argv in (
            [*base, "--field", "series"],
            [*base, "--ids", "999"],
            [*base, "--ids", ","],
            [*base, "--search", " "],
            [*base, "--json", str(self.rules)],
            [*base, "--json", str(self.scratch.parent / "r.json")],
            ["apply", "--rules", missing],
            ["validate", "--rules", missing],
        ):
            with self.subTest(argv=argv):
                rc, _, err = self.run_verb(argv)
                self.assertEqual(rc, 2)
                self.assertIn("ERROR", err)

    def test_preview_always_matches_the_stored_result(self):
        """Random rules and libraries: predicted, stored, and repeatable."""
        words = ["Ab", "ab", "aB c", "Cd", "cd/ef", "Ef", "gh", "Gh/ab", "ij"]
        names = ["Ab, Ab", "ab, Cd"]
        fields = ["tags", "authors", "publishers", "series", "#moods"]
        applied = 0
        for seed in range(int(FIRST), int(LAST)):
            rng = random.Random(seed)

            def some(extra=(), rng=rng):
                picked = rng.sample([*words, *extra], rng.randint(1, 4))
                return rule_module.distinct(picked)

            self.scratch = self._fresh_library(seed)
            ids = self.library(
                [
                    {
                        "tags": some(),
                        "authors": some(names),
                        "publisher": rng.choice(words),
                        "series": (rng.choice(words), float(rng.randint(1, 9))),
                        "#moods": some(),
                    }
                    for _ in range(5)
                ],
                columns=[("moods", {"is_multiple": True})],
            )
            tables = []
            for _ in range(rng.randint(1, 5)):
                field = rng.choice(fields)
                single = field in ("publishers", "series")
                action = rng.choice(
                    ["replace", "replace", "drop"]
                    + ([] if single else ["split", "add"])
                )
                match = rng.choice(["exact", "exact", "prefix", "regex"])
                pool = [*words, *names] if field == "authors" else words
                value = {"drop": None, "split": "/"}.get(action, rng.choice(pool))
                pattern = "/" if action == "split" else rng.choice(pool)
                if action == "split":
                    match = "regex"
                tables.append(rule(field, pattern, action, value, match))
            self.write_rules(*tables)
            chosen = sorted(rng.sample(ids, 3)) if seed % 2 else ids
            scope = ["--ids", ",".join(map(str, chosen))] if seed % 2 else []
            before = self.state(["#moods"])
            rc, report, err = self.map(*scope, apply=True)
            after = self.state(["#moods"])
            with self.subTest(seed=seed, rules="".join(tables), scope=scope):
                if rc:
                    self.assertEqual(rc, 2, err)
                    self.assertEqual(after, before)
                    continue
                applied += 1
                expected = {book_id: dict(row) for book_id, row in before.items()}
                for change in report["changes"]:
                    self.assertIn(change["id"], chosen)
                    values = change["after"]
                    if change["field"] in ("tags", "#moods"):
                        values = sorted(values)
                    expected[change["id"]][change["field"]] = values
                    if change["field"] == "series" and not values:
                        expected[change["id"]]["index"] = None
                self.assertEqual(after, expected)
                rc, again, err = self.map(*scope)
                self.assertEqual((rc, again and again["changes"]), (0, []), err)
        self.assertGreater(applied, 15)

    def _fresh_library(self, seed):
        from cquarry.write import create_library

        return Path(create_library(self.tmp / f"random-{seed}"))


class TestAuditedRefusals(TestTagMapper):
    """#211: forbidden columns, the database's own case rule, and the
    report-destination preflight."""

    def test_a_forbidden_column_refuses_validate_and_apply(self):
        from cquarry.write import WritableCalibreDB

        with WritableCalibreDB(self.scratch) as db:
            db.create_custom_column("status", "Status", "text", is_multiple=False)
        rule = '[[rule]]\nfield = "#status"\npattern = "x"\naction = "drop"\n'
        self.rules.write_text(rule, encoding="utf-8")
        rc, out, err = self.run_verb(
            ["validate", "--rules", str(self.rules)], capabilities=("read",)
        )
        self.assertEqual(rc, 2, out)
        self.assertIn("host-forbidden", err)
        rc, out, err = self.map()
        self.assertEqual(rc, 2)
        self.assertIn("host-forbidden", err)
        self.assertNotIn("Traceback", err)

    def test_a_unicode_case_pair_merges_into_the_existing_spelling(self):
        # The writer dedups values case-insensitively over Unicode, so
        # planning folds the same way (#211): replacing "Other" with
        # "élan" when "Élan" already exists lands on the library's
        # existing spelling. One entry, no duplicate row, and the stored
        # state is exactly what the plan predicted.
        ids = self.library([{"tags": ["Other", "Élan"]}])
        self.write_rules(
            '[[rule]]\nfield = "tags"\npattern = "Other"\naction = "replace"\nvalue = "élan"\n'
        )
        rc, report, err = self.map("--ids", str(ids[0]), apply=True)
        self.assertEqual(rc, 0, err)
        state = self.state()
        self.assertEqual(state[ids[0]]["tags"], ["Élan"])
        with db_connect(self.scratch) as conn:
            names = sorted(row[0] for row in conn.execute("SELECT name FROM tags"))
        self.assertEqual(names, ["Élan"])
        predicted = report["changes"][0]["after"]
        self.assertEqual(sorted(predicted), ["Élan"])


if __name__ == "__main__":
    unittest.main()


class TestAuditedCoverage(TestTagMapper):
    """#223: the search surface and publishers drop."""

    def test_search_selects_and_malformed_search_refuses(self):
        ids = self.library([{"tags": ["keep-me"]}, {"tags": ["drop-me"]}])
        self.write_rules(
            '[[rule]]\nfield = "tags"\npattern = "drop-me"\naction = "drop"\n'
        )
        rc, report, err = self.run_verb(
            [
                "apply",
                "--rules",
                str(self.rules),
                "--search",
                'tags:"=drop-me"',
                "--format",
                "json",
            ],
            apply=True,
        )
        self.assertEqual(rc, 0, err)
        state = self.state()
        self.assertEqual(state[ids[0]]["tags"], ["keep-me"])
        self.assertEqual(state[ids[1]]["tags"], [])
        rc, _report, err = self.run_verb(
            ["apply", "--rules", str(self.rules), "--search", "("],
        )
        self.assertEqual(rc, 2)

    def test_publishers_drop_applies(self):
        ids = self.library([{"publisher": "Old House"}])
        self.write_rules(
            '[[rule]]\nfield = "publishers"\npattern = "Old House"\naction = "drop"\n'
        )
        rc, _report, err = self.map("--ids", str(ids[0]), apply=True)
        self.assertEqual(rc, 0, err)
        self.assertEqual(self.state()[ids[0]]["publishers"], [])
