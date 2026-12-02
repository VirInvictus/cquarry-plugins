# find_duplicates

A 1:1 port of kiwidude68's **Find Duplicates** calibre plugin for the
CalibreQuarry plugin system.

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

## Status

Implemented (Phase 2 complete, updated in v0.6.0). Read verbs: `search` (the
three search types with the per-field matcher ladder carried verbatim, accepting
`--type isbn` as an alias for `identifier`; groups render as text or
`--format json` in upstream's export shape), `exempt` (`--books`/`--authors`
record not-duplicate sets per library in this plugin's config,
`--list`/`--remove [--kind book|author]`/`--clear` manage them, with
`--format text|json`), `variations` (the field clusters per matcher, with
`--format text|json`), and cross-library comparison via `search --against
/path/to/other/metadata.db` (report-only, no exemptions, upstream's rule;
honors `--format json`). Action verbs, dry-run by default (`--dry-run`
overrides `--apply`) and `--apply` behind the host's gates and mandatory
out-of-tree backup rail: `merge --keeper ID --ids ID,ID [--fields ...]
[--format text|json]` (calibre's merge: formats copied into the keeper, chosen
fields fill/union, absorbed rows removed; a conflicting identifier is
reviewer-visible and never overwritten), `remove-duplicate-formats (--ids ID,...
| --search QUERY) [--format FMT] [--output-format text|json]` (keep the
earliest-mtime copy of each byte-identical format), `delete (--ids ID,... |
--search QUERY) [--format text|json]` (upstream's Delete key), and
`rename --kind --from --to [--format text|json]` (the entity rename behind the
variations report).

## Locking note (`cquarry >= 1.29.9`)

When Calibre holds a write lock past `cquarry`'s `SNAPSHOT_LEASH` (10 seconds),
opening either the primary library or a `--against` secondary library raises
`sqlite3.OperationalError` rather than falling back to an unsafe raw file copy.
Close Calibre (or retry after Calibre's write finishes) before running
`find_duplicates`. The parity ledger rows live in `docs/crosswalk.md`.
