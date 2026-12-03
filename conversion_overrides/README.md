# conversion_overrides

List books that carry manual conversion recipes.

```text
cquarry plugin run --library METADATA_DB conversion_overrides scan [--quiet]
```

Reports recipe presence and size without deserializing the stored recipe. Exit 1 indicates overrides.

This original GPL-3.0-only plugin was adapted from
[CalibreQuarry 3.102.0's audit_conversion_overrides.py](https://github.com/VirInvictus/CalibreQuarry/blob/v3.102.0/scripts/audit_conversion_overrides.py).
The source is MIT-licensed. See [LICENSE.source](LICENSE.source).
