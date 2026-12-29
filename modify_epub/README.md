# Modify EPUB

Preview or apply upstream EPUB transformations. The engine runs through the existing Calibre executable on a scratch copy.

## Upstream provenance (attribution)

- Upstream repository: [kiwidude68/calibre_plugins](https://github.com/kiwidude68/calibre_plugins)
- Upstream plugin folder: [`modify_epub`](https://github.com/kiwidude68/calibre_plugins/tree/9bb4e541aeb5dd97cebe9a69dc90eccc747e960d/modify_epub), version tracked: **1.8.15**
- Upstream license: GPL-3.0 (see the manifest's `[upstream]` section)
- Derivation class: `port`

See the [plugin table](../README.md#plugins) for minimum host and engine versions.

```text
cquarry plugin run --library METADATA_DB modify_epub modify --ids 21,22 --remove-calibre-bookmarks --remove-os-artifacts
cquarry plugin run --library METADATA_DB --apply --backup-dir BACKUPS modify_epub modify --ids 21 --remove-unused-images
```

Select the operations as flags or load a JSON `--preset` mapping upstream
option names such as `"remove_os_artifacts"` to booleans. Explicit flags
override the preset. Use `--save-preset FILE` to save the selected options.
The preset destination must be outside the library and separate from the EPUB
input and output, cover, and stylesheet. Use `--extra-css` for the stylesheet
and `--margin-top`, `--margin-right`, `--margin-bottom`, or
`--margin-left` for conversion overrides. `--output-profile` controls
cover and jacket rendering. Select via `--id` or `--ids`, `--search EXPR`,
or `--file`. Each operation accepts a corresponding `--no-...` override.
Use `--json FILE` for a separate machine report and `--quiet` to suppress
routine details. See the [operation table](../docs/crosswalk.md#modify_epub-1815-upstream-modify_epub)
for the full list.
The original EPUB stays in place during preview. Apply keeps the first
`ORIGINAL_EPUB` by default. Use `--no-save-original` to opt out.

With `--format json`, apply status goes to stderr and stdout carries the
report. Signed or rights-managed EPUBs, ambiguous protection, missing required
covers, and malformed archives produce per-book errors. A known font
obfuscation declaration must reference an existing manifest-declared font.
The candidate must preserve its declaration and bytes. A book error cancels the batch before apply.
Margin values must be finite. The install probe checks the CLI in a scratch
library and uses an empty selection, so it does not need Calibre.

## Content checks

Preview and apply both compare every changed copy with its original. A held
copy is never installed or exported, the command exits 1, and one held book
cancels a catalogued batch.

The plugin compares the archive itself. It holds an edit that removes a
document, an internal link or contents entry, a link's target anchor, or an
image a page shows, unless one of these explains the loss:

- a jacket operation removed or rewrote that jacket page
- a cover operation removed or rewrote a page with no text
- `--remove-unmanifested-files` removed a document the package never listed
- the link was already broken in the original

The report's `structure` object lists unexplained losses under `lost` and
the explained ones, with their reason, under `expected`.

When `bindery` is on PATH, its `verify` command adds a content comparison.
An edit is also held if it:

- loses more text than it gains, outside a jacket being replaced
- loses headings, emphasis, or other formatting outside a jacket page that an
  enabled operation may change
- drops an image without a cover, unused-image, or unmanifested-file operation
- changes package metadata without `--update-metadata`

Without `bindery` the report says that comparison was unavailable. A version
too old to compare formatting reports `markup_compared` as false.

If the only removal enabled is `--remove-legacy-jackets`,
`--remove-all-jackets`, `--smarten-punctuation`, `--remove-page-map`, or
`--remove-calibre-bookmarks`, use `--allow-reviewed-loss` to accept a text
loss and record the reason in the report. With two or more of them enabled
the hold stands. The flag does not excuse any other loss.

Add `--epubcheck` to validate both copies with
[EPUBCheck](https://www.w3.org/publishing/epubcheck/) and hold an edit that
introduces errors. Problems the original already had do not hold it. The
result is inconclusive when a fatal error stopped the original's validation.

## Jackets and standalone files

`--add-replace-jacket` keeps an existing jacket at its spine position. A new
jacket goes at the start, or immediately after a cover declared as the
first spine item. Use `--jacket-end-book` to append a new jacket instead.

For a standalone EPUB outside the library, use `--file INPUT` and optionally
`--output NEW_FILE`. Applying without `--output` atomically replaces the
standalone input. With `--output`, the path must be new and the source stays
in place. A standalone apply reports success after installing the output.
These edits can use `--cover IMAGE` for cover replacement.
Metadata and jacket updates use catalogued books. The original-preservation
flags apply only in library mode. Standalone use prints a warning when
either flag is passed.

## Standalone batch exports

Repeat `--file` with `--export-dir` to preview a batch of standalone EPUBs.
Use the same command with the host's `--apply` and `--backup-dir` flags to
export changed books.

```sh
cquarry plugin run --library METADATA_DB modify_epub modify \
  --file 'staging/Book One.epub' --file 'staging/Book Two.epub' \
  --export-dir reviewed --remove-calibre-bookmarks --format json
```

Each export uses the input's basename inside the export directory. All
paths are checked before any EPUB is processed. An input or destination
inside a Calibre library, a duplicate or existing destination, or a
conflicting report or preset path is a usage error (exit 2). Use
`--output` only with the single-file form.

The report lists every input and destination in command order. Changed
books are `planned` in preview and `completed` after export. Unchanged
books are `skipped`. A `held` row lost content and was not exported. A
`failed` row includes an error. The other inputs are still processed, and
any held or failed file gives exit 1. Preview
writes no EPUBs, and apply preserves the input files and any destination
that appears after the initial path checks.
