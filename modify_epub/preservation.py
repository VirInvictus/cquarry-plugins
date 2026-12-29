"""Compare the structure of an edited EPUB with its original.

The transforms never rename a member, so documents, links, and anchors are
compared by name. Text, markup, and image bytes are `bindery verify`'s job.
"""

import posixpath
import re
import xml.etree.ElementTree as ET
import zipfile
from collections import Counter
from html.parser import HTMLParser
from urllib.parse import unquote, urlsplit

JACKET_OPERATIONS = {
    "remove_legacy_jackets",
    "remove_all_jackets",
    "add_replace_jacket",
}
COVER_OPERATIONS = {"remove_broken_covers", "remove_cover", "insert_replace_cover"}
#: Operations that may drop an image nothing in the book still uses.
IMAGE_OPERATIONS = COVER_OPERATIONS | {
    "remove_unused_images",
    "remove_unmanifested_files",
}

_HTML = (".htm", ".html", ".xhtml", ".xht")
_IMAGES = (".jpg", ".jpeg", ".png", ".gif", ".svg", ".webp", ".bmp", ".tif", ".tiff")
_CSS_URL = re.compile(r"url\(\s*['\"]?([^'\")]+)", re.I)
_ENCODING = re.compile(rb"(?:encoding|charset)\s*=\s*['\"]?([A-Za-z0-9._-]+)", re.I)


class _Page(HTMLParser):
    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.links = []
        self.media = []
        self.anchors = set()
        self.has_text = False
        self.is_jacket = False
        self._skip = 0
        self._in_style = False

    def handle_starttag(self, tag, attrs):
        # Namespaced serializations (<xhtml:a>, <svg:image ns0:href=...>)
        # carry the same meaning as their plain forms (#214).
        tag = tag.rpartition(":")[2] or tag
        values = {
            (name.rpartition(":")[2] or name): (value or "") for name, value in attrs
        }
        self.anchors.update(
            value
            for name in ("id", *(("name",) if tag == "a" else ()))
            if (value := values.get(name))
        )
        if tag in ("a", "area") and values.get("href"):
            self.links.append(values["href"])
        elif tag == "content" and values.get("src"):
            self.links.append(values["src"])
        elif tag in ("img", "audio", "source", "embed") and values.get("src"):
            self.media.append(values["src"])
        elif tag == "video":
            self.media += filter(None, (values.get("src"), values.get("poster")))
        elif tag == "object" and values.get("data"):
            self.media.append(values["data"])
        elif tag == "image" and (
            href := values.get("xlink:href") or values.get("href")
        ):
            self.media.append(href)
        elif tag == "meta":
            self.is_jacket |= (
                values.get("name") == "calibre-content"
                and values.get("content") == "jacket"
            )
        elif tag in ("h1", "h2"):
            self.is_jacket |= values.get("class", "").startswith("calibrerescale")
        self.media += _CSS_URL.findall(
            re.sub(r"/\*.*?\*/", " ", values.get("style", ""), flags=re.S)
        )
        self._in_style = tag == "style"
        self._skip += tag in ("head", "script", "style")

    def handle_startendtag(self, tag, attrs):
        self.handle_starttag(tag, attrs)
        self._skip -= tag.rpartition(":")[2] in ("head", "script", "style")
        self._in_style = False

    def handle_endtag(self, tag):
        if tag.rpartition(":")[2] in ("head", "script", "style"):
            self._skip = max(0, self._skip - 1)
            self._in_style = False

    def handle_data(self, data):
        self.has_text |= not self._skip and bool(data.strip())
        # A style body's url() references are real; a script body or a
        # CSS comment mentioning a file is not (#214).
        if self._skip and self._in_style:
            self.media += _CSS_URL.findall(re.sub(r"/\*.*?\*/", " ", data, flags=re.S))


def _decode(raw):
    if raw.startswith((b"\xff\xfe", b"\xfe\xff")):
        return raw.decode("utf-16", "replace")
    declared = _ENCODING.search(raw[:1024])
    try:
        return raw.decode(declared[1].decode("ascii") if declared else "utf-8")
    except LookupError, UnicodeDecodeError:
        return raw.decode("utf-8", "replace")


def _resolve(uri, base):
    """The archive member and fragment an internal reference names."""
    try:
        parts = urlsplit(uri.strip())
    except ValueError:
        return None
    if parts.scheme or parts.netloc:
        return None
    path = unquote(parts.path)
    target = (
        posixpath.normpath(posixpath.join(posixpath.dirname(base), path))
        if path
        else base
    )
    return target, unquote(parts.fragment)


#: Far above any real chapter, stylesheet, or package document.
MAX_MEMBER_BYTES = 32 * 1024 * 1024


def read_member(archive, member) -> bytes:
    """Read one whole member (a name or a ZipInfo). zipfile never returns
    more than the declared size, so refusing on that bounds the read (#214)."""
    info = archive.getinfo(member) if isinstance(member, str) else member
    if info.file_size > MAX_MEMBER_BYTES:
        raise ValueError(
            f"{member if isinstance(member, str) else member.filename} expands to "
            f"{info.file_size:,} bytes (limit {MAX_MEMBER_BYTES:,})"
        )
    return archive.read(info)


class _Book:
    def __init__(self, path):
        self.pages = {}
        self.styles = {}
        with zipfile.ZipFile(path) as archive:
            self.names = {posixpath.normpath(name) for name in archive.namelist()}
            for member in archive.namelist():
                name = posixpath.normpath(member)
                lower = name.lower()
                if lower.endswith((*_HTML, ".ncx")):
                    page = _Page()
                    page.feed(_decode(read_member(archive, member)))
                    page.close()
                    self.pages[name] = page
                elif lower.endswith(".css"):
                    self.styles[name] = _CSS_URL.findall(
                        _decode(read_member(archive, member))
                    )
            self.manifest = self._manifest(archive)

    @staticmethod
    def _manifest(archive):
        names = set()
        try:
            container = ET.fromstring(read_member(archive, "META-INF/container.xml"))
            for package in container.iterfind(".//{*}rootfile"):
                opf = posixpath.normpath(unquote(package.get("full-path", "")))
                for item in ET.fromstring(read_member(archive, opf)).iterfind(
                    "./{*}manifest/{*}item"
                ):
                    if resolved := _resolve(item.get("href", ""), opf):
                        names.add(resolved[0])
        except KeyError, ET.ParseError:
            return None
        return names

    def links(self, name):
        page = self.pages[name]
        return Counter(filter(None, (_resolve(uri, name) for uri in page.links)))

    def images(self, name):
        """Images a page or stylesheet shows, each present in the archive."""
        uris = self.pages[name].media if name in self.pages else self.styles[name]
        found = (_resolve(uri, name) for uri in uris)
        return {
            item[0]
            for item in found
            if item and item[0] in self.names and item[0].lower().endswith(_IMAGES)
        }


def compare_structure(original, candidate, options):
    """Report documents, links, anchors, and images the edit took away.

    ``jackets`` names the jacket pages an enabled operation may rewrite.
    Each loss is ``expected`` when an enabled operation removes it by design
    or when the original was already broken there. Any other loss should hold
    the edit."""
    enabled = {name for name, value in options.items() if value}
    before, after = _Book(original), _Book(candidate)
    losses = []

    def record(kind, source, target, reason):
        losses.append(
            {"kind": kind, "source": source, "target": target, "expected": reason}
        )

    def by_design(name):
        page = before.pages[name]
        if page.is_jacket and enabled & JACKET_OPERATIONS:
            return "jacket"
        if not page.has_text and enabled & COVER_OPERATIONS:
            return "cover page"
        if (
            "remove_unmanifested_files" in enabled
            and before.manifest is not None
            and name not in before.manifest
        ):
            return "unmanifested document"
        return None

    removed = {}
    for name in sorted(before.pages.keys() - after.pages.keys()):
        removed[name] = by_design(name)
        record("document", name, None, removed[name])

    kept = sorted(before.pages.keys() & after.pages.keys())
    for name in kept:
        replaced = by_design(name)
        remaining = after.links(name)
        for (target, fragment), count in sorted(before.links(name).items()):
            address = f"{target}#{fragment}" if fragment else target
            # A link left pointing at a file the edit removed is lost too.
            dangling = target in before.names and target not in after.names
            if dangling or remaining[target, fragment] < count:
                record(
                    "link",
                    name,
                    address,
                    replaced
                    or (
                        "broken in the original" if target not in before.names else None
                    )
                    or removed.get(target),
                )
            elif (
                fragment
                and target in after.pages
                and target in before.pages
                and fragment in before.pages[target].anchors
                and fragment not in after.pages[target].anchors
            ):
                record("anchor", name, address, by_design(target))

    for name in [*kept, *sorted(before.styles.keys() & after.styles.keys())]:
        shown = after.images(name)
        for image in sorted(before.images(name) - shown):
            record(
                "image", name, image, by_design(name) if name in before.pages else None
            )

    return {
        "documents": len(before.pages),
        "links": sum(sum(before.links(name).values()) for name in before.pages),
        "losses": losses,
        "jackets": {
            name
            for book in (before, after)
            for name, page in book.pages.items()
            if page.is_jacket and enabled & JACKET_OPERATIONS
        },
    }
