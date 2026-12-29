"""List parsing, matching, and synced writes over scratch libraries."""

import json
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace

from import_list import lists, matching
from tests._harness import PluginTestCase, verify


def options(kind, **changes):
    values = {
        "kind": kind,
        "mapping": {},
        "delimiter": None,
        "encoding": "utf-8",
        "no_header": False,
        "no_quotes": False,
        "no_tidy": False,
        "reverse": False,
        "text_layout": "title",
        "text_pattern": None,
    }
    return SimpleNamespace(**{**values, **changes})


class TestLists(unittest.TestCase):
    def read(self, text, kind="csv", **changes):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "list"
            data = text if isinstance(text, bytes) else text.encode()
            path.write_bytes(data)
            return lists.read(path, options(kind, **changes))

    def test_goodreads_columns_are_recognized(self):
        (row,) = self.read(
            "Book Id,Title,Author,Author l-f,ISBN,ISBN13,My Rating,Average Rating\n"
            '1,"Dune (Dune, #1)",Frank Herbert,"Herbert, Frank",="0441013597",'
            '="9780441013593",5,4.27\n'
        )
        self.assertEqual(row.number, 2)
        self.assertEqual(row.title, "Dune")
        self.assertEqual(row.authors, ["Frank Herbert"])
        self.assertEqual(row.values["series"], "Dune")
        self.assertEqual(row.values["series_index"], "1")
        self.assertEqual(row.values["identifier:isbn"], "9780441013593")
        self.assertEqual(row.values["rating"], "5")

    def test_storygraph_and_librarything_authors(self):
        row, uid = self.read(
            "Title,Authors,Contributors,ISBN/UID,Format,Read Status,Star Rating\n"
            'Good Omens,"Terry Pratchett, Neil Gaiman",,9780060853983,paperback,'
            "read,4.25\n"
            "Zine,Someone,,B08FHBV4ZX,digital,read,\n"
        )
        self.assertEqual(uid.values["identifier:isbn"], "")
        self.assertEqual(row.authors, ["Terry Pratchett", "Neil Gaiman"])
        self.assertEqual(row.values["identifier:isbn"], "9780060853983")
        self.assertEqual(row.values["rating"], "4.25")
        text = (
            "Book Id\tTitle\tPrimary Author\tDate\tRating\tISBN\n"
            "1\tIn Real Life\tDoctorow, Cory\t2014\t4\t[0134757408]\n"
            "2\tBeowulf\tHomer\t\t\t[]\n"
        )
        first, second = self.read(text, "tsv")
        self.assertEqual(first.authors, ["Cory Doctorow"])
        self.assertEqual(first.values["pubdate"], "2014")
        self.assertEqual(first.values["identifier:isbn"], "0134757408")
        self.assertEqual(second.authors, ["Homer"])
        self.assertEqual(second.values["identifier:isbn"], "")
        # A column chosen by hand is taken as written.
        first, _ = self.read(text, "tsv", mapping={"authors": "Primary Author"})
        self.assertEqual(first.authors, ["Doctorow, Cory"])

    def test_only_one_plain_series_is_taken_from_a_title(self):
        for title, series in (
            ("Mort (Discworld, #4)", "Discworld"),
            ("Mort (Discworld #4)", "Discworld"),
            ("Mort (Discworld, #4; Death, #1)", None),
            ("Mort (Discworld, #1-3)", None),
        ):
            with self.subTest(title=title):
                (row,) = self.read(f'title\n"{title}"\n')
                self.assertEqual(row.values.get("series"), series)
                self.assertEqual(row.title, "Mort" if series else title)

    def test_the_next_column_fills_a_blank_isbn(self):
        rows = self.read('Title,ISBN,ISBN13\nA,="0441013597",=""\nB,,\n')
        self.assertEqual(rows[0].values["identifier:isbn"], "0441013597")
        self.assertEqual(rows[1].values["identifier:isbn"], "")

    def test_mapping_by_name_and_number(self):
        mapping = lists.parse_map(["title=Name, of Book,author=2", "#shelf=Where"])
        self.assertEqual(
            mapping, {"title": "Name, of Book", "authors": "2", "#shelf": "Where"}
        )
        (row,) = self.read(
            '"Name, of Book",Who,Where\nEmma,Jane Austen,Attic\n', mapping=mapping
        )
        self.assertEqual((row.title, row.authors), ("Emma", ["Jane Austen"]))
        self.assertEqual(row.values["#shelf"], "Attic")
        (row,) = self.read("x\tEmma\n", "tsv", no_header=True, mapping={"title": "2"})
        self.assertEqual((row.number, row.title), (1, "Emma"))
        for bad in (["title"], ["colour=x"], ["title="]):
            with self.assertRaises(lists.ListError):
                lists.parse_map(bad)
        with self.assertRaisesRegex(lists.ListError, "it has A, B"):
            self.read("A,B\n1,2\n", mapping={"title": "C"})

    def test_table_details(self):
        rows = self.read(
            "\ufefftitle;authors\r\n\r\nA;B\r\n;\r\nC;D\r\n", delimiter=";"
        )
        self.assertEqual([row.title for row in rows], ["A", "C"])
        rows = self.read("title\nA\nB\n", reverse=True)
        self.assertEqual([row.title for row in rows], ["B", "A"])
        (row,) = self.read('title,authors\n"A",B\n', no_quotes=True, no_tidy=True)
        self.assertEqual(row.title, '"A"')
        (row,) = self.read("title\ncaf\xe9\n".encode("latin-1"), encoding="latin-1")
        self.assertEqual(row.title, "café")
        with self.assertRaisesRegex(lists.ListError, "--encoding"):
            self.read("title\ncaf\xe9\n".encode("latin-1"))
        with self.assertRaisesRegex(lists.ListError, "no rows"):
            self.read("title\n")

    def test_json(self):
        rows = self.read(
            '{"books": [{"title": "Good Omens", "authors": ["Terry Pratchett", '
            '"Neil Gaiman"], "tags": ["a", "b"], "rating": 4}, {"title": null}]}',
            "json",
        )
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0].authors, ["Terry Pratchett", "Neil Gaiman"])
        self.assertEqual(rows[0].values["tags"], "a, b")
        self.assertEqual(rows[0].values["rating"], "4")
        for bad in ("[1]", "{}", "{"):
            with self.assertRaises(lists.ListError):
                self.read(bad, "json")

    def test_text_layouts(self):
        for layout, line in (
            ("title-dash-author", "1. Emma - Jane Austen"),
            ("title-by-author", "Emma by Jane Austen"),
            ("title-slash-author", "Emma / Jane Austen"),
            ("title-paren-author", "Emma (Jane Austen)"),
            ("title-tab-author", "Emma\tJane Austen"),
        ):
            with self.subTest(layout=layout):
                (row,) = self.read(line + "\n\n", "text", text_layout=layout)
                self.assertEqual((row.title, row.authors), ("Emma", ["Jane Austen"]))
        rows = self.read(
            "9780441013593: Dune\nno number here\n",
            "text",
            text_pattern=r"(?P<identifier:isbn>\d+): (?P<title>.*)",
        )
        self.assertEqual(rows[0].values["identifier:isbn"], "9780441013593")
        self.assertEqual(rows[1].title, "no number here")
        for bad in ("(", "(?P<colour>.*)"):
            with self.assertRaises(lists.ListError):
                self.read("x\n", "text", text_pattern=bad)

    def test_tidying_follows_upstream(self):
        for raw, clean in (
            ('  \n1. "The Magicians"  ', "The Magicians"),
            ("  The  \nMagicians.", "The Magicians"),
            ("  1942  ", "1942"),
            (" \n1. 1942  ", "1942"),
            ("1.5 Degrees", "1.5 Degrees"),
        ):
            self.assertEqual(lists.tidy_title(raw), clean)
        for raw, clean in (
            ("  \n by Joe Bloggs ", "Joe Bloggs"),
            (" Bloggs, S. ", "Bloggs, S."),
            ("by S.  Bloggs with Mr. Foo", "S. Bloggs & Mr. Foo"),
            ("S. Bloggs and Mr. Foo", "S. Bloggs & Mr. Foo"),
            ("A B; C D", "A B & C D"),
        ):
            self.assertEqual(lists.tidy_authors(raw), clean)


class TestMatching(unittest.TestCase):
    def matcher(self, *books, mode="isbn-then-title", id_type="isbn"):
        rows = [
            {
                "id": number,
                "title": title,
                "authors": authors,
                "identifiers": identifiers,
                "uuid": f"uuid-{number}",
            }
            for number, (title, authors, identifiers) in enumerate(books, 1)
        ]
        return matching.Matcher(rows, mode, id_type)

    def match(self, matcher, title="", authors="", **identifiers):
        values = {"title": title, "authors": authors}
        values |= {f"identifier:{kind}": text for kind, text in identifiers.items()}
        return matcher.match(lists.Row(1, values))

    def test_tiers(self):
        matcher = self.matcher(
            ("The Left Hand of Darkness", ["Ursula K. Le Guin"], {}),
            ("Dune: Deluxe Edition", ["Herbert| Frank"], {}),
            ("Émile", ["Jean Rousseau"], {}),
        )
        for title, author, expected in (
            (
                "the left hand of darkness",
                "ursula k. le guin",
                ([1], "identical title, identical author"),
            ),
            (
                "Left Hand of Darkness",
                "Ursula K. Le Guin",
                ([1], "similar title, identical author"),
            ),
            (
                "The Left Hand of Darkness",
                "Le Guin, Ursula",
                ([1], "identical title, similar author"),
            ),
            (
                "Left Hand of Darkness",
                "Ursula Le Guin",
                ([1], "similar title, similar author"),
            ),
            ("Dune", "Frank Herbert", ([2], "fuzzy title, similar author")),
            ("Emile", "Jean Rousseau", ([3], "similar title, identical author")),
            ("Left Hand of Darkness", "", ([1], "similar title")),
            ("Dune", "Brian Herbert", ([], None)),
            ("", "Frank Herbert", ([], None)),
        ):
            with self.subTest(title=title, author=author):
                self.assertEqual(self.match(matcher, title, author), expected)

    def test_typographic_punctuation(self):
        matcher = self.matcher(
            ("Ender's Game", ["Orson Scott Card"], {}),
            ("War, 1914-1918", ["Conan O'Brien"], {}),
        )
        for title, author, book_id in (
            ("Ender\u2019s Game", "Orson Scott Card", 1),
            ("\u201cEnder\u2019s Game\u201d", "Orson Scott Card", 1),
            ("War, 1914\u20131918", "Conan O\u2019Brien", 2),
        ):
            with self.subTest(title=title):
                self.assertEqual(self.match(matcher, title, author)[0], [book_id])

    def test_other_alphabets_do_not_collapse(self):
        matcher = self.matcher(
            ("Война и мир", ["Лев Толстой"], {}), ("Идиот", ["Фёдор Достоевский"], {})
        )
        self.assertEqual(self.match(matcher, "Обломов", "Иван Гончаров")[0], [])
        self.assertEqual(self.match(matcher, "идиот", "Федор Достоевский")[0], [2])

    def test_identifiers(self):
        books = (
            ("Dune", ["Frank Herbert"], {"isbn": "0-441-01359-7", "goodreads": "234"}),
            ("Dune", ["Frank Herbert"], {}),
        )
        matcher = self.matcher(*books)
        self.assertEqual(
            self.match(matcher, "Other", "X", isbn="9780441013593"), ([1], "isbn")
        )
        # An unknown or damaged ISBN falls back to the title.
        for isbn in ("9780000000002", "9780441013594", "some-uid"):
            self.assertEqual(
                self.match(matcher, "Dune", "Frank Herbert", isbn=isbn)[0], [1, 2]
            )
        strict = self.matcher(*books, mode="isbn")
        self.assertEqual(self.match(strict, "Dune", "Frank Herbert"), ([], None))
        other = self.matcher(*books, mode="identifier", id_type="goodreads")
        self.assertEqual(self.match(other, goodreads="234"), ([1], "goodreads"))
        uuid = self.matcher(*books, mode="identifier", id_type="uuid")
        self.assertEqual(self.match(uuid, uuid="uuid-2"), ([2], "uuid"))


class TestImportList(PluginTestCase):
    PLUGIN_NAME = "import_list"
    CLEAR_SCRATCH = True

    def setUp(self):
        super().setUp()
        self.list = self.tmp / "list.csv"

    def library(self, *books, columns=()):
        from cquarry.write import WritableCalibreDB

        with WritableCalibreDB(self.scratch) as db:
            for label, kind, extra in columns:
                db.create_custom_column(label, label.title(), kind, **extra)
        ids = []
        with WritableCalibreDB(self.scratch) as db, db.batch():
            for book in books:
                book_id = db.add_book(book["title"], book.get("authors", ["Someone"]))
                db.set_tags(book_id, book.get("tags", []))
                if "series" in book:
                    db.set_series(book_id, *book["series"])
                for kind, value in book.get("identifiers", {}).items():
                    db.set_identifier(book_id, kind, value)
                ids.append(book_id)
        return ids

    def run_list(self, verb, *argv, text=None, apply=False):
        if text is not None:
            self.list.write_text(text, encoding="utf-8")
        rc, out, err = self.run_verb(
            [verb, "--input", str(self.list), *argv, "--format", "json"], apply=apply
        )
        return rc, json.loads(out) if out else None, err

    def books(self):
        with self.make_context() as context:
            return {book["title"]: book for book in context.db.get_all_books()}

    def test_the_host_accepts_the_plugin(self):
        report, _, _ = verify(self.plugin_dir(), scratch_root=self.tmp / "verify")
        self.assertTrue(report.ok, report.text("Import List verify"))

    def test_case_duplicate_authors_deduplicate_in_dry_run_and_apply(self):
        (dune,) = self.library({"title": "Dune", "authors": ["Frank Herbert"]})
        text = "Title,Author\nDune,Frank Herbert & frank herbert\n"
        rc, report, err = self.run_list("sync", "--update", "authors", text=text)
        self.assertEqual(rc, 0, err)
        rc, report, err = self.run_list(
            "sync", "--update", "authors", text=text, apply=True
        )
        self.assertEqual(rc, 0, err)
        self.assertEqual(self.books()["Dune"]["authors"], ["Frank Herbert"])

    def test_mixed_case_json_keys_keep_every_row(self):
        one, _two = self.library(
            {"title": "Scratch One", "identifiers": {"isbn": "9780140445688"}},
            {"title": "Scratch Two"},
        )
        text = (
            '[{"ISBN": "9780140445688", "Title": "Scratch One"}, '
            '{"isbn": "9780140445688", "title": "Scratch Two"}]'
        )
        rc, report, err = self.run_list("match", "--input-format", "json", text=text)
        self.assertEqual(rc, 0, err)
        self.assertEqual(report["counts"]["rows"], 2)

    def test_an_isbn_group_in_a_text_pattern_is_accepted(self):
        text = "9780140445688 Scratch One\n"
        rc, report, err = self.run_list(
            "match",
            "--input-format",
            "text",
            "--text-pattern",
            "(?P<isbn>\\d+) (?P<title>.*)",
            text=text,
        )
        self.assertEqual(rc, 0, err)
        self.assertEqual(report["counts"]["rows"], 1)

    def test_a_separator_only_languages_cell_never_clears(self):
        (dune,) = self.library(
            {"title": "Dune", "authors": ["Frank Herbert"]},
        )
        from cquarry.write import WritableCalibreDB

        with WritableCalibreDB(str(self.scratch)) as db, db.batch():
            db.add_book("Seed", ["Someone"])  # keep the writer warm
            db.set_languages(dune, ["eng"])
        text = "Title,Author,Languages\nDune,Frank Herbert & frank herbert,,\n"
        rc, _report, err = self.run_list(
            "sync", "--update", "authors,languages", text=text, apply=True
        )
        self.assertEqual(rc, 0, err)
        book = self.books()["Dune"]
        self.assertEqual(book["languages"], ["eng"])
        self.assertEqual(book["authors"], ["Frank Herbert"])

    def test_a_blank_boolean_token_is_a_list_error(self):
        (dune,) = self.library(
            {"title": "Dune"},
            columns=[("read", "bool", {})],
        )
        text = "Title,#read\nDune,maybe\n"
        rc, report, err = self.run_list("sync", "--update", "#read", text=text)
        # A row problem is reported per row, never a silent coercion.
        self.assertEqual(rc, 1, err)
        self.assertEqual(
            report["problems"][0]["reason"], "#read 'maybe' is not a true/false value"
        )

    def test_a_delimiter_only_cell_never_clears_a_value(self):
        (dune,) = self.library(
            {"title": "Dune", "tags": ["sci-fi"]},
        )
        text = "Title,Tags\nDune,,\n"
        rc, report, err = self.run_list("sync", "--update", "tags", text=text)
        self.assertEqual(rc, 0, err)
        self.assertEqual(self.books()["Dune"]["tags"], ["sci-fi"])

    def test_match_reports_every_row(self):
        one, two, three = self.library(
            {"title": "Emma", "authors": ["Jane Austen"]},
            {"title": "Dune", "authors": ["Frank Herbert"]},
            {"title": "Dune", "authors": ["Frank Herbert"]},
        )
        text = (
            "Title,Author\nEmma,Jane Austen\nDune,Frank Herbert\nKim,Rudyard Kipling\n"
        )
        rc, report, err = self.run_list("match", text=text)
        self.assertEqual(rc, 0, err)
        self.assertEqual(
            report["counts"], {"rows": 3, "matched": 1, "ambiguous": 1, "missing": 1}
        )
        self.assertEqual([row["id"] for row in report["rows"]], [one, None, None])
        self.assertEqual(report["rows"][1]["candidates"], [two, three])

        rc, report, _ = self.run_list(
            "match", "--choose", f"3={three}", "--choose", "2=none"
        )
        self.assertEqual(
            [row["status"] for row in report["rows"]], ["missing", "matched", "missing"]
        )
        base = ["match", "--input", str(self.list)]
        _, out, _ = self.run_verb([*base, "--status", "missing", "--format", "tsv"])
        header, line = out.splitlines()
        self.assertTrue(header.startswith("row\tstatus\tid\tbasis\ttitle\tauthors"))
        self.assertTrue(line.startswith("4\tmissing\t\t\tKim\tRudyard Kipling"))
        _, out, _ = self.run_verb(base)
        self.assertIn(f"row 3: Dune / Frank Herbert: ambiguous, #{two}, #{three}", out)
        self.assertIn("3 row(s): 1 matched, 1 ambiguous, 1 missing", out)

    def test_sync_updates_only_the_chosen_fields(self):
        (dune, other) = self.library(
            {"title": "Dune", "authors": ["Frank Herbert"], "tags": ["sci-fi"]},
            {"title": "Other", "tags": ["Award"]},
        )
        text = (
            "Title,Author,Publisher,Year Published,My Rating,Tags,ISBN13,Language\n"
            'Dune,F. Herbert,Chilton,1965,4,"SCI-FI, classic",9780441013593,English\n'
        )
        before = self.books()
        argv = ["--update", "publisher,pubdate,rating,tags,isbn,languages"]
        argv += ["--add-tag", "award", "--choose", f"2={dune}"]
        rc, preview, err = self.run_list("sync", *argv, text=text)
        self.assertEqual(rc, 0, err)
        self.assertFalse(preview["applied"])
        self.assertEqual(self.books(), before)
        unset = {
            change["field"]: change["before"]
            for change in preview["books"][0]["changes"]
        }
        self.assertIsNone(unset["pubdate"])
        self.assertIsNone(unset["rating"])
        rc, report, err = self.run_list("sync", *argv, apply=True)
        self.assertEqual(rc, 0, err)
        self.assertTrue(report["applied"])
        self.assertEqual(report["books"], preview["books"])
        book = self.books()["Dune"]
        self.assertEqual(book["publisher"], "Chilton")
        self.assertEqual(book["pubdate"][:10], "1965-01-01")
        self.assertEqual(book["rating"], 8)
        # The library's own capitals are used, for this book and every other.
        self.assertEqual(sorted(book["tags"]), ["Award", "classic", "sci-fi"])
        self.assertEqual(book["identifiers"], {"isbn": "9780441013593"})
        self.assertEqual(book["languages"], ["eng"])
        self.assertEqual(book["authors"], ["Frank Herbert"])
        self.assertEqual(self.books()["Other"], before["Other"])
        rc, report, _ = self.run_list("sync", *argv, apply=True)
        self.assertEqual((report["applied"], report["counts"]["unchanged"]), (False, 1))

        rc, report, _ = self.run_list(
            "sync",
            "--update",
            "tags",
            "--replace-tags",
            apply=True,
            text="Title,Author,Tags\nDune,Frank Herbert,classic\nOther,Someone,\n",
        )
        self.assertEqual(self.books()["Dune"]["tags"], ["classic"])
        self.assertEqual(self.books()["Other"]["tags"], ["Award"])

    def test_series_updates_keep_the_number_when_none_is_given(self):
        self.library({"title": "Dune", "series": ("Dune", 3.0)})
        for text, expected in (
            ("title,series\nDune,dune\n", ("Dune", 3.0)),
            ("title,series,series_index\nDune,Dune,1.5\n", ("Dune", 1.5)),
            ("title,series\nDune,Arrakis\n", ("Arrakis", 1.0)),
        ):
            rc, _, err = self.run_list(
                "sync", "--update", "series", text=text, apply=True
            )
            self.assertEqual(rc, 0, err)
            book = self.books()["Dune"]
            self.assertEqual((book["series"], book["series_index"]), expected)

    def test_missing_books_in_a_series_are_added_once(self):
        self.library({"title": "Dune", "authors": ["Frank Herbert"]})
        text = (
            "Title,Author,Year Published\n"
            '"Dune (Dune, #1)",Frank Herbert,1965\n'
            '"Dune Messiah (Dune, #2)",Frank Herbert,1969\n'
            '"Dune Messiah (Dune, #2)","Herbert, Frank",1969\n'
            "Emma,Jane Austen,1815\n"
        )
        rc, report, err = self.run_list(
            "sync", "--create-missing", text=text, apply=True
        )
        self.assertEqual(rc, 0, err)
        # The series row creates into Dune; the series-less row creates a
        # plain book (#229). Only the duplicate row is skipped.
        self.assertEqual(report["counts"]["create"], 2)
        reasons = [entry["reason"] for entry in report["skipped"]]
        self.assertEqual(reasons, ["the same book as row 3"])
        books = self.books()
        self.assertEqual(set(books), {"Dune", "Dune Messiah", "Emma"})
        added = books["Dune Messiah"]
        self.assertEqual((added["series"], added["series_index"]), ("Dune", 2.0))
        self.assertEqual(added["authors"], ["Frank Herbert"])
        self.assertEqual(added["pubdate"][:10], "1969-01-01")
        # The added book now matches, so a second run can fill in the rest.
        rc, report, _ = self.run_list(
            "sync", "--create-missing", "--add-tag", "wishlist", apply=True
        )
        self.assertEqual(report["counts"]["create"], 0)
        self.assertEqual(self.books()["Dune Messiah"]["tags"], ["wishlist"])
        self.assertEqual(self.books()["Emma"]["tags"], ["wishlist"])

    def test_custom_columns(self):
        self.library(
            {"title": "Dune"},
            columns=[
                ("moods", "text", {"is_multiple": True}),
                ("shelf", "text", {}),
                ("n", "int", {}),
                ("f", "float", {}),
                ("owned", "bool", {}),
                ("seen", "datetime", {}),
                ("stars", "rating", {}),
                ("cycle", "series", {}),
                ("state", "enumeration", {"display": {"enum_values": ["new", "old"]}}),
                ("notes", "comments", {}),
            ],
        )
        names = "moods shelf n f owned seen stars cycle cycle_index state notes".split()
        header = ",".join(["title", *(f"#{name}" for name in names)])
        text = (
            f'{header}\nDune,"dark, dry",Attic,7,1.5,yes,2024-03-05,3.5,Saga,2,old,Hi\n'
        )
        update = ",".join(f"#{name}" for name in names if name != "cycle_index")
        rc, _, err = self.run_list("sync", "--update", update, text=text, apply=True)
        self.assertEqual(rc, 0, err)
        with self.make_context() as context:
            (book,) = context.db.get_all_books()
            read = {name: context.db.field(book["id"], f"#{name}") for name in names}
        self.assertEqual(sorted(read["moods"]), ["dark", "dry"])
        self.assertEqual((read["shelf"], read["n"], read["f"]), ("Attic", 7, 1.5))
        self.assertTrue(read["owned"])
        self.assertEqual(str(read["seen"])[:10], "2024-03-05")
        self.assertEqual((read["cycle"], read["cycle_index"]), ("Saga", 2.0))
        self.assertEqual((read["state"], read["notes"]), ("old", "Hi"))
        rc, report, _ = self.run_list("sync", "--update", update)
        self.assertEqual(report["books"][0]["changes"], [])
        rc, report, _ = self.run_list(
            "sync",
            "--create-missing",
            "--series-column",
            "cycle",
            apply=True,
            text="title,series,series_index\nKim,Raj,4\n",
        )
        self.assertEqual(report["counts"]["create"], 1)
        with self.make_context() as context:
            (kim,) = context.db.search("title:=Kim")
            self.assertEqual(context.db.field(kim, "#cycle"), "Raj")
            self.assertEqual(context.db.field(kim, "#cycle_index"), 4.0)

    def test_one_bad_value_cancels_the_whole_write(self):
        self.library({"title": "Dune"}, {"title": "Emma"})
        before = self.books()
        for column, value, reason in (
            ("pubdate", "last year", "not a date"),
            ("pubdate", "1965-13-01", "not a date"),
            ("rating", "9", "not between 0 and 5"),
            ("series_index", "two", "not a number"),
            ("isbn", "123", "not a valid ISBN"),
            ("languages", "Klingonese", "unknown language"),
        ):
            field = "series" if column == "series_index" else column
            text = f"title,series,{column}\nEmma,S,\nDune,S,{value}\n"
            with self.subTest(column=column, value=value):
                rc, report, _ = self.run_list(
                    "sync",
                    "--update",
                    f"title,{field}",
                    "--add-tag",
                    "x",
                    text=text,
                    apply=True,
                )
                self.assertEqual(rc, 1)
                self.assertFalse(report["applied"])
                self.assertIn(reason, report["problems"][0]["reason"])
                self.assertEqual(self.books(), before)

    def test_ratings_round_to_half_stars_and_zero_is_ignored(self):
        self.library({"title": "Dune"})
        for stars, stored in (("4.25", 9), ("0", 9), ("3", 6)):
            rc, _, err = self.run_list(
                "sync",
                "--update",
                "rating",
                text=f"title,rating\nDune,{stars}\n",
                apply=True,
            )
            self.assertEqual(rc, 0, err)
            self.assertEqual(self.books()["Dune"]["rating"], stored)

    def test_ancient_years(self):
        self.library({"title": "Iliad"}, {"title": "Beowulf"})
        rc, report, err = self.run_list(
            "sync",
            "--update",
            "pubdate",
            "--create-missing",
            apply=True,
            text="title,pubdate,series\nIliad,-750,\nBeowulf,800,\nOdyssey,-725,Epic\n",
        )
        self.assertEqual(rc, 0, err)
        self.assertEqual(report["books"][0]["changes"], [])
        self.assertEqual(self.books()["Beowulf"]["pubdate"][:10], "0800-01-01")
        self.assertEqual(self.books()["Odyssey"]["series"], "Epic")

    def test_usage_errors(self):
        self.library({"title": "Dune"})
        self.list.write_text("title\nDune\n", encoding="utf-8")
        for argv in (
            ["sync"],
            ["sync", "--update", "publisher"],
            ["sync", "--update", "colour"],
            ["sync", "--add-tag", "a,b"],
            ["sync", "--create-missing", "--series-column", "nope"],
            ["sync", "--update", "title", "--replace-tags"],
            ["match", "--match-mode", "isbn"],
            ["match", "--match-mode", "identifier"],
            ["match", "--id-type", "goodreads"],
            ["match", "--no-header"],
            ["match", "--delimiter", "ab"],
            ["match", "--choose", "9=1"],
            ["match", "--choose", "2=99"],
            ["match", "--choose", "x"],
            ["match", "--encoding", "nope"],
            ["match", "--json", str(self.list)],
            ["match", "--json", str(self.scratch.parent / "r.json")],
        ):
            with self.subTest(argv=argv):
                rc, _, err = self.run_verb(
                    [argv[0], "--input", str(self.list), *argv[1:]]
                )
                self.assertEqual(rc, 2)
                self.assertIn("ERROR", err)
        rc, _, err = self.run_verb(["match", "--input", str(self.tmp / "x.pdf")])
        self.assertEqual(rc, 2)
        self.assertIn("--input-format", err)


if __name__ == "__main__":
    unittest.main()


class TestAuditedCommentsAndBlankUpdate(TestImportList):
    """#226: the comments read is one cached query, and a blank --update
    refuses even when another write flag rides along."""

    PLUGIN_NAME = "import_list"
    CLEAR_SCRATCH = True

    def setUp(self):
        super().setUp()
        self.list = self.tmp / "list.csv"

    def test_a_blank_update_refuses(self):
        (dune,) = self.library({"title": "Dune", "authors": ["Frank Herbert"]})
        self.list.write_text("Title,Author\nDune,Frank Herbert\n", encoding="utf-8")
        rc, _out, err = self.run_verb(
            [
                "sync",
                "--input",
                str(self.list),
                "--add-tag",
                "X",
                "--update",
                "",
            ],
            apply=False,
        )
        self.assertEqual(rc, 2)
        self.assertIn("--update", err)

    def test_comments_sync_still_writes(self):
        from cquarry.write import WritableCalibreDB

        (dune,) = self.library({"title": "Dune", "authors": ["Frank Herbert"]})
        with WritableCalibreDB(str(self.scratch)) as db, db.batch():
            db.set_comments(dune, "<p>old description</p>")
        self.list.write_text(
            "Title,Author,Description\nDune,Frank Herbert,<p>new text</p>\n",
            encoding="utf-8",
        )
        rc, report, err = self.run_verb(
            [
                "sync",
                "--input",
                str(self.list),
                "--map",
                "comments=Description",
                "--update",
                "comments",
                "--format",
                "json",
            ],
            apply=True,
        )
        self.assertEqual(rc, 0, err)
        with self.make_context() as context:
            self.assertEqual(context.db.field(dune, "comments"), "<p>new text</p>")


class TestSeriesLessCreate(PluginTestCase):
    """#229: --create-missing adds a plain book when the list has no
    series."""

    PLUGIN_NAME = "import_list"

    def test_a_series_less_row_creates_a_plain_book(self):
        self.list = self.tmp / "list.csv"
        self.list.write_text(
            "Title,Author,ISBN13\nOnly Book,Some Writer,9780060853983\n",
            encoding="utf-8",
        )
        rc, out, err = self.run_verb(
            [
                "sync",
                "--input",
                str(self.list),
                "--create-missing",
                "--update",
                "authors",
                "--format",
                "json",
            ],
            apply=True,
        )
        self.assertEqual(rc, 0, err)
        self.assertEqual(json.loads(out)["counts"]["create"], 1)
        with self.make_context() as context:
            books = context.db.get_all_books()
            self.assertEqual(len(books), 3)
            created = [b for b in books if b["title"] == "Only Book"][0]
            self.assertIsNone(created["series"])
            self.assertEqual(
                (created["identifiers"] or {}).get("isbn"), "9780060853983"
            )
            self.assertEqual(created["authors"], ["Some Writer"])


class TestAuditedListParsing(TestImportList):
    """#223: the delimiter, the JSON array root, and the stored rating."""

    PLUGIN_NAME = "import_list"
    CLEAR_SCRATCH = True

    def setUp(self):
        super().setUp()
        self.list = self.tmp / "list.csv"

    def test_a_tab_delimiter_is_taken_by_name(self):
        one, _two = self.library(
            {"title": "Emma", "authors": ["Jane Austen"]},
            {"title": "Dune", "authors": ["Frank Herbert"]},
        )
        self.list.write_text(
            "Title\tAuthor\nEmma\tJane Austen\nDune\tFrank Herbert\n",
            encoding="utf-8",
        )
        rc, out, err = self.run_verb(
            [
                "match",
                "--input",
                str(self.list),
                "--delimiter",
                "tab",
                "--format",
                "json",
            ]
        )
        self.assertEqual(rc, 0, err)
        self.assertEqual(json.loads(out)["counts"]["matched"], 2)

    def test_a_json_array_root_is_accepted(self):
        one, _two = self.library(
            {"title": "Emma", "authors": ["Jane Austen"]},
            {"title": "Dune", "authors": ["Frank Herbert"]},
        )
        self.list.write_text(
            '[{"Title": "Emma", "Author": "Jane Austen"}]', encoding="utf-8"
        )
        rc, report, err = self.run_verb(
            [
                "match",
                "--input",
                str(self.list),
                "--input-format",
                "json",
                "--format",
                "json",
            ]
        )
        self.assertEqual(rc, 0, err)
        report = json.loads(report)
        self.assertEqual(report["counts"]["rows"], 1)
        self.assertEqual(report["rows"][0]["id"], one)

    def test_a_rating_column_stores_the_doubled_scale(self):
        (dune,) = self.library({"title": "Dune", "authors": ["Frank Herbert"]})
        self.list.write_text(
            "Title,Author,My Rating\nDune,Frank Herbert,4\n", encoding="utf-8"
        )
        rc, report, err = self.run_verb(
            [
                "sync",
                "--input",
                str(self.list),
                "--update",
                "rating",
                "--format",
                "json",
            ],
            apply=True,
        )
        self.assertEqual(rc, 0, err)
        self.assertEqual(json.loads(report)["counts"]["update"], 1)
        with self.make_context() as context:
            # A 4-star list rating stores 8 raw; field() reads stars.
            self.assertEqual(context.db.field(dune, "rating"), 4.0)
