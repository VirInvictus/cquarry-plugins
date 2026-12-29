# cquarry-plugins spec

The contract. Read before changing semantics.

## Purpose

This repository holds the GPL-3 plugins for the CalibreQuarry plugin system.
The three proof-of-concept plugins are 1:1 ports of the same-named plugins from
kiwidude68/calibre_plugins (Quality Check, Extract ISBN, Find Duplicates):
each reproduces its upstream plugin's functional contract exactly, with GUI
idioms mapped to named CLI twins. The CalibreQuarry host is MIT and lives in a
separate repository; the import boundary is one-way (plugins depend on the
host API; the host never imports from this repository), so the MIT license of
the host and the GPL-3 license of these plugins coexist cleanly. Original
curation plugins adapt author-owned CalibreQuarry scripts and use the same
manifest and host gates.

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
| `[upstream]` | Source repository, source plugin directory or script path, source version, license, and derivation class. |
| `[verify]` | Optional `probes` list of plugin verb and argument strings. The host runs each as a dry run against a fresh scratch library, never against the live library. Modify EPUB uses an empty selection so the probe can run without Calibre. |

### The version floors (fail-closed)

`[requires]` carries two explicit dependency floors, never inherited or
defaulted:

- `requires.cquarry`: the minimum supported cquarry engine. The host judges
  this against the engine the process actually imported (its `__version__`),
  never against distribution metadata, which can lag a checkout.
- `requires.calibrequarry`: the minimum supported host. API 4 in this
  repository requires CalibreQuarry 3.101.0 or newer.

All three version gates (`schema`/`api_version` plus the two floors) are
checked by the host at install, update, and load, naming the version found,
the floor required, and the fix. In this repository, the floors are declared
honestly and re-pinned when the releases they name actually cut; the lint
suite validates manifest structure and that the API 4 host floor is compatible.

The [plugin table](README.md#plugins) mirrors the current manifest versions
and floors. The nine search consumers on cquarry 2.19.2 use the clean
tag-hierarchy rule. A tag containing an empty hierarchy component is an
opaque root and is excluded from ancestor matches. Existing search results
for well-formed hierarchies keep their engine semantics.


### API 4 storage and report behavior

Plugin selectors reject an explicitly blank search. Where selectors accept
repeated ID flags, duplicate IDs do not repeat work. CLI contract tests
exercise selection, report containment, and encoded EPUB package paths
against the independently loaded plugins.

Persistent exemptions and exclusions use the host library key (UUID first,
path hash for libraries without a UUID). Reads fall back to the old resolved
database path when the host key is absent. Editing that entry saves it under
the host key. The binary hash cache and the ten newest distinct EPUB search
patterns live in the per-plugin cache directory.

Report files use the host's guarded output API. The pager is opt-in for text
written to stdout. Interactive progress stays out of JSON reports. A verb
with JSON output can also save the same report with `--json FILE` outside
the library. Its normal output format and exit status still apply when the
report is saved successfully, and a catalogued write through PlanGate and
WriteGate runs before the report is emitted, so a failed apply is reflected
in the saved file and the stdout payload (Modify EPUB and Count Pages carry
`applied` and `exit_code` in those reports; Modify EPUB also unpipes
Calibre's internal `Last| First` author spellings before any EPUB metadata
or jacket write). Find Duplicates `remove-duplicate-formats`
selects stdout JSON with `--output-format json` and uses `--format` for the
ebook format filter. Spot Check uses TSV and text files. Quiet mode suppresses
progress or detail while retaining results and errors.
Find Duplicates skips malformed binary hash-cache entries and skips authorless
records when matching authors across libraries. Exemptions require at least
two distinct members. Repeat `--author` for exact author names containing
commas. Find Duplicates trash is opt-in, runs through PlanGate and WriteGate, and
requires the host's usual apply and backup rails. Trashing a duplicate format
leaves any file that another catalogue entry also names. An entity rename covers
the library by default. `--ids` or `--search` limits it to those books, and an
empty selection is refused. Duplicate merges copy
formats and register them only after WriteGate has checked that Calibre is
closed and taken the backup. A merge fills an unset publication date only
from a dated source. Duplicate-format removal and deletion process each ID
once, and unreadable formats are skipped during hashing. A merge refuses a readable source format when
the keeper registers that format but lacks a readable file. In-library `search --prefer` ranks the report
and suggests a keeper. Merge requires an explicit keeper ID. The original read-only
curation tools acquire their library data from the host context. Their
explicitly requested reports and Spot Check ledger writes use guarded paths
outside the library. Quiet text output from the cover, truncation, and
conversion audits carries distinct book IDs. Library Codes, Compress PDF,
Comments Census, and Conversion Overrides can emit JSON on stdout. Comments
Census checks prose outside tags and comments. The report file and stdout
carry identical JSON when both are requested. A report write failure emits
no stdout. Audit Truncation compares a stored count of zero with the PDF.
Content Duplicates rejects explicitly empty selectors and distances
outside 0–64, accepts zero fingerprints, and fingerprints EPUB text with
scripts and styles removed and entities decoded. Library Codes uses the bounded
network gate and plans identifier changes before apply. It validates explicit
cache and misses paths before processing the selection and checks default
paths before using them. Work fallback requires a full
title match and compatible author evidence, and caches the result by full
title and author. An interrupted lookup
cancels identifier writes and retains responses when caching is enabled. Existing
classification codes are preserved
unless the operator requests a refresh. Compress PDF holds catalogued
replacement pending independent preservation verification. Preview and apply
of a derived reading copy require an explicit new destination outside the
library, a successful Poppler preflight for encryption, forms, JavaScript,
tagged structure, signatures, and attachments, and an unchanged page count.
These checks establish eligibility for reading-copy export. The inspection
report cannot replace a scoped PDF even when it was filtered by size.
PDF and EPUB exports create new files when hard links are unavailable and
refuse a destination that already exists. Their minimum versions are in the plugin table.

Quality Check repairs drifted book folders through the host's planning
and write gates. MOBI EXTH repairs use scratch copies and a guarded atomic
replacement that refuses a stale source and updates the registered size.
Preview and apply validate the MOBI header before planning that repair.
JSON apply keeps the report on stdout.
Each fix processes a selected book once. ASCII author repair defers a name
when no nonblank ASCII approximation is available. Initials repair preserves
honorifics, suffixes, and punctuation.
For NFC normalization, `--ids` and `--search` limit built-in tag and series
renames to the selected books through `PlanGate.plan_rename_entity`.
Unselected books retain their entity links and series indices. Without a
selector, normalization applies throughout the library. Editable custom
series and normalized text custom columns normalize through the same scoped
rename seam with their indices retained; non-normalized text keeps the
per-book gated write.
Book ID selectors accept repeatable `--id` and `--ids` spellings and
comma-separated IDs. Where a verb offers `--search`, searching and selecting
by ID are mutually exclusive. Write-capable selectors reject an explicitly
supplied blank search before planning. Audit ISBNs applies the selected search scope
before tag filtering and sampling. Audit ISBNs skips unresolved book paths
and reads formats within the selected library. Positive limits govern the
selection and printed-number threshold. Empty selections succeed and emit
an empty result. ISBN evidence allows bounded horizontal separators between
digits. Copyright year advisories use the first scan window, ignoring
statutory Act years. The EPUB container's declared package identifies
extensionless content, with the first OPF as fallback.
Quality Check reports failing checks in its
report. Its check and EPUB search refuse explicitly empty selectors. Cover size
accepts less-than and greater-than comparisons. Exclusions take one action
per call and require a known check key when specified.
EPUB search matches case-insensitively by default and searches HTML
and plaintext independently when both are selected.
A damaged EPUB produces a per-book finding, failure, or skip according to the
plugin's report contract. Quality Check reports damaged members as archive
corruption and skips replaceable-cover checks on protected EPUBs.
Quality Check and Extract ISBN load EPUB text members of at most 32 MiB
decompressed and report a larger one. Archive integrity is checked by
streaming, so images and fonts are never held in memory.
Extract ISBN compares valid ISBNs in canonical
ISBN-13 form and upgrades an equivalent stored ISBN-10 only by explicit
request through the write gate. Spot Check validates its report and review paths
before opening them. The ledger must be a separate file outside the library
when importing verdicts. Review output includes one import command per chunk
with the selected library, ledger, and IDs path. Import requires one verdict
per emitted book ID and preserves tabs in ledger notes.
Cover Aspect and Quality Check skip
unusable cover paths. `fix_normalize_notes` runs the whole-sidecar NFC pass
through the host's notes gate; selectors do not narrow it, and an absent or
already-normalized sidecar is a no-op.

Audit ISBNs can add a bounded evidence report with source-format digests,
per-member or per-page locators, ISBN validation, date candidates, and
coverage. Library Codes records classification evidence per MODS record.
Conflicting schemes and ambiguous matches are held. Explicit record choice
applies to one book through the existing write gate.

Content Duplicates can compare two to eight explicit loose files or
catalogued formats. The read-only report separates exact byte identity
from directional text overlap and records matched, missing, extra,
reordered, and unverified segments. Coverage is explicitly limited by
the extractor and the comparison budget.

### Upstream Calibre worker processes

Count Pages keeps its handler stdlib-only and calls the installed Calibre
CLI for the upstream calculation algorithms. One worker handles the local
measurements for a selection, loads and verifies the readability model at
most once, and returns a result or error for each input. Plugins acquire library metadata through the
host and route all catalog changes through its normal write gates. Count
Pages validates editable integer or float metric columns before measuring.
Unavailable requested metrics are row errors. A row error cancels all
writes in the selection and preserves available metrics in the report.
Download failures are recorded per provider and allow the next provider
to be tried. Downloaded native counts record an external algorithm marker
and an empty source format. Count Pages and Modify EPUB include the last
nonblank line from each Calibre worker stream on failure.

Modify EPUB uses the same subprocess boundary. The candidate must pass
archive checks before the format plan can reach the guarded write path.
The plugin refuses signed or rights-managed archives and ambiguous protection.
Known font obfuscation must identify existing, declared font resources, and
the candidate must retain their declarations and bytes. Every changed
candidate is compared with its original in preview and apply. A lost document,
internal link, anchor, or displayed image holds it unless an enabled operation
removes that item by design or the original link was already broken. When
Bindery is installed, its public `verify` command adds text, formatting, image,
and metadata comparison. Without it the report says so, and a comparison that
did not run is never reported as passed. `--epubcheck` also holds a candidate
that adds validator errors. A held or failed book cancels a catalogued batch. Replacing a jacket preserves its
spine position. New jackets go at the start or immediately after a declared
first cover, with an option to append at the end. Preset output stays separate from the
standalone EPUB paths, cover, and stylesheet. Standalone paths and options
are validated before saving the preset. Single-file apply reports success
after installation, and an explicit `--output` requires a new file. JSON
output stays on stdout, with write status on stderr. Standalone batch export maps each repeated
`--file` to its basename under `--export-dir`. It checks the full mapping
and rejects existing or duplicate destinations before processing. Preview
and apply report each input and destination in order. Apply writes new EPUBs
only for changed files, preserves the source files, and continues after
individual failures, returning exit 1 if any occur.

Manage Series applies explicit ordered rows through the series, custom
series, and empty-book actions. Unchanged series and indices need no write.
Conflicting indices require an explicit
override before apply. Manage Series 0.1.1 preserves the first existing index
when no start or indent override applies. Outdents advance to the next
coarser boundary, and the Calibre title worker writes its sort order to a
separate JSON file.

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
