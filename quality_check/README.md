# quality_check

A 1:1 port of kiwidude68's **Quality Check** calibre plugin for the
CalibreQuarry plugin system. See the [plugin table](../README.md#plugins)
for minimum host and engine versions.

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
host's write gates. The parity ledger rows live in
[`docs/crosswalk.md`](../docs/crosswalk.md).

## Usage

```text
cquarry plugin run --library METADATA_DB quality_check check --family metadata
cquarry plugin run --library METADATA_DB quality_check fix --key fix_title_sort --ids 21,22
cquarry plugin run --library METADATA_DB --apply --backup-dir BACKUPS quality_check fix --key fix_title_sort --ids 21,22
cquarry plugin run --library METADATA_DB quality_check search-epub --pattern 'lorem ipsum'
cquarry plugin run --library METADATA_DB quality_check exclude --check check_title_case --add 21
```

- `check`, `fix`, and `search-epub` select books with `--id` or `--ids`
  (repeatable and comma-separated), or with `--search EXPR`. A blank selector
  is refused.
- All four verbs accept `--format text|json`, `--json FILE`, and `--quiet`.
- `check` and `search-epub` also accept `--output PATH` to write the report to
  a file, or `--page` for interactive text.

## check

`--family` is `all` (default), `metadata`, `missing`, `covers`, `mobi`, or
`epub`. The battery has 19 metadata checks, including a language-aware
`check_title_sort`, 11 missing-data searches, 4 cover modes, 4 MOBI/AZW EXTH
checks, and 41 EPUB checks.

- `--max-tags` sets the limit for `check_excess_tags` (default 5).
- `--initials-mode` accepts `A.B.` (default), `A. B.`, `A B`, or `AB`.

The EPUB checks flag damaged archives. An unexpected error in a check is listed
under check errors, not as a finding. So is a page, stylesheet, or package file
that expands past 32 MiB, which is not loaded. Both replaceable-cover checks
skip protected EPUBs.

### Covers

`--family all` includes cover checks only when you give a cover mode or
threshold. `--family covers` checks for missing covers unless you give one.

| `--cover-mode` | Options | `--cover-op` |
|---|---|---|
| `no-cover` | none | none |
| `size` | `--cover-size KIB` | `lt`, `gt` |
| `dimensions` | `--cover-width PX`, `--cover-height PX`, or both | `lt`, `gt`, `eq`, `neq` |
| `aspect` | `--cover-aspect WIDTH_OVER_HEIGHT` (default 0.66), `--cover-tolerance PERCENT` (default 10) | `lt`, `gt`, `eq`, `neq` |

A threshold selects its mode by itself. `--cover-op` defaults to `lt`. Size and
aspect ratio must be positive and finite. The tolerance must be finite and not
negative; use zero for an exact match. Dimension and aspect checks skip
malformed JPEG frame headers.

## fix

`fix --key KEY` is a dry run until you add the host's `--apply` and
`--backup-dir`. The backup must be outside the library. The legacy `--dry-run`
flag still works but is deprecated and will be removed; omit `--apply` instead.

| Key | What it repairs |
|---|---|
| `fix_swap_author_names` | Swaps "First Last" and "Last, First". Needs a selection |
| `fix_reformat_initials` (alias `fix_author_initials`) | Author initials, in the `--initials-mode` style. Keeps honorifics, suffixes, and punctuation. Needs a selection |
| `fix_ascii_authors` (alias `fix_author_ascii`) | Author names to ASCII. Defers a name without a nonblank ASCII form. Needs a selection |
| `fix_mobi_asin` | ASIN and type fields in MOBI/AZW files (EXTH 113, 504, and 501), and the stored size. Needs a selection |
| `fix_author_sort`, `fix_title_sort` | Stored sort values |
| `check_fix_book_size` | Stored format sizes |
| `check_fix_book_paths` | Book folders and format file names |
| `fix_normalize_fields` | Text fields to Unicode NFC |
| `fix_normalize_notes` | Category notes to Unicode NFC |

A key that needs a selection exits 2 without `--ids` or `--search`. The others
cover the whole library by default. Each book is processed once.

- **`fix_mobi_asin`** edits a copy and replaces the original through the host's
  WriteGate, which verifies the original first. Files with unsupported headers
  are skipped.
- **`fix_normalize_fields`** covers writable fields, including `title` and text
  custom columns. A selection limits tag, series, and custom column renames to
  those books, and series keep their indices. Values in read-only columns are
  reported as deferred.
- **`fix_normalize_notes`** always covers every note, because selectors do not
  narrow it. A missing or already normalized notes database is a no-op.
- Upstream's `cleanup_opf_files` is declined on upstream's own warning never to
  run it against the calibre library itself.

## search-epub

`search-epub --pattern REGEX` searches EPUB contents and shows 25 characters of
context around a match.

- `--scope` takes any of `html,plaintext,css,opf,ncx,zip` (default `html`).
  With `html,plaintext`, both forms of the text are searched.
- Matching ignores case unless you pass `--case-sensitive`.
- `--all-matches` shows every match instead of the first.
- `--exclude-matches` lists the books where nothing matched.
- `--history` lists up to ten distinct recent patterns, newest first.

Unreadable members are reported and the search continues. A member that expands
past 32 MiB is named and skipped.

## exclude

`exclude --check KEY --add ID` stops one check from flagging one book, and
`--remove ID` undoes that. `--list` shows the exclusions, for one check if you
add `--check KEY`. Use one action per call. Exclusions are stored by library
UUID when there is one, with a fallback to existing path-keyed settings.

## Check keys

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

If Calibre is busy writing, see
[Locking behavior](../README.md#locking-behavior).
