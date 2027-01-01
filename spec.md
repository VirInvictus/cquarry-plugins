# cquarry-plugins spec

The contract. Read before changing semantics.

## Purpose

This repository holds the GPL-3 plugins for the CalibreQuarry plugin system.
Eight plugins are 1:1 ports of the same-named plugins from
kiwidude68/calibre_plugins (Quality Check, Extract ISBN, Find Duplicates,
Count Pages, Modify EPUB, Manage Series, Resize Cover, and Import List): each reproduces its
upstream plugin's functional contract exactly, with GUI idioms mapped to named
CLI twins. The CalibreQuarry host is MIT and lives in a separate repository; the import boundary is one-way (plugins depend on the
host API; the host never imports from this repository), so the MIT license of
the host and the GPL-3 license of these plugins coexist cleanly. Original
curation plugins adapt author-owned CalibreQuarry scripts and use the same
manifest and host gates. Tag Mapper and Verify Formats were written here and have
no script behind them.

## Semantics

### The manifest contract

Every plugin declares itself in a `cquarry-plugin.toml` at its package root:

| Field | Meaning |
|---|---|
| `schema` | Manifest schema version; the host refuses values it does not know, fail-closed. |
| `name` | Plugin name; must equal the directory name. Unique across a source. |
| `version` | The plugin's own numeric SemVer core, independent of this repository's VERSION and the upstream version. It tracks changes to the plugin's payload and CLI, including check and report fixes. |
| `api_version` | The host plugin-API contract the plugin targets (integer). The plugins in this source target 4. |
| `license` | SPDX expression; `GPL-3.0-only` for every plugin in this repo. |
| `capabilities` | Subset of `read`, `write`, `network`. `read` is the floor; `write` requires the host's approval harness; `network` is declared and every fetch is logged by the host. |
| `entry` | `module:function` registration hook the host imports and calls from the plugin directory. |
| `description` | A single, nonempty line summarizing the plugin's supported work. |
| `[requires]` | Minimum host and engine versions. Plugins that depend on catalogue, cover, or guarded format fixes declare the engine floor described below. |
| `[upstream]` | Source repository, source plugin directory or script path, source version, license, and derivation class. A plugin written here names this repository, its own directory, and the version it first shipped with. |
| `[verbs]` | One `[verbs.NAME]` table per registered verb, nonempty. `summary` names the verb's work; `effects` lists `library_read`, `library_write`, `file_write`, `config_write` (settings kept by the plugin), `network`; `scope` names what a selection covers (`none`, `optional`, `required`); an optional integer `version` tracks the verb's own contract. |
| `[verbs.NAME.input]` | The verb's flags as typed properties: `type` with optional `enum`, `minimum`, `maximum`, `default`; repeatable flags declare `type = "array"` with `items`, and `required` names the inputs the verb refuses to run without. The lint suite checks the declared flags, types, choices, and defaults against the live argparse parser. |
| `[verbs.NAME.output]` | The report schema the verb emits. |
| `[verify]` | Optional `probes` list of plugin verb and argument strings. The host runs each as a dry run against a fresh scratch library, never against the live library. Modify EPUB uses an empty selection so the probe can run without Calibre. |

### The version floors (fail-closed)

`[requires]` carries two explicit dependency floors, never inherited or
defaulted:

- `requires.cquarry`: the minimum supported cquarry engine. The host judges
  this against the engine the process actually imported (its `__version__`),
  never against distribution metadata, which can lag a checkout.
- `requires.calibrequarry`: the minimum supported host. Every plugin here
  needs CalibreQuarry 5.13.2 or newer for the shared report check. Import List
  needs 5.26.0 to create a book without a series. Count Pages needs 5.31.1,
  because https downloads crash on 5.27.1 to 5.31.0. Quality Check needs
  5.33.0, because an older host with cquarry 3.19.0 or newer
  splits a renamed tag or author at its separator. Find Duplicates needs 5.34.0
  for the host's book merge, and cquarry 3.21.1, because an older engine moves
  a folder to the trash even when another book uses it.

A host brings its own engine minimum. CalibreQuarry 5.13.2 requires cquarry
3.4.0, 5.26.0 requires 3.12.0, 5.31.1 requires 3.18.0, 5.33.0 requires
3.19.1, and 5.34.0 requires 3.21.0, so a lower `requires.cquarry` states what the plugin itself uses and
does not make an older engine installable.

All three version gates (`schema`/`api_version` plus the two floors) are
checked by the host at install, update, and load, naming the version found,
the floor required, and the fix. In this repository, the floors are declared
honestly and re-pinned when the releases they name actually cut; the lint
suite validates manifest structure and that every host floor is at least 5.13.2.

The [plugin table](README.md#plugins) mirrors the current manifest versions
and floors. The fourteen search consumers on cquarry 2.19.2 use the clean
tag-hierarchy rule. So do Find Duplicates and Verify Formats, which are pinned
higher for scored name matching and receipts. A tag containing an empty hierarchy component is an
opaque root and is excluded from ancestor matches. Existing search results
for well-formed hierarchies keep their engine semantics.

### Shared storage and report behavior

These rules apply to every plugin on host API 4. The next section holds what
is specific to each plugin.

- **Selection.** Book ID selectors accept repeatable `--id` and `--ids`
  spellings and comma-separated IDs, and duplicate IDs do not repeat work.
  Where a verb offers `--search`, searching and selecting by ID are mutually
  exclusive. An explicitly blank search or an explicitly blank ID selector
  is rejected, before planning for verbs that write.
- **Reports.** Report files use the host's guarded output API. A verb with
  JSON output can also save the same report with `--json FILE` outside the
  library. Its normal output format and exit status still apply when the
  report is saved. For every verb with a JSON report, the file and stdout
  JSON are identical, and interactive progress stays out of JSON reports.
  The pager is opt-in for text written to stdout.
- **Report destinations.** Every verb checks its report destination before any
  work, and a refused one is exit 2 with no report. The library, a directory, an
  unwritable parent, and a path that collides with an input are refused. The
  saved file is written before JSON goes to stdout, so a late write failure is
  exit 2 without a stdout report. Audit ISBNs is the exception: it prints first
  and then saves.
- **Quiet mode** suppresses progress or detail while retaining results and
  errors.
- **Writes** go through PlanGate and WriteGate, with the host's apply and
  backup rails. A catalogued write runs before its report is emitted, so a
  failed apply is reflected in the saved file and the stdout payload where
  the verb emits one on failure; Modify EPUB and Count Pages carry `applied`
  and `exit_code` in those reports, and Manage Series, Resize Cover, Tag
  Mapper, and Import List surface the apply's own exit code without
  emitting a JSON report.
- **State.** Persistent exemptions and exclusions use the host library key
  (UUID first, path hash for libraries without a UUID). Reads fall back to the
  old resolved database path when the host key is absent, and editing that
  entry saves it under the host key. Hash caches and search history live in
  the per-plugin cache directory.
- **Read-only curation tools** acquire their library data from the host
  context. Requested reports and Spot Check ledger writes use guarded paths
  outside the library.
- **Damaged files.** A damaged EPUB produces a per-book finding, failure, or
  skip according to the plugin's report contract below.

CLI contract tests exercise selection, report containment, and encoded EPUB
package paths against the independently loaded plugins.

### Plugin contracts

#### Audit Cover Aspect

Skips unusable cover paths. Quiet text output carries distinct book IDs.

#### Audit ISBNs

The selected search scope applies before tag filtering and sampling.
Unresolved book paths are skipped and formats are read within the selected
library. Positive limits govern the selection and the printed-number
threshold. Empty selections succeed and emit an empty result.

ISBN evidence allows bounded horizontal separators between digits. Copyright
year advisories use the first scan window, ignoring statutory Act years. The
EPUB container's declared package identifies extensionless content, with the
first OPF as fallback.

`--evidence` adds a bounded report with source-format digests, per-member or
per-page locators, ISBN validation, date candidates, and coverage.

#### Audit Truncation

Compares a stored count of zero with the PDF. Quiet text output carries
distinct book IDs.

#### Comments Census

Checks prose outside tags and comments. JSON is available on stdout.

#### Compress PDF

Holds catalogued replacement pending independent preservation verification.
Preview and apply of a derived reading copy require an explicit new
destination outside the library, a successful Poppler preflight for
encryption, forms, JavaScript, tagged structure, signatures, and attachments,
and an unchanged page count.

The candidate is compared with the source in preview and apply. Text that is
mostly missing or different, a page of another size or rotation, a render past
`--max-page-difference`, a page that matches another source page, or an image
reduced below `--min-image-ppi` holds the copy. So does losing bookmarks, web
links, annotations, or layers, unless `--allow-reviewed-loss` accepts it. A
comparison that could not run is reported and never counted as passed. These
checks establish eligibility for reading-copy export. The inspection report cannot replace a scoped PDF even
when it was filtered by size.

An export creates a new file when hard links are unavailable and refuses a
destination that already exists. JSON is available on stdout.

#### Content Duplicates

`scan` rejects explicitly empty selectors and distances outside 0 to 64,
accepts zero fingerprints, and fingerprints EPUB text with scripts and styles
removed and entities decoded.

`compare` takes two to eight explicit loose files or catalogued formats. The
read-only report separates exact byte identity from directional text overlap
and records matched, missing, extra, reordered, and unverified segments.
Coverage is explicitly limited by the extractor and the comparison budget.

#### Conversion Overrides

Quiet text output carries distinct book IDs. JSON is available on stdout.

#### Count Pages

The handler stays stdlib-only and calls the installed Calibre CLI for the
upstream calculation algorithms. One worker handles the local measurements for
a selection, loads and verifies the readability model at most once, and
returns a result or error for each input. A worker failure includes the last
nonblank line from each of its streams.

Metric columns must be editable integer or float columns, validated before
measuring. Apply requires an explicit selection. Unavailable requested metrics
are row errors. A row error cancels all writes in the selection and preserves
available metrics in the report. Download failures are recorded per provider
and allow the next provider to be tried. Downloaded native counts record an
external algorithm marker and an empty source format.

#### Extract ISBN

Compares valid ISBNs in canonical ISBN-13 form and upgrades an equivalent
stored ISBN-10 only by explicit request through the write gate. EPUB text
members are loaded up to 32 MiB decompressed, and a larger one is reported.

#### Find Duplicates

`remove-duplicate-formats` selects stdout JSON with `--output-format json` and
uses `--format` for the ebook format filter.

Malformed binary hash-cache entries are skipped, and so are authorless records
when matching authors across libraries. Exemptions require at least two
distinct members. Repeat `--author` for exact author names containing commas.
In-library `search --prefer` ranks the report and suggests a keeper.

A merge requires an explicit keeper ID. `PlanGate.plan_merge_books` moves the
formats, extra files, highlights and bookmarks and trashes the absorbed books,
and the plugin's own field rules follow in the same batch. A dry run shows the
engine's preview. Content that can't be carried refuses the merge with exit 1,
before any backup, unless `--drop-uncarried` accepts the loss. A missing
keeper file, an occupied trash folder, a folder shared with any other book, or
a failed format check always refuses. The plan lists each absorbed book's
cover, series and custom columns that stay behind. An unset publication date is
filled only from a dated source.

Duplicate-format removal and deletion process each ID once, and unreadable
formats are skipped during hashing. Trash is opt-in for both. Trashing a
duplicate format leaves any file that another catalogue entry also names.
`delete --trash` refuses the whole selection with exit 1, before any backup,
when another book uses a selected book's folder. Paths match in either slash
direction and any ASCII letter case. Without `--trash` only the row is removed.

An entity rename covers the library by default. `--ids` or `--search` limits
it to those books, and an empty selection is refused. The new name is always
stored as one name, even when it contains a comma or `&`.

`variations --match scored` reports pairs and never clusters, because
similarity does not chain. It leaves out names with no books, and `pair_count`
is the full total even when `--limit` shortens the list. `--threshold` and
`--limit` are refused with the other matchers.

#### Library Codes

Uses the bounded network gate and plans identifier changes before apply.
Explicit cache and misses paths are validated before the selection is
processed, and default paths before they are used. Work fallback requires a
full title match and compatible author evidence, and caches the result by full
title and author. Books without an ISBN are looked up only with
`--title-author`, under the same match rule and always as work-level. Editions
with different codes are held. An interrupted lookup cancels identifier writes and retains
responses when caching is enabled. Existing classification codes are preserved
unless the operator requests a refresh.

Classification evidence is recorded per MODS record. Conflicting schemes and
ambiguous matches are held. Explicit record choice applies to one book through
the write gate. JSON is available on stdout.

#### Manage Series

Applies explicit ordered rows through the series, custom series, and
empty-book actions. Unchanged series and indices need no write. Conflicting
indices require an explicit override before apply. The first existing index is
preserved when no start or indent override applies. Outdents advance to the
next coarser boundary, and the Calibre title worker writes its sort order to a
separate JSON file.

#### Modify EPUB

Calls the installed Calibre CLI on scratch copies, and reports a worker
failure the way Count Pages does. Calibre's internal `Last| First` author
spellings are unpiped before any EPUB metadata or jacket write.

The candidate must pass archive checks before the format plan can reach the
guarded write path. Signed or rights-managed archives and ambiguous protection
are refused. Known font obfuscation must identify existing, declared font
resources, and the candidate must retain their declarations and bytes.

Every changed candidate is compared with its original in preview and apply. A
lost document, internal link, anchor, or displayed image holds it unless an
enabled operation removes that item by design or the original link was already
broken. When Bindery is installed, its public `verify` command adds text,
formatting, image, and metadata comparison. Without it the report says so, and
a comparison that did not run is never reported as passed. `--epubcheck` also
holds a candidate that adds validator errors. A held or failed book cancels a
catalogued batch.

Replacing a jacket preserves its spine position. New jackets go at the start
or immediately after a declared first cover, with an option to append at the
end.

Preset output stays separate from the standalone EPUB paths, cover, and
stylesheet. Standalone paths and options are validated before saving the
preset. Single-file apply reports success after installation, and an explicit
`--output` requires a new file. JSON output stays on stdout, with write status
on stderr.

Standalone batch export maps each repeated `--file` to its basename under
`--export-dir`. It checks the full mapping and rejects existing or duplicate
destinations before processing. Preview and apply report each input and
destination in order. Apply writes new EPUBs only for changed files, preserves
the source files, and continues after individual failures, returning exit 1 if
any occur. Exports create new files when hard links are unavailable.

#### Quality Check

`check` reports the checks that failed to run apart from its findings. It and
EPUB search refuse explicitly empty selectors. Cover size accepts less-than
and greater-than comparisons, and unusable cover paths are skipped. Exclusions
take one action per call and require a known check key when specified.

Damaged EPUB members are reported as archive corruption. Integrity is checked
by streaming, so images and fonts are never held in memory. Text members are
loaded up to 32 MiB decompressed, and a larger one is a check error.
Replaceable-cover checks skip protected EPUBs. EPUB search matches
case-insensitively by default, searches HTML and plaintext independently when
both are selected, and keeps the ten newest distinct patterns.

Each fix processes a selected book once, and JSON apply keeps the report on
stdout. Author-name and MOBI ASIN fixes require an explicit selection. ASCII
author repair defers a name when no nonblank ASCII approximation is available.
Initials repair preserves honorifics, suffixes, and punctuation. Drifted book
folders are repaired through the host's planning and write gates. MOBI EXTH
repairs validate the header in preview and apply, use scratch copies, and make
a guarded atomic replacement that refuses a stale source and updates the
registered size.

For NFC normalization, `--ids` and `--search` limit built-in tag and series
renames to the selected books through `PlanGate.plan_rename_entity`.
Unselected books retain their entity links and series indices. Without a
selector, normalization applies throughout the library. Editable custom series
and normalized text custom columns normalize through the same scoped rename
seam with their indices retained. Non-normalized text keeps the per-book gated
write. `fix_normalize_notes` runs the whole-sidecar NFC pass through the
host's notes gate. Selectors do not narrow it, and an absent or
already-normalized sidecar is a no-op. A sidecar the engine refuses to read is
exit 2 with nothing applied.

#### Import List

Reads a local list and never opens a network connection. Each row is matched,
ambiguous, or missing. A valid ISBN in the library decides first, then the
strictest title and author step that finds any book. More than one book at
that step is ambiguous, and an ambiguous row is never written.

Only the fields named by `--update` are written, and an empty cell never
clears one. A value the library already holds keeps its spelling, so an update
cannot recase other books. Two rows for one book use the first. One value that
does not fit its field cancels the write. A missing book is created only when
its row has a title. A row with a series creates the book in that series, and
its identifiers are not written. A row without one creates a plain book with its
identifiers.

#### Resize Cover

Measures each selected cover, applies the size rules, and resizes the rest in
a temporary folder, in preview and apply. Target sizes use Qt's integer
arithmetic whichever backend runs, and a result that is not a JPEG of the
planned size is an error. One unreadable or failed cover cancels the batch.

The host backs up only `metadata.db`, so an apply first copies every cover it
will replace into a new folder under the backup directory and resizes from
those copies. It refuses to write if a live cover no longer matches its copy.
The copies are removed when nothing was written and kept otherwise.

#### Spot Check

Uses TSV and text files. Report and review paths are validated before they are
opened. The ledger must be a separate file outside the library when importing
verdicts. Review output includes one import command per chunk with the selected
library, ledger, and IDs path. Import requires one verdict per emitted book ID
and preserves tabs in ledger notes.

#### Tag Mapper

Applies an ordered TOML rule file to one field value at a time. A rule never
depends on a book's other values, so a value gives the same result in every
book. A rule file is refused when a second run would change its results again.
Literal patterns are checked without a library, and every value in the
selection is checked before any write.

A value replaced by one other value is planned as an entity rename, restricted
to the selected books when there is a selection. Other changes are planned per
book. The preview predicts the stored spelling and order: an existing spelling
wins over a rule's, a case-only change needs every book that shares the value,
and books that join an existing series keep their index. A plan that would
leave a book without an author is refused.

#### Verify Formats

All three verbs are read-only against the library. `scan` checks structure and
never counts an unavailable external validator as a defect. `baseline` keeps a
SHA-256 manifest in the plugin cache, keyed by library identity, and rewrites
it only with `--update`, reporting the differences. A scoped update keeps the
entries outside its selection. A file found damaged, missing, or unreadable
keeps its trusted hash. A book whose catalogue row cannot be read is recorded
and never stops a sweep, and an update keeps its recorded hashes. `scan` reports
a stored size that is not a number as a size mismatch. A corrupt
manifest, or one with an unexpected schema version, is refused instead of
being treated as empty.

`reconcile` compares explicit replica copies with that baseline. Independence
domains are declared by the operator and never inferred. A preservation
receipt can explain a changed replica: a completed receipt from this library
whose bytes and predecessor chain link back to the trusted baseline. Identical
unexpected bytes on two or more replicas flag a matching corrupt set. The
report plans known-good candidates and never restores, transfers, or deletes
a file. A scoped pass reports only on the selected books.

Each verb records its progress in the plugin cache. `--resume` continues an
interrupted pass and reuses a result only while the file keeps its size and
modification time. An unfinished pass never changes the baseline.

`--restore-request` writes a proposal for the files the operator names with
`--restore`. Both the library file and the replica copy are read again first.
An item is refused when the copy does not match the baseline, when the library
file already does, or when a receipt records the library's change. One refusal
withholds the whole request.

### Source discovery

A directory containing a `cquarry-plugin.toml` at its root is a plugin. A
repository holding one such manifest is a single-plugin source; a repository
holding several (one per plugin directory, this repository's shape) is a
multi-plugin source. Detection is by discovery. A plugin can use relative
imports within its own directory. The host discovers and verifies each
plugin directory independently.

### Attribution

Every plugin derived from upstream carries, in its README: the upstream
repository and plugin folder, the upstream version this port tracks, the
upstream license, and the derivation class (`port` for code derived from
upstream GPL-3, `clean-room` for reimplementations, `original` for
new plugins). When an original plugin adapts a CalibreQuarry script, the
manifest identifies the MIT source and the plugin carries its license notice.
The repository's LICENSE is GPL-3.0-only and covers every
plugin; no GPL code enters the MIT host repositories, ever.

### Versions

`VERSION` at the repository root is the tooling version (CI, release
tooling); it moves with `pyproject.toml` and the newest patchnotes heading
(`tests/test_version.py` pins all three). Each plugin's manifest version is
that plugin's own lineage.

### Upstream sync

`docs/upstream-sync.md` carries dated entries recording which upstream commit
this repository's ports track and what changed in each upstream window. The
GPL obligation runs both ways: carrying upstream changes cleanly, or
recording the divergence here.

## Non-goals

- No host code: the plugin system itself lives in CalibreQuarry.
- No pip packaging: plugins are git-sourced directories loaded by manifest.
- No GUI: every surface is CLI-shaped by design.
