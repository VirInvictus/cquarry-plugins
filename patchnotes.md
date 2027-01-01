# Patchnotes

## v0.45.1 (2027-01-01): Keep shared book files when deleting to the trash

In a damaged library, two books can point to the same folder. Find Duplicates
0.14.1 no longer takes the other book's files when you run `delete --trash` on
one of them (#250).

- `delete --trash` refuses the whole selection and changes nothing. The dry run
  shows which books share a folder and exits 1.
- `merge` already refused this. It now also catches folder paths that differ
  only in letter case or slash direction, and two absorbed books that share a
  folder. The refusal is included in the JSON report.
- To repair such a library, run `delete` on the extra book without `--trash`.
  Only its catalogue entry is removed, and the files stay.
- JSON reports from `delete` add `problems`, and the verb's contract moves to
  version 2.

Find Duplicates now needs cquarry 3.21.1 or newer. It still works with
CalibreQuarry 5.34.0, but that version doesn't update cquarry for you.
CalibreQuarry 5.35.1 does. CI's minimum-version job runs cquarry 3.21.1 with
CalibreQuarry 5.34.0.

## v0.45.0 (2027-01-01): Keep highlights and extra files when merging books

Find Duplicates 0.14.0 no longer loses an absorbed book's highlights, bookmarks
and extra files in `merge` (#247). They used to be deleted or left in a folder
that no book pointed to, and the plan didn't say so.

- Highlights and bookmarks are copied when both books hold the same file.
  Extra files, such as `data/notes.txt`, are copied too.
- When something can't be copied, such as highlights made in a different
  edition, the merge is refused and the dry run exits 1. `--drop-uncarried`
  merges anyway and loses it.
- The plan lists the cover, series and custom columns that stay behind on an
  absorbed book. They are still not copied.
- **Changed:** absorbed books always go to Calibre's recoverable trash. Their
  files used to stay in place unless you passed `--trash`. That flag still
  works on `merge`, but it does nothing now and prints a warning.
- A merge is refused when an absorbed book uses the same folder as a book that
  stays, because the trash would take both.
- JSON reports add `annotations`, `files`, `lost`, `not_copied` and `problems`.

Your `--fields` rules for authors, tags, comments and the rest work as before.

Find Duplicates now needs CalibreQuarry 5.34.0 and cquarry 3.21.0 or newer. If
you have an older host, update CalibreQuarry before this plugin. CI's
minimum-version job runs those two versions.

## v0.44.1 (2027-01-01): Keep a renamed name in one piece

Quality Check 0.13.4 and Find Duplicates 0.13.1 now need CalibreQuarry 5.33.0
or newer (#246). If you have an older host, update CalibreQuarry before these
plugins.

On an older host with cquarry 3.19.0 or newer, a new name was split at its
separator:

- Find Duplicates `rename --kind authors --to "Simon & Schuster"` made two
  authors. Tags with a comma were split the same way.
- Quality Check's `fix_normalize_fields` could turn one tag or custom column
  value with a comma in it into two. It should only change how the letters are
  stored.

The other plugins are unaffected. CI's minimum-version job now runs
CalibreQuarry 5.33.0 with cquarry 3.19.1.

## v0.44.0 (2027-01-01): Look up library codes by title and author

Library Codes 0.6.0 adds `scan --title-author` for books that have no ISBN
(#237). Until now `scan` skipped them without saying so.

- A record counts only when its full title matches and the first author's
  surname and given names agree. Close matches are never written.
- The code describes the work, not always your edition, and is labeled
  work-level in the output.
- When editions carry different codes, the book is held for review and nothing
  is written. This is common for reprinted books. Choose a code with
  `--record-id`.
- Books that still have no code go to the misses file as before.

Without the flag, lookups work as before. `scan` now says how many books it
skipped for having no ISBN, and how many are held for review.

## v0.43.0 (2027-01-01): Score similar names in Find Duplicates

Find Duplicates 0.13.0 adds `variations --match scored` (#240). The other
matchers only group names that reduce to the same key, so they miss pairs such
as "Fyodor Dostoevsky" and "Fyodor Dostoyevsky". The new one lists pairs of
authors, series, publishers, or tags, each with a score, a reason, and the
number of books under both names.

- `--threshold` sets the lowest spelling score to list, from 0.5 to 1. The
  default is 0.84.
- `--limit` sets how many pairs are listed, 200 by default. The total is always
  shown.
- Names with no books are left out.
- The `similar`, `soundex`, and `fuzzy` matchers work as before.

Find Duplicates now needs cquarry 3.17.0 or newer for all of its commands.

## v0.42.3 (2027-01-01): Fix Count Pages downloads, and stop three failures from escaping

- Count Pages 0.3.1 now needs CalibreQuarry 5.31.1 or newer. On 5.27.1 to
  5.31.0, every https download crashed and stopped the command (#242). If you
  have an older host, update CalibreQuarry before this plugin.
- Verify Formats 0.5.2: when a damaged database holds text instead of a
  format's size, `scan` reports that format as `SIZE-MISMATCH` and carries on.
  It used to stop without a report (#241).
- Quality Check 0.13.3: `fix --key fix_normalize_notes` prints a one-line error
  and exits 2 when the notes folder is a link or can't be read. It used to end
  in a traceback. Nothing is applied in that case (#239).

CI's minimum-version job now runs CalibreQuarry 5.31.1 with cquarry 3.18.0.

## v0.42.2 (2026-12-30): Correct the docs against the code

No verb changes what it does in this release. Plugins whose files changed ask
for approval again when you update them, if they can write to the library.

Corrections:

- Verify Formats 0.5.1 was written in this repository. Its README and manifest
  said it was adapted from a CalibreQuarry script that never existed, and the
  link was dead. It now names this repository as its source, and its copy of
  the MIT notice is gone.
- Import List 0.2.1 describes what `sync --create-missing` has done since
  v0.42.0: any missing row with a title gets a book. The README, help text,
  manifest, spec, and crosswalk still asked for a series. The README also said
  every new book gets its identifiers. A book created in a series does not, so
  run `sync` again with `--update isbn` to add them.
- `spec.md` states the real host minimum, 5.13.2, or 5.26.0 for Import List. It
  said 3.101.0. It also lists the `config_write` effect, and describes report
  destinations as they work now: checked before any work, and saved before JSON
  is printed, except in Audit ISBNs. The manifest lint enforces 5.13.2.
- Find Duplicates 0.12.1 and Quality Check 0.13.2 no longer show the deprecated
  `--dry-run` flag in their module notes.

Additions:

- The Extract ISBN and Quality Check READMEs say that `--dry-run` is
  deprecated.
- The Tag Mapper README names the three columns no rule may touch, and the
  Import List README covers `--reverse`.
- The README and spec explain that the host brings its own, newer cquarry
  minimum.
- The roadmap links the open proposals.

The Extract ISBN, Find Duplicates, and Quality Check READMEs now start with
commands and have a section for each verb. The main README introduces all eight
ports. Notes about cquarry versions older than any supported host are removed.

## v0.42.1 (2026-12-29): Reject zero cover aspect ratios

Quality Check 0.13.1 (#232): an explicitly supplied aspect ratio must be
positive when the aspect check is active, including when `--cover-aspect`
selects that mode implicitly. Zero previously slipped through as a
successful empty report. This retains the non-finite threshold refusal
from #222, documents the valid ranges, and adds regression tests for
both aspect-selection paths, all non-finite values, and exact matches
with zero tolerance. Invalid values refuse before emitting a report.
Thanks to @Pybsama for finding the remaining case and contributing the
fix and tests.

## v0.42.0 (2026-12-29): Unify report preflight on the host check, and extend the CLI contract tests

The report-destination preflight is now one contract backed by the host
(#227): every plugin that accepts `--json` or `--output` keeps its
library-containment and input-collision checks and delegates the rest
(directory targets, the nearest existing ancestor, writability, /dev/null)
to the host's `validate_output_file`, which walks the unresolved path so a
dangling-symlink ancestor refuses before the run. Compress PDF's
`_pdfinfo_fields` rides the shared probe wrapper, and the setup checks
duplicated inside `_compress` are gone (the catalogued-replacement hold
stays). The host floor rises to 5.13.2 in the nineteen plugins whose
preflight now rides the host check, and Import List's floor is 5.26.0
(#229): `--create-missing` adds a plain book for a series-less row,
carrying the row's ISBN, instead of refusing.

Import List 0.2.0 (#226): the comments read is one cached query instead of
a per-book loop, and a blank `--update` refuses as a usage error even when
`--add-tag` rides along.

Resize Cover 0.2.0 (#225): the ImageMagick backend converts CMYK covers to
sRGB like the Calibre worker, so both backends produce standard 3-component
JPEGs.

The legacy `--dry-run` shadow flag is deprecated (#228): hidden from
`--help` in extract_isbn, find_duplicates, and quality_check, with a
deprecation warning on use; the supported spelling for a dry run is
omitting `--apply`.

Verify Formats 0.5.0 (#224): the EPUB container and OPF check shares the
CRC sweep's single archive open (container defects keep the
`EPUB-CONTAINER` label), a missing external validator is reported once
per run instead of once per book, a file unlinked mid-sweep is a MISSING
defect instead of a crashed sweep, and an unavailable validator names
the last line of either output stream.

The cross-plugin CLI contract matrix now covers the newer plugins
(#223): malformed-search, blank-search, JSON-parity, and library-symlink
cases include verify_formats, tag_mapper, import_list, resize_cover, and
find_duplicates rename, and the per-plugin suites gained the tag mapper's
search and publisher drops, Import List's tab delimiter, JSON array root,
and stored rating scale, Verify Formats' DjVu magic and quiet mode, and
Compress PDF's option bounds.

## v0.41.5 (2026-12-29): Fix the audit wave's remaining per-plugin defects

Tag Mapper 0.1.1 (#211): a rule naming a host-forbidden column (`#status`,
`#reading_status`, `#date_read`) refuses at validate and apply instead of
crashing; the plan folds values the way the writer does (Unicode case, so a
replacing value merges into an existing spelling instead of inventing a
second entry); and `--json` destinations are preflighted before the apply.

Import List 0.1.2 (#213): case-duplicate authors deduplicate in dry-run,
apply, and create instead of rolling back the batch; a custom series row
with no number plans cleanly; an enumeration column with no values and an
unrecognized boolean token are row problems in dry-run; a cell of only
separators never clears a held value; text patterns accept the `isbn`
group; JSON keys match case-insensitively across rows; blank `--id-type`
and `--text-pattern` refuse; and `--json` destinations are preflighted.

Modify EPUB 0.6.1 (#214): `--json` destinations are preflighted before the
catalogued apply; preservation reads namespaced tags and attributes
(`<xhtml:a>`, `<svg:image ns0:href=...>`) the same as their plain forms,
in style comments and script bodies no longer invent image holds, and every
EPUB member read is bounded; a custom rating column is doubled into the
catalogue's scale before the metadata writer sees it; changed-field
comparisons notice metadata the candidate added; and a names custom column
keeps its `&` separator.

Resize Cover 0.1.2 (#215): ImageMagick treats a truncated JPEG as a failed
resize (`-regard-warnings`) and reports its last error line; the Calibre
worker's real error rides stdout past Qt's stderr noise; `--json`
destinations are preflighted; and a cover that disappears mid-run is a
clean refusal.

Compress PDF 0.4.2 (#216): the structure parser skips PDF literal strings,
so a `]` inside annotation text no longer truncates the page's arrays;
mixed inline and indirect annotations both count; zero-sized renders are
refused; the moved-page search is gated by a coarse mean so large PDFs
stay fast while swaps still pair up; `pdfimages` counts only real images
and reads the trailing ppi columns (inline images included); a failed
export is exit 1 with the JSON report written; and the report refuses a
hard-link alias of the input.

Find Duplicates 0.11.4 (#219): `delete --apply` with only missing IDs
takes no backup and no write transaction, reports the real removal count,
and shows the skip lines.

Audit ISBNs 0.4.4 and Content Duplicates 0.3.5 (#220): the ISBN audit
decodes HTML entities in EPUB text and its evidence covers the same tail
pages the verdict reads; Content Duplicates preflights `--json` in scan
and compare and names a failed input's reason in text mode.

Extract ISBN 0.6.8 (#221): a book with an invalid catalogued format path
appears in the text report and the summary counts it.

Quality Check 0.12.14 (#222): `--cover-size`, `--cover-aspect`, and
`--cover-tolerance` refuse `nan` and `inf` as the usage errors they are.

## v0.41.4 (2026-12-29): Fix Count Pages reports, correct the manifest schemas, and reconcile the plugin docs

Count Pages 0.2.9 (#207):

- `estimate` and `download` JSON reports carry `planned_actions` (the true
  plan size, even when the apply fails), `applied`, and `exit_code`; a
  failing catalogued write no longer reports the exit code as a planned
  action count.
- `--json` destinations are preflighted in `estimate`, `download`, and
  `totals`: a directory, a non-directory parent, and an unwritable parent
  are refused with exit 2 before any network fetch, worker launch, or
  database write.
- `download --metrics` that needs local statistics refuses up front when
  `calibre-debug` is missing, instead of downloading every page count
  first.

Manifest schemas and floors (#208, #209): `quality_check` 0.12.13 drops the
impossible `--cover-mode auto` enum/default; `verify_formats` 0.4.3 raises
its engine floor to the receipts-capable cquarry 3.4.0 and declares
`--replica`, `--domain`, and `--restore` as string arrays with `--replica`
required; `content_duplicates` 0.3.4 corrects its file description (no DjVu)
and completes its array schemas; `find_duplicates` 0.11.3 marks `rename`'s
`from`/`to` required; `compress_pdf` 0.4.1 marks `compress`'s path required;
`resize_cover` 0.1.1 bounds quality to 100; `import_list` 0.1.1 enumerates
`match --status`; and `comments_census` 0.3.6, `extract_isbn` 0.6.7,
`find_duplicates`, and `content_duplicates` re-pin their search-capable
engine floors to 2.19.2. The manifest lint now checks enum values against
argparse choices, manifest defaults against choices, and repeatable flags
against array types.

Docs reconciliation (#209): spec.md documents the `[verbs]` manifest tables,
states the file-and-stdout JSON parity for every verb, and names which write
plugins emit JSON on a failed apply; AGENTS.md carries the current upstream
pin and lint scope; the root README names the real test prerequisites;
compress_pdf, import_list, and find_duplicates READMEs state the real hold,
update, and grammar behavior; crosswalk rows lost their stale phrasing; the
v0.34.0 entry is dated 2026-12-28; prose em-dashes are rewritten and now
linted; and the v0.31.0/v0.32.0 GitHub release titles lost their stray
markdown prefixes.

## v0.41.3 (2026-12-29): Reject blank ID selectors and decode encoded EPUB container paths

Blank selectors fail closed (#217):

- `library_codes` 0.4.3: `scan --id ""` no longer falls back to the whole
  library and, under `--apply`, queries the network gate and writes
  identifiers everywhere; the blank selector is a usage error, exit code 2,
  before either happens.
- `comments_census` 0.3.5, `audit_cover_aspect` 0.2.4, `audit_truncation`
  0.2.7, and `conversion_overrides` 0.3.4 no longer report a clean scan of
  zero books for a blank `--id`/`--ids`; the same selection refusal applies.
- `find_duplicates` 0.11.2: `remove-duplicate-formats` no longer reports a
  clean empty sweep for a whitespace-only `--ids`; its selector refusal now
  matches the other verbs.
- Omitting `--id`/`--ids` still means the whole library, and the spec's
  shared selection contract now states the blank-selector rule for every
  verb.

Encoded EPUB container paths (#218): `quality_check` 0.12.12,
`content_duplicates` 0.3.3, `audit_isbns` 0.4.3, and `verify_formats` 0.4.2
decode percent escapes and collapse dot segments in the container's
`full-path` before archive lookups, following the extract_isbn hardening. An
EPUB whose container names `OPS/content%20one.opf` now resolves
`OPS/content one.opf`: Quality Check finds its OPF, the ISBN audit and
Content Duplicates read the declared package, and Verify Formats no longer
reports the OPF as missing from the archive. A decoy `.opf` member can no
longer rescue a misread declaration in the ISBN audit.

## v0.41.2 (2026-12-29): Keep Verify Formats sweeps running and its reconciliation alerts honest

`verify_formats` 0.4.1 (#210, #212):

- One book with a damaged catalogue row no longer aborts a whole `scan`,
  `baseline`, or `reconcile` pass. The book is recorded (`CATALOGUE` defect,
  `UNREADABLE`, or `UNKNOWN`) and the sweep continues. An update keeps the
  recorded hashes of a book it cannot reread.
- `reconcile` works when the library root is reached through a symlinked
  path, and records `UNKNOWN` instead of crashing when a catalogue path
  escapes the library.
- A single disagreeing replica, and a receipt-linked `EXPECTED-CHANGE`, no
  longer raise the `match-corrupt` flag. The flag now means what it says:
  two or more replicas holding the identical unexpected bytes.
- `--receipts` filters the ledger by the library's UUID, so another
  library's lines are reported as foreign and never link a change, and only
  receipts with a `completed` outcome can explain a change.
- A corrupt baseline manifest, or one with an unexpected schema version, is
  refused with exit code 2 instead of being silently treated as empty and
  overwritten. Reconciling against one refuses with the same message.
- An invalid `--receipts` path is rejected before the progress checkpoint
  opens, so a resumable pass is no longer destroyed by a bad ledger path.
- Tiny files (under 32 bytes) get a real magic verdict, not a seek error.
- `--json` and `--restore-request` destinations are validated up front: a
  symlink planted in the library, an unwritable or non-directory parent, and
  a dangling `--restore-request` symlink are all refused before the pass
  runs.

## v0.41.1 (2026-12-28): Stop grouping unrelated non-Latin books

`find_duplicates` 0.11.1 (#205):

- `similar` and `fuzzy` matching no longer put every book with a non-Latin
  title and author into one duplicate group. Titles in other alphabets are now
  compared, so real duplicates among them are still found. **Check any group
  of such books from an earlier report before merging or deleting it.**
- A title or author with nothing left to compare, such as `???`, matches only
  itself. This now also holds in `--against` comparisons and with
  `--include-languages`.
- Curly quotes, long dashes, and letters such as `ø` match their plain forms.

## v0.41.0 (2026-12-28): Match book lists against the library

New plugin `import_list` 0.1.0, a port of kiwidude68's Import List 1.9.11
(#119):

- `match --input FILE` reports which books of a CSV, TSV, JSON, or text list
  the library has. Goodreads, StoryGraph, and LibraryThing exports need no
  setup, and `--map` names the columns of any other list.
- Rows match by ISBN first, then by title and author with upstream's steps.
  A row that fits several books is reported and never written, unless you
  settle it with `--choose`.
- `sync` previews, and with `--apply` writes, the fields you name with
  `--update`, tags from `--add-tag`, and empty entries for missing books in a
  series with `--create-missing`.
- Missing books without a series are only reported, because the host cannot
  add them yet (CalibreQuarry #510).
- Upstream's web page import is not included. The plugin never goes online.

## v0.40.0 (2026-12-28): Rewrite tags and names from a rule file

New plugin `tag_mapper` 0.1.0 (#120):

- `apply --rules FILE` applies ordered rules to tags, publishers, series,
  authors, and editable text columns. A rule matches exactly, by prefix, or by
  regular expression, and replaces, splits, drops, or adds a value.
- The preview lists every change by book, with the rules behind it. `--apply`
  writes them in one transaction. `--ids`, `--search`, and `--field` limit a
  run.
- `validate` checks a rule file, and `example` prints a commented one.
- A file is refused when a second run would change its results again.
- Books that join an existing series keep their series numbers, and a run that
  would leave a book without an author is refused.

## v0.39.0 (2026-12-28): Resize covers in bulk and keep the originals

New plugin `resize_cover` 0.1.0, a port of kiwidude68's Resize Cover 1.3.0
(#118):

- `resize --width W --height H` resizes the covers of the selected books.
  `--keep-aspect-ratio`, `--only-shrink`, and the four `--if-...` size
  conditions follow upstream's rules.
- The preview reports the exact dimensions and byte counts before and after.
- `--apply` first copies every cover it will replace to a `covers-...` folder
  in the backup directory, because the host backs up only `metadata.db`.
- Calibre does the scaling and gives the same image as the upstream plugin.
  ImageMagick is used when Calibre is missing.
- Unlike upstream, a cover that is already the target size is skipped, so
  repeating a run does not lower its quality.

## v0.38.0 (2026-12-28): Resume interrupted scans and write reviewed restoration requests

`verify_formats` 0.4.0 (#132):

- `--resume` continues an interrupted `scan`, `baseline`, or `reconcile`.
  Files that have not changed since are not read again. An unfinished pass
  never changes the baseline.
- `reconcile --restore BOOKID:FORMAT --restore-request FILE` writes a request
  naming the replica copy that would repair each file you list. Every copy is
  read again first, and one refused file withholds the whole request. Nothing
  is restored, and no tool applies the request yet.

Fixes:

- `baseline --update` no longer replaces the trusted hash of a file it reports
  as `BITROT`, or drops the hash of a missing one. Those files keep being
  reported until they are repaired. If you updated past such a report before,
  the good hash is gone.
- `reconcile` reports a file that is missing from the library. It used to say
  nothing and could exit 0.
- `reconcile --ids` no longer reads the whole replica and reports every other
  book as new.
- A replica that is the library itself is refused, and a link back to the
  library's own file no longer counts as a good copy.
- One unreadable file no longer stops `baseline` or `reconcile`, and a
  password-protected archive no longer stops `scan`.
- An unusable `--json` path is refused before the pass, and reports are
  replaced whole.

## v0.37.0 (2026-12-28): Compare rendered pages and document structure before a PDF export

`compress_pdf` 0.4.0 (#131).

**The text check now runs.** Since v0.27.8 the plugin called `pdftotext`
without asking for output, compared two empty results, and labelled every
export `page_text_preserved`. That label on copies made before this release
means nothing. Export them again if you rely on them.

- Text is compared by content instead of length, so swapped pages are caught.
- Each page is rendered small and compared with its source. A missing picture,
  a moved page, or a changed page size or rotation holds the copy.
  `--max-page-difference` sets the limit (default 10 percent).
- Lost bookmarks, web links, annotations, or layers hold the copy.
  Ghostscript always drops layers, so PDFs with layers are now held.
  `--allow-reviewed-loss` exports anyway and lists what was lost.
- `--min-image-ppi` holds a copy whose images were reduced below a resolution
  you choose. It is off by default.
- Ghostscript no longer rotates pages whose text runs sideways.
- A missing or unusable certificate store no longer makes every PDF look
  signed. On such machines each export was held.
- The report gains `render` and `structure` sections, which also name any check
  that could not run.

The page checks use `pdftoppm`, `pdfimages`, and `pdftohtml` from Poppler.
Without them a copy still exports, and the report says what was not checked.

## v0.36.1 (2026-12-28): Keep the full baseline on scoped updates and reconcile the plugin docs

`verify_formats` 0.3.1 fixes two ways it could lose track of files:

- `baseline --update` with `--ids` or `--formats` rewrote the baseline with
  only the selected entries and lost the trusted hash of every other file.
  Those entries are now kept. If you have run a scoped update, the entries it
  dropped are gone, so run a full `baseline --update` once you trust the files.
- A mistyped ID such as `--ids abc` was ignored, so a scan could check nothing
  and exit 0. It is now an error.

`--search` was accepted and then refused as unfinished. It now works on `scan`
and `baseline`. `--id` works as an alias for `--ids`.

Documentation:

- `spec.md` states the shared storage and report rules once, then gives each
  plugin one section. Several contracts had been split across distant
  paragraphs, and `verify_formats` was missing (#173).
- Plugin READMEs and the crosswalk now state the selector rules, options,
  defaults, and quiet output the code has. That includes the `fix` keys that
  need a selection, the `count_pages` apply rule, and the `spot_check` review
  commands (#172).
- The `quality_check` README lists every key that `exclude --check` accepts,
  and a test keeps the list complete.
- Eight READMEs restated minimum versions, most of them outdated. They now
  point to the plugin table, which is tested against the manifests.
- The `verify_formats` README is rewritten as a command reference.

## v0.36.0 (2026-12-28): Scoped renames, recoverable format removal and bulk format reads

`find_duplicates` 0.11.0 (#171):

- `rename` accepts `--ids` or `--search` and then changes only those books.
  Without a selector it still renames across the library. A selector that
  matches no books is refused.
- `remove-duplicate-formats --trash` moves removed files to `.caltrash`.
  Without it, the catalogue entry is removed and the file stays in the book
  folder, as before. A file that another catalogue entry also names is never
  moved.
- Binary search reads only the selected books' formats instead of the whole
  library's. One entry with an unusable path used to end the search with a
  traceback. It is now a warning, and the other books are compared.

`extract_isbn` 0.6.6 reads every selected book's formats in one query and no
longer looks up unknown IDs one by one. Its engine floor is now cquarry 2.10.0,
which its CalibreQuarry floor already required.

## v0.35.1 (2026-12-28): Bound EPUB member reads and stream the CRC check

- `quality_check` 0.12.11 checks archive integrity by streaming each file.
  It used to keep every image and font in memory until the book's last
  check, so a 300 MB illustrated EPUB cost at least 300 MB (#170).
- `quality_check` and `extract_isbn` 0.6.5 no longer load a page,
  stylesheet, or package file that expands past 32 MiB. Each reports it by
  name or count instead: `check` lists the affected checks as errors rather
  than findings, `search-epub` names the skipped file, and `extract_isbn`
  keeps scanning the other chapters.

## v0.35.0 (2026-12-28): Hold EPUB candidates that lose links, navigation or markup

`modify_epub` 0.6.0 holds edits that earlier versions installed. A copy that
lost emphasis, a heading, an internal link, or a contents entry installed as
long as its text did not shrink, and `--export-dir` exports were not checked
at all. Every changed copy is now compared with its original on all three
paths: catalogued books, single files, and batch exports (#130).

- The plugin compares documents, internal links, anchors, and displayed
  images itself, with or without `bindery`. A loss holds the edit unless an
  enabled operation removes that item by design or the link was already
  broken. The report lists both kinds, with the reason for each expected one.
- With `bindery` installed, lost formatting, images dropped without an image
  operation, and metadata changed without `--update-metadata` also hold.
- `--epubcheck` validates both copies and holds an edit that introduces
  errors.
- Preview runs the same checks as apply, so it shows a hold before you apply.
  Batch exports report `held` rows and exit 1.

Three fixes to the existing text check:

- `--add-replace-jacket` was held whenever the new jacket was shorter than the
  old one. Jacket text no longer counts on either side, so a long new jacket
  cannot hide a loss elsewhere.
- `--allow-reviewed-loss` now recognizes an operation enabled by a preset.
- An unused image removed by `--remove-unused-images` or
  `--remove-unmanifested-files` no longer holds the edit.

## v0.34.1 (2026-12-28): Cover the untested CLI paths and remove a leaked debug line

Refusing a `compress_pdf` export path printed a debug line to stderr that
listed the files in the target directory. When that directory did not
exist, the listing itself failed and replaced the refusal with a "No such
file" error. The line is gone, and the refusal names only the path
(compress_pdf 0.3.7).

`verify_formats` accepted `--format json` on `scan`, `baseline`, and
`reconcile` but printed a text summary. It now prints the same report that
`--json FILE` saves. Text runs that also save a report show the full text.

Two manifests had fallen behind their commands. `verify_formats` still
declared 0.1.0 after `reconcile` and `--receipts` shipped, and omitted
`--receipts`, `--search`, `--format`, and its book selection. It is now
0.3.0 with every flag declared. `modify_epub` 0.5.1 declares
`--allow-reviewed-loss`, and its README now explains the content check and
that flag. A new lint test compares every verb's parser with its manifest
in both directions.

Test coverage (#169):

- Every test module now runs its full set directly. Six had no entry point
  and exited 0 with nothing run, and `test_manifests` skipped the classes
  after its entry point.
- The CLI contract tests cover `quality_check search-epub`,
  `content_duplicates compare`, `audit_isbns scan --evidence`, and
  `verify_formats`.
- New offline tests cover `compare` text and quiet output, refused
  selections, ambiguous segments, and an input that changes mid-read;
  evidence text output, its item limit, and a format that changes
  mid-read; `library_codes --record-id` through a real gated write, plus
  multi-ISBN and work-level records; and the `compress_pdf` refusals for
  JavaScript, tagged, and attachment-carrying PDFs, missing Ghostscript,
  and invalid Ghostscript output.

## v0.34.0 (2026-12-28): The stale-candidate digest gate (#130)

`modify_epub` binds the verified candidate digest to the bytes about
to install: the bindery verify bridge records the candidate's sha256
at verification time, and both the standalone and the batch install
paths refuse when the candidate's bytes no longer match ("stale
candidate: the bytes changed after bindery verified them"). The
issue's stale-candidate fixture holds. A verification that never ran
(unavailable bindery) carries no digest and degrades to its label as
always: the binding applies only when there is something to bind.

Suite: 437 tests + 491 subtests.

## v0.33.0 (2026-12-28): Receipt-linked expected changes (#132, #304)

`verify_formats reconcile --receipts LEDGER` (opt-in): a replica whose
changed bytes a #304 preservation receipt records classifies
EXPECTED-CHANGE instead of defecting. The link is a TRANSITION proof,
not a coincidence: the receipt's object digest must equal the
replica's bytes with measured provenance (verified or derived --
"planned" candidates and "legacy" imports never link), and its
predecessor chain must reach the baseline's digest. Without the flag,
behavior is exactly v0.32.0's: every change is unexpected and defects.
A missing named ledger refuses (exit 2); torn or foreign-library
ledger lines are flagged and never link a change; EXPECTED-CHANGE rows
carry the receipt evidence (event, action, provenance) and are
excluded from the anomaly count. The report gains a `receipts`
coverage block. The row site now keys receipts on each row's OWN
book UUID (the scoped-rows loop previously read the loop's last book).

Suite: 436 tests + 491 subtests.

## v0.32.0 (2026-12-28): verify_formats reconcile, the replica reconciliation (#132)

The third `verify_formats` verb: `reconcile --replica LABEL=DIR`
(repeatable, `--domain LABEL=DOMAIN` annotations) verifies explicit
independent copies byte by byte against the trusted baseline
manifest. States: CONFIRMED-UNCHANGED (byte-verified this pass,
never a manifest-only claim), UNEXPECTED-CHANGE (digest recorded for
the later #304 receipt reconciliation), MISSING, UNKNOWN (unreadable,
counted, never skipped silently), UNVERIFIED-NEW (replica payloads
the baseline never saw: recorded, never blessed), and BASELINE-DRIFT
(the live library bytes moved off the baseline, stated before any
replica comparison). The tool flags what only a human can judge:
matching-corrupt replica sets (identical wrong bytes with the
baseline as the only witness), undeclared domains, and single-domain
exposure; independence is the human's declaration, never an
inference. The report is a read-only plan of known-good candidates
matched to previous trusted digests; no restore, transfer, or delete
is ever automatic, and a scan that cannot read a replica fails that
entry as UNKNOWN rather than passing the replica as clean. Refuses
without a trustworthy baseline: matching corrupt replicas would be
indistinguishable from good ones. Receipt-linked expected changes
(#304) are the next slice.

## v0.31.0 (2026-12-28): verify_formats, the whole-library scan and the bitrot baseline (#121)

The new read-only `verify_formats` plugin closes the gap between
`spot_check`'s sample and the loose-file PDF check: `scan` verifies
every scoped catalogued file: missing, zero-byte, catalogued-size
mismatches, ZIP member CRC (EPUB/CBZ), EPUB container/OPF resolution,
PDF/PalmDB/DjVu magic bytes, continuing past per-book failures and
exiting 1 when defects exist, with the external validators (pdfinfo,
epubcheck) behind `--deep`/`--epubcheck` and an unavailable validator
recorded as skipped, never a defect. `baseline` maintains a per-library
SHA-256 manifest in the plugin cache keyed by library identity (never
inside the library): compare without `--update`, sweep for bitrot with
`--verify-hashes` (same size, same mtime, different bytes: the
silent corruption signature), and `--update` rehashes everything,
reports the diff, and rewrites the manifest, never silently. CHANGED
and NEW are recorded evolution, not anomalies; BITROT and MISSING fail
the run. #132's replica reconciliation consumes this manifest.

## v0.30.0 (2026-12-28): The reviewed-loss vocabulary for modify_epub (#130 remainder 1)

The net-shrink gate's deferred remainder: naming which operations lose
text BY DESIGN, so their holds become explicit approvals instead of
gate comments.

Five operations are in the vocabulary (remove-legacy-jackets,
remove-all-jackets, smarten-punctuation, remove-page-map,
remove-calibre-bookmarks). When a run enables exactly ONE of them and
its candidate is held by the net-shrink gate, `--allow-reviewed-loss`
turns the hold into a labeled install: the report carries
`loss_review` (operation + the design reason), the human line names
the operation, and the catalogued path plans the install with the
label instead of aborting the batch. Without the flag the hold stands
exactly as before, and an ambiguous attribution (two or more
vocabulary operations enabled) never installs; there is no
approve-all.

Suite: 389 tests (the reviewed-loss install and the ambiguous-hold
cases pinned).

## v0.29.0 (2026-12-28): Declare every plugin's verbs in its manifests (#174)

All 15 plugins now carry `[verbs.NAME]` tables: 28 verbs declared with
summary, effects, scope, and typed input (the menu form, the typed
`plugin list --format json` rows, and the tighter per-verb capability
caps all follow). Verbs with stable, tested JSON also declare `version`
and an `output` schema, which moves every declaring plugin's
`calibrequarry` floor to `>=5.13.0` (5.12 refuses those two keys);
spot_check declares no version/output and keeps its floor.

Honesty notes: `compress_pdf` declares `file_write` only (its
catalogued in-place path is permanently held; the export goes outside
the library), `find_duplicates`' exempt and `quality_check`'s exclude
declare `config_write` (their ids are stored data, not host selection),
and `modify_epub` declares an object output without `required` because
one verb has catalogued, standalone, and batch modes with different
shapes. Cache artifacts (the response cache, the sha cache, the search
history, spot_check's TSVs) count as `file_write`.

The lint suite grows two tests: every plugin declares non-empty verbs
tables, and the host's own `verify()` pass (manifest parse, floors,
register agreement, probes) must be green for all 15 plugins.

Suite: 387 tests.

## v0.28.0 (2026-12-28): Verify changed EPUBs through the bindery bridge before they install

The modify_epub half of the safety audit's priority-high pair (#130; the compress_pdf half shipped as v0.27.8), and the consumption end of the Spine A proof slice: bindery 1.40.0's `bindery verify` is the engine, and this plugin consumes it through the CLI JSON bridge decided 2026-12-28 (the public verb, never its code; never a mandatory dependency).

- **Content proof on the install paths.** When a derived candidate actually changed and the run is applying, the plugin runs `bindery verify SOURCE CANDIDATE --json --max-rows 400` and reads the digest-bound report. The net-shrink gate (decided 2026-12-28 with Brandon, after the real Calibre jacket worker's replacement shape tripped the first cut) holds an install only on genuine shrinkage: lost text with no counterpart addition, or a dropped noncover image. A held standalone export exits 1 with the candidate unwritten and the report carrying `held` plus the verification payload; a held catalogued book cancels the whole batch through its abort gate, leaving the catalogued EPUB byte-identical (pinned byte-for-byte by a test). A replacement that added at least as much as it lost (the jacket shape) installs with the verification label attached.
- **Explicit labels, never a fake pass.** Bindery absent from PATH degrades to `verification: unavailable (bindery not on PATH)` and behavior stays exactly as before the bridge; a non-zero verb exit (an older bindery without the verb, a refused compare) degrades to `unavailable (<detail>)`; an unreadable report degrades likewise. Nothing unverifiable is labeled verified.
- **Report payload.** Changed standalone and catalogued rows carry `verification` with the verb's verdict, lost/added unit counts, restructured/reordered counts, missing-image count, and the candidate SHA-256. Exact-payload tests scrub the key when absent, so a PATH without bindery (CI) and one with v1.39.0 both stay green.
- **Deferred remainders kept on #130:** profile-aware protection inspection beyond `_safe_zip`'s font-obfuscation set, signature-aware refusals, reviewed-exception vocabulary (approved cover replacement and the like), validator comparison, and per-operation deltas with expected exceptions.

Manifest: modify_epub 0.4.0 (repo 0.28.0, README row moved with it). Tests: suite grew from 380 to 385 (adding the jacket-shape replacement that installs under the net-shrink gate): the unavailable-label unit, the loss-held standalone install, the clean-verdict install with its label, and the catalogued loss that cancels the batch byte-for-byte.

## v0.27.9 (2026-12-28): Repair the audit wave's CLI contract defects

Issues #164, #165, and #168: nine small defects across extract_isbn, manage_series, and spot_check, all in the machine-surface and evidence-handling class.

- **extract_isbn.** `scan --ids ""` exits 2 instead of running a silent zero-book scan (#164.1); the `--json` preflight refuses a directory destination and a non-directory parent before any book runs, and the dead in-write directory check (open_output already refuses) is gone (#164.2); `scan_pdf` surfaces a failed rear window even when the front window produced text without an ISBN, so a corrupt tail explains the miss instead of a bare "no isbn" (#164.3); `_spine_paths` normalizes the container's `full-path` (percent escapes, dot segments) and strips `?query` from OPF hrefs, so valid EPUBs with `./OEBPS/content.opf`, `My%20Book/book.opf`, or query-bearing hrefs scan (#164.4).
- **manage_series.** `_ordered` takes the last nonblank line from stderr AND stdout when calibre-debug's title sort fails, so a stdout-only diagnostic is never masked (count_pages' pattern, #165.3); the `--json` preflight refuses directory destinations and non-directory parents (the --plan collision check already existed) (#165.2); under `--apply`, the JSON surfaces wait until the write gate succeeds: a failed apply publishes neither `--json FILE` nor stdout JSON, and the human text report keeps its pre-write plan-display slot (#165.1).
- **spot_check.** `check_epub` resolves the container's `full-path` through `unquote` + `posixpath.normpath`, so valid encoded or dot-segmented declarations no longer flag `EPUB_OPF_UNREADABLE:KeyError` (#168.1); `--against` reads UTF-8 and refuses non-integer tokens (including Unicode digits like `superscript two`) instead of silently shrinking the emitted-id set (#168.2); `--review` validates the ledger path like every report destination (library containment, broken symlink) before reading it (#168.3).

Manifests: extract_isbn 0.6.3, manage_series 0.2.6, spot_check 0.3.3 (repo 0.27.9, README rows moved with them). Tests: suite grew from 370 to 380: the four extract_isbn regressions, the three manage_series contracts (stdout diagnostics, destination refusals, the failed-apply silence), and the three spot_check regressions.

## v0.27.8 (2026-12-27): Verify compress_pdf exports page by page before they leave the plugin

The compress_pdf half of the safety audit's priority-high pair (#131; #130's modify_epub half consumes the bindery interface contract and stays its own lane). The catalogued-replacement path has held unconditionally since the plugin shipped; this adds the export-side content verification so a derived reading copy is never silently trusted.

- **Per-page text verification.** After Ghostscript produces the candidate, `pdftotext` extracts ordered per-page text from the original and the candidate; a candidate losing substantial text on any page is HELD (`lost text on page(s) N`), and pages compare positionally so reordered content surfaces as loss on the pages that moved.
- **Explicit verification labels, never a preservation claim.** The report carries `verification: page_text_preserved` when text evidence confirms the candidate, `unavailable (image-only pages carry no text evidence)` for born-image scans (text equality on textless pages proves nothing), and `unavailable (pdftotext missing or failed)` when the tool is absent.
- **Candidate digest binding.** The candidate SHA-256 is recorded at verification time and re-checked before the export copy is written; a candidate that changed after verification exits 1 without exporting.
- **The catalogued path stays held unconditionally** (independent preservation verification remains required there), matching the issue's "reject unknown verification, bind exact input/output SHA-256 to guarded install".

Deferred remainders kept on #131: rendering/image evidence for image-only books, structural (bookmark/annotation/form) deltas, and the reviewed quality-threshold lane.

Manifest: compress_pdf 0.3.5 (repo 0.27.8, README row moved with it). Tests: suite grew from 369 to 370 with the text-loss hold, the image-only unavailable label, the missing-pdftotext label, and the verified-export digest pins.

## v0.27.7 (2026-12-27): Refuse without Poppler and quiet the census's false hyphen findings

Two more audit-wave bugs (#167, #166), both in the read-only census surface.

- **audit_truncation refuses without Poppler (#167).** A library with catalogued PDFs and no `pdfinfo` on PATH used to exit 0 reporting "Count Pages data matches the real PDFs" with `checked: 0`; it now exits 2 with a setup refusal, matching compress_pdf, modify_epub and manage_series. Libraries without PDF formats keep the quiet empty report.
- **comments_census stops fabricating spaced-hyphen findings (#166).** An inline tag directly abutting a hyphen (`<b>multi</b>-word`) spliced into `multi -word` during tag stripping and fabricated a `spaced_hyphen_dash` finding; when the space-spliced form looks flagged and the original carried inline markup, the scan re-checks with tags removed entirely, so only real spaced-hyphen prose reports.

Manifests: audit_truncation and comments_census each bump their own lineage (repo 0.27.7, README rows moved with them). Tests: suite grew from 367 to 369 with the missing-Poppler refusal (a seeded claimed-pages PDF row refuses with exit 2) and the tag-abutting-hyphen non-finding plus the real-prose control.

## v0.27.6 (2026-12-27): Report malformed format rows per book and fix modify_epub's report ordering

The audit wave's write-path correctness fixes (#160, #161, #163): cquarry's `format_paths()` raises `ValueError` on a malformed or symlinked catalogued row and five plugins let it escape as a run-killing traceback; Modify EPUB wrote literal pipe characters into author metadata and published success reports before the catalog write ran; Count Pages left `needs_scan` flags stuck and misclassified setup refusals as per-row errors.

- **count_pages estimate/download**: the book's row carries `invalid catalogued format path (...)` exactly like an unknown book does, and the sweep continues.
- **modify_epub modify**: the outcome is a per-book error; a genuinely unknown book keeps its existing `no catalogued EPUB` shape.
- **spot_check scan**: the sample report records the book as a HARD finding with the reason, and the sample continues.
- **extract_isbn scan**: the book lands in the report with its reason under a new `error` count bucket.
- **compress_pdf inspect/compress**: a malformed row reads as uncatalogued, which both flows' existing `use --out-dir` refusal already covers.

- **modify_epub carries display author spellings and applies before reporting (#161).** The worker request unpipes Calibre's internal `Last| First` form, so EPUB `<dc:creator>` and jacket writes no longer embed literal pipes; a malformed worker `response.json` is a per-book error instead of an uncaught `KeyError`; and the catalogued flow runs the WriteGate apply before the report is emitted, with `applied` and `exit_code` in the JSON so a failed catalog write is never reported as success.
- **count_pages refuses a missing worker up front and applies before reporting (#163).** A missing `calibre-debug` is one clean exit 2 before any rows are written instead of per-row errors after all the network fetches ran; a host network-capability refusal surfaces immediately; a `needs_scan` flag counts as staleness so `--overwrite` clears it after a same-size format swap; and the catalogued flow applies before the report, carrying `applied` and `exit_code`.

Manifests: count_pages 0.2.7, modify_epub 0.3.8, spot_check 0.3.2, extract_isbn 0.6.2 and compress_pdf 0.3.4 each bump their own lineage (repo 0.27.6, README rows moved with them). Tests: a symlinked EPUB row errors per book across the battery instead of raising, and the modify_epub request/report pins cover the unpiped spellings and the apply-first ordering, suite 364 → 367.

## v0.27.5 (2026-12-27): Fix the audit wave's edition, coverage and report-probe contracts

The audit_isbns and content_duplicates correctness fixes from the audit wave (#153, #155, first halves; both issues stay open on their named remainders).

- **An ISBN-10 X splits only where a check digit can be (#153).** `_edition_class` used to split the binding-label context on every `X`/`x`, so the `x` in "export" or "deluxe" discarded the real binding cue; the split now requires a digit before the X.
- **A truncated evidence payload never reports complete (#153).** `--evidence` now reports `coverage: "partial"` when `_MAX_EVIDENCE_ITEMS` cut candidates or dates, instead of claiming complete alongside `report_limited: true`.
- **A usable `--json` target is probed before any book runs in audit_isbns scan (#153).** A directory or an unwritable/unparented destination exits 2 up front instead of processing the library, printing the whole report to stdout, and failing at write time.
- **A short-but-clean cover page keeps compare coverage complete (#155).** Cover, half-title and divider documents (under three words, so no shingles) no longer force `coverage: "partial"`, which had been suppressing `missing_from_right`/`extra_in_right` for ordinary single-volume-versus-omnibus comparisons; only replacement characters (extraction damage) downgrade a segment now.

**Deferred remainders (both issues stay open):** #153's evidence tail-window scan (units past 64 on long PDFs) and the `html.unescape` parity between `epub_text` and `_located_units`; #155's `--json` preflight in compare and the missing `reason` in text output.

Manifest: audit_isbns 0.4.1 and content_duplicates 0.3.1 (repo 0.27.5, README rows moved with them). Tests: suite grew from 361 to 364 with the X-in-word edition classification, the short-cover coverage shape, and the directory-json refusal pinned.

## v0.27.4 (2026-12-27): Fix compress_pdf's probe honesty, locale pinning and report hygiene

The compress_pdf verb's four bugs from the audit wave (#156; #131's preservation-verification scope stays its own release).

- **Absent tools mean unknown, not zero.** `pdf_features` reported `attachments: 0` and `images: 0` when `pdfdetach`/`pdfimages` were missing or failed; both now stay `None` (unknown), matching the docstring, and `recommend()` handles the unknown cleanly.
- **Every Poppler probe pins `LC_ALL=C`.** `_pdfinfo_fields` and the `pdfdetach`/`pdfimages` calls rode the ambient locale, making `Pages:` and `embedded files` parsing fragile under non-English environments; all three now pin the locale exactly like `_probe_pdf` already did.
- **`--json` usability is checked before the inspection runs.** A directory or an unwritable/unparented `--json` destination now refuses up front instead of processing the whole tree, printing the full report to stdout, and only then failing at write time.
- **A setup-refused compress writes no report.** The input, cataloguing and Ghostscript refusals that `_compress` turns into exit 2 are surfaced through `_compress_setup_refusal()` before the report output opens, so `compress --json FILE` on a bad input exits 2 with no file and no stdout payload.

Manifest: compress_pdf bumps its own lineage (repo 0.27.4, README row moved with it). Tests: the existing compress_pdf battery stays green over the reshaped contract.

## v0.27.3 (2026-12-27): Fix library_codes' fallback reachability and usage-error hygiene

The library_codes scan verb's five bugs from the audit wave (#152, #154): reviewed work-level record ids were unreachable and usage errors destroyed report files.

- **A reviewed work-level `--record-id` stays reachable (#152).** When the ISBN SRU query returned only classification-less stub records, the fallback guard refused to run the work query even though none of the stubs matched the reviewed id; the guard now also falls back when `--record-id` names a record the ISBN response never carried, so the reviewed selection can actually apply.
- **Usage errors neither clobber `--json` nor print JSON (#152).** An invalid `--id`/`--search` used to route through `finish(2)`, overwriting `--json FILE` with an empty report and leaking the payload to stdout; the selector error now returns 2 directly like every other usage refusal.
- **Calibre's "Unknown" placeholder carries no contributor evidence (#154).** `_match_record` treated the placeholder as a real name and held exact-ISBN + exact-title matches as false contributor conflicts; an author with no surname is now treated as absent for the edition match, while work-level fallback still requires a real surname.
- **The 8th fallback failure lands in the report (#154).** The abort break on the consecutive-failure limit used to swallow the triggering book from `results`, the JSON `books` array, and the misses worklist; the failed row is appended before the break, mirroring the primary ISBN failure path.
- **`--record-id` is stripped once and validated before the banner (#154).** A padded `--record-id` failed its own match, and exit-2 usage runs printed the header to stdout first; the strip and the one-explicit-id validation now precede the banner.

Manifest: library_codes bumps its own lineage (repo 0.27.3, README row moved with it). Tests: two regression shapes pinned (the Unknown-author exact-ISBN edition match, and the usage error's untouched json file with clean stderr).

## v0.27.2 (2026-12-27): Fix find_duplicates' selector, merge and soundex contracts

The find_duplicates verb family's five bugs from the audit wave (#157): every one either silently did the wrong thing or passed dry run and rolled back at apply.

- **The merge author union dedupes by normalized display form.** A keeper `Smith| Jane` plus a source `Smith, Jane` is ONE author in Calibre's authors table; the raw union used to plan both spellings and `set_authors` refused the duplicate at apply, rolling the whole merge batch back. The union now dedupes by `unpipe_author` + casefold with the keeper's spelling first, and the merge applies cleanly. The plan's format-path lookups also ride `.get("path")` instead of raw indexing.
- **Blank selectors refuse with exit 2.** `search --ids ""` used to sweep zero books with exit 0 and `--against ""` silently ran an in-library search; both now refuse, and the `--against` dispatch keys on `is not None` instead of truthiness.
- **A no-letter string has no soundex.** `_soundex("1984", 8)` returned `"00000000"`, clustering every purely numeric or non-Latin title and author into one false group; it now returns `""` (never matching), and the soundex eval sites give such strings a per-author/per-title sentinel key so unrelated entities cannot collapse together. `--soundex-title`/`--soundex-author` values below 1 exit 2.
- **A failed --output gates the --json file in search.** The report target is probed (without creating anything) before the --json file is written, the same contract quality_check's check verb has carried since #159.
- **Action guards.** `delete --ids 999999` is a reported `MISSING BOOK, skipped` instead of planning a removal that fails at apply, and `rename --kind "#"` (a bare octothorpe naming nothing) exits 2.

Manifest: find_duplicates bumps its own lineage (repo 0.27.2, README row moved with it). Tests: suite grew from 353 to 359 with the regression shapes pinned (the pipe/comma merge end-to-end on dry and apply, the blank selectors and soundex-length refusals, the bare-octothorpe rename, the delete skip, the gated json file, and the empty-soundex unit pins).

## v0.27.1 (2026-12-27): Fix the quality_check CLI's threshold, exclusion and report-target contracts

The quality_check CLI's four bugs from the audit wave (#159): every one let a malformed invocation silently do the wrong thing.

- **Cover thresholds demand their arguments.** `--cover-mode dimensions` with neither `--cover-width` nor `--cover-height` used to flag every covered book (0 was a wildcard on both omitted axes); it now exits 2 demanding one positive axis, `--cover-mode size` demands a positive `--cover-size`, and negative `--cover-size`, `--cover-width`, `--cover-height`, `--cover-aspect`, `--cover-tolerance` or `--max-tags` exit 2. One omitted axis with the other supplied keeps its wildcard behavior, and `--cover-mode no-cover` is unchanged.
- **No-op exclusions leave config.json untouched.** `exclude --remove 999` (or a duplicate `--add`) used to rewrite the config file anyway; the write now happens only when the exclusion set changed, and non-positive book ids exit 2.
- **A failed --output never leaves a written --json file.** The report target is probed (without creating anything) before the run starts in `check` and `search-epub`, so `--json ok.json --output <existing-dir>` exits 2 with no `ok.json` on disk. The shared parse guard already owns `--json`'s own usability.
- **A query-only guide reference no longer flags the package.** `check_guide_broken_links` strips the `?query` before the fragment, so `href="?q=1"` is skipped instead of resolving to the OPF and falsely reporting a broken link.

Manifest: quality_check 0.12.9 (repo 0.27.1, README row moved with it). Tests: suite grew from 349 to 353, covering all four behaviors (the threshold refusals, the no-op exclusion's untouched config and the duplicate add's stable bytes, the gated json file, and the query-only guide href).

## v0.27.0 (2026-12-27): Fix the quality_check repair wave's dry-run/apply divergences

The quality_check `fix` verb's three correctness bugs from the audit wave (#158): every one used to pass dry run and then fail, crash, or roll back at apply.

- **Malformed MOBI record tables refuse at staging.** `read_exth(for_update=True)` now enforces the same PalmDB record-table bounds `update_exth_asin` enforces (shared `_validate_record_table`, full-file-size offset bounds), so a broken table is a clean per-book skip in the dry run's plan. A staged update that still gets refused at apply is a per-book skip too, never a whole-run abort, and the apply JSON carries the same `actions` strings the dry run promised plus a `skipped` list.
- **Padded built-in series and tags ride the per-book gated write.** A non-NFC series or tag with boundary whitespace (or double spaces) cannot resolve through `rename_entity` (the engine strips `old` before matching), which used to roll the whole apply batch back. The padded case now plans one `set series`/`set tags` write for that book (series index preserved; the whole tag list normalized in one write), while plain spellings keep the scoped rename exactly as before.
- **The ASCII approximation strips dropped-glyph boundary space.** `fix_ascii_authors` wrote `"Rene "` (trailing space) for `"Ren\u00e9 \u738b"`; the decode now strips boundary whitespace, so the author becomes `"Rene"`, and an all-non-Latin name still defers as before.

Manifest: quality_check 0.12.8 (repo 0.27.0). Tests: suite grew from 316 to 349, covering all four regression shapes (the malformed-table staging refusal on dry and apply, the padded series and tags per-book writes with the index preserved, and the stripped ASCII form).

## v0.26.0 (2026-12-27): Compare explicit ebook editions and omnibus segments

- Compare explicitly selected loose files and held formats offline. Report
  exact file identity, directional text overlap, EPUB or PDF segment
  matches, and incomplete or unknown coverage (#128).

## v0.25.0 (2026-12-27): Report ISBN and catalog-record provenance

- Add bounded ISBN and date evidence with source-format digests, EPUB and
  page locators, binding cues, validation, and explicit coverage (#126).
- Report where each classification record came from and why it matched.
  Hold conflicting or ambiguous codes for review and support choosing a
  reviewed record for one book (#127).

## v0.24.0 (2026-12-27): Align search requirements, CLI behavior, and documentation

- Require cquarry 2.19.2 for the nine named search consumers and test the
  new minimum with CalibreQuarry 4.21.0 (#95).
- Link every plugin's CLI guide from a manifest-checked version and floor
  table. Document selection, quiet output, and missing CLI options (#99).
- Make Count Pages totals quiet output a single summary line and remove
  unused internal code (#117).

## v0.23.9 (2026-12-27): Align plugin helpers and their contracts

- Align blank-search refusal and repeated-ID handling. Exercise local
  contracts for selectors, report containment, and EPUB spine paths (#116).
- Unify Modify EPUB's JSON report encoding and split its preset and
  catalogue paths. Reuse MODS traversal and EPUB margin patterns, and
  sort Find Duplicates groups by numeric size (#116).

## v0.23.8 (2026-12-27): Reduce repeat scan work and cover plugin edge cases

- Index nearby content fingerprints before exact distance checks. Load and
  verify the readability model once per worker batch. Bulk-read EPUB and
  duplicate-format paths, hash only size collisions, avoid cover reads for
  jacket-only work, and skip unchanged series writes (#114).
- Add offline fixtures for Count Pages, Modify EPUB, Quality Check, Spot
  Check, Content Duplicates, Comments Census, and Library Codes (#115).

## v0.23.7 (2026-12-27): Correct duplicate matching and exemptions

- Rehash malformed binary cache entries, skip cross-library matches
  without authors when author matching is active, and rank any existing
  format ahead of a formatless book (#112).
- Use the variation matchers' accent folding, field-specific drop words,
  and reversed author keys. Refuse conflicting or self-only exemptions
  and accept repeatable exact author names (#112).

## v0.23.6 (2026-12-27): Hold unverified format transformations

- Hold catalogued PDF replacement. Export a derived reading copy only
  after a supported Poppler preflight and a matching page count (#131).
- Refuse signed, rights-managed, and ambiguously protected EPUBs. Require
  known font obfuscation to identify existing font resources, and keep
  their declarations and bytes intact during a transform (#130).

## v0.23.5 (2026-12-26): Preserve Modify EPUB jacket placement and restore Library Codes installation

- Port Modify EPUB 1.8.15 jacket placement. Replacements keep the original
  spine position. New jackets go before the text, after a declared first
  cover, or at the end when explicitly requested (#98).
- Restore Library Codes installation by deferring validation of unused
  default output files during the host's empty-selection approval probe.
  Explicit cache and misses paths are still checked before the selection
  is processed (#109).

## v0.23.4 (2026-12-26): Correct ISBN evidence and classification matching

- Verify full titles and compatible names in Library Codes work lookups.
  Keep subtitles and full author names in the cache key (#96).
- Keep statutory years and full-book narrative out of ISBN copyright
  advisories (#97).
- Skip invalid book paths, refuse nonpositive limits, and keep TSV fields
  intact. An empty selection succeeds and returns empty JSON (#108).
- Escape Library Codes title queries, skip placeholder classifications,
  and validate report paths before processing the selection (#109).
- Recognize ISBNs with OCR spacing around hyphens without joining numbers
  across lines (#125).

## v0.23.3 (2026-12-26): Keep page and content audit reports accurate

- Compare stored zero page counts with the actual PDF page count (#104).
- Continue after failed Count Pages provider responses and report any
  downloaded count even if another requested metric is unavailable.
  Treat a null worker metric as missing and keep both Calibre output
  streams in failure diagnostics (#106).
- Reject empty Content Duplicates selectors and thresholds outside 0–64.
  Keep valid zero fingerprints and extract EPUB prose without scripts or
  styles (#110).
- Run Comments Census prose checks on visible text and emit identical JSON
  to stdout and the report file. Report file errors leave stdout empty (#111).

## v0.23.2 (2026-12-26): Correct Quality Check EPUB, cover, and selector results

- Flag damaged EPUB members as archive corruption without repeated errors.
  Skip replaceable-cover checks on protected EPUBs and check image and
  navigation links using their actual targets (#105).
- Reject empty selectors, unsupported cover-size comparisons, and invalid
  exclusion requests. Skip unknown IDs and compute author sort the same way
  for check and fix (#113).
- Check MOBI header bounds before planning or applying an EXTH metadata
  update (#113).

## v0.23.1 (2026-12-26): Prevent unsafe plugin writes and misleading export results

- Plan each duplicate-format removal and book deletion once. Skip unreadable
  formats and fill unset publication dates from real dates during merges (#100).
- Preserve authors whose names have no ASCII approximation. Keep honorifics,
  suffixes, and punctuation intact when reformatting initials, report only
  non-NFC read-only values as deferred, and process each selected book once (#101).
- Keep Spot Check outputs outside the library, protect the verdict and ID
  inputs during ledger import, and reject directories passed as ledger files (#102).
- Validate standalone EPUB paths and options before saving presets. Publish a
  success report only after installation succeeds. Explicit `--output`
  requires a new file. Omit it for an in-place edit (#103).
- Protect inspected PDFs below the size threshold and reject invalid export
  directories during preview. EPUB and PDF exports can create new files on
  filesystems without hard links while preserving existing destinations (#103, #107).

## v0.23.0 (2026-12-21): Add planned standalone EPUB batch exports

- Repeat `--file` with `--export-dir` to preview an ordered batch of
  standalone EPUBs and export changed books as new files. Check every
  destination before starting, preserve inputs and existing destinations,
  and report each planned, completed, skipped, or failed file (#85).

## v0.22.0 (2026-12-21): Improve review imports and Quality Check dispatch

- Refuse duplicate Spot Check verdict IDs and round-trip tabbed notes in
  existing ledgers (#76).
- Print a shell-quoted import command for each review chunk with its real
  IDs path, library, and ledger (#82).
- Keep Quality Check EPUB search case-insensitive by default, document
  `--case-sensitive`, and continue accepting the hidden legacy
  `--ignore-case` flag (#87).
- Dispatch every metadata check through its registry entry, including the
  four checks that use bulk-prepared data (#88).
- Align the parity crosswalk with current report keys, guarded MOBI repair,
  and the Count Pages ICU default and fallback (#81).

## v0.21.3 (2026-12-21): Exercise real Calibre workers in CI

- Install native Calibre in the required published-dependencies job, check
  its executables, and run the real Count Pages, Modify EPUB, and Manage
  Series worker tests against disposable fixtures (#83).

## v0.21.2 (2026-12-20): Correct page metrics and EPUB ISBN discovery

- Report missing requested measurements per book, including words for comics,
  and cancel the selection's writes while showing available values (#77).
- Refuse nonnumeric Count Pages write destinations before lookup or
  measurement. Editable integer and float mappings remain supported (#80).
- Discover extensionless Audit ISBNs chapters using the declared EPUB
  package even when another OPF comes first in the archive (#89).
- Put active and deferred work before the compact roadmap history (#84).

## v0.21.1 (2026-12-20): Guard plugin writes and search selection

- Refuse a Find Duplicates merge if it would discard a source EPUB or other
  format while the keeper registers that format without a readable file (#74).
- Validate Modify EPUB preset output against the standalone input, export,
  cover, and stylesheet before opening it (#75).
- Cancel Library Codes identifier writes on Ctrl+C, report the interruption,
  and keep collected responses available when caching is enabled (#78).
- Return usage errors for malformed searches in Content Duplicates, Count
  Pages, Manage Series, and Modify EPUB (#79).
- Refuse explicitly blank searches on write-capable selectors and retain
  deliberate whole-library defaults when the selector is omitted (#86).

## v0.21.0 (2026-12-19): Adopt scoped custom-column renames

- Normalize editable custom columns through scoped `plan_rename_entity`:
  series and normalized text columns rename the shared value once per
  selection, preserving series indices and leaving unselected books
  untouched; non-normalized text keeps the per-book gated write and
  read-only columns stay deferred. Quality Check 0.12.0 requires cquarry
  2.13.0 (#68).
- Accept `#label` kinds in Find Duplicates' rename verb for editable
  normalized custom columns; the engine refuses the rest at apply.
  Find Duplicates 0.10.0 requires cquarry 2.13.0 (#68).

## v0.20.1 (2026-12-19): Build test scratch libraries on authentic v28 DDL

- Switch the test harness to `cquarry.write.create_library()`: every
  WriteGate and PlanGate test now runs on authentic Calibre v28 triggers,
  constraints, and annotations_fts instead of the lightweight fixture
  schema (#69).
- Fixture adaptations the real schema forced: raw test connections
  register Calibre's trigger UDFs; the stable-library-uuid tests update
  the real `library_id` row; the `conversion_options` creates are
  idempotent against the real table; the language-aware title-sort
  fixture writes its sort through a non-title update (the v28 insert
  trigger rewrites sort through the default UDF); and the truncation
  staleness test pins the scan timestamp the real column now defaults
  (#69).

## v0.20.0 (2026-12-19): Delegate path construction and adopt scoped plan seams

- Delegate Quality Check's expected book-path construction to the engine's
  `construct_book_path` and drop the legacy author-sort SQL fallback that
  predates hydrated rows (#57).
- Move merge format installs through the engine's journalled
  `add-format-file` action: copy, registration, and the pages and FTS
  follow-ups land as one atomic batch step, and a failed later action
  rolls the install back. A format whose canonical destination file
  already exists untracked (a removed format row whose file stayed)
  refuses the merge loudly instead of overwriting. Find Duplicates 0.9.0
  requires cquarry 2.4.0 and CalibreQuarry 4.21.0 (#57).
- Plan index-only Manage Series renumbers through the host's
  `plan_set_series_index` seam instead of re-setting the series; Manage
  Series 0.2.1 requires CalibreQuarry 4.21.0 (#57).
- Keep the per-book gated writes for custom-column NFC normalization this
  release: the engine's scoped custom-column rename seam exists (cquarry
  2.13.0, host 4.20.0), but adopting it raises plugin floors above this
  batch's and reworks the NFC write path, so it moves to its own lane (#57).

## v0.19.0 (2026-12-19): Implement note normalization on the host notes seam

- Add `fix --key fix_normalize_notes`: plan the whole-sidecar NFC pass
  through the host's notes gate, preview rail-free rows in dry-run, and
  apply through `WriteGate.apply_notes` with the snapshot and
  closed-Calibre rails. An absent or already-normalized sidecar is a
  no-op; `--ids` and `--search` do not narrow the whole-library pass (#64).
- Quality Check requires CalibreQuarry 4.21.0 for the notes seam (the
  engine's notes tier needs cquarry 2.15.0, which the host floor carries
  transitively). The CI minimum-engine lane pins cquarry 2.15.0 and
  calibrequarry 4.21.0 (#64).

## v0.18.0 (2026-12-19): Adopt cquarry bulk format reads and rating helpers

- Fill merge ratings through `normalize_rating` instead of the deprecated
  `calibre_rating_to_stars` alias, leaving no deprecation warnings (#62).
- Read stored formats through the engine's bulk `get_formats_bulk` for
  Quality Check size and ASIN repairs, the MOBI EXTH pass, and audit
  truncation PDF paths. Find Duplicates requires cquarry 2.3.0 or newer;
  Quality Check and audit_truncation require cquarry 2.10.0 or newer,
  audit_truncation up from 1.32.0 (#63).
- Keep the plugins' own duplicate ladders after evaluating the engine's
  `find_duplicate_groups` helper: it lacks soundex matching, exemptions,
  and keeper preferences (#62).
- The CI minimum-engine lane pins cquarry 2.10.0 (#62).

## v0.17.0 (2026-12-15): Align plugin selectors and report flags

- Accept repeatable `--id` and `--ids` wherever plugins select books by ID.
  Audit ISBNs also accepts `--search` (#56).
- Save JSON to a file alongside the normal report with `--json FILE`.
  Duplicate format removal still uses `--output-format json` for stdout.
  All plugins accept `--quiet`, and Spot Check keeps its TSV and text
  reports (#56).

## v0.16.4 (2026-12-15): Split duplicate and Quality Check internals

- Move Find Duplicates matching, scans, and write actions into focused
  modules. Give Quality Check repairs and EPUB search their own modules.
  Both plugins still load from their own directory with the same verbs,
  reports, and write gates (#34).
- Share the failure-limit handling within Library Codes and the PDF metadata
  probe within Compress PDF (#34).

## v0.16.3 (2026-12-15): Adopt cquarry 2.1.5 for catalogue and format fixes

- Require cquarry 2.1.5 for Quality Check, Cover Aspect, Modify EPUB,
  Compress PDF, Find Duplicates, and Manage Series. Upgrade the engine
  before updating these plugins if you are on an older version (#58).
- Skip invalid or missing catalogue cover paths in Cover Aspect. Test
  the published minimum engine in CI alongside the existing lanes (#58).

## v0.16.2 (2026-12-13): Skip malformed JPEG dimensions in plugin cover checks

- Require cquarry 2.1.1 for Quality Check and Cover Aspect. Both cover
  checks skip malformed JPEG headers, while valid small or unusual-aspect
  covers still report their real dimensions (#47).

## v0.16.1 (2026-12-13): Batch plugin scans and remove unused code

- Run one Calibre worker for a Count Pages selection and keep errors
  attached to individual books. Download-only page counts skip local
  format lookups (#28).
- Use the engine's bulk path index for binary duplicate scans, scan each
  ISBN audit text window once, and avoid extra cover and custom metadata
  lookups when a Modify EPUB operation does not use them (#28).
- Remove unused helpers and stale script guidance. Warn when original
  preservation flags are used with a standalone EPUB. Library Codes still
  accepts `--write-ddc` as an alias for `--all-codes` (#35).

## v0.16.0 (2026-12-13): Add curation JSON and suggest duplicate keepers

- Emit JSON on stdout for Library Codes, Compress PDF, Comments Census,
  and Conversion Overrides. Add compatible ID aliases and search selectors
  to the curation scans that need them. Library Codes quiet mode suppresses
  the banner and progress and waits only between requests (#29).
- Suggest a keeper per in-library duplicate group with `search --prefer`.
  Rank by preferred format, metadata completeness, cover, or book ID.
  Merge still requires an explicit `--keeper` (#32).

## v0.15.0 (2026-12-13): Normalize custom series and recognize equivalent ISBNs

- Normalize editable custom series names through WriteGate while preserving
  their exact indices, including zero. Report read-only columns as deferred
  (#27).
- Treat equivalent ISBN-10 and ISBN-13 values as the same identifier.
  Use `--upgrade-isbn10` to plan a guarded write when the found ISBN-13
  matches the stored ISBN-10. Ignore the dummy ISBN `0123456789` and accept
  additional typographic dashes (#33).

## v0.14.8 (2026-12-13): Report Modify EPUB failures and keep JSON clean

- Keep Modify EPUB apply messages off JSON stdout. Report a cancelled
  batch when a book fails, with zero planned replacements (#22).
- Report DRM and missing cover failures, reject non-finite margins, and
  add a safe dry-run verification probe (#22).

## v0.14.7 (2026-12-13): Correct author and curation audit reports

- Interpret Calibre's stored author commas in Quality Check and the
  Find Duplicates similar, Soundex, and fuzzy matchers (#13).
- Accept paragraph attributes and legitimate accented text in Comments
  Census. Check lost ligatures in prose, accept trailing commas in ID
  lists, and validate JSON destinations first (#23).
- Keep quiet cover, truncation, and conversion audits to distinct book
  IDs. Reject invalid thresholds, skip zero-size covers, and count only
  readable PDFs as checked (#24).

## v0.14.6 (2026-12-13): Keep EPUB scans running through damaged files

- Flag damaged EPUBs in Quality Check. Continue content searches and ISBN
  extraction after per-book read failures. Report exceptions raised by the
  EPUB checks (#14).
- Keep ISBN audits running through malformed stored identifiers, trailing
  copyright markers, and unreadable EPUBs. Ignore unset publication dates
  and validate JSON destinations before scanning (#15).
- Search HTML and plaintext independently. Refuse conflicting selectors,
  report malformed search expressions and cross-library database errors,
  and leave exemption config alone after a failed removal (#21).
- Resolve encoded EPUB spine paths, keep quiet output to ID pairs, and
  validate Spot Check destinations before starting reports. Continue after
  file errors and keep tabs and line breaks inside report fields from
  disrupting TSV rows (#25).

## v0.14.5 (2026-12-13): Fix plugin fixtures and verify search compatibility

- Skip host-dependent fixtures when CalibreQuarry or cquarry is absent.
  Accept both old and new scratch-library custom column schemas (#26).
- Cover invalid EPUB archives, saved presets, Library Codes cache behavior,
  PDF exports, series plans, and ISBN audit verdicts (#26).
- Verify exact language and identifier searches through Find Duplicates
  and Quality Check with CalibreQuarry 4.4.0, cquarry 2.1.0, and vir-tui 2.6.0
  (#44).

## v0.14.4 (2026-12-12): Keep Quality Check normalization within selected books

- Quality Check 0.8.3 limits built-in tag and series normalization to the
  books selected by `--ids` or `--search`. Other books keep their original
  links, spellings, and series positions. Omitting a selector still
  normalizes the whole library (#45).
- Require CalibreQuarry 4.1.8 and cquarry 2.0.0 or newer for the guarded
  selected-book rename.

## v0.14.3 (2026-12-12): Fix Manage Series numbering and title sorting

- Manage Series 0.1.1 advances outdented rows to the next whole number or
  tenth and keeps zero or fractional first indices when no start or indent
  override applies.
- Calibre title sorting reads its order from a JSON file rather than console
  output and includes stderr when the worker fails.
- Thanks to @mikeyerke for all three fixes in #42, resolving #18.

## v0.14.2 (2026-12-10): Preserve curated codes and fix page-count writes

- Library Codes keeps existing LCC and DDC unless refreshed. It quotes ISBN
  queries, recognizes pipe-encoded author names, and checkpoints fallback
  lookups. Bad cache encoding is treated as a cache miss (#17).
- Count Pages validates selections, metric columns, and model paths before
  measuring. A book error cancels the entire apply. Zero readability scores
  are retained, and totals omit boolean values (#19).
- Downloaded page counts record external provenance. Provider path IDs keep
  their slashes where required, and failed requests report their cause (#19).

## v0.14.1 (2026-12-10): Guard duplicate merges and MOBI repairs before writing

- Quality Check stages MOBI EXTH repairs and uses the host's atomic format
  replacement. Refused applies leave the original file and timestamp alone.
- Find Duplicates copies formats inside the guarded write batch, cleans up
  copies that fail to register, and reports an empty merge accurately (#20).

## v0.14.0 (2026-12-10): Require safer format writes and keep HTTP fixtures offline

- Compress PDF checks ownership before preview and apply, requires a new
  export path outside the library, and handles unavailable PDF probes and
  uppercase PDF extensions (#16).
- Quality Check, Modify EPUB, and Compress PDF require cquarry 1.34.3 for
  safer path repair, rollback, and original-format preservation (#36).
- Count Pages and Library Codes tests use the host's HTTP opener and block
  outbound network access during fixture runs (#37).

## v0.13.0

Released 2026-12-04.

- Quality Check 0.8.0 repairs book folders and format names through
  CalibreQuarry's WriteGate and emits clean JSON on apply. Requires
  CalibreQuarry 4.1.0 and cquarry 1.34.0 or newer (CalibreQuarry #113).

## v0.12.0

Released 2026-12-03. Completes issue #8 with Manage Series.

- Preview or apply ordered, locked, and fractional series indices for
  standard and custom series. Use an ordered JSON plan to edit titles and
  dates, omit books, or insert empty series entries.
- Report conflicting indices before apply. Title sorting uses Calibre's ICU
  collation. Series changes take the existing WriteGate path.

## v0.11.0

Released 2026-12-03. Ships Modify EPUB for issue #8.

- Run Modify EPUB 1.8.14 operations over scratch copies using the installed
  Calibre CLI. Select operations individually or from a JSON preset.
- Validate the candidate archive, refuse stale plans on apply, and keep the
  first `ORIGINAL_EPUB` through the host's guarded format replacement.

## v0.10.0

Released 2026-12-03. Ships Count Pages for issue #8.

- Estimate page counts, words, and readability using the pinned Count Pages
  1.15.3 algorithms and Calibre's existing command-line tools. Download page
  counts through the host from the six upstream providers.
- Preview or apply custom metric columns and native page metadata. Use
  `totals` to summarize stored values for a selection.
- Readability accepts the pinned English model from an upstream install or
  archive. The model is supplied separately because its redistribution terms
  are unclear.

## v0.9.0

Released 2026-12-03. Completes the optional script migration in issue #1.

- `library_codes` looks up Library of Congress and Dewey classifications
  through the logged network gate. Review the dry run and apply through
  the normal approval and backup checks. Responses and per-library misses
  worklists live in the plugin cache by default.
- `compress_pdf` inspects PDFs, previews verified Ghostscript compression,
  and replaces catalogued PDFs through the WriteGate. Library applies
  preserve the first `ORIGINAL_PDF` and synchronize stored format and
  matching page-cache sizes. Out-of-tree exports leave the source alone.
- Both plugins require CalibreQuarry 3.103.0 and cquarry 1.33.0. Existing
  plugin manifests keep their previous floors.

## v0.8.0

Released 2026-12-03. Ships the read-only curation tools from issue #1.

- Install `content_duplicates`, `audit_isbns`, `audit_cover_aspect`,
  `audit_truncation`, `conversion_overrides`, `comments_census`, and
  `spot_check` directly through CalibreQuarry. Each uses the host's
  read-only library context and declares its original-script provenance.
- Content duplicate scanning retains the compact fingerprint pass and
  candidate-only text re-extraction. A bulk format lookup selects the
  largest supported file available on disk for each book.
- ISBN and comments JSON reports and Spot Check review files use guarded
  output. Spot Check still supports sampling, review bundles, verdict
  recording with ID reconciliation, and a follow-up worklist.
- CI now lints every plugin directory and validates manifests for both the
  upstream ports and original tools.

## v0.7.0

Released 2026-12-02. Resolves issues #7 and #9
(`extract_isbn` 0.4.0, `find_duplicates` 0.6.0, `quality_check` 0.7.0).

- All three manifests now target plugin API 4 and require CalibreQuarry
  3.101.0 or newer. The cquarry engine floor stays at 1.32.0.
- Find Duplicates stores the binary hash cache in the host cache directory
  and reuses existing hashes from the old location. Find Duplicates exemptions
  and Quality Check exclusions follow the library UUID when available.
  Existing path-keyed settings are read as a fallback and migrate on edit.
- Find Duplicates `delete --trash` and `merge --trash` move removed book
  directories to Calibre's `.caltrash` on apply. Merge keeps the formats
  copied into the surviving book. Without the flag, removal affects rows only.
- ISBN scans, duplicate searches, and Quality Check audit and EPUB searches
  support guarded `--output PATH` exports, opt-in `--page` for text, and
  host progress on interactive scans. JSON reports keep their existing shape.
- `quality_check search-epub --history` lists up to ten distinct patterns,
  newest first, from the host cache. `fix_normalize_fields` normalizes title
  and writable text custom columns through the host. Custom series wait for
  a setter that preserves their indices.

## v0.6.0

Released 2026-12-02. Resolves issue #6 and the in-repo items of issue #5
(`extract_isbn` 0.3.0, `find_duplicates` 0.5.0, `quality_check` 0.6.0).

- Engine floor and lock behavior (#6):
  - Bumped all three plugin manifests' `requires.cquarry` floor to `>=1.32.0`
    while keeping `requires.calibrequarry = ">=3.98.1"`.
  - Upgraded `quality_check`'s `check_title_sort` and `fix_title_sort` to use
    `cquarry >= 1.32.0`'s language- and preference-aware `title_sort(...)`,
    reading `per_language_title_sort_articles` and `title_series_sorting` from
    `db.get_preference(...)`.
  - Documented `cquarry >= 1.29.9`'s `SNAPSHOT_LEASH` (10 s) lock-raise
    behavior (`sqlite3.OperationalError` when Calibre holds a write lock) in
    `README.md` and each plugin's `README.md`.
- Engine helper reuse (#5):
  - `extract_isbn` and `quality_check` now delegate ISBN-10 / ISBN-13 check
    digit validation to `cquarry.helpers.isbn_check_digit_is_valid`.
  - `quality_check` resolves cover files via `db.get_cover_path()` and reads
    `title_sort` from hydrated book rows instead of ad-hoc SQL and manual path
    assembly.
- `quality_check` v0.6.0 crosswalk parity (#5):
  - Added the 7 missing ePub checks (`check_epub_jacket`,
    `check_epub_no_jacket`, `check_epub_legacy_jacket`,
    `check_epub_multiple_jackets`, `check_epub_no_repl_cover`,
    `check_epub_no_svg_cover`, `check_epub_not_converted`), bringing
    `EPUB_CHECKS` to all 41 crosswalk checks.
  - Added `check_fix_book_size` (stored format-size repair via
    `PlanGate.plan_refresh_format_size`), `fix_mobi_asin` (atomic stdlib
    BOOKMOBI EXTH 113/504/501 writer in `quality_check/mobi_exth.py` with
    PalmDB record-offset shifting, rollback on apply failure, and stored-size
    refresh), `fix_normalize_fields` (Unicode NFC normalization over writable
    fields, normalizing `title` and text custom columns on hosts exposing
    `plan_set_title`/`plan_set_column` as in `calibrequarry >= 3.101.0` and
    reporting them as deferred on `3.98.1` hosts), and `check_fix_book_paths`
    (Calibre path drift detection, wired to `PlanGate.plan_update_path` when
    exposed and refusing to bypass `WriteGate` otherwise).
  - Accepted crosswalk aliases `fix_author_initials` and `fix_author_ascii`,
    applied first-author polarity in `fix_swap_author_names`, and added
    `--search` targeting across `fix` and `search-epub`.
- Performance and N+1 elimination (#5):
  - Prefetched `db.get_all_books()` once per run in `extract_isbn scan`,
    `find_duplicates search`, and `quality_check check`; prefetched
    `db.get_comments()` once for metadata HTML checks; rewrote
    `find_duplicates` `_unique_names` to use one `db.get_entities()` query;
    read each MOBI header once per book across all 4 MOBI checks; and cached
    decompressed member bytes/text on `EpubBook` so every HTML/CSS/NCX entry is
    decoded at most once across all 41 ePub checks.
- Strict CLI contracts and JSON output (#5):
  - Replaced `parse_known_args` across all verbs in `find_duplicates` and
    `quality_check` with strict `argparse` parsers (flag typos exit 2,
    `-h`/`--help` exits 0).
  - Standardized `--format {text,json}` (and `--output-format {text,json}` on
    `find_duplicates remove-duplicate-formats` to keep its `--format FMT`
    ebook-format filter backward-compatible) plus `--dry-run` override across
    write verbs, keeping JSON stdout clean during `--apply`.
- Test harness and documentation hygiene (#5):
  - Added `tests/__init__.py` and `tests/_harness.py` (isolated
    `CQUARRY_PLUGIN_HOME`, out-of-tree `backup_dir`, context-managed SQLite
    helpers, repo-wide `SyntaxWarning` check), replaced the weak
    `test_clean_book_has_no_findings` assertion with real behavioral checks,
    and added 18 new tests (123 tests OK).
  - Replaced stale `"Skeleton"` / `"Implementation pending"` text in
    `README.md`, `quality_check/README.md`, `__init__.py` files, manifests,
    and `roadmap.md`, and removed duplicate `# Patchnotes` headings from
    historical entries in `patchnotes.md`.

## v0.5.4

Released 2026-12-02. Fixes issues #2 and #3 in `quality_check` (manifest
0.5.2).

- `quality_check` DB and fix defects (#2):
  - `_initials_format` now mirrors upstream `helpers.get_formatted_author_initials`,
    reformatting only actual initial tokens across all four modes (`A.B.`,
    `A. B.`, `A B`, `AB`) and preserving full given names and surnames intact;
    `fix_reformat_initials` skips unchanged books cleanly.
  - `fix_author_sort` and `fix_title_sort` now compute real sort values via
    `cquarry.helpers.author_to_author_sort` and `cquarry.helpers.title_sort`
    and plan them through CalibreQuarry 3.98.1's `PlanGate` sort setters.
  - `check_mobi_missing_ebok` drops its always-true `or True` and inverted
    default; `mobi_exth.py` streams only the PalmDB header and record 0 with
    strict bounds validation and offset-0 Topaz (`b"TPZ"`) rejection raising
    `NotMobiError` (never `struct.error`); the three remaining MOBI checks
    (`check_mobi_missing_asin`, `check_mobi_share_disabled`,
    `check_mobi_clipping_limit`) are wired into `MOBI_CHECKS`.
  - `check_series_gaps` aligns its series-index map contract (eliminating the
    `TypeError` on every book in a series); `check_series_pubdate` is wired
    into `METADATA_CHECKS`; `check_author_sort` preserves Calibre link order
    (`author_sorts` / `ORDER BY bl.id`); `--family covers` is wired with size,
    dimensions, aspect, and no-cover modes; `image_dimensions` delegates to
    `cquarry.helpers.get_image_size` (handling `0xFF` fill bytes and >64 KB
    EXIF blocks).
- `quality_check` ePub, `search-epub`, and `titlecase` defects (#3):
  - `check_non_dc_metadata` inspects ElementTree Clark-notation
    `{http://purl.org/dc/...}` tags and flags non-DC `<meta>` elements while
    exempting `property="dcterms:modified"`.
  - `DRM_ALGORITHM_OK` fixes the Adobe font-obfuscation URI to
    `http://ns.adobe.com/pdf/enc#RC`.
  - `_ncx_name`, `check_replaceable_cover`, and `check_unused_images` read OPF
    metadata and manifest items from parsed `ElementTree` attributes instead of
    attribute-order-sensitive regexes.
  - `check_toc_hierarchical` checks case-sensitive `navPoint` elements.
  - `EpubBook._parse_opf`, `_resolve`, `check_guide_broken_links`, and
    `check_toc_broken_links` resolve relative `OEBPS/` paths with
    `posixpath.normpath` and compare full normalized archive paths.
  - `check_broken_image_links` handles single/double quotes, `unquote`,
    relative resolution, and skips `data:`/`http(s):` URIs;
    `check_smarten_punctuation` inspects only `<body>...</body>`; `search-epub`
    runs `zip` scope independently across all entry names, emits all matches
    with 25-char context under `--all-matches`, and returns exit 2 on invalid
    regexes; `titlecase.py` adopts calibre's algorithm (escaping `v.`/`vs.`,
    fixing ALL-CAPS and `"Mix"`).
- Tests: 12 new regression tests covering issues #2 and #3 (105 tests OK).

## v0.5.3

Released 2026-12-02. Fixes issue #4 and adopts CalibreQuarry 3.98.1's mandatory
`WriteGate.apply(..., backup_dir=...)` rail across all three plugins.

- Host 3.98.1 write rails: `extract_isbn` (0.2.1), `find_duplicates` (0.4.2),
  and `quality_check` (0.5.1) now pass `backup_dir=context.backup_dir` to
  `context.write.apply(...)`, pin `requires.calibrequarry = ">=3.98.1"`, and
  suppress success messages when `apply()` returns a non-zero exit code.
- `find_duplicates`: `merge` converts Calibre's internal 0-10 rating scale to
  0-5 stars via `calibre_rating_to_stars` (preventing crashes and doubled
  ratings), accumulates list/identifier/scalar fields across multi-source
  merges without clobbering earlier sources, handles missing `--keeper` cleanly,
  and removes copied format files if `apply()` fails or raises.
- `find_duplicates`: `search --against` now skips the discarded local scan,
  closes the secondary `CalibreDB` handle in a `finally`, indexes identifiers
  and binary hashes in O(N + M), honors `--author-match ignore`, `--soundex-*`,
  `--ids`, `--search`, and `--format json`.
- `find_duplicates`: `exempt --remove` gains `--kind {book,author}` so author
  exemptions remain reachable when book exemptions exist; binary SHA caching
  moves per-library into `sha_cache.json` beside `config.json` (never rewriting
  `config.json` on read-only searches); `--type isbn` is accepted as an alias
  for `identifier`; JSON output populates `library_uuid` via
  `db.get_library_uuid()`; single-token author soundex and author variations
  honor `DEFAULT_AUTHOR_SOUNDEX` (8).
- `extract_isbn`: lower-case `x` check digits on ISBN-10s are now uppercased
  before stripping instead of dropped; `RE_ISBN` drops its invalid escape
  (`SyntaxWarning` clean while preserving Unicode dash separators); EPUB spine
  paths normalize with `posixpath.normpath`; `scan_pdf` checks the rear window
  even when the front window is near-empty and catches `pdftotext` errors and
  timeouts; `scan` switches to `argparse` (clean `--help` and exit 2 on
  trailing flags), skips missing format files without crashing, and preserves
  the earlier scanned format's failure detail over later deferred formats.
- Tests: isolated `CQUARRY_PLUGIN_HOME` and out-of-tree `backup_dir` across the
  suite, plus 19 regression tests covering every fix (93 tests OK).

## v0.5.2

TESTS: the quality_check suite's own `_load_plugin` helper never
registered the loaded module in sys.modules before exec_module, the
harness's loader does exactly that, and a multi-file package's relative
imports resolve their parent THROUGH sys.modules, so the suite failed
to import wherever the harness's registration hadn't already primed
the name. Registration added; suite 74 OK. (The single-file plugins'
helpers never hit it: no relative imports, no parent lookup.)

## v0.5.1

ERRATUM for v0.5.0, found by the dogfood drill the moment the package
loaded outside its repository root: the package's imports were ABSOLUTE
(`from quality_check import ...`), which only resolve when the repo root
happens to be on sys.path, everywhere else the battery died with
ModuleNotFoundError before the first check ran. The imports are relative
(`from . import checks_db, checks_epub`), the layout the host
3.96.0 package loader's submodule_search_locations exists to support,
and exactly the multi-file shape the fixture plugin's test pins. No
other code moved. The dogfood drill after the fix: the verify/approve
gate passed, the missing-family battery flagged the scratch's blank
fields, the corrupt-placeholder file tripped corrupt_zip honestly, the
swap-fix dry plan named the swap, and search-epub's does-not-contain
ran clean.

## v0.5.0

The quality_check port lands (Phase 3): the battery as a multi-file
package riding host 3.96.0's package loader (api_version 3, floor
calibrequarry >= 3.96.1). Check families: metadata quality (sorts via
the engine's own helpers, ISBN checksums ported from calibre's
check_isbn, duplicate ISBN/series, series gaps and ordering, excess
tags, HTML-in-comments with upstream's comma bug as the recorded
correction, the author-format family with the NFKD-strip substitution,
title case via the ported titlecase), the 11 missing-data saved searches
carried verbatim, covers (size/dimensions/aspect via a stdlib
PNG-IHDR/JPEG-SOF parser, the recorded PIL substitution), MOBI/AZW
(EBOK cdetype, ASIN, sharing, clipping via a minimal EXTH reader; Topaz
rejected like upstream), and the ePub structure/style battery (DRM,
containers, namespaces, manifest consistency both directions, unused
assets, broken links, cruft files, oversized HTML, TOC and guide checks,
covers, conversion markers, style patterns). The saved-regex content
search carries upstream's scopes (html/plaintext/css/opf/ncx/zip),
ignore-case, all-matches, and the does-not-contain flag. Fixes behind
the gates: author swap/reorder, initials format (the four modes),
ascii rename, author/title sort recomputation. Deferred with recorded
reasons: MOBI ASIN/cdetype repair (needs a MOBI writer), stored-size
repair (rides host 3.95.1's refresh seam, wired in v0.6.0's fix batch),
the save-to-disk orphan cleanup (declined on upstream's own warning),
and the css_margins prefs comparison (flag-only for now). The check
verb's error handling is honest: a raising check lands in a visible
check-errors section instead of vanishing (found live: the first
check_isbn port imported from plugin.py circularly and silently
vanished behind the battery's exception handler).

## v0.4.2

CARRIERS: v0.4.1 shipped with the root VERSION still reading 0.4.0 (the
bump script updated pyproject and patchnotes but missed the VERSION file
and pyproject), and the actions suite's version pin still asserted
0.4.0, the version-sync gate caught both, and the release went out
anyway, which is exactly the failure mode the gate exists to prevent.
This release moves the carriers and the pin; no other code moved.

## v0.4.1

ERRATUM for v0.4.0, whose CI ran red after the tag: the merge verb's
fill/union fields plan through seven WriteGate methods
(plan_set_authors, plan_add_tags, plan_set_languages, plan_set_rating,
plan_set_pubdate, plan_set_publisher, plan_set_comments) that were
written but left UNCOMMITTED in the host repo when v0.4.0 shipped, so
every merge test failed on the released host (`plan_set_authors`
missing). The host shipped them as calibrequarry 3.95.3; this release
changes exactly one thing: the manifest floor moves to
`calibrequarry >= 3.95.3`, so the version gates refuse v0.4.0's broken
dependency window the honest way. No other code moved.

## v0.4.0

The find_duplicates actions land (Phase 2's actions half, contract 3):
`merge --keeper ID --ids ID,ID [--fields ...]` carries calibre's merge
behind the gates, formats copied into the keeper's directory and
registered (a format the keeper already carries stays), the chosen
fields fill/union into the keeper (a conflicting identifier is
reviewer-visible and never overwritten), and the absorbed rows are
removed in the same one-batch transaction; the plan prints in BOTH modes
(the plan is the record under --apply too, so a CONFLICT line is never
invisible), and the file copies happen outside the batch. The engine's
author re-lay renames the keeper's files after the authors change; the
tests resolve format paths through the engine for exactly that reason.
`remove-duplicate-formats --ids` keeps the earliest-mtime copy of each
byte-identical format; `delete --ids` is upstream's Delete key; the
`variations` report (authors/series/publishers/tags clusters per
matcher) supplies `rename --kind --from --to`. All actions are dry-run
by default, plan through the contract-3 plan seam, and execute through
the WriteGate's action seams (host >=3.95.2). Manifest: find_duplicates
0.4.0, api_version 3.

## v0.3.0

The find_duplicates port lands (Phase 2, the read half): the matcher
ladder carried verbatim (identical / similar with the automerge strip /
soundex with the adjustable per-field lengths / fuzzy with its aggressive
reductions, the author reversal hashes, the ignore-word lists; the
recorded tags-soundex length correction noted for the variations half),
the three search types (title/author with the reversed-author hash,
binary compare over the two-pass size-then-sha walk with an mtime-keyed
sha cache in the plugin config, identifier exact-equality), the grouping
pipeline with upstream's exemption partition (the don't-repartition
subtlety ported with its comment), per-library exemptions stored in the
plugin config under contract 2 (`exempt --books/--authors/--list/
--remove/--clear`; upstream's library-database prefs is the recorded
storage substitution, keyed by the absolute library path), the
cross-library mode (`search --against PATH`, report-only, no exemptions),
and the group report as text or `--format json` in upstream's export
shape (the recorded replacement for the GUI's marked-book highlighting).
Manifest: find_duplicates 0.3.0 on api_version 2, floor calibrequarry
>=3.95.0. The actions half (merge, binary-format removal, row deletion,
bulk rename, the variations reports) stays the recorded Phase 2 actions
box.

## v0.2.0

The extract_isbn port lands (Phase 1): the scanner (upstream's regex, strip
passes, -10/-13 prefix handling, same-digit rejection, and validation order;
the checksum formulas ported from calibre's check_isbn), the EPUB spine
windows (stdlib zip + container.xml + OPF parsing under the
EPUB_FILE_SCANS table), the PDF page windows (pdftotext + pdfinfo; the
100-byte near-empty extraction is the recorded encrypted/image-only
decline), and the scan verb with upstream's failure classes carried: the
dry run reports found / same / CONFLICT / none-found / no-format per book
(a stored different ISBN is reviewer-visible, never auto-overwritten; the
changed-ids line is pipe-ready) and the host's --apply writes through the
WriteGate. Manifests: extract_isbn 0.2.0 with the calibrequarry floor
raised to >=3.94.1 for the WriteGate label-pair fix. CI installs the host
pair from their mains; the suite runs the end-to-end verb over a scratch
library and the real poppler over crafted PDFs (skipped where poppler is
absent).
## v0.1.0

Initial skeleton: repository layout, GPL-3 license, the three plugin packages
with valid manifests (capabilities, api_version, cquarry and calibrequarry
version floors, upstream provenance), the manifest lint suite, the
version-sync pin, and house-hardened CI.
