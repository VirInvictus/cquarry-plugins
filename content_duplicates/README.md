# content_duplicates

Find duplicate and substantially overlapping book contents.

```text
cquarry plugin run --library METADATA_DB content_duplicates scan [--search EXPR | --ids IDS] [--threshold DISTANCE] [--quiet] [--format text|json] [--json FILE]
```

Uses the largest available supported format on disk per book. Poppler’s `pdftotext` is optional for PDFs. Exit 1 indicates duplicate or overlap findings. Quiet text output contains only ID pairs.
EPUB fingerprints use text with script and style bodies removed and HTML
entities decoded. Supply a nonblank selector or omit it to scan the library.
The distance threshold accepts integers from 0 to 64.

This original GPL-3.0-only plugin was adapted from
[CalibreQuarry 3.102.0's audit_duplicates_content.py](https://github.com/VirInvictus/CalibreQuarry/blob/v3.102.0/scripts/audit_duplicates_content.py).
The source is MIT-licensed. See [LICENSE.source](LICENSE.source).

Use `--id` as an alias for `--ids`, and `--json FILE` to save a machine report. `--threshold DISTANCE` accepts 0–64 and defaults to 6.

## Compare explicit formats

```sh
cquarry plugin run --library METADATA_DB content_duplicates compare \
  --file 'incoming/Volume One.epub' --held 42:EPUB --format json
```

Repeat `--file PATH` for loose EPUB, PDF, TXT, or Markdown files and
`--held ID:FORMAT` for catalogued formats. Select two to eight distinct
files. The verb compares all pairs and writes no book or library data.
`--json FILE` saves the machine report outside the library and separate
from the inputs. `--quiet` keeps text pair summaries.

The report gives exact file digests, directional three-word shingle
containment, and Jaccard similarity over the readable text. It identifies
matching, unmatched, and reordered EPUB spine members or PDF pages where
the evidence supports that judgment. Short or unreadable segments and
incomplete comparisons report unknown coverage. Ambiguous segment links
remain visible. Readability and lexical overlap are evidence for review.
For PDFs, install Poppler's `pdftotext`. Scanned images without a text
layer require separate OCR. The comparison reads up to 128 MiB per input,
extracts up to 2 MiB of text and 128 segments per file, and reports partial
coverage when limits interrupt extraction.
