"""Progress of an unfinished pass, so --resume does not read files twice.

One JSON line per checked file, in the plugin cache. A line is reused only
while the file keeps the size and modification time it had when it was read.
The file is removed when the pass finishes, and it never touches the baseline."""

import hashlib
import json
import sys
import time
from pathlib import Path

SCHEMA_VERSION = 1
_CHUNK = 1 << 20


def sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as f:
        for chunk in iter(lambda: f.read(_CHUNK), b""):
            digest.update(chunk)
    return digest.hexdigest()


class Checkpoint:
    def __init__(self, context, verb: str, *, resume: bool, options: dict) -> None:
        self.path = (
            context.cache_dir() / f"progress-{verb}-{context.library_key()}.jsonl"
        )
        self.started = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())
        self.reused = 0
        self._known: dict[str, list] = {}
        header = {"schema_version": SCHEMA_VERSION, "verb": verb, "options": options}
        found = self._load(header) if resume else False
        if resume and not found:
            print("Nothing to resume; starting a new pass.", file=sys.stderr)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self._stream = self.path.open("a" if found else "w", encoding="utf-8")
        # A torn last line must not swallow the next record.
        self._write({**header, "started": self.started} if not found else None)

    def _load(self, header: dict) -> bool:
        try:
            lines = self.path.read_text(encoding="utf-8", errors="replace").splitlines()
            first = json.loads(lines[0])
        except OSError, ValueError, IndexError:
            return False
        if not isinstance(first, dict) or first.get("schema_version") != SCHEMA_VERSION:
            return False
        if first.get("options") != header["options"]:
            raise ValueError(
                "the unfinished pass used other options; repeat them, or run "
                "without --resume to start again"
            )
        self.started = first.get("started", self.started)
        for line in lines[1:]:
            try:
                name, size, mtime_ns, value = json.loads(line)
            except ValueError, TypeError:
                continue
            self._known[name] = [size, mtime_ns, value]
        return True

    def _write(self, record) -> None:
        self._stream.write("\n" if record is None else json.dumps(record) + "\n")
        self._stream.flush()

    def get(self, path: Path, measure):
        """The recorded result for this file, or a new one from measure(path)."""
        stat = path.stat()
        known = self._known.get(str(path))
        if known and known[:2] == [stat.st_size, stat.st_mtime_ns]:
            self.reused += 1
            return known[2]
        value = measure(path)
        after = path.stat()
        # A file that changed while it was read is not worth remembering.
        if (after.st_size, after.st_mtime_ns) == (stat.st_size, stat.st_mtime_ns):
            self._write([str(path), stat.st_size, stat.st_mtime_ns, value])
        return value

    def sha256(self, path: Path) -> str:
        return self.get(path, sha256_file)

    def report(self) -> dict:
        return {"pass_started": self.started, "files_reused": self.reused}

    def close(self, *, finished: bool) -> None:
        self._stream.close()
        if finished:
            self.path.unlink(missing_ok=True)
