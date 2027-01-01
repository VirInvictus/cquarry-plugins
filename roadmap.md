# cquarry-plugins Roadmap

Updated as of v0.45.1. The plugin system is Phase 21 of the
[CalibreQuarry roadmap](https://github.com/VirInvictus/CalibreQuarry/blob/main/roadmap.md).
See [patchnotes](patchnotes.md) for release detail and issue references.

## Deferred

- [ ] Revisit host-owned output validation and selection helpers when the
      plugin contract needs more shared behavior.
- [ ] Consider an engine EPUB helper once callers agree on container, OPF,
      and spine fallback rules.
- [ ] Keep a new book's identifiers when Import List creates it in a series.

## Proposed

Each links to its issue. None is scheduled.

- New plugins: [Reading List port](https://github.com/VirInvictus/cquarry-plugins/issues/124),
  [cover generator](https://github.com/VirInvictus/cquarry-plugins/issues/123), and
  [EpubMerge port](https://github.com/VirInvictus/cquarry-plugins/issues/122).
- Evidence and review tools:
  [passage extraction](https://github.com/VirInvictus/cquarry-plugins/issues/133),
  [author authority](https://github.com/VirInvictus/cquarry-plugins/issues/134),
  [citations](https://github.com/VirInvictus/cquarry-plugins/issues/135),
  [collection discovery](https://github.com/VirInvictus/cquarry-plugins/issues/136),
  [companion resources](https://github.com/VirInvictus/cquarry-plugins/issues/137),
  [KOReader annotations](https://github.com/VirInvictus/cquarry-plugins/issues/138), and
  [review worklists](https://github.com/VirInvictus/cquarry-plugins/issues/129).
- [Typed read-only contracts for agents](https://github.com/VirInvictus/cquarry-plugins/issues/139).

## Shipped

| Versions | Dates | Outcome |
|---|---|---|
| v0.1.0 | 2026-11-23 | Phase 0. Plugin skeletons, manifest lint, CI, and the parity ledger. |
| v0.2.0–v0.3.0 | 2026-11-23 | Phase 1. Extract ISBN scanning and gated identifier writes. |
| v0.3.0–v0.5.0 | 2026-11-23 to 2026-11-24 | Phase 2. Find Duplicates matching, exemptions, reports, and guarded actions. |
| v0.5.0–v0.6.0 | 2026-11-24 to 2026-12-02 | Phase 3. Quality Check metadata, cover, EPUB, and MOBI checks and repairs. The parity pass added the backup rail and shared test harness. |
| v0.7.0 | 2026-12-02 | Adopt host API 4, including library keys, report guards, and recoverable trash. |
| v0.8.0–v0.9.0 | 2026-12-03 | Ship the seven read-only curation plugins, Library Codes, and Compress PDF. |
| v0.10.0–v0.12.0 | 2026-12-03 | Port Count Pages, Modify EPUB, and Manage Series. |
| v0.13.0 | 2026-12-04 | Move Quality Check folder and format-name repairs to the host gates. |
| v0.14.0–v0.14.8 | 2026-12-10 to 2026-12-13 | Harden write, report, and selection paths and keep provider fixtures offline. |
| v0.15.0–v0.17.0 | 2026-12-13 to 2026-12-15 | Normalize series and ISBNs, expand reports, streamline scans, and align CLI flags. |
| v0.18.0–v0.19.0 | 2026-12-19 | Adopt bulk format reads and rating normalization. Ship gated category-note NFC normalization. |
| v0.20.0–v0.21.0 | 2026-12-19 | Adopt journalled format installs, scoped custom-column renames, and authentic Calibre v28 fixtures. |
| v0.21.1–v0.21.2 | 2026-12-20 | Guard plugin writes and selectors. Fix Count Pages metrics and declared-package ISBN discovery. |
| v0.21.3 | 2026-12-21 | Run the real Calibre workers in the required published-dependencies CI job. |
| v0.22.0 | 2026-12-21 | Preserve Spot Check verdicts and notes, print scoped review imports, and reconcile Quality Check help, dispatch, and parity documentation. |
| v0.23.0 | 2026-12-21 | Plan and export standalone EPUB batches with collision checks and per-file reports. |
| v0.23.1 | 2026-12-26 | Make duplicate and author write plans safe and validate Spot Check, EPUB, and PDF destinations before writing. |
| v0.23.2 | 2026-12-26 | Correct Quality Check EPUB findings, validate selectors and cover/exclusion options, and preflight MOBI headers. |
| v0.23.3 | 2026-12-26 | Correct page-count and content audit results, preserve partial metrics, and align machine reports. |
| v0.23.4 | 2026-12-26 | Harden ISBN evidence and output, and verify classification matches by full title and author. |
| v0.23.5 | 2026-12-26 | Preserve EPUB jacket placement and restore the Library Codes installation probe. |
| v0.23.6 | 2026-12-27 | Hold catalogued PDF replacement and refuse EPUBs with signed or ambiguous protection. |
| v0.23.7 | 2026-12-27 | Fix Find Duplicates cache misses, matching, keeper ranking, and exemptions. |
| v0.23.8 | 2026-12-27 | Reduce repeated scans and writes, and expand offline plugin regression coverage. |
| v0.23.9 | 2026-12-27 | Align independent plugin CLI contracts and simplify duplicated internal code. |
| v0.24.0 | 2026-12-27 | Adopt clean tag-hierarchy search for nine plugins and reconcile CLI guidance. |
| v0.25.0 | 2026-12-27 | Report ISBN, date, and classification evidence with source identity and review outcomes. |
| v0.26.0 | 2026-12-27 | Compare explicit loose and held editions and show directional omnibus segment coverage. |
| v0.27.0–v0.27.9 | 2026-12-27 to 2026-12-28 | Fix the contract defects the plugin audit found, and add page checks to Compress PDF exports. |
| v0.28.0–v0.30.0 | 2026-12-28 | Verify changed EPUBs through Bindery, declare every verb in the manifests, and add reviewed loss. |
| v0.31.0–v0.33.0 | 2026-12-28 | Ship Verify Formats with its scan, baseline, replica reconciliation, and receipt links. |
| v0.34.0–v0.35.1 | 2026-12-28 | Bind installs to verified bytes, hold EPUB candidates that lose structure, and bound EPUB reads. |
| v0.36.0–v0.36.1 | 2026-12-28 | Scope renames, trash removed formats, protect scoped baselines, and regroup the spec by plugin. |
| v0.37.0 | 2026-12-28 | Compare text, rendered pages, and structure before a Compress PDF export. |
| v0.38.0 | 2026-12-28 | Resume interrupted Verify Formats passes and write reviewed restoration requests. |
| v0.39.0 | 2026-12-28 | Port Resize Cover 1.3.0 with saved originals. |
| v0.40.0 | 2026-12-28 | Add Tag Mapper for declarative metadata rules. |
| v0.41.0–v0.41.1 | 2026-12-28 | Port Import List 1.9.11 for local book lists, and fix Find Duplicates matching for non-Latin books. |
| v0.41.2 | 2026-12-29 | Keep Verify Formats sweeps running through damaged catalogue rows, and make its reconciliation alerts and receipts honest. |
| v0.41.3 | 2026-12-29 | Refuse blank ID selectors across every verb, and decode encoded EPUB container paths in four readers. |
| v0.41.4 | 2026-12-29 | Fix Count Pages reports, correct the manifest schemas and search floors, and reconcile the plugin docs. |
| v0.41.5 | 2026-12-29 | Fix the audit wave's remaining per-plugin defects across ten plugins. |
| v0.42.0 | 2026-12-29 | Unify report preflights on the host check, deprecate the legacy --dry-run flag, add Import List series-less creation, and extend the CLI contract tests. |
| v0.42.1 | 2026-12-29 | Reject zero aspect ratios and extend cover threshold regression tests. |
| v0.42.2 | 2026-12-30 | Correct the docs against the code, and regroup three plugin READMEs around usage. |
| v0.42.3 | 2027-01-01 | Require a host with working https downloads for Count Pages, and report bad stored sizes and notes refusals instead of stopping. |
| v0.43.0 | 2027-01-01 | Add scored name pairs to the Find Duplicates variations report. |
| v0.44.0 | 2027-01-01 | Look up Library Codes by title and author for books without an ISBN. |
| v0.44.1 | 2027-01-01 | Keep a renamed name in one piece in Quality Check and Find Duplicates. |
| v0.45.0 | 2027-01-01 | Carry highlights, bookmarks and extra files through a Find Duplicates merge. |
| v0.45.1 | 2027-01-01 | Refuse to move a folder to the trash when another book uses it. |
