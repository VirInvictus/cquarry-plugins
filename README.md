# cquarry-plugins

GPL-3 plugins for the [CalibreQuarry](https://github.com/VirInvictus/CalibreQuarry)
plugin system. The original three ports are **extract_isbn**, **find_duplicates**, and **quality_check**, each a 1:1
port of the same-named plugin from
[kiwidude68/calibre_plugins](https://github.com/kiwidude68/calibre_plugins)
(Grant Drake's calibre plugin collection, GPL-3).

## The licensing shape

CalibreQuarry (the host) is MIT and never imports a byte of this repository.
The plugins are GPL-3, with upstream attribution carried in each plugin’s
README. The original curation tools are adapted from author-owned MIT scripts
and include their source license notices. The import boundary is one-way:
plugins depend on the host's plugin API; the host depends on nothing here.

## Status

The original three ports use only the standard library in the host.
Extract ISBN requires CalibreQuarry 3.101.0 and cquarry 1.32.0 or newer.
Cover Aspect requires CalibreQuarry 3.101.0 or newer, and Find Duplicates
and Quality Check require CalibreQuarry 4.21.0 or newer. Cover Aspect
requires cquarry 2.1.5 or newer, Find Duplicates requires cquarry 2.13.0
or newer, and Quality Check requires cquarry 2.13.0 or newer.

- **extract_isbn** (`0.6.0`): scans EPUB spine windows, PDF page windows
  (via poppler), and TXT files for printed ISBNs and adopts non-conflicting
  values through the host's WriteGate (`scan [--ids/--search] [--prefixes ...]
  [--format text|json] [--dry-run]`).
- **find_duplicates** (`0.10.5`): title/author matcher ladder, byte-identical
  binary comparison (per-library `sha_cache.json`), exact identifier compare
  (`--type isbn` alias accepted), cross-library comparison (`--against PATH`),
  per-library exemptions, variations reports, opt-in trash for `merge` and
  `delete`, and gated `merge`, `delete`,
  `remove-duplicate-formats`, and `rename` actions.
- **quality_check** (`0.12.6`): 19 metadata checks (with language-aware
  `check_title_sort`), 11 missing-data saved searches, 4 cover modes, 4
  MOBI/AZW EXTH checks, 41 ePub structure/jacket/cover/conversion/style checks,
  saved-regex `search-epub` with recent pattern history, per-library `exclude` lists, and gated `fix` verbs
  (author swap/initials/ASCII, author/title sorts, stored format-size repair,
  atomic stdlib MOBI EXTH ASIN/EBOK repair, NFC field normalization, and book
  path drift checks).

### Read-only curation tools

| Plugin | What it reports |
|---|---|
| [`content_duplicates`](content_duplicates/) | Near-duplicate books and omnibus overlaps from body text |
| [`audit_isbns`](audit_isbns/) | Stored ISBN disagreements with the number printed in a book |
| [`audit_cover_aspect`](audit_cover_aspect/) | Unusually narrow or wide cover images |
| [`audit_truncation`](audit_truncation/) | PDF page-count disagreements and stale Count Pages rows |
| [`conversion_overrides`](conversion_overrides/) | Books with manual conversion recipes |
| [`comments_census`](comments_census/) | Mechanical description defects and exact duplicate bodies |
| [`spot_check`](spot_check/) | Sampled metadata and file defects, with review bundles and a verdict ledger |

### Write-capable curation tools

- [`library_codes`](library_codes/) looks up Library of Congress and Dewey
  codes and can store them as book identifiers.
- [`compress_pdf`](compress_pdf/) inspects PDFs and exports derived
  reading copies outside the library. Catalogued replacement is held
  pending independent preservation verification.

Both tools require CalibreQuarry 3.103.0 or newer. Library Codes requires
cquarry 1.33.0 or newer, and Compress PDF requires cquarry 2.1.5 or newer.

### Additional upstream ports

- [Count Pages](count_pages/) estimates or downloads page counts and
  reports word and readability metrics, with optional gated writes.
- [Modify EPUB](modify_epub/) previews or applies upstream transforms. It
  preserves the first original for catalogued books by default and can
  export batches of standalone EPUBs.
- [Manage Series](manage_series/) previews ordered and fractional indices,
  with optional edits and empty series entries.

Count Pages and Modify EPUB require CalibreQuarry 3.103.0 or newer, and
Manage Series requires CalibreQuarry 4.21.0 or newer for the series-index
seam. Count Pages requires cquarry 1.33.0 or newer. Manage Series and
Modify EPUB require cquarry 2.1.5 or newer.

Each plugin directory carries a `cquarry-plugin.toml` declaring its
capabilities, `api_version = 4`, and minimum supported `cquarry` and
`calibrequarry` versions.

## Install and use

Install the [CalibreQuarry host](https://github.com/VirInvictus/CalibreQuarry#install) first. Consult each plugin's linked README for its commands, requirements and write behavior.

```
cquarry plugin add https://github.com/VirInvictus/cquarry-plugins
```

The host discovers one manifest per plugin directory, reports what it found, and gates
the write-capable plugins behind its verify-and-approve harness. Write verbs
default to dry-run; passing `--apply` with `--backup-dir` writes through the
host's WriteGate behind the closed-Calibre guard and mandatory out-of-tree
backup rail. Use `cquarry plugin verify NAME` to re-verify and approve a
specific plugin. Install and update check each plugin's declared minimum
host and engine versions. If your engine is older than 2.1.5, upgrade it
before updating the six plugins that require it.

For a single read-only curation tool, register the source and install it by name:

```
cquarry plugin add https://github.com/VirInvictus/cquarry-plugins --no-install
cquarry plugin install comments_census
cquarry plugin run --library /path/to/metadata.db comments_census scan --quiet
```

### Shared report and selection flags

On verbs that select books by ID, `--id` and `--ids` are interchangeable.
Repeat either flag or pass comma-separated IDs. A blank search is a usage error. Where `--search EXPR` is
available, including Audit ISBNs, use it as the alternative to ID selection.

JSON-capable verbs accept `--json FILE` to save the machine report outside
the library alongside the usual text output. `--format json` sends JSON to
stdout and can be combined with `--json FILE`. In Find Duplicates
`remove-duplicate-formats`, use `--output-format json` for stdout because
`--format` selects an ebook format. Spot Check continues to write TSV and
text reports.

Use `--quiet` for less console detail. Existing quiet audits still print
IDs or ID pairs. ISBN scans, duplicate searches, and Quality Check reports
also support `--output PATH` or `--page` for interactive text.

## Locking behavior (`cquarry >= 1.29.9`)

When Calibre holds a write lock on `metadata.db` for longer than `cquarry`'s
`SNAPSHOT_LEASH` (10 seconds), opening the library raises
`sqlite3.OperationalError` rather than falling back to a raw file copy that
could read uncommitted rows. Close Calibre (or retry once Calibre releases
the lock) before running plugins or `--against` cross-library scans.

## Layout

- Upstream ports: `extract_isbn/`, `find_duplicates/`, `quality_check/`,
  `count_pages/`, `modify_epub/`, and `manage_series/`.
- Read-only curation: `content_duplicates/`, `audit_isbns/`,
  `audit_cover_aspect/`, `audit_truncation/`, `conversion_overrides/`,
  `comments_census/`, and `spot_check/`.
- Write-capable curation: `library_codes/` and `compress_pdf/`.
- `tests/`: manifest contract, host integration, and plugin behavior tests.
- `docs/crosswalk.md`: the parity ledger; every upstream check, matcher,
  option, and fix mapped to its CLI twin.
- `docs/upstream-sync.md`: dated upstream windows against kiwidude68.

## Tests

The required `test (published)` CI job installs the native Calibre package
and checks that its executables run before exercising the real Count Pages,
Modify EPUB, and Manage Series workers. To run the same suite locally, use
Python 3.14 or newer with CalibreQuarry and Calibre installed, and close
Calibre before running the scratch-library integration tests.

```sh
calibre-debug --version && calibredb --version
CALIBRE_CONFIG_DIRECTORY="$(mktemp -d)" QT_QPA_PLATFORM=offscreen \
  PYTHONDONTWRITEBYTECODE=1 python -m unittest discover -v -s tests
```

The normal suite skips Calibre-dependent tests when the executables are absent.

## Contributing and support

See the [shared contribution guidance](https://github.com/VirInvictus/.github/blob/main/CONTRIBUTING.md). Report reproducible plugin defects in this repository's [issue tracker](https://github.com/VirInvictus/cquarry-plugins/issues); include host and plugin versions and a sanitized reproduction. Preserve upstream attribution and the host/plugin licensing boundary.

## License

GPL-3.0-only. See [LICENSE](LICENSE) and each plugin’s README for its source
attribution.
