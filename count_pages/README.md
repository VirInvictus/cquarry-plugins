# Count Pages

A GPL-3 port of kiwidude68's [Count Pages 1.15.3](https://github.com/kiwidude68/calibre_plugins/tree/e14a679/count_pages).
The calculation sources retain their upstream notices. The bundled NLTK
source carries its Apache 2.0 notice in `_calibre_vendor/nltk_lite`.

```text
cquarry plugin run --library METADATA_DB count_pages estimate --ids 21,22 --metrics pages,words --algorithm ade
cquarry plugin run --library METADATA_DB count_pages download --ids 21 --source goodreads
cquarry plugin run --library METADATA_DB count_pages totals --native-pages --column words=wordcount
```

Estimate runs the upstream algorithms using the existing `calibre-debug`
executable. It accepts `paragraphs`, `viewer`, `ade`, and `chars`, and reads
native PDF and comic page counts. Use a repeatable `--column METRIC=LABEL`
or `--native-pages` to plan writes. Column targets must be editable.
Use the host's `--apply` and `--backup-dir` before the plugin name to execute.
If any selected book returns an error, the run reports it and cancels all
writes. `totals` ignores boolean values.

Downloaded native counts use algorithm `-1` to mark an external count and
leave the source format empty. Provider errors appear in the report.

For Flesch Reading Ease, Flesch-Kincaid Grade, or Gunning Fog, point
`--readability-model` at the upstream Count Pages 1.15.3 ZIP or its English
model. The adapter verifies the pinned model before loading it. The model
is supplied by the operator because its redistribution terms are unclear.
