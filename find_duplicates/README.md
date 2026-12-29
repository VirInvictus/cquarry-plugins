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
uses the library database's namespaced preferences.

Choose one selector, repeatable `--id` or `--ids`, or `--search`. Save a JSON
report with `--json FILE`. On `remove-duplicate-formats`, use
`--output-format json` for stdout and `--format` for the ebook format. Cross-library search reports an
unreadable `--against` database as a usage error.

For in-library search, use `--prefer format,completeness,cover,oldest` to
rank members and suggest a keeper per group. Choose criteria in priority
order. Use `newest` to favor higher book IDs. When all criteria tie, the
lower ID leads. JSON adds `suggested_keeper`, a map from group IDs to book
IDs. Merge still requires `--keeper`.

Defaults: `search` compares title and author (`--type titleauthor`) with
`identical` matching for both, sorts groups by title, and uses soundex lengths
of 6 for titles and 8 for authors. An identifier search compares `isbn`.
`variations` lists `authors` with `similar` matching. `merge --fields` covers
authors, tags, languages, identifiers, rating, pubdate, publisher, and
comments. `rename --kind` is `authors`.

## Status

Read verbs: `search` (the
three search types with the per-field matcher ladder carried verbatim, accepting
`--type isbn` as an alias for `identifier`; groups render as text or
`--format json` in upstream's export shape), `exempt` (`--books`/`--authors`
record not-duplicate sets per library in this plugin's config. Repeat
`--author` to enter exact names such as `--author "Smith, Jane" --author
"Jane Smith"`. Each set requires at least two distinct members. Use
`--list`/`--remove [--kind book|author]`/`--clear` to manage them, with
`--format text|json`), `variations` (the field clusters per matcher, with
`--format text|json`), and cross-library comparison via `search --against
/path/to/other/metadata.db` (report-only, no exemptions, upstream's rule;
honors `--format json`). Use `--output PATH` to save a search report or
`--page` for interactive text. Exemptions follow the library UUID when present,
with a fallback to existing path-keyed settings. The binary SHA cache is
stored in the host cache directory. Action verbs, dry-run by default (no `--apply`
overrides `--apply`) and `--apply` behind the host's gates and mandatory
out-of-tree backup rail: `merge --keeper ID --ids ID,ID [--fields ...]
[--trash] [--format text|json]` (calibre's merge: formats copied into the keeper, chosen
fields fill/union, absorbed rows removed; a conflicting identifier is
reviewer-visible and never overwritten), `remove-duplicate-formats (--ids ID,...
| --search QUERY) [--format FMT] [--trash] [--output-format text|json]` (keep the
earliest-mtime copy of each byte-identical format), `delete (--ids ID,... |
--search QUERY) [--trash] [--format text|json]` (upstream's Delete key), and
`rename --kind --from --to [--ids ID,... | --search QUERY] [--format text|json]`
(the entity rename behind the variations report, across the whole library
unless a selector limits it to those books; `--kind` also accepts `#label` for editable normalized
custom columns, which the engine refuses otherwise). A merge refuses to
absorb a readable source format if the keeper's matching row points at an
unreadable or missing file. Repair the keeper's format entry and retry. By default, merge, delete, and
`remove-duplicate-formats` remove database rows only and leave the files in place.
Pass `--trash` with `--apply` to move removed book directories or format files
to Calibre's recoverable `.caltrash`. A format file that another catalogue
entry also names is left in place and marked `shared_file` in the report. Merge copies any missing formats into the keeper
only after the host checks that Calibre is closed and takes a backup.
Merge fills a missing publication date from a dated source. Deletion and
duplicate-format removal consider each book ID once, and duplicate-format
removal skips files it cannot hash. Binary search warns about an entry with
an unusable catalogued path and compares the rest.

## Locking note (`cquarry >= 1.29.9`)

When Calibre holds a write lock past `cquarry`'s `SNAPSHOT_LEASH` (10 seconds),
opening either the primary library or a `--against` secondary library raises
`sqlite3.OperationalError` rather than falling back to an unsafe raw file copy.
Close Calibre (or retry after Calibre's write finishes) before running
`find_duplicates`. The parity ledger rows live in `docs/crosswalk.md`.

### Additional search and report options

Choose `--title-match` and `--author-match` from `identical`, `similar`,
`soundex`, `fuzzy`, and `ignore`. Use `--soundex-title N` and
`--soundex-author N` for soundex lengths, `--include-languages` to match
language metadata as well, and `--sort title|count` to order groups.
`--identifier-type NAME` selects the identifier scheme.

For `variations`, choose `--item authors|series|publishers|tags` and
`--match similar|soundex|fuzzy`. Verbs with an ID selector accept both
`--id` and `--ids`. All verbs accept `--json FILE` and `--quiet`.
The legacy `--dry-run` flag still works on the write verbs but is deprecated and will be removed; omit `--apply` instead.
