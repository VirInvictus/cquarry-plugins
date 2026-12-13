# comments_census

Find mechanical defects and duplicate book descriptions.

```text
cquarry plugin run --library METADATA_DB comments_census scan [--id IDS] [--quiet] [--json PATH]
```

Exit 1 indicates defects or exact duplicate descriptions. The optional JSON report must be outside the library.

Paragraph attributes and URL query strings in link attributes are accepted. JSON report paths are validated before scanning.

This original GPL-3.0-only plugin was adapted from
[CalibreQuarry 3.102.0's comments_census.py](https://github.com/VirInvictus/CalibreQuarry/blob/v3.102.0/scripts/comments_census.py).
The source is MIT-licensed. See [LICENSE.source](LICENSE.source).
