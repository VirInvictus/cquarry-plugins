# find_duplicates

A 1:1 port of kiwidude68's **Find Duplicates** calibre plugin for the
CalibreQuarry plugin system. See the [plugin table](../README.md#plugins)
for minimum host and engine versions.

## Upstream provenance (attribution)

- Upstream repository: https://github.com/kiwidude68/calibre_plugins
- Upstream plugin folder: `find_duplicates`, version tracked: **1.10.11**
- Upstream author: kiwidude (Grant Drake)
- Upstream license: GPL-3; this port is GPL-3 and carries the derivation
  forward (see `cquarry-plugin.toml` `[upstream]`).
- Derivation class: `port`

## What it does (parity contract)

Finds duplicate books across three search types (title/author compare over
the per-field matcher ladder, byte-identical format compare, identifier
compare), forms groups, and reports them. Upstream's GUI idioms map to CLI
twins: the marked-book highlighting becomes the group report; the merge
action, which upstream delegates to calibre's GUI merge, is implemented
directly behind the host's write gates (the recorded parity extension);
exemptions persist in the host's config keyed per library, where upstream
uses the library database's namespaced preferences. The parity ledger rows live in
[`docs/crosswalk.md`](../docs/crosswalk.md).

## Usage

```text
cquarry plugin run --library METADATA_DB find_duplicates search --title-match similar --author-match similar
cquarry plugin run --library METADATA_DB find_duplicates merge --keeper 21 --ids 22,23
cquarry plugin run --library METADATA_DB --apply --backup-dir BACKUPS find_duplicates merge --keeper 21 --ids 22,23
```

| Verb | What it does |
|---|---|
| `search` | Report groups of duplicate books |
| `variations` | Report names of one field that look like the same name |
| `exempt` | Record books or authors that are not duplicates |
| `merge` | Merge books into a keeper |
| `remove-duplicate-formats` | Keep the earliest copy of each byte-identical format |
| `delete` | Remove the named books |
| `rename` | Rename an author, series, publisher, tag, or custom column value |

`merge`, `remove-duplicate-formats`, `delete`, and `rename` are dry runs until
you add the host's `--apply` and `--backup-dir` before the plugin name. The
backup must be outside the library. The legacy `--dry-run` flag still works on
these verbs but is deprecated and will be removed; omit `--apply` instead.

Where a verb selects books, use `--id` or `--ids` (repeatable and
comma-separated), or `--search EXPR` on every such verb except `merge`. All
verbs accept `--format text|json`, `--json FILE`, and `--quiet`. The exception
is `remove-duplicate-formats`, where `--format` filters the ebook format and
`--output-format json` prints JSON.

## search

- `--type` is `titleauthor` (default), `binary` for byte-identical formats, or
  `identifier`. `isbn` is an alias for `identifier`.
- `--title-match` and `--author-match` are `identical` (default), `similar`,
  `soundex`, `fuzzy`, or `ignore`.
- `--soundex-title N` (default 6) and `--soundex-author N` (default 8) set the
  soundex lengths.
- `--include-languages` also compares languages.
- `--identifier-type NAME` picks the identifier to compare (default `isbn`).
- `--sort title|count` orders the groups (default `title`).
- `--output PATH` saves the report and `--page` pages the text.

JSON output has upstream's export shape. Binary search warns about an entry
with an unusable catalogued path and compares the rest. Its file hashes are
cached in the host cache directory.

**Suggest a keeper.** For in-library search, use
`--prefer format,completeness,cover,oldest` to rank members and suggest a
keeper per group. Choose criteria in priority order. Use `newest` to favor
higher book IDs. When all criteria tie, the lower ID leads. JSON adds
`suggested_keeper`, a map from group IDs to book IDs. Merge still requires
`--keeper`.

**Compare two libraries.** `--against /path/to/other/metadata.db` only reports
and ignores exemptions, as upstream does. An unreadable second database is a
usage error.

## variations and rename

`variations` groups the names of `--item authors|series|publishers|tags`
(default `authors`) with `--match similar|soundex|fuzzy` (default `similar`).

`--match scored` is not part of the upstream plugin. It lists pairs of names
with a score from 0 to 1, a reason, and the number of books under each name:

```text
cquarry plugin run --library METADATA_DB find_duplicates variations --item series --match scored --limit 20
```

| Reason | The two names |
|---|---|
| `same-words` | Differ only in word order, case, accents, or punctuation |
| `same-letters` | Also differ in spacing |
| `spelling` | Score at least `--threshold` (0.5 to 1, default 0.84) |
| `contained` | One has every word of the other. Not reported for tags |

Pairs are never joined into groups, because A close to B and B close to C does
not make A close to C. Names whose numbers or symbols differ stay apart.
`--limit` sets how many pairs are listed (default 200), and the summary and
JSON `pair_count` still give the total. The search is fast but approximate, so
it can miss an unusual pair. Check each pair before you rename anything.

`rename --kind KIND --from OLD --to NEW` acts on that report. `--kind` defaults
to `authors` and also accepts `#label` for editable normalized custom columns.
A rename covers the whole library unless a selector limits it to those books.
The new name stays one name, even with a comma or `&` in it.

## exempt

- `--books ID,ID` or `--authors NAME,NAME` records one set of non-duplicates.
  Each set needs at least two distinct members.
- Repeat `--author` for exact names that contain commas, such as
  `--author "Smith, Jane" --author "Jane Smith"`.
- `--list`, `--remove INDEX [--kind book|author]`, and `--clear` manage them.

Exemptions are stored in this plugin's config by library UUID when there is
one, with a fallback to existing path-keyed settings.

## merge

`merge --keeper ID --ids ID,ID` copies what the keeper lacks, fills or combines
the fields in `--fields`, and moves the absorbed books to Calibre's recoverable
`.caltrash`. `--fields` defaults to authors, tags, languages, identifiers,
rating, pubdate, publisher, and comments.

- Formats and extra files, such as `data/notes.txt`, are copied. An extra file
  whose name is taken goes in a `merge conflict` folder.
- Highlights and bookmarks are copied when both books hold the same file, byte
  for byte. Their positions mean nothing in a different file.
- When highlights, bookmarks or files can't be copied, the merge is refused and
  the dry run exits 1. `--drop-uncarried` merges anyway and loses them.
- A merge is always refused when another book uses an absorbed book's folder,
  because the trash would take both. See
  [Books that share a folder](#books-that-share-a-folder).
- Covers, series and custom columns are never copied. The plan lists the ones
  an absorbed book has as `not copied`. Last-read positions aren't copied or
  listed.
- A conflicting identifier is reported and never overwritten.
- A missing publication date is filled only from a dated source.
- Formats are copied only after the host checks that Calibre is closed and
  takes a backup.
- A merge refuses to absorb a readable source format if the keeper's matching
  row points at an unreadable or missing file. Repair the keeper's format entry
  and retry.

## Removing books and formats

`remove-duplicate-formats` keeps the copy with the earliest file time and skips
files it cannot hash. It and `delete` consider each book ID once.

By default, `delete` and `remove-duplicate-formats` remove database rows only
and leave the files in place. `delete` also removes a book's highlights and
bookmarks. Pass `--trash` with `--apply` to move removed book directories or
format files to Calibre's recoverable `.caltrash`.
A format file that another catalogue entry also names is left in place and
marked `shared_file` in the report.

### Books that share a folder

In a damaged library, two books can point to the same folder. `merge` and
`delete --trash` refuse those books and change nothing, and the dry run exits 1.
To repair the library, run `delete` on the extra book without `--trash`. That
removes its catalogue entry, highlights and bookmarks, and leaves the files in
place.

If Calibre is busy writing, see
[Locking behavior](../README.md#locking-behavior). It applies to the `--against`
library too.
