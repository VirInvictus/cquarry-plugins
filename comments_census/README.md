# comments_census

Find mechanical defects and duplicate book descriptions.

```text
cquarry plugin run --library METADATA_DB comments_census scan [--ids IDS | --search EXPR] [--format text|json] [--quiet] [--json PATH]
```

Exit 1 indicates defects or exact duplicate descriptions. The optional JSON report must be outside the library.

Prose checks skip HTML tags, attribute values, and comments. Report file
errors are returned before any findings are printed.

`--id` remains an alias for `--ids`. Use `--format json` for stdout and `--json FILE` for an additional report. Both destinations use identical JSON.

This original GPL-3.0-only plugin was adapted from
[CalibreQuarry 3.102.0's comments_census.py](https://github.com/VirInvictus/CalibreQuarry/blob/v3.102.0/scripts/comments_census.py).
The source is MIT-licensed. See [LICENSE.source](LICENSE.source).

Use `--id` as an alias for `--ids`, and `--json FILE` to save a machine report. `--quiet` retains the summary line.
