# audit_cover_aspect

Flag covers with unusual width-to-height ratios. See the [plugin table](../README.md#plugins) for minimum host and engine versions.

```text
cquarry plugin run --library METADATA_DB audit_cover_aspect scan [--search EXPR | --ids IDS] [--low RATIO] [--high RATIO] [--quiet] [--format text|json] [--json FILE]
```

Exit 1 indicates a cover outside the ratio bands. Missing or unreadable covers are skipped.

Quiet text output contains one book ID per finding. Ratio thresholds must be finite, nonnegative, and ordered.

This original GPL-3.0-only plugin was adapted from
[CalibreQuarry 3.102.0's audit_cover_aspect.py](https://github.com/VirInvictus/CalibreQuarry/blob/v3.102.0/scripts/audit_cover_aspect.py).
The source is MIT-licensed. See [LICENSE.source](LICENSE.source).

Use `--id` as an alias for `--ids`, and `--json FILE` to save a machine report. `--low` defaults to 0.55 and `--high` defaults to 0.8.
