# cquarry-plugins

cquarry-plugins is a collection of 19 specialized GPL-3 plugins for [CalibreQuarry](https://github.com/VirInvictus/CalibreQuarry), covering library curation, bibliographic metadata, ebook quality assurance and digital preservation. Identify duplicate editions and overlapping text, extract and verify ISBNs, estimate page counts, assign library classifications, organize series and tags, transform EPUBs, export compressed PDF reading copies and reconcile files against checksum baselines. Write-capable library operations use the host's preview, approval and backup mechanisms.

Eight are 1:1 ports of the same-named plugins from
[kiwidude68/calibre_plugins](https://github.com/kiwidude68/calibre_plugins)
(Grant Drake's calibre plugin collection, GPL-3): Quality Check, Extract ISBN,
Find Duplicates, Count Pages, Modify EPUB, Manage Series, Resize Cover, and
Import List. The other eleven are original curation tools.

## The licensing shape

CalibreQuarry (the host) is MIT and never imports a byte of this repository.
The plugins are GPL-3, with upstream attribution carried in each plugin’s
README. The original curation tools are adapted from author-owned MIT scripts
and include their source license notices, except Tag Mapper and Verify Formats,
which were written here. The import boundary is one-way:
plugins depend on the host's plugin API; the host depends on nothing here.

## Plugins

Each folder contains its CLI reference and a manifest. The manifest
declares the plugin version, capabilities, API version, and minimum
supported engine and host versions.

| Plugin | Version | cquarry | CalibreQuarry | Purpose |
|---|---|---|---|---|
| [`audit_cover_aspect`](audit_cover_aspect/) | 0.3.0 | >=2.19.2 | >=5.13.2 | Find unusually narrow or wide covers |
| [`audit_isbns`](audit_isbns/) | 0.5.0 | >=2.19.2 | >=5.13.2 | Audit printed ISBN and copyright evidence |
| [`audit_truncation`](audit_truncation/) | 0.3.0 | >=2.19.2 | >=5.13.2 | Compare recorded page counts and PDF pages |
| [`comments_census`](comments_census/) | 0.4.0 | >=2.19.2 | >=5.13.2 | Find mechanical description defects and exact duplicate bodies |
| [`compress_pdf`](compress_pdf/) | 0.5.0 | >=2.1.5 | >=5.13.2 | Inspect PDFs and export derived reading copies |
| [`content_duplicates`](content_duplicates/) | 0.4.0 | >=2.19.2 | >=5.13.2 | Find near-duplicates and compare explicit book formats and omnibus segments |
| [`conversion_overrides`](conversion_overrides/) | 0.4.0 | >=2.19.2 | >=5.13.2 | List books with manual conversion recipes |
| [`count_pages`](count_pages/) | 0.3.1 | >=2.19.2 | >=5.31.1 | Estimate or download page counts and report text metrics |
| [`extract_isbn`](extract_isbn/) | 0.7.0 | >=2.19.2 | >=5.13.2 | Scan book formats and adopt non-conflicting ISBNs |
| [`find_duplicates`](find_duplicates/) | 0.14.1 | >=3.21.1 | >=5.34.0 | Group duplicates and plan guarded merge or removal actions |
| [`import_list`](import_list/) | 0.2.1 | >=2.19.2 | >=5.26.0 | Match a book list against the library, and update or add books |
| [`library_codes`](library_codes/) | 0.6.0 | >=2.19.2 | >=5.13.2 | Look up and store LCC or Dewey classifications |
| [`manage_series`](manage_series/) | 0.3.0 | >=2.19.2 | >=5.13.2 | Plan ordered and fractional series indices |
| [`modify_epub`](modify_epub/) | 0.7.0 | >=2.19.2 | >=5.13.2 | Preview, apply, or export EPUB transforms on scratch copies |
| [`quality_check`](quality_check/) | 0.13.4 | >=2.19.2 | >=5.33.0 | Audit metadata, covers, EPUB, and MOBI, with guarded repairs |
| [`resize_cover`](resize_cover/) | 0.2.0 | >=2.19.2 | >=5.13.2 | Resize covers in bulk and keep the originals |
| [`spot_check`](spot_check/) | 0.4.0 | >=1.32.0 | >=5.13.2 | Build sampled review bundles and import verdicts |
| [`tag_mapper`](tag_mapper/) | 0.2.0 | >=2.19.2 | >=5.13.2 | Rewrite tags, publishers, series, and authors from a rule file |
| [`verify_formats`](verify_formats/) | 0.5.2 | >=3.4.0 | >=5.13.2 | Scan formats, track a SHA-256 baseline, and reconcile replica copies |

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
host and engine versions. Check the minimum in the table before updating.
The host sets its own engine minimum too: CalibreQuarry 5.13.2 already requires
cquarry 3.4.0, 5.26.0 requires 3.12.0, 5.31.1 requires 3.18.0, 5.33.0
requires 3.19.1, and 5.34.0 requires 3.21.0.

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

Use `--quiet` to reduce text output. Cover Aspect and Content Duplicates
print IDs or pairs. Comments Census and Count Pages totals print a summary.
Audit ISBNs prints its findings, and Spot Check reports its summary and
output paths. JSON retains its normal structure.

## Locking behavior

When Calibre holds a write lock on `metadata.db` for longer than `cquarry`'s
`SNAPSHOT_LEASH` (10 seconds), opening the library raises
`sqlite3.OperationalError` rather than falling back to a raw file copy that
could read uncommitted rows. Close Calibre (or retry once Calibre releases
the lock) before running plugins or `--against` cross-library scans.

## Layout

- Upstream ports: `extract_isbn/`, `find_duplicates/`, `quality_check/`,
  `count_pages/`, `modify_epub/`, `manage_series/`, `resize_cover/`, and
  `import_list/`.
- Read-only curation: `content_duplicates/`, `audit_isbns/`,
  `audit_cover_aspect/`, `audit_truncation/`, `conversion_overrides/`,
  `comments_census/`, `spot_check/`, and `verify_formats/`.
- Write-capable curation: `library_codes/`, `compress_pdf/`, and
  `tag_mapper/`.
- `tests/`: manifest contract, host integration, and plugin behavior tests.
- `docs/crosswalk.md`: the parity ledger; every upstream check, matcher,
  option, and fix mapped to its CLI twin.
- `docs/upstream-sync.md`: dated upstream windows against kiwidude68.

## Tests

The required `test (published)` CI job installs the native Calibre package
plus Ghostscript, ImageMagick, and Poppler, and checks that their executables
run before exercising the real Count Pages, Modify EPUB, Manage Series, and
Resize Cover workers. To run the same suite locally, use Python 3.14 or newer
with CalibreQuarry, Calibre, `ghostscript`, `imagemagick`, and
`poppler-utils` installed, and close Calibre before running the
scratch-library integration tests.

```sh
calibre-debug --version && calibredb --version
CALIBRE_CONFIG_DIRECTORY="$(mktemp -d)" QT_QPA_PLATFORM=offscreen \
  PYTHONDONTWRITEBYTECODE=1 python -m unittest discover -v -s tests
```

The normal suite skips Calibre-dependent tests when the executables are absent.

## Contributing and support

See the [shared contribution guidance](https://github.com/VirInvictus/.github/blob/main/CONTRIBUTING.md). Report reproducible plugin defects in this repository's [issue tracker](https://github.com/VirInvictus/cquarry-plugins/issues); include host and plugin versions and a sanitized reproduction. Preserve upstream attribution and the host/plugin licensing boundary.

## On the site

The [cquarry-plugins entry](https://virinvictus.github.io/codex/cquarry-plugins/) in the Vir Invictus software catalogue.

## License

GPL-3.0-only. See [LICENSE](LICENSE) and each plugin’s README for its source
attribution.
