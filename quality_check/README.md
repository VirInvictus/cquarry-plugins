# quality_check

A 1:1 port of kiwidude68's **Quality Check** calibre plugin for the
CalibreQuarry plugin system.

## Upstream provenance (attribution)

- Upstream repository: https://github.com/kiwidude68/calibre_plugins
- Upstream plugin folder: `quality_check`, version tracked: **1.15.0**
- Upstream author: kiwidude (Grant Drake); the Quality Check fork Charles
  Haley maintained was returned upstream and is not a source of truth
- Upstream license: GPL-3; this port is GPL-3 and carries the derivation
  forward (see `cquarry-plugin.toml` `[upstream]`).
- Derivation class: `port`

## What it does (parity contract)

A battery of checks over the library: cover size and dimensions, ePub
structure and style, MOBI/AZW EXTH checks, and metadata quality, plus the
saved-regex ePub content search and the fix actions (author formats, stored
sizes, MOBI ASIN/cdetype). Upstream's GUI idioms map to CLI twins: the check
results display becomes the audit report; the fixes become verbs behind the
host's write gates. The save-to-disk orphan cleanup stays declined on
upstream's own warning (never run against the calibre library itself).

Use either `--ids` or `--search` to select books. The EPUB family flags
damaged archives and reports unexpected check errors. EPUB search continues
past unreadable members and searches both representations with
`--scope html,plaintext`. A page, stylesheet, or package file that
expands past 32 MiB is not loaded. A check that needs it is listed under
check errors, not as a finding, and EPUB search names the skipped member.

## Status

Quality Check requires CalibreQuarry 4.21.0 and cquarry 2.19.2 or newer.
Cover dimension and aspect checks skip malformed JPEG frame headers.

Verbs:

- `check [--family all|metadata|missing|covers|mobi|epub] [--ids ID,... | --search QUERY] [--max-tags N] [--initials-mode A.B.] [--cover-mode no-cover|size|dimensions|aspect] [--format text|json]`:
  runs the full check battery (19 metadata checks including language-aware
  `check_title_sort`, 11 missing-data saved searches, 4 cover modes, 4 MOBI/AZW
  EXTH checks, and 41 EPUB structure/jacket/cover/conversion/style checks).
  For cover checks, use `--cover-size KIB`, `--cover-width PX` and/or
  `--cover-height PX`, or `--cover-aspect WIDTH_OVER_HEIGHT`. Select a
  comparison with `--cover-op`: use `lt` or `gt` for size, and
  `lt`, `gt`, `eq`, or `neq` for dimensions and aspect ratio.
  `--cover-tolerance PERCENT` sets the aspect ratio tolerance (default 10).
  Damaged EPUB members produce an archive-corruption finding. Both
  replaceable-cover checks skip protected EPUBs.
- `fix --key KEY [--ids ID,... | --search QUERY] [--initials-mode A.B.] [--dry-run] [--format text|json]`:
  dry-run by default; `--apply` executes behind the host's WriteGate and
  mandatory out-of-tree backup rail. Supported keys: `fix_swap_author_names`,
  `fix_reformat_initials` (alias `fix_author_initials`), `fix_ascii_authors`
  (alias `fix_author_ascii`), `fix_author_sort`, `fix_title_sort`,
  `check_fix_book_size`, `fix_mobi_asin` (atomic stdlib EXTH 113/504/501
  updater plus stored-size refresh), `fix_normalize_fields` (NFC
  normalization across writable fields, including `title` and text
  custom columns. With `--ids` or `--search`, built-in tag and series
  renames affect only selected books; without a selector, normalization
  covers the whole library. Editable custom series and normalized text
  columns normalize through scoped entity renames that retain their
  indices, non-normalized text keeps the per-book gated write, and
  non-NFC values in read-only columns are reported as deferred), and
  `check_fix_book_paths` (preview or apply folder and format-name repair
  through WriteGate). MOBI EXTH repair stages a copy and applies it through
  the same gate, which verifies the original and updates the stored size.
  Preview and apply skip unsupported MOBI headers before planning a repair.
  `fix_normalize_notes` plans the whole-sidecar NFC pass through the host's
  notes gate and applies it behind the snapshot rail; selectors do not
  narrow the whole-library pass, and an absent or already-normalized
  sidecar is a no-op.
  `cleanup_opf_files` stays declined per upstream's warning.
  Fixes process each book once. ASCII author repair defers names without a
  nonblank ASCII form. Initials formatting keeps honorifics, suffixes,
  and punctuation.
- `search-epub --pattern REGEX [--scope html,plaintext,css,opf,ncx,zip] [--case-sensitive] [--all-matches] [--exclude-matches] [--ids ID,... | --search QUERY] [--format text|json]`:
  saved-regex content and archive-entry search with 25-character context.
  Matching is case-insensitive by default.
  `search-epub --history` lists up to ten distinct recent search patterns,
  newest first.
- `exclude --list [--check KEY] | --check KEY --add ID | --check KEY --remove ID [--format text|json]`:
  per-library check exclusions. Supply a known check key and at most one
  action. Missing-data checks are non-excludable.
  Exclusions follow the library UUID when available, with a fallback to
  existing path-keyed settings.

`check` and `search-epub` support `--output PATH` for a guarded export or
`--page` for interactive text. Both reject explicitly empty book selectors.

## Locking note (`cquarry >= 1.29.9`)

When Calibre holds a write lock past `cquarry`'s `SNAPSHOT_LEASH` (10 seconds),
opening the library raises `sqlite3.OperationalError` rather than falling back
to an unsafe raw file copy. Close Calibre before running `quality_check`.
The parity ledger rows live in `docs/crosswalk.md` at the repository root.

All four verbs accept `--json FILE` and `--quiet`. Select books with
`--id` or `--ids` where a verb has a book selector. `check --family all`
includes cover checks only when a cover mode or threshold is supplied.
`--initials-mode` accepts `A.B.`, `A. B.`, `A B`, or `AB`.
