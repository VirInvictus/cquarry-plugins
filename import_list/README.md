# Import List

Match a book list from Goodreads, StoryGraph, LibraryThing, a spreadsheet, or
a text file against the library. Update the books you have, and add empty
entries for missing books in a series.

## Upstream provenance (attribution)

- Upstream repository: [kiwidude68/calibre_plugins](https://github.com/kiwidude68/calibre_plugins)
- Upstream plugin folder: [`import_list`](https://github.com/kiwidude68/calibre_plugins/tree/a627543/import_list), version tracked: **1.9.11**
- Upstream license: GPL-3.0 (see the manifest's `[upstream]` section)
- Derivation class: `port`

See the [plugin table](../README.md#plugins) for minimum host and engine versions.

```text
cquarry plugin run --library METADATA_DB import_list match --input goodreads_library_export.csv
cquarry plugin run --library METADATA_DB import_list match --input list.csv --status missing --format tsv
cquarry plugin run --library METADATA_DB import_list sync --input list.csv --add-tag "Hugo Winner" --update rating,pubdate
```

`match` only reports. `sync` previews its changes. To write them, use the
host's `--apply` and `--backup-dir` before the plugin name. The plugin reads a
local file and never goes online.

## The list

The format comes from the file name: `.csv`, `.tsv` or `.tab`, `.json`, and
`.txt`. Use `--input-format` for anything else.

**CSV and TSV.** The columns of Goodreads, StoryGraph, and LibraryThing exports
are recognized, and so are Calibre's own field names. Name any other column
with `--map`, by header or by number:

```text
--map "title=Book Name,author=Writer" --map "#shelf=Location"
```

The fields are `title`, `authors`, `series`, `series_index`, `publisher`,
`pubdate`, `rating`, `tags`, `languages`, `comments`, `identifier:TYPE`, and
`#custom_column`. `author` and `isbn` are short for `authors` and
`identifier:isbn`. For a custom series, `#name_index` holds the number.
Separate several authors with `&`. `--update series_index` is rejected: the
`series` field writes the index itself, so the list carries the series and
the import derives the number. `--delimiter`, `--encoding`, `--no-quotes`,
and `--no-header` describe unusual files.

**JSON.** An array of objects, or `{"books": [...]}`, with the same names.

**Text.** One book per line. `--text-layout` says how a line is written, such
as `title-by-author` or `title-dash-author`. `--text-pattern` takes a regular
expression with named groups instead, such as
`(?P<identifier:isbn>\d+) (?P<title>.*)`. A line that does not fit is read as
a title.

Titles and authors are tidied: extra spaces, quotation marks, list numbers, and
a leading "by" are removed. Goodreads titles such as `Dune (Dune, #1)` also
give the series. `--no-tidy` turns this off.

Goodreads and LibraryThing keep further authors in a separate column, which is
not read. StoryGraph puts its own ID in the ISBN column when a book has no
ISBN, and those are ignored.

## Matching

By default a row matches by ISBN first, and an ISBN-10 equals its ISBN-13. A
row whose ISBN is missing, invalid, or not in the library is then compared by
title and author, from strict to loose: exact, then without accents,
punctuation, and leading articles, then without a subtitle. The first step
that finds anything decides. One matching author is enough.

- `--match-mode isbn` or `titleauthor` uses only that comparison.
- `--match-mode identifier --id-type goodreads` compares another identifier
  exactly. `uuid` also works.

Each row is `matched`, `ambiguous` (several books fit), or `missing`. An
ambiguous row is never written. Settle it with `--choose ROW=BOOKID`, or mark
it missing with `--choose ROW=none`. Row numbers are printed in the report.
They count the header, but not line breaks inside a cell.

## Updating the library

`sync` needs at least one of these:

- `--update FIELD,...` copies those fields to matched books. An empty cell
  changes nothing, and neither does a rating of 0 or a year before 1, which
  Calibre cannot store. Other ratings are rounded to half stars.
- `--add-tag TAG` tags every matched book. Tags are added to the ones a book
  has. `--replace-tags` with `--update tags` replaces them.
- `--create-missing` adds an empty book for each missing row that has a title
  and a series. The host cannot yet add an empty book without a series
  ([CalibreQuarry #510](https://github.com/VirInvictus/CalibreQuarry/issues/510)),
  so other missing rows are reported and skipped. A new book gets its title,
  authors, series, and publication date. Run the same `sync` again to add tags
  and the other fields, because it then matches.
- `--series-column LABEL` stores the series in that custom column.

A tag, series, author, or publisher the library already has keeps the
library's capital letters. A book keeps its series number when the list gives
none. When two rows are the same book, the first one is used. If any value
does not fit its field, nothing is written.

Use `--format`, `--json FILE`, or `--quiet` for reporting. `match` also writes
TSV. The exit code is 1 when a value does not fit and 2 for a usage or setup
error.
