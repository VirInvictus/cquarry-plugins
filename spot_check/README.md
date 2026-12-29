# spot_check

Sample catalogued books for metadata and file-integrity defects.

```text
cquarry plugin run --library METADATA_DB spot_check scan [--n N] [--seed N] [--report PATH] [--bundle PATH] [--review] [--batch N] [--review-prefix PATH] [--ledger PATH] [--include-reviewed] [--quiet]
cquarry plugin run --library METADATA_DB spot_check scan --record VERDICTS_FILE --against IDS_FILE [--ledger PATH]
cquarry plugin run --library METADATA_DB spot_check scan --worklist [--ledger PATH]
```

| Option | Default |
|---|---|
| `--n` | 600 books |
| `--report` | `spot_check_report.tsv` |
| `--bundle` | `spot_check_bundle.txt` |
| `--batch` | 100 books per review chunk |
| `--review-prefix` | `spot_review` |
| `--ledger` | `spot_check_verdicts.tsv` |

The default paths are relative to the current directory. A run started inside
the library folder is refused unless you name paths outside it.

Output files must be outside the library. Use `scan --worklist` for existing
BAD verdicts. Use `--record VERDICTS_FILE --against IDS_FILE` to import
reviewed rows. `--quiet` keeps the summary and output paths. For each review chunk, replace `VERDICTS_FILE` in the printed
command with the file containing that chunk's verdicts. The command includes
the same library and ledger, and pairs the verdicts with the chunk's IDs.

```sh
cquarry plugin run --library 'Library/metadata.db' spot_check scan \
  --record 'reviews/chunk 1.tsv' --against 'reviews/spot_review.001.ids' \
  --ledger 'reviews/my ledger.tsv'
```

Enter one verdict per book ID. Duplicate IDs are rejected before the
ledger is written. Tab-separated verdicts can include tabs in the note.
Use a separate ledger file outside the library, away from the verdict
and IDs files.

A scan returns the hard-failure count, capped at 99. Report and review paths
are checked before output begins.

This original GPL-3.0-only plugin was adapted from
[CalibreQuarry 3.102.0's spot_check.py](https://github.com/VirInvictus/CalibreQuarry/blob/v3.102.0/scripts/spot_check.py).
The source is MIT-licensed. See [LICENSE.source](LICENSE.source).

Spot Check verifies that catalogued MOBI and AZW3 files exist. It checks
archive or file contents for EPUB, PDF, and DjVu.
