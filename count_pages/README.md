# Count Pages

Estimate or download page counts and report word and readability metrics.

## Upstream provenance (attribution)

- Upstream repository: [kiwidude68/calibre_plugins](https://github.com/kiwidude68/calibre_plugins)
- Upstream plugin folder: [`count_pages`](https://github.com/kiwidude68/calibre_plugins/tree/e14a679/count_pages), version tracked: **1.15.3**
- Upstream license: GPL-3.0 (see the manifest's `[upstream]` section)
- Derivation class: `port`

The calculation sources retain their upstream notices. The bundled NLTK
source carries its Apache 2.0 notice in `_calibre_vendor/nltk_lite`.

See the [plugin table](../README.md#plugins) for minimum host and engine versions.

```text
cquarry plugin run --library METADATA_DB count_pages estimate --ids 21,22 --metrics pages,words --algorithm ade
cquarry plugin run --library METADATA_DB count_pages download --ids 21 --source goodreads
cquarry plugin run --library METADATA_DB count_pages totals --native-pages --column words=wordcount
```

Estimate runs the upstream algorithms using the existing `calibre-debug`
executable. It accepts `paragraphs`, `viewer`, `ade`, and `chars`, and reads
native PDF and comic page counts. `--metrics` defaults to `pages` and
`--algorithm` to `paragraphs`. Use a repeatable `--column METRIC=LABEL`
or `--native-pages` to plan writes. Column targets must be editable integer
or float columns.
Use the host's `--apply` and `--backup-dir` before the plugin name to execute.
Apply requires `--ids` or `--search`. Without a selector, a preview covers the
whole library and apply exits 2.
If any selected book returns an error, the run reports it and cancels all
writes. Requesting an unavailable metric, such as words for a comic, is a
book error. The report still shows any metrics available for that book.
`totals` ignores boolean values.

Select books by `--ids` or `--search QUERY` and choose `--format text|json`
for any verb. For `estimate` or `download`, use `--preferred-format FORMAT`
to try one format first and `--input-order FORMAT,...` to order the next
choices. The remaining supported formats still serve as fallbacks.
`--chars-per-page N` sets the denominator for the `chars` algorithm
(default 1500). Word counts use ICU by default. The standard counter runs
with `--no-icu-words` or when ICU returns no count. `--overwrite` is the default for metric writes;
`--no-overwrite` fills missing values only. `--update-if-unchanged`
also plans actions for values that already match. On `download`,
`--all-sources` tries the supported providers in order until one returns
a count, unless `--source` selects providers explicitly.
Failed responses are reported by source and the download continues.
Any downloaded count stays in the report if a local metric fails.

Downloaded native counts use algorithm `-1` to mark an external count and
leave the source format empty. Provider errors appear in the report.

For Flesch Reading Ease, Flesch-Kincaid Grade, or Gunning Fog, point
`--readability-model` at the upstream Count Pages 1.15.3 ZIP or its English
model. The adapter verifies the pinned model before loading it. The model
is supplied by the operator because its redistribution terms are unclear.

Count Pages starts one Calibre worker for the local measurements in a
selection. Downloads that only fetch page counts do not read local format
paths. A row error cancels apply for the selection.

All three verbs accept `--id` as an alias for `--ids` and `--json FILE`
for a separate machine report. `totals --quiet` prints the selection and
metric summaries on one line. JSON output uses the same fields with or
without `--quiet`.

Download sources are `goodreads` (the default), `lubimyczytac.pl`, `skoob`,
`databazeknih.cz`, `cbdb.cz`, and `babelio.com`. Repeat `--source` to
try providers in the listed command order.
