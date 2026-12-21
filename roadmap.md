# cquarry-plugins Roadmap

What is done, what is next. Updated as of v0.21.1.

The lane this repository serves is Phase 21 of CalibreQuarry's roadmap (the
CalibreQuarry plugin system lane). The host ships first; these plugins prove
it. Ship order: `extract_isbn`, then `find_duplicates`, then `quality_check`.

## Completed phases (v0.1.0 - v0.21.1)

- [x] **Phase 0: skeleton (v0.1.0)**: house layout, GPL-3 LICENSE, manifests,
      manifest lint suite, version-sync pin, SHA-pinned CI,
      `docs/upstream-sync.md`, and `docs/crosswalk.md` enumeration against
      `kiwidude68/calibre_plugins` (`e14a679`).
- [x] **Phase 1: extract_isbn port (v0.2.0 -> 0.3.0)**: EPUB spine windows,
      PDF page windows via poppler, TXT scan, conflict-safe WriteGate adoption,
      `cquarry.helpers.isbn_check_digit_is_valid` reuse, strict CLI parsing,
      and `--format json` / `--dry-run`.
- [x] **Phase 2: find_duplicates port (v0.3.0 - v0.4.2 -> 0.5.0)**: full
      matcher ladder, binary/identifier/titleauthor comparison, cross-library
      `--against` mode, per-library exemptions and `sha_cache.json`,
      variations reports, gated `merge`/`delete`/`remove-duplicate-formats`/
      `rename` actions, N+1 DB query removal, strict CLI parsing, and
      standardized JSON output.
- [x] **Phase 3: quality_check port (v0.5.0 - v0.6.0)**: 19 metadata checks
      (language-aware `check_title_sort` on `cquarry >= 1.32.0`), 11
      missing-data saved searches, 4 cover modes (`get_image_size` +
      `get_cover_path`), 4 MOBI/AZW EXTH checks, all 41 ePub checks with
      per-member ZIP decompression caching, `search-epub`, per-library
      `exclude` lists, and gated `fix` verbs (`fix_swap_author_names`,
      `fix_reformat_initials`, `fix_ascii_authors`, `fix_author_sort`,
      `fix_title_sort`, `check_fix_book_size`, `fix_mobi_asin` atomic stdlib
      EXTH writer, `fix_normalize_fields`, and `check_fix_book_paths` drift
      check). `cleanup_opf_files` stays declined per upstream's warning.
- [x] **Hardening & parity wave (v0.5.3 - v0.6.0)**: mandatory `backup_dir`
      write rails (`calibrequarry >= 3.98.1`), `cquarry >= 1.32.0` floor bump
      and `SNAPSHOT_LEASH` lock-raise docs, N+1 removal across all three
      plugins, shared `tests/_harness.py`, and full bug/parity sweep.

- [x] **Adopt host API 4 (v0.7.0, issues #7 and #9)**: CalibreQuarry
      3.101.0 floor, host cache directories, UUID-first library settings with
      legacy path fallback, guarded reports, progress and paging, recoverable
      trash, and title and text custom-field normalization.

- [x] **Read-only curation tools (v0.8.0, issue #1)**: seven original
      plugins for content duplicates, printed ISBN audits, cover aspect,
      PDF truncation, conversion overrides, comments, and spot checks.

- [x] **Write-capable curation tools (v0.9.0, issue #1)**: Library Codes uses
      the logged network and identifier gates. Compress PDF uses verified
      format replacement with a recoverable original and synchronized sizes.

- [x] **Count Pages (v0.10.0, issue #8)**: estimates, downloads, totals,
      custom metric columns, and native page metadata.

- [x] **Modify EPUB (v0.11.0, issue #8)**: upstream EPUB transformations with
      staged archive validation and recoverable originals.

- [x] **Manage Series (v0.12.0, issue #8)**: standard and custom series planning,
      index conflict checks, metadata edits, and empty series entries.

- [x] **Quality Check path repair (v0.13.0, CalibreQuarry #113)**: apply
      folder and format-name repairs through `PlanGate.plan_update_path`
      and WriteGate. Quiet action builders keep JSON reports on stdout.
      Category-note normalization remains deferred.

- [x] **Format safeguards and offline fixtures (v0.14.0, 2026-12-10)**:
      Compress PDF validates preview and export paths, three plugins require
      cquarry 1.34.3, and both HTTP fixtures run offline (#16, #36, #37).

- [x] **Guarded format changes (v0.14.1, 2026-12-10)**: duplicate
      merges and MOBI EXTH repairs pass the backup and closed-Calibre checks
      before changing library files (#20).

- [x] **Library Codes and Count Pages fixes (v0.14.2, 2026-12-10)**:
      preserve curated codes, handle fallback lookups, and apply counts as
      a batch only when all selected books succeed (#17, #19).

- [x] **Manage Series fixes (v0.14.3, 2026-12-12)**: advance outdents to
      the next boundary, preserve the first index by default, and separate
      Calibre title-sort results from console output (#18).

- [x] **Selected-book NFC normalization (v0.14.4, 2026-12-12)**:
      Quality Check 0.8.3 keeps built-in tag and series renames within the
      selected books (#45).

- [x] **Plugin fixtures and search compatibility (v0.14.5, 2026-12-13)**:
      hostless discovery skips integration fixtures, and the suite covers
      exact language and identifier searches (#26, #44).

- [x] **Keep EPUB scans running through damaged files (v0.14.6, 2026-12-13)**:
      Report damaged archives per book and validate scan scope and output paths (#14, #15, #21, #25).

- [x] **Correct author and curation audit reports (v0.14.7, 2026-12-13)**:
      Read Calibre author commas correctly, narrow description checks, and fix quiet audit output (#13, #23, #24).

- [x] **Report Modify EPUB failures and keep JSON clean (v0.14.8, 2026-12-13)**:
      Refuse unreadable transforms, retain JSON through apply, and verify the plugin with a dry-run probe (#22).

- [x] **Normalize custom series and recognize equivalent ISBNs (v0.15.0, 2026-12-13)**:
      Apply editable custom series normalization and offer an opt-in ISBN-10 upgrade (#27, #33).

- [x] **Add curation JSON and suggest duplicate keepers (v0.16.0, 2026-12-13)**:
      Add compatible curation report flags and opt-in keeper suggestions for duplicate groups (#29, #32).

- [x] **Batch plugin scans and remove unused code (v0.16.1, 2026-12-13)**:
      Batch Count Pages workers, avoid repeated format and text scans, and simplify migrated helpers (#28, #35).

- [x] **JPEG cover validation (v0.16.2, 2026-12-13)**: Quality Check and
      Cover Aspect require cquarry 2.1.1 and skip malformed JPEGs (#47).

- [x] **Catalogue and format fixes (v0.16.3, 2026-12-15)**: Adopt cquarry
      2.1.5 for six plugins and test the published engine floor in CI (#58).

- [x] **Plugin internals (v0.16.4, 2026-12-15)**: Split Find Duplicates and
      Quality Check within their plugin directories, and simplify repeated
      Library Codes and Compress PDF logic (#34).

- [x] **Shared CLI flags (v0.17.0, 2026-12-15)**: Align ID selectors,
      add Audit ISBNs search, and support JSON report files and quiet mode
      across applicable verbs (#56).

- [x] **Engine adoption wave (v0.18.0, 2026-12-19)**: Migrate Find Duplicates
      rating fills to `normalize_rating` and read stored formats through the
      engine's bulk `get_formats_bulk` in Quality Check and audit_truncation
      (#62, #63).

- [x] **Notes seam (v0.19.0, 2026-12-19)**: Implement `fix_normalize_notes`
      on the host's notes gate (plan, rail-free preview, apply with the
      snapshot rail), raising the Quality Check host floor to 4.21.0 (#64).

- [x] **Plan-seam adoption (v0.20.0, 2026-12-19)**: Delegate Quality Check
      path construction to the engine, move merge format installs onto the
      engine's journalled add-format-file action, and adopt
      `plan_set_series_index` for index-only renumbers (#57). The suite's
      scratch libraries build through authentic v28 `create_library()`
      since v0.20.1.

- [x] **Authentic fixtures (v0.20.1, 2026-12-19)**: Build the suite's
      scratch libraries through `cquarry.write.create_library()` so the
      WriteGate and PlanGate battery runs on real v28 triggers and
      constraints (#69). Closes the fixture lane from #57.

- [x] **Custom-column entity renames (v0.21.0, 2026-12-19)**: Route
      quality_check's editable series and normalized text columns through
      scoped `plan_rename_entity` (indices preserved, unselected books
      untouched) and accept `#label` kinds in Find Duplicates' rename
      verb; both plugins require cquarry 2.13.0 (#68). Non-normalized
      text keeps the per-book gated write; read-only columns stay
      deferred.

- [x] **Write and search safeguards (v0.21.1, 2026-12-20)**: Refuse unsafe
      merge and preset paths, cancel interrupted identifier writes, and
      validate search selection (#74, #75, #78, #79, #86).

## Deferred & next lanes

- [ ] **Shared host helpers**: Consider host-owned validation for report
      destinations outside the library when the output API is revised.
      Revisit a host selector helper when the plugin contract needs additional shared behavior. Consider an
      engine EPUB helper once callers agree on container, OPF, and spine
      fallback rules (#34).
