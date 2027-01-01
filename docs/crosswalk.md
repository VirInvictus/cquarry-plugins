# The parity crosswalk (the 1:1 ledger)

What every upstream surface item becomes in this repository. Row dispositions:

- **ported**: carried into the CQ plugin, CLI twin named.
- **substituted**: upstream's calibre-internal mechanism replaced by an
  equivalent the host provides; behavior unchanged.
- **extension**: a CLI capability upstream delegates to the GUI; implemented
  here behind the host's gates.
- **declined**: with the recorded reason. A deviation without a twin is
  recorded, never silent.

Sources: `~/.gitrepos/calibre_plugins` at `e14a679` for extract_isbn 1.6.7,
find_duplicates 1.10.11, quality_check 1.15.0, count_pages 1.15.3, and
manage_series 1.5.5, at `9bb4e541` for modify_epub 1.8.15, and at `a627543`
for resize_cover 1.3.0 and import_list 1.9.11. Path cites are upstream files. A check lands in code only after it has a row here.

## Conventions carried across the ports

- Upstream's marked-ids mechanism (`db.set_marked_ids` + `marked:<text>`
  searches) becomes the plugin's report: id lists (CSV/JSON, pipe-ready).
  This is the standing CLI twin for every check's result surface.
- Scope: upstream iterates the GUI's current view or selection. The CLI
  default is the whole library; explicit target arguments (`--ids`,
  `--search`) narrow it. Fixes that are selection-only upstream require an
  explicit target in the port (recorded per row).
- Progress dialogs become plain iteration with per-book log lines;
  error/info dialogs become stderr and the host's exit 0/1/2 contract.
- Confirmation dialogs become the host's dry-run default plus `--apply`
  (upstream's `askForConfirmation: True` default matches the house rail).
- `common/` imports are GUI-only in every ported plugin (icons, menus, dialogs,
  widgets; verified per plugin); zero logic ports from `common/`.
- Upstream gates some features on the running calibre version (quality_check:
  size repair needs calibre >= 5.9's API, notes normalization >= 7.0). The
  port's floors are declared in the manifest and judged by the HOST; plugin
  code never probes calibre.

## extract_isbn 1.6.7 (upstream `extract_isbn/`)

This port compares valid ISBNs canonically and offers an opt-in upgrade of
an equivalent stored ISBN-10. The scanner ignores the dummy `0123456789` and
accepts common OCR dash variants.

| Upstream surface | Disposition | CLI twin / notes |
|---|---|---|
| Scan driver: in-process thread (<= `workerThreshold` books) vs queued out-of-process batches (`jobs.py:30-203`) | substituted (partial) | One sequential foreground verb over the target set. `workerThreshold`/`batchSize` are GUI job-queue cancel-safety and are **declined** (recorded). |
| Format preference order (`sort_formats_by_preference` over calibre's `input_format_order`, EPUB first, PDF near-last) | ported | The port uses a fixed format order (EPUB first, PDF near the end, TXT last); unknown formats sort alphabetically after the known formats. |
| PDF page-count via podofo with `pdfinfo` fallback (`pdf.py:94-157`) | substituted | Page count via poppler (`pdfinfo`); single tool, no podofo. |
| PDF windows: 10 front + 5 back, one whole-document pass at <= 15 pages (`pdf.py:23-24, 77-86`) | ported | Windows carried exactly; extraction via `pdftotext` (the host's poppler seam) instead of `pdftohtml -xml`. |
| `< 100` bytes of extracted text reads as DRM (`pdf.py:229-230`) | ported | An empty/near-empty extraction is the decline class; the DRM naming becomes the row error. |
| Non-PDF spine windows `EPUB_FILE_SCANS` `((15,10,-5),(10,6,-4),(6,4,-2),(3,2,-1),(2,1,-1),(1,1,0))`, front forward / rear reversed / middle forward, stop on first hit (`nonpdf.py:17-22, 63-78`) | ported | Table carried verbatim; spine iteration via stdlib zip + OPF parsing through the host's file resolver instead of calibre's `EbookIterator`. |
| Markup skipping + scan regex (`scan.py:17-20`: style blocks deleted, tags to `!`, the 9-22 char window ending in digit/x) | ported | Verbatim (pure logic). |
| Cleanup: `-10 `/`-13 ` 4-char prefix strip, non-`[0-9X]` strip, all-identical-digit rejection (`scan.py:65-90`) | ported | Verbatim. |
| Validation: ISBN-10 checksum unrestricted; ISBN-13 prefix gate (default `977/978/979`, comma-extended) then checksum; first ISBN-13 else first ISBN-10 (`scan.py:32-37`, calibre `check_isbn`) | ported | Checksum delegates to `cquarry.helpers.isbn_check_digit_is_valid`; `--prefixes` sets the comma-separated list; the port does not read a plugin setting for it. |
| Classification: extracted / same-isbn / failed / no-format (`jobs.py:83-92, 101-131`) | ported | The four classes and the detail-line format carried into the report. |
| Write: bulk `set_field('identifiers', ...)`, key `isbn`, identical-skip (`action.py:160-177`) | ported | Through the host WriteGate (`set_identifier` seams); identical-skip policy carried. |
| Staleness re-check before apply (`action.py:132-159`) | substituted | The host's read-back verify owns this class; the plan names the snapshot. |
| `proceed_question` apply prompt + "Some books changed" warning | substituted | The dry run IS the prompt; `--apply` proceeds; changed-since-plan rows re-evaluated at apply. |
| `postTask` `marked:isbn_updated` search | ported | The report carries the changed-book ids, pipe-ready (the recorded twin). |
| `displayFailures` failure dialog | ported | Failures always in the report; the exit contract carries the signal (no dialog toggle). |
| Config: `validISBN13Prefix`, `postTask`, `workerThreshold`, `batchSize`, `displayFailures`, `askForConfirmation` (`config.py:32-56`) | ported / declined | `--prefixes` replaces `validISBN13Prefix` and the report shape is retained; `askForConfirmation` = the host dry-run default; `workerThreshold`/`batchSize` declined (GUI cancel-safety); `displayFailures` declined (report is unconditional). |

## find_duplicates 1.10.11 (upstream `find_duplicates/`)

The CLI extension `search --prefer` suggests a keeper in local search
reports. The guarded merge still requires an explicit keeper ID.

| Upstream surface | Disposition | CLI twin / notes |
|---|---|---|
| Search types `titleauthor` / `binary` / `identifier` (legacy `'isbn'` value migrates) (`dialogs.py:49, 287-288`; `book_algorithms.py:414-435`) | ported | Three search modes; the legacy `isbn` spelling accepted as an alias for `identifier`. |
| TitleAuthor grouping: `title_hash + author_hash` with the reversed-order author hash second entry; languages option prefixes the title hash; title-`ignore` becomes author-only grouping (`book_algorithms.py:333-406`; `matching.py:175-205`) | ported | Verbatim semantics, including the reversal entry and the language participation option. |
| Binary compare: group by exact size, then SHA per (book, fmt); per-book mtime-keyed hash cache in plugin book data (`book_algorithms.py:251-330`) | ported | Same two passes; the cache becomes a plugin-side cache keyed by (path, mtime, size) in the host's cache area, not the calibre DB. |
| Identifier compare: user-chosen type from the library's identifier types, exact string equality, default `isbn` (`book_algorithms.py:212-248`) | ported | Carried, no normalization (the exact-equality semantics are the point). |
| Grouping pipeline: shrink < 2, subset-clean, sort by title/count, exemption partition, multi-group membership (`book_algorithms.py:45-69, 96-161, 163-209`) | ported | Verbatim pipeline. |
| Soundex: Knuth/Jorgensen variant, first-letter kept, zero-stripped, per-field lengths (title 6, author 8, publisher 6, series 6, tags 4) (`matching.py:96-128, 11-72`) | ported (corrected) | Upstream quirk recorded: the tags matcher actually reads the PUBLISHER length (`matching.py:406`). The port wires `tagsSoundexLength` honestly; the quirk is the recorded deliberate correction. |
| Title ladder strips: identical (lower), similar (automerge strip: punctuation/article/`[-._]`/whitespace), soundex, fuzzy (subtitle drop, edition-paren tokens, `and/&/or/aka` tail drop, `a`/`the` token drop, no-separator join) (`matching.py:81-94, 135-205`) | ported | Verbatim strip lists. |
| Author ladder: identical; similar (initials dropped, space-joined, rotation reversal); soundex (surname-fronted, length 8, reversal = original order); fuzzy (`F` + surname); ignore-word list `von van jr sr i ii iii second third md phd`; apostrophes kept (`matching.py:216-282`) | ported | Verbatim, including the reversal hashes. |
| `get_udc()` transliteration in the similar, soundex, and fuzzy matchers | substituted | Accents and typographic punctuation are removed and other alphabets are kept, so a name does not match its transliteration. A name with nothing left to compare matches only itself. Soundex covers Latin letters only. |
| Series/publisher/tags ladders with their drop lists (`matching.py:289-413`) | ported (corrected) | Fold accents, use per-field drop lists, and keep the configured four-character tag soundex. |
| Variations reports (authors/series/publisher/tags over similar/soundex/fuzzy) + bulk rename via `db.rename_*` (`variation_algorithms.py:25-138`; `dialogs.py:618-1034`) | ported | The variation report; rename through the WriteGate as a gated bulk-rename verb. As a CLI extension, `--ids` or `--search` limits the rename to those books. `--match scored` is another CLI extension: it lists cquarry's scored name pairs and leaves the three ported matchers unchanged. The session-only "Ignore" button becomes a declined row (upstream does not persist it either; recorded). |
| Merge: **not implemented upstream**; delegated to calibre's GUI merge, the plugin only prunes dead ids afterward (`duplicates.py:634-690`) | extension | The port implements merge semantics behind the WriteGate because there is no GUI to delegate to; the recorded parity extension. The host's book merge moves formats, extra files, highlights and bookmarks into the kept row and trashes the absorbed books, and the port merges the chosen metadata. Unlike calibre, it unions authors and languages, fills comments only when empty, and reports covers, series and custom columns instead of merging them. |
| Row deletion: not implemented upstream (the GUI Delete key) | extension | Gated delete verb, same class as merge; dry-run default names every removal. |
| Binary-format auto-removal: keep the earliest-timestamp copy, `remove_format` the same-size same-sha rest (`duplicates.py:762-788`) | ported | Behind the WriteGate. The plan considers each selected ID once and hashes only same-size candidates, skipping unreadable files. The catalogue entry is removed and the file stays unless `--trash` moves it to `.caltrash`. `autoDeleteBinaryDups` default False carried. |
| Mark-as-exempt (group or all remaining) with confirmations (`duplicates.py:374-425`) | ported | An exempt verb; no confirmation dialog (the dry run is the review). |
| Exemption persistence: per-library `db.prefs` namespaced `FindDuplicatesPlugin/settings` (`bookExemptions`, `authorExemptions`, schema 1.7; legacy global-JSON migration) (`config.py:23-123`) | substituted | Host persistent config keyed by library UUID with legacy path fallback. Upstream stores INSIDE the library DB; the CQ store is separate, so GUI-plugin and CQ-plugin exemption sets are independent (the recorded coexistence answer: they do not co-mingle). |
| Cross-library mode: read-only second db, exemptions NOT applied, three comparison paths (author / binary / title-identifier), `marked:library_duplicate` surfacing, save-log (`duplicates.py:791-1110`) | ported | Second root opened read-only through the host read API; report-only (the mark becomes report output); the log save becomes the report file. |
| Export groups JSON (`books_for_group`, `entangled_groups_for_book`, library uuid/path, timestamp) (`action.py:332-367`) | ported | The JSON report carries the same field set. |
| Group navigation: skip/next/previous, highlight, one-at-a-time restriction, tag-browser author boxing, sort-history (`duplicates.py:692-758`) | declined | Pure GUI navigation; the report replaces it (recorded). |
| Config keys: `searchType`, `identifierType`, `titleMatch`, `authorMatch`, soundex lengths x5, `includeLanguages`, `autoDeleteBinaryDups` | ported | Verb options with the same defaults. |
| Config keys: `showAllGroups`, `sortGroupsByTitle`, `showTagAuthor`, `showVariationBooks`, `displayLibraryResults` | declined | Pure display idioms with no CLI twin (recorded). |

## quality_check 1.15.0 (upstream `quality_check/`)

Quality Check author format checks and Find Duplicates inexact author
matchers use Calibre's display comma for pipe-encoded separators.

Framework: `BaseCheck.check_all_files` iterates books, drops per-check
exclusions, collects verdicts, surfaces via marked ids (`check_base.py:41-84`).
The ported framework is the same loop with the report as the surface.

### Cover checks (1)

| Check / menu key | Disposition | Notes |
|---|---|---|
| `check_covers`: four modes (no cover; size < / > N KB; dimensions comparisons with 0-as-wildcard; aspect-ratio band +/- tolerance%) (`check_covers.py:24-147`) | ported | Modes become flags; PIL's `Image.open` becomes a stdlib IHDR/JPEG-header read (the host's cover-audit precedent) or a declared fallback. `cover:False` mode runs the engine search (row below). |

### Missing-data checks (11; all are literally saved searches, non-excludable)

| Check | Disposition | Notes |
|---|---|---|
| `check_missing_title/author/isbn/pubdate/publisher/tags/rating/comments/languages/cover/formats` (`check_missing.py:19-41`) | ported | Each carries its exact search expression (`title:"=Unknown"`, `isbn:False`, ...) executed through the host's search API (substituted: `db.search` instead of the GUI search box). |

### MOBI/AZW checks (4)

| Check | Disposition | Notes |
|---|---|---|
| `check_mobi_missing_ebok` (EXTH 501 != EBOK) | ported | EXTH reads via a stdlib MOBI/EXTH parser (upstream's `mobi6.py` reads depend on calibre internals only for the UPDATER half; the reader logic ports). |
| `check_mobi_missing_asin` (EXTH 113 empty) | ported | Same parser. |
| `check_mobi_share_disabled` (EXTH 113 vs 504 mismatch; MOBI only) | ported | Carried. |
| `check_mobi_clipping_limit` (EXTH 401 < 100) | ported | Carried. |

### Metadata checks (19)

| Check | Disposition | Notes |
|---|---|---|
| `check_title_sort` / `check_author_sort` (stored vs computed) | ported | Sort computation via the host (cquarry's author-sort and title-sort semantics are the engine's own). |
| `check_isbn` (checksum fails) | ported | The ported checksum formulas. |
| `check_pubdate` (== import timestamp default) | ported | Carried. |
| `check_dup_isbn` / `check_dup_series` (grouping > 1) | ported | CLI report keys: `check_dup_isbn` and `check_duplicate_series`. |
| `check_series_gaps` (missing integers in 1..max-1; max >= 1000 skipped) | ported | Carried. |
| `check_series_pubdate` (index-ascending vs pubdate; index < 1 = anthologies ignored) | ported | Carried. |
| `check_excess_tags` (unique count minus exclusions > `maxTags` default 5) | ported | Config carried. |
| `check_html_comments` / `check_no_html_comments` (closing-tag patterns) | ported (corrected) | Upstream bug recorded: a missing comma concatenates `</div>` + `</p>` into one pattern (`check_metadata.py:393-394`). The port carries the intended list; the bug is the recorded deliberate correction. |
| `check_authors_commas` / `check_authors_no_commas` / `check_authors_case` | ported | Carried. |
| `check_authors_non_alpha` (post-unidecode `[^A-Za-z'.,\- ]`) / `check_authors_non_ascii` (unidecode != raw) | substituted | CLI report keys: `check_authors_non_alphabetic` and `check_authors_non_ascii`. Unidecode has no stdlib twin; the port carries a small NFKD-strip approximation and the row records the substitution (a non-ascii author the approximation folds differently is a possible false negative; noted). |
| `check_authors_initials` (formatted initials != author, mode from config) | ported | The four modes (`A.B.`, `A. B.`, `A B`, `AB`) use upstream's formatter (`helpers.py:7-76`) with stricter initial recognition to preserve name words and punctuation. |
| `check_titles_series` (title contains `-` or starts with a digit) | ported | Carried. |
| `check_title_case` (titlecase comparison) | ported | calibre's `titlecase` algorithm ported locally (small, pure). |

### EPUB checks (41 checks, plus content search)

All ported unless noted; the shared machinery carries verbatim: the
manifest-worthy filter (`mimetype`, META-INF, `.opf`, pagemap, display-options
skipped), the DRM skip (any non-Adobe-RC `encryption.xml` algorithm skips the
check with a named reason), the file-class lists, and stdlib zip/XML parsing
(upstream already uses stdlib here; no calibre internals in the check path).

| Group | Checks | Notes |
|---|---|---|
| Jacket | `check_epub_jacket` (+ `no` / `legacy` / `multiple`) | Current `<meta content="jacket" name="calibre-content">` and legacy `calibrerescale` markers carried. |
| Structure | `no_container`, `namespaces`, `non_dc_metadata` (dcterms:modified exempt), `opf_files_missing`, `unmanifested_files` (iTunes/bookmark/OS artifacts tolerated), `unused_css_files`, `unused_images`, `broken_image_links`, `itunes`, `bookmark`, `os_artifacts`, `inside_epub`, `corrupt_zip` | Damaged members produce one archive finding. Image links use actual `src` and `href` attributes and ignore comments. |
| TOC | `toc_hierarchical`, `toc_size` (< 3 navLabels; no-NCX flags), `toc_broken_links`, `guide_broken_links` | File checks ignore query and fragment suffixes. A fragment-only link resolves to its own document. |
| Cover | `replaceable_cover` (+ `no_`), `calibre_svg_cover` (+ `no_`) | Carried; DRM-encrypted-cover and non-raster-extension rules verbatim. |
| Conversion | `conversion` (+ `not_converted`) | `calibre:timestamp` / `dc:contributor bkp` markers carried. |
| Style | `html_size` (> 260 KB), `drm`, `drm_meta` (adept.resource), `address`, `embedded_fonts`, `font_faces`, `xpgt_margins`, `inline_xpgt_links`, `css_justify`, `css_margins`, `css_no_margins`, `inline_margins`, `javascript`, `smarten_punctuation` | `css_margins` flags a margin declaration in a `body` or `@page` rule. It does not compare with Calibre defaults or read plugin margin settings. |
| Declined | `check_epub_calibre_cover` | Deprecated upstream and unreachable from any menu key; dead code, not ported (recorded). |

### The saved-regex ePub content search

| Surface | Disposition | Notes |
|---|---|---|
| Regex search with scopes (html / plaintext / css / opf / ncx / zip), `ignore_case` default True, show-all-matches with 25-char context, first-match-stop | ported | The CLI defaults to case-insensitive matching and exposes `--case-sensitive`. Scope semantics are carried (`check_epub.py:256-293`). |
| "Does not contain" (`exclude_matches`; flags books the expression matched NOTHING in; disables show-all) | ported | Carried (the 1.15.0 feature; negative lookahead does not work, this does). |
| EPUB search representation and file errors | ported | HTML and plaintext are searched separately when both are selected. Unreadable members are reported on stderr and the scan continues. |
| History: gprefs `previous_finds`, deduped newest-first, `searchHistoryLength` default 10 | substituted | Host cache storage, newest distinct patterns first, capped at ten. View with `search-epub --history`. |

### Fix actions (11)

| Fix | Disposition | Notes |
|---|---|---|
| `fix_swap_author_names` (FN LN <-> LN, FN; polarity from first author) | ported | Selection-only upstream: requires an explicit target in the port (recorded). WriteGate. |
| `fix_reformat_initials` (alias `fix_author_initials`) (four modes) | ported | Selection-only, as above. WriteGate. |
| `fix_ascii_authors` (alias `fix_author_ascii`) (unidecode rename) | substituted | Selection-only, as above. The NFKD approximation (same substitution as the check). Names with no nonblank ASCII form are deferred. |
| `fix_author_sort` / `fix_title_sort` (recompute + write) | ported | Through the host's sort seams. |
| `check_fix_book_size` (stored size vs filesystem; `format_metadata(update_db=True)`) | ported | Upstream requires calibre >= 5.9's API; the port's equivalent is the host's format-metadata rescan; the calibre floor rides the manifest's `[requires]` pin. |
| `check_fix_book_paths` (comma-less folder repair via calibre's `construct_path_name`) | ported | `quality_check` reports folder drift and applies the repair through `PlanGate.plan_update_path` and `WriteGate`. |
| `cleanup_opf_files` (save-to-disk orphan cleanup) | declined | On upstream's own warning: never run against the calibre library itself. Recorded. |
| `fix_mobi_asin` (ASIN priority: asin/mobi-asin -> amazon -> amazon_* -> uuid; EXTH 113/504/501 rebuild per format) | ported | Selection-only, as above. Preview and apply validate the header. The stdlib updater in `quality_check/mobi_exth.py` stages the update and calls `PlanGate.plan_replace_format`. WriteGate verifies the source digest and applies the replacement and size update. |
| `fix_normalize_fields` (NFC over text fields except the composite/excluded set) | ported | Exclusion list carried verbatim; writable fields apply through `PlanGate` (including `title` and writable text custom columns). Built-in tag and series renames respect `--ids` and `--search`. Editable custom series are normalized with their existing indices. Read-only columns are deferred. |
| `fix_normalize_notes` (NFC over category notes; calibre >= 7 notes API) | ported | The whole-sidecar NFC pass plans through `PlanGate.plan_notes` and applies through `WriteGate.apply_notes` (the engine's calibre-debug dispatch behind the snapshot rail). `normalize_colnames` stays off: upstream's fix normalizes note docs, not colnames. An absent or already-normalized sidecar is an honest no-op (CalibreQuarry #113). |

### Config and exclusions

| Surface | Disposition | Notes |
|---|---|---|
| `maxTags`, `maxTagExclusions`, `authorInitialsMode`, `searchScope`, `hiddenMenus`, `suppressFixDialog`, `searchHistoryLength` (`config.py:174-177`) | ported / declined | `--max-tags`, `--initials-mode`, and `search-epub --scope` replace `maxTags`, `authorInitialsMode`, and `searchScope`. There is no `maxTagExclusions` setting; per-check exclusions are managed separately. History keeps ten distinct patterns with no length option. `hiddenMenus` and `suppressFixDialog` are declined GUI settings. |
| Exclusion lists per check (`exclusionsByCheck`, library-DB namespaced `QualityCheckPlugin/settings`, schema 1.9 migration, dead-id pruning) | substituted | Host persistent config keyed by library UUID with legacy path fallback; the missing-data checks stay non-excludable (carried rule). |
| Action Chains hook (`action_chains.py`) | substituted | The plugin's verb surface IS the headless entry shape (fix key + target ids); no separate hook needed. |

## count_pages 1.15.3 (upstream `count_pages/`)

The rows below shipped in v0.10.0 for issue #8. The host process stays
stdlib-only. Calibre's own helper process supplies its viewer, conversion,
and word-breaking semantics.

| Upstream surface | CLI twin |
|---|---|
| Estimate over selected books, preferences-based format selection, or preferred output | `estimate --ids/--search --preferred-format`; reports the format used and any unsupported or unreadable input |
| Paragraph APNX, calibre viewer, Adobe Digital Editions, custom characters per page (`statistics.py`) | `estimate --algorithm paragraphs/viewer/ade/chars --chars-per-page` (default `paragraphs`); helper runs the matching upstream calculation |
| Exact PDF, CBR, CBZ page counts | `estimate` chooses the native page-count path for those formats |
| Standard or ICU word count | `estimate --metrics words` uses ICU by default. The standard counter runs with `--no-icu-words` or when ICU returns no count. |
| Flesch Reading Ease (including German), Flesch-Kincaid grade, Gunning Fog | `estimate --metrics ease,grade,fog`, using the upstream tokenizer and formulae with the operator-supplied pinned English model |
| Six page-download providers; selected provider or ordered configured providers; try all sources | `download --source` (repeatable, default `goodreads`), `--all-sources`. Network calls use the host gate. Failed responses are reported by source and the next provider is tried. |
| Optional word and readability estimates alongside downloaded pages | `download --metrics` combines downloaded counts with local statistics and retains the count if a local metric is unavailable. |
| Column routing, overwrite-existing, update-if-unchanged | Explicit metric-to-column mapping with `--column METRIC=LABEL`; `--native-pages` for native page rows; overwrite controls the plan. Apply requires `--ids` or `--search`. |
| Show totals, count/average/range for selection | `totals --column METRIC=LABEL` over the same scope |
| Per-library settings and ordered source preferences | Explicit repeatable flags, with automation supplying the same arguments for subsequent runs |
| Background batch size, confirmation, job failures, marked results | Foreground per-book work and results, dry-run/apply, stdout reports, stderr diagnostics |
| Default toolbar action, icon, menus, dialog reset and keyboard shortcuts | Declined: GUI-only controls. Explicit verb and arguments select the equivalent operation |

## modify_epub 1.8.15 (upstream `modify_epub/`)

The plugin holds signed, rights-managed, and ambiguously protected EPUBs.
Verified font-only obfuscation is allowed when the transform preserves those
resources. An unavailable cover for cover replacement also gives a per-book
failure that cancels a catalogued batch.

Shipped in v0.11.0. Run the pinned transform engine under Calibre on a scratch copy. Only a
candidate that passes archive and protection checks reaches the host's
guarded format replacement. The option
spelling follows `dialogs.py` and the order follows `modify.py`.

| Upstream surface | CLI twin |
|---|---|
| Remove missing manifest entries | `--remove-missing-files` |
| Add or remove unmanifested files | `--add-unmanifested-files` or `--remove-unmanifested-files` |
| Flatten TOC and prune broken NCX links | `--flatten-toc`, `--remove-broken-ncx-links` |
| Zero XPGT margins or remove XPGT/style references | `--zero-xpgt-margins`, `--remove-xpgt-files` |
| Adobe and Google Play page maps; recognized DRM metadata markers | `--remove-page-map`, `--remove-gp-page-map`, `--remove-drm-meta-tags` |
| Remove legacy or all jackets, add or replace jacket, put a new jacket last | `--remove-legacy-jackets`, `--remove-all-jackets`, `--add-replace-jacket`, `--jacket-end-book`. Replacement preserves the spine position. A new jacket goes before the text or just after a declared first cover. |
| Remove broken cover refs, remove cover, insert or replace from library | `--remove-broken-covers`, `--remove-cover`, `--insert-replace-cover` |
| Remove non-DC metadata or update from library metadata | `--remove-non-dc-elements`, `--update-metadata` |
| Encode HTML as UTF-8, remove embedded fonts, rewrite CSS margins, append configured CSS | `--encode-html-utf8`, `--remove-embedded-fonts`, `--rewrite-css-margins`, `--append-extra-css` |
| Remove JavaScript and smarten punctuation | `--remove-javascript`, `--smarten-punctuation` |
| Strip Kobo markup, spans, and pretty-print whitespace | `--strip-kobo`, `--strip-spans`, `--unpretty` |
| Remove iTunes files, Calibre bookmarks, OS artifacts, unused images | `--remove-itunes-files`, `--remove-calibre-bookmarks`, `--remove-os-artifacts`, `--remove-unused-images` |
| Load/save selected options; inspect processing results | JSON `--preset` and `--save-preset` files; text and JSON results |
| Upstream standalone `me.py` input, output, and cover | `modify --file INPUT [--output NEW_FILE] [--cover IMAGE]` outside libraries. Omit `--output` for in-place apply. Metadata and jacket updates require a catalogued book. |
| Standalone batch export (CLI extension) | Repeat `--file` with `--export-dir` to preview the full mapping and export changed books as new files, with a result per input |
| Content checks (CLI extension) | Every changed copy is compared with its original in preview and apply. An unexplained loss of documents, links, anchors, images, text, formatting, or metadata holds it. `--allow-reviewed-loss` accepts a by-design text loss, and `--epubcheck` also holds new validator errors. |
| Confirmation, background processing, retain original format | Dry-run/apply, foreground transform, and first `ORIGINAL_EPUB` through the WriteGate |
| Dialog layouts, buttons, shortcuts, help windows, toolbar, row marking | Declined: GUI-only controls; CLI arguments and reports provide their operations |

## manage_series 1.5.5 (upstream `manage_series/`)

Shipped in v0.12.0.

| Upstream surface | CLI twin |
|---|---|
| Select standard or a custom series column, name, starting number | `renumber --column --series --start`, using standard series by default |
| Bring in selected books; reorder by drag, arrows, sort keys, and remove from working set | Ordered IDs or rows in a plan; `--order` for sorting; omit rows to exclude them from the plan |
| Lock one or many indices, lock original indices, clear assigned indices | Per-row fixed or original index in the plan; omit the lock to unassign |
| Indent and outdent, zero/one/two decimal slots, invalid non-increasing rows | Explicit per-row indent levels; preview reports conflicts before apply |
| Edit titles and dates alongside series values | Per-row title and publication date changes in the same batch |
| Add an empty book inside the series sequence | A new-book row in the ordered plan, using the host's empty-book action |
| Open Goodreads/Fantastic Fiction/other search shortcuts | Declined: GUI browser shortcuts leave the series plan untouched |
| Approval, context menus, row icons, warnings, keyboard navigation | Dry-run/apply, explicit CLI plan data, and report diagnostics |

## resize_cover 1.3.0 (upstream `resize_cover/`)

Shipped in v0.39.0.

| Upstream surface | CLI twin |
|---|---|
| Resize the covers of the selected books | `resize --ids` or `--search`, preview by default |
| Size table with a default entry (450x680), one menu item per size | Declined: explicit `--width` and `--height` on each run; saved sizes are GUI configuration |
| Keep aspect ratio, per size | `--keep-aspect-ratio`, with Qt's integer rounding |
| Only shrink, per size: skip unless the target is smaller on at least one side | `--only-shrink`, same rule |
| Only if width or height is smaller than a threshold | `--if-width-below`, `--if-height-below` |
| Only if width or height is greater than a minimum | `--if-width-above`, `--if-height-above` |
| Enabled conditions combine with "any" | Same rule |
| `QPixmap` smooth scaling, JPEG at quality 90 | Substituted: `QImage` in a `calibre-debug` worker, byte-identical to upstream on a 96 DPI screen. Extension: `--quality` |
| A cover already at the target size is encoded again | Deviation: skipped, so a repeated run does not lose quality |
| Replace the cover through `db.set_cover` | `PlanGate.plan_set_cover_image` and `WriteGate.apply` |
| No copy of the original | Extension: originals are saved to the backup folder before the write |
| Calibre is always present | Extension: `--backend imagemagick`, and automatic fallback to it |
| "No selected covers met the resize conditions" message | Per-book skip reasons and totals |
| Menus, shortcuts, help, cover browser refresh | Declined: GUI-only controls |

## import_list 1.9.11 (upstream `import_list/`)

Shipped in v0.41.0.

| Upstream surface | CLI twin |
|---|---|
| CSV tab: delimiter, tab, skip first row, quoting, encoding | `--delimiter`, `.tsv`, `--no-header`, `--no-quotes`, `--encoding` |
| CSV tab: header names set the columns | Same field names, plus the headers of Goodreads, StoryGraph, and LibraryThing exports. They are recognized without a preset flag |
| CSV tab: pick a column for each field | `--map FIELD=COLUMN`, by name or number |
| Clipboard tab: lines, an optional pattern with named groups, five sample patterns | `.txt` lists, `--text-pattern`, `--text-layout` |
| Tidy titles, authors, and dates | Same rules, `--no-tidy`. Deviation: a title such as "1.5 Degrees" keeps its number. Extension: the series in Goodreads titles is read |
| Reverse list | `--reverse` |
| Web page tab and its site settings | Declined: the port is offline only |
| JSON input | Extension |
| Match by title and author, five steps, or two steps without authors | Same steps and order. The first step that finds a book decides |
| `get_udc()` transliteration in the similar and fuzzy steps | Substituted: accents are removed and other alphabets are kept, so a title does not match its transliteration |
| Match by one identifier type or UUID, exact value | `--match-mode identifier --id-type TYPE` |
| ISBN-10 and ISBN-13 are different values | Extension: compared as ISBN-13, and tried before the title by default |
| Resolve page: choose a book, search again, clear a match | `--choose ROW=BOOKID`, `--choose ROW=none` |
| Resolve page: add an empty book for an unmatched row | `sync --create-missing`, for rows with a title. A row without a series creates a plain book with its identifiers. Deviation: a book created in a series does not get its identifiers |
| Update title, authors, series, publisher, date, rating, tags, comments, languages, identifiers, custom columns | `sync --update FIELD,...` through the matching `PlanGate` action |
| Append or replace tags | Append by default, `--replace-tags` |
| Series without a number becomes number 0 | Same for a new book. Deviation: a matched book keeps its number in the same series, or gets 1 in another |
| Export the list to CSV | `match --format tsv` or `json` |
| Add the books to the Reading List plugin | Declined: it is a Calibre GUI plugin. `--add-tag` marks the books instead |
| Saved settings, last-used state, column widths, wizard pages | Declined: GUI configuration |
