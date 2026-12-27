# conversion_overrides

List books that carry manual conversion recipes.

```text
cquarry plugin run --library METADATA_DB conversion_overrides scan [--ids IDS | --search EXPR] [--format text|json] [--quiet] [--json FILE]
```

Reports recipe presence and size without deserializing the stored recipe. Exit 1 indicates overrides.

Quiet mode emits sorted, distinct book IDs. The text summary counts books and override rows. JSON includes only the book ID, format, and recipe size for each override.

This original GPL-3.0-only plugin was adapted from
[CalibreQuarry 3.102.0's audit_conversion_overrides.py](https://github.com/VirInvictus/CalibreQuarry/blob/v3.102.0/scripts/audit_conversion_overrides.py).
The source is MIT-licensed. See [LICENSE.source](LICENSE.source).

Use `--id` as an alias for `--ids`, and `--json FILE` to save a machine report. The report includes the size of each stored conversion recipe.
