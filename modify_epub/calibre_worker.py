"""Apply the upstream Modify EPUB transforms to a caller-owned scratch copy."""

import json
import sys
from datetime import datetime
from pathlib import Path
from types import ModuleType


def main():
    from calibre.ebooks.metadata.book.base import Metadata
    from calibre.ebooks.metadata.meta import get_metadata
    from calibre.ebooks.metadata.opf2 import metadata_to_opf
    from calibre.utils.logging import Log

    namespace = "calibre_plugins.modify_epub"
    package = ModuleType(namespace)
    package.__path__ = [str(Path(__file__).resolve().parent / "_calibre_vendor")]
    sys.modules[namespace] = package

    from calibre.ebooks.conversion import config
    from calibre_plugins.modify_epub.modify import BookModifier

    class TransformLog(Log):
        def exception(self, *parts, **kwargs):
            raise RuntimeError(" ".join(map(str, parts)).strip())

    request = json.loads(Path(sys.argv[1]).read_text(encoding="utf-8"))
    book = request["book"]
    if book is None:
        with open(request["epub"], "rb") as source:
            metadata = get_metadata(source, "epub")
    else:
        metadata = Metadata(book["title"], book["authors"])
        for field in (
            "author_sort",
            "title_sort",
            "comments",
            "tags",
            "publisher",
            "languages",
            "series",
            "series_index",
            "identifiers",
            "rating",
            "uuid",
        ):
            value = book.get(field)
            if value is not None:
                setattr(metadata, field, value)
        if book.get("pubdate"):
            metadata.pubdate = datetime.fromisoformat(book["pubdate"])
        if book.get("timestamp"):
            metadata.timestamp = datetime.fromisoformat(book["timestamp"])

    for label, column in request["custom"].items():
        if column["datatype"] == "datetime" and column["#value#"]:
            column["#value#"] = datetime.fromisoformat(column["#value#"])
        if column["datatype"] == "rating" and column["#value#"]:
            # A custom rating column holds stars; set_user_metadata wants
            # the catalogue's doubled scale (#214).
            column["#value#"] = float(column["#value#"]) * 2
        metadata.set_user_metadata(label, column)

    overrides = request["conversion"]
    if overrides:
        load_defaults = config.load_defaults

        def load_with_overrides(profile):
            return {**load_defaults(profile), **overrides.get(profile, {})}

        config.load_defaults = load_with_overrides

    epub = request["epub"]
    opf = Path(epub).with_suffix(".opf")
    opf.write_bytes(metadata_to_opf(metadata))
    changed = BookModifier(TransformLog()).process_book(
        metadata.title, epub, str(opf), request["cover"], request["options"]
    )
    Path(sys.argv[2]).write_text(
        json.dumps({"changed": bool(changed)}), encoding="utf-8"
    )


if __name__ == "__main__":
    main()
