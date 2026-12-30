# extract_isbn

A 1:1 port of kiwidude68's **Extract ISBN** calibre plugin for the
CalibreQuarry plugin system. See the [plugin table](../README.md#plugins)
for minimum host and engine versions.

## Upstream provenance (attribution)

- Upstream repository: https://github.com/kiwidude68/calibre_plugins
- Upstream plugin folder: `extract_isbn`, version tracked: **1.6.7**
- Upstream author: kiwidude (Grant Drake)
- Upstream license: GPL-3; this port is GPL-3 and carries the derivation
  forward (see `cquarry-plugin.toml` `[upstream]`).
- Derivation class: `port`

## What it does (parity contract)

Scans a book's own text for printed ISBNs and adopts the found value into the
library metadata. Upstream's GUI idioms map to CLI twins: the prompt-to-apply
flow becomes the host's dry-run/apply rails; the failure dialog becomes the
per-book report (identical stored / missing stored / none found). The parity
ledger rows live in [`docs/crosswalk.md`](../docs/crosswalk.md).

## Usage

```text
cquarry plugin run --library METADATA_DB extract_isbn scan [--ids IDS | --search EXPR] [--prefixes LIST] [--upgrade-isbn10] [--format text|json] [--json FILE] [--output PATH | --page] [--quiet]
cquarry plugin run --library METADATA_DB --apply --backup-dir BACKUPS extract_isbn scan --ids 21,22
```

The first form is a dry run: the report shows what would change, and its
changed-ids line is pipe-ready. With the host's `--apply` and `--backup-dir`,
missing ISBNs are written through the host's WriteGate after a backup outside
the library. A stored ISBN that differs from the printed one is reported and
never overwritten.

- Select books with `--id` or `--ids` (repeatable and comma-separated), or with
  `--search`. Without a selector the scan covers the whole library.
- `--prefixes` lists the accepted ISBN-13 prefixes (default `977,978,979`).
- `--output PATH` writes the report to a file and `--page` pages it. `--page`
  is for text reports.
- `--json FILE` saves a machine report as well.

The legacy `--dry-run` flag still works but is deprecated and will be removed;
omit `--apply` instead.

## Formats

EPUBs are read through windows of the spine, PDFs through page windows with
Poppler, and TXT files whole. Other formats are reported as deferred.

An unreadable EPUB or text file is reported for its book, and the scan
continues through the selection. A spine file that expands past 32 MiB is
skipped and counted in the book's "no ISBN" detail. A package file past that
limit makes the EPUB unreadable.

## Equivalent ISBNs

Equivalent ISBN-10 and ISBN-13 values are reported as the same ISBN. Pass
`--upgrade-isbn10` to preview replacing an equivalent stored ISBN-10 with
the ISBN-13 found in the file, and add the host's `--apply` and `--backup-dir`
to write it. Conflicting identifiers still require manual review.

If Calibre is busy writing, see
[Locking behavior](../README.md#locking-behavior).
