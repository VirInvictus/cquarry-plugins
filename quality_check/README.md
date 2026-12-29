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

See the [plugin table](../README.md#plugins) for minimum host and engine
versions.
Cover dimension and aspect checks skip malformed JPEG frame headers.

Verbs:

- `check [--family all|metadata|missing|covers|mobi|epub] [--ids ID,... | --search QUERY] [--max-tags N] [--initials-mode A.B.] [--cover-mode no-cover|size|dimensions|aspect] [--format text|json]`:
  runs the full check battery (19 metadata checks including language-aware
  `check_title_sort`, 11 missing-data saved searches, 4 cover modes, 4 MOBI/AZW
  EXTH checks, and 41 EPUB structure/jacket/cover/conversion/style checks).
  `--max-tags` defaults to 5. For cover checks, use `--cover-size KIB`, `--cover-width PX` and/or
  `--cover-height PX`, or `--cover-aspect WIDTH_OVER_HEIGHT`. Select a
  comparison with `--cover-op` (default `lt`): use `lt` or `gt` for size, and
  `lt`, `gt`, `eq`, or `neq` for dimensions and aspect ratio. The aspect
  ratio defaults to 0.66.
  `--cover-tolerance PERCENT` sets the aspect ratio tolerance (default 10).
  Use positive, finite values for size and aspect ratio. The tolerance
  must be finite and non-negative. Use zero for an exact match.
  Damaged EPUB members produce an archive-corruption finding. Both
  replaceable-cover checks skip protected EPUBs.
- `fix --key KEY [--ids ID,... | --search QUERY] [--initials-mode A.B.] [--format text|json]`:
  dry-run by default; `--apply` executes behind the host's WriteGate and
  mandatory out-of-tree backup rail. `fix_swap_author_names`,
  `fix_reformat_initials`, `fix_ascii_authors`, their aliases, and
  `fix_mobi_asin` require `--ids` or `--search` and exit 2 without one. The
  other keys cover the whole library by default. Supported keys: `fix_swap_author_names`,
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
  per-library check exclusions. Supply a key from [Check keys](#check-keys)
  and at most one action. Missing-data checks are non-excludable.
  Exclusions follow the library UUID when available, with a fallback to
  existing path-keyed settings.

### Check keys

These are the names `check` reports and `exclude --check` accepts. The
`check_missing_...` keys cannot be excluded.

- **Metadata:** `check_author_sort`, `check_authors_case`,
  `check_authors_commas`, `check_authors_initials`, `check_authors_no_commas`,
  `check_authors_non_alphabetic`, `check_authors_non_ascii`, `check_dup_isbn`,
  `check_duplicate_series`, `check_excess_tags`, `check_html_comments`,
  `check_isbn`, `check_no_html_comments`, `check_pubdate`, `check_series_gaps`,
  `check_series_pubdate`, `check_title_case`, `check_title_sort`,
  `check_titles_series`
- **Covers:** `check_cover_aspect`, `check_cover_dimensions`,
  `check_cover_no_cover`, `check_cover_size`
- **MOBI:** `check_mobi_clipping_limit`, `check_mobi_missing_asin`,
  `check_mobi_missing_ebok`, `check_mobi_share_disabled`
- **EPUB:** `check_epub_address_tags`, `check_epub_adobe_meta_tags`,
  `check_epub_bookmark`, `check_epub_broken_images`, `check_epub_converted`,
  `check_epub_corrupt_zip`, `check_epub_css_justify`, `check_epub_css_margins`,
  `check_epub_css_no_margins`, `check_epub_drm`, `check_epub_embedded_fonts`,
  `check_epub_files_missing`, `check_epub_font_face`,
  `check_epub_guide_broken`, `check_epub_html_oversize`,
  `check_epub_inline_margins`, `check_epub_inline_xpgt`,
  `check_epub_inside_epub`, `check_epub_itunes`, `check_epub_jacket`,
  `check_epub_javascript`, `check_epub_legacy_jacket`,
  `check_epub_multiple_jackets`, `check_epub_namespaces`,
  `check_epub_no_container`, `check_epub_no_jacket`,
  `check_epub_no_repl_cover`, `check_epub_no_svg_cover`,
  `check_epub_non_dc_metadata`, `check_epub_not_converted`,
  `check_epub_os_artifacts`, `check_epub_repl_cover`,
  `check_epub_smarten_punctuation`, `check_epub_svg_cover`,
  `check_epub_toc_broken`, `check_epub_toc_hierarchy`, `check_epub_toc_size`,
  `check_epub_unmanifested_files`, `check_epub_unused_css`,
  `check_epub_unused_images`, `check_epub_xpgt_margins`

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
