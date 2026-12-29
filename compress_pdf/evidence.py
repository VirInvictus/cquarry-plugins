"""Evidence that a compressed PDF still shows and links what its source did.

Pages are compared as low-resolution renders, so ordinary recompression noise
averages out while a missing picture or a moved page does not. Structure comes
from Poppler plus a small object reader for what Poppler cannot list."""

import html
import mmap
import re
import subprocess
import unicodedata
import zlib
from collections import Counter
from pathlib import Path

# The long side of a comparison render and of the tiles averaged over it, in
# pixels. Clean Ghostscript output measured under 5% in its worst tile, and a
# lost picture far above DIFFERENCE_LIMIT.
RENDER_SIDE = 384
TILE = 24
RENDER_BATCH = 10
DIFFERENCE_LIMIT = 10.0
# Pages closer to their source than this on average are never called moved.
MOVED_FLOOR = 0.5
MOVED_PREFILTER_TOLERANCE = 5.0
# How much closer another source page must be, besides matching within
# DIFFERENCE_LIMIT. Losing a picture also leaves a page closer to its neighbours.
MOVED_RATIO = 4
SHINGLE = 16
_OBJECT_STREAM_LIMIT = 64 * 1024 * 1024
# A popup only belongs to another annotation, and forms are refused earlier.
_IGNORED_ANNOTATIONS = {"Popup", "Widget"}


class Unavailable(Exception):
    """This evidence could not be gathered."""


def _squash(text: str) -> str:
    return "".join(unicodedata.normalize("NFKC", text).split())


def changed_text_pages(original: list[str], candidate: list[str]) -> list[int]:
    """Pages whose text is mostly not the text the original page had. Spacing
    and ligatures are ignored, because rewriting fonts changes both."""
    changed = []
    for number, (before, after) in enumerate(zip(original, candidate), 1):
        before, after = _squash(before), _squash(after)
        if len(before) < SHINGLE:
            same = not before or before in after
        else:
            wanted = {before[i : i + SHINGLE] for i in range(len(before) - SHINGLE + 1)}
            found = {after[i : i + SHINGLE] for i in range(len(after) - SHINGLE + 1)}
            same = len(wanted & found) * 2 >= len(wanted)
        if not same:
            changed.append(number)
    return changed


def _output(probe, tool, path, *options) -> str:
    result = probe(tool, path, *options)
    if result is None or result.returncode:
        raise Unavailable(f"{tool} missing or failed")
    return result.stdout


def page_shapes(probe, path: Path, pages: int) -> list[tuple[float, float]]:
    """Each page's displayed width and height in points, rotation applied."""
    text = _output(probe, "pdfinfo", path, "-f", "1", "-l", str(pages))
    sizes = re.findall(r"^Page +\d+ size: +([\d.]+) x ([\d.]+) pts", text, re.M)
    turns = re.findall(r"^Page +\d+ rot: +(\d+)", text, re.M)
    if len(sizes) != pages or len(turns) != pages:
        raise Unavailable("pdfinfo did not list every page size")
    return [
        (float(h), float(w)) if int(turn) % 180 else (float(w), float(h))
        for (w, h), turn in zip(sizes, turns)
    ]


def _render(executable, path: Path, first: int, last: int, timeout: int):
    try:
        result = subprocess.run(
            [
                executable,
                "-f",
                str(first),
                "-l",
                str(last),
                "-cropbox",
                "-scale-to",
                str(RENDER_SIDE),
                str(path),
            ],
            capture_output=True,
            check=False,
            timeout=timeout,
        )
    except (OSError, subprocess.SubprocessError) as exc:
        raise Unavailable("pdftoppm failed") from exc
    if result.returncode:
        raise Unavailable("pdftoppm failed")
    images, data, at = [], result.stdout, 0
    while at < len(data):
        header = re.compile(rb"P6\s+(\d+)\s+(\d+)\s+255\s").match(data, at)
        if not header:
            raise Unavailable("pdftoppm output was not understood")
        width, height = int(header[1]), int(header[2])
        if width <= 0 or height <= 0:
            raise Unavailable("pdftoppm rendered a zero-sized page")
        end = header.end() + width * height * 3
        images.append((width, height, data[header.end() : end]))
        at = end
    if len(images) != last - first + 1 or at != len(data):
        raise Unavailable("pdftoppm did not render every page")
    return images


def _fingerprint(image) -> tuple[int, int, list[float]]:
    """The mean of each colour in each tile, as a percentage. Averages keep
    lost content and ignore the edge noise that recompression adds."""
    width, height, data = image
    columns, rows = max(1, round(width / TILE)), max(1, round(height / TILE))
    means = []
    for row in range(rows):
        top, bottom = row * height // rows, (row + 1) * height // rows
        lines = [data[y * width * 3 : (y + 1) * width * 3] for y in range(top, bottom)]
        for column in range(columns):
            left = column * width // columns * 3
            right = (column + 1) * width // columns * 3
            area = (right - left) // 3 * (bottom - top) * 2.55
            for colour in range(3):
                total = sum(sum(line[left + colour : right : 3]) for line in lines)
                means.append(total / area)
    return columns, rows, means


def _distance(before, after) -> tuple[float, float]:
    """The worst and the average tile difference between two pages."""
    if before[:2] != after[:2]:
        return 100.0, 100.0
    gaps = [abs(a - b) for a, b in zip(before[2], after[2])]
    return max(gaps), sum(gaps) / len(gaps)


def compare_renders(executable, original, candidate, pages, timeout):
    """Each page's worst tile difference, and the pages that look more like
    another source page than their own."""
    if not executable:
        raise Unavailable("pdftoppm missing")
    before, after = [], []
    for first in range(1, pages + 1, RENDER_BATCH):
        last = min(first + RENDER_BATCH - 1, pages)
        for path, prints in ((original, before), (candidate, after)):
            images = _render(executable, path, first, last, timeout)
            prints += [_fingerprint(image) for image in images]
    differences, moved = {}, []
    # A swapped page matches its twin almost exactly, so a coarse global
    # mean gates the expensive comparison: large PDFs stay linear in the
    # common case, and genuine swaps still pair up (#216).
    coarse = [sum(fingerprint[2]) / len(fingerprint[2]) for fingerprint in before]
    for number, (source, result) in enumerate(zip(before, after), 1):
        differences[number], average = _distance(source, result)
        if average <= MOVED_FLOOR:
            continue
        result_mean = sum(result[2]) / len(result[2])
        for other, other_mean in zip(before, coarse):
            if abs(other_mean - result_mean) > MOVED_PREFILTER_TOLERANCE:
                continue
            other_worst, other_average = _distance(other, result)
            if (
                other_worst <= DIFFERENCE_LIMIT
                and other_average * MOVED_RATIO < average
            ):
                moved.append(number)
                break
    return differences, moved


def lowest_image_ppi(probe, path: Path) -> dict[int, int]:
    """The lowest effective resolution among each page's images."""
    lowest: dict[int, int] = {}
    for line in _output(probe, "pdfimages", path, "-list").splitlines()[2:]:
        columns = line.split()
        if len(columns) < 14 or columns[2] != "image":
            continue
        try:
            page, ppi = int(columns[0]), min(int(columns[-4]), int(columns[-3]))
        except ValueError:
            raise Unavailable("pdfimages output was not understood") from None
        lowest[page] = min(ppi, lowest.get(page, ppi))
    return lowest


def _bookmarks(probe, path: Path) -> list[tuple[str, str]]:
    text = _output(probe, "pdftohtml", path, "-xml", "-i", "-stdout", "-l", "1")
    return [
        (" ".join(html.unescape(title).split()), page)
        for page, title in re.findall(
            r'<item(?: page="(\d+)")?>(.*?)</item>', text, re.S
        )
    ]


def _web_links(probe, path: Path) -> Counter:
    text = _output(probe, "pdfinfo", path, "-url")
    return Counter(
        (int(page), url)
        for page, url in re.findall(r"^ *(\d+)  \S+ +(\S.*)$", text, re.M)
    )


_OBJECT = re.compile(rb"(?<!\d)(\d+)\s+(\d+)\s+obj\b")
_BODY_END = re.compile(rb">>\s*stream\r?\n|\bendobj\b")


def _objects(data) -> tuple[dict[int, bytes], int]:
    """Every object's dictionary text and the catalog's number. Later
    definitions win, as they do in an incrementally saved file."""
    objects: dict[int, bytes] = {}
    root = None
    at = 0
    while found := _OBJECT.search(data, at):
        for trailer in re.finditer(
            rb"/Root\s+(\d+)\s+\d+\s+R", data[at : found.start()]
        ):
            root = int(trailer[1])
        end = _BODY_END.search(data, found.end())
        if not end:
            raise Unavailable("the PDF objects could not be read")
        if end[0] == b"endobj":
            objects[int(found[1])] = data[found.end() : end.start()]
            at = end.end()
            continue
        body = data[found.end() : end.start()] + b">>"
        objects[int(found[1])] = body
        at = data.find(b"endstream", end.end())
        if at < 0:
            raise Unavailable("the PDF objects could not be read")
        if re.search(rb"/Type\s*/XRef\b", body):
            if named := re.search(rb"/Root\s+(\d+)\s+\d+\s+R", body):
                root = int(named[1])
        elif re.search(rb"/Type\s*/ObjStm\b", body):
            objects.update(_packed_objects(body, data[end.end() : at]))
    for trailer in re.finditer(rb"/Root\s+(\d+)\s+\d+\s+R", data[at:]):
        root = int(trailer[1])
    if root not in objects:
        raise Unavailable("the PDF catalog could not be read")
    return objects, root


def _packed_objects(body: bytes, raw: bytes) -> dict[int, bytes]:
    count = re.search(rb"/N\s+(\d+)", body)
    first = re.search(rb"/First\s+(\d+)", body)
    if not count or not first or not re.search(rb"/Filter\s*\[?\s*/FlateDecode", body):
        raise Unavailable("the PDF object streams could not be read")
    try:
        text = zlib.decompressobj().decompress(raw, _OBJECT_STREAM_LIMIT)
        header = [int(n) for n in text[: int(first[1])].split()[: int(count[1]) * 2]]
    except (zlib.error, ValueError) as exc:
        raise Unavailable("the PDF object streams could not be read") from exc
    numbers, starts = header[::2], [int(first[1]) + n for n in header[1::2]]
    return {
        number: text[start:end]
        for number, start, end in zip(numbers, starts, [*starts[1:], len(text)])
    }


def _array(body: bytes, key: bytes, objects) -> bytes:
    """The text of the array at key, followed through one reference."""
    if found := re.search(key + rb"\s+(\d+)\s+\d+\s+R", body):
        body = objects.get(int(found[1]), b"")
        start = body.find(b"[")
    else:
        found = re.search(key + rb"\s*\[", body)
        start = found.end() - 1 if found else -1
    if start < 0:
        return b""
    depth = 0
    in_string = False
    string_parens = 0
    # A literal string's brackets and parens are data, not structure: a
    # /Contents (see ] note) must not truncate the array (#216). Nested
    # unescaped parens are legal inside a string (spec 7.3.4.3).
    for mark in re.finditer(rb"\\.|[()\[\]]", body[start:], re.S):
        token = mark[0]
        if in_string:
            if token.startswith(b"\\"):
                pass
            elif token == b"(":
                string_parens += 1
            elif token == b")":
                if string_parens:
                    string_parens -= 1
                else:
                    in_string = False
            continue
        if token.startswith(b"\\"):
            continue
        if token == b"(":
            in_string = True
        elif token == b"[":
            depth += 1
        elif token == b"]":
            depth -= 1
            if depth == 0:
                return body[start + 1 : start + mark.start()]
    raise Unavailable("the PDF arrays could not be read")


def _top_level(text: bytes) -> bytes:
    """The array text with inline dictionary bodies and literal strings
    blanked, so reference scans see only the top level."""
    out = bytearray()
    at = 0
    dict_depth = 0
    in_string = False
    string_parens = 0
    for mark in re.finditer(rb"\\.|[()<>\[\]]", text, re.S):
        start, end = mark.span()
        token = mark[0]
        if dict_depth == 0 and not in_string:
            out += text[at:start]
        at = end
        if in_string:
            if not token.startswith(b"\\"):
                if token == b"(":
                    string_parens += 1
                elif token == b")":
                    if string_parens:
                        string_parens -= 1
                    else:
                        in_string = False
            out += token
            continue
        if token.startswith(b"\\"):
            out += token
        elif token == b"(":
            in_string = True
            out += token
        elif token == b"<" and text[end : end + 1] == b"<":
            dict_depth += 1
            out += b"<<"
            at = end + 1
        elif token == b">" and text[end : end + 1] == b">":
            dict_depth = max(0, dict_depth - 1)
            out += b">>"
            at = end + 1
        elif dict_depth > 0:
            out += b" "
        else:
            out += token
    if dict_depth == 0 and not in_string:
        out += text[at:]
    return bytes(out)


def _annotations_and_layers(path: Path, pages: int) -> tuple[Counter, int]:
    """Annotation counts by kind over the page tree, and the layer count."""
    with (
        path.open("rb") as stream,
        mmap.mmap(stream.fileno(), 0, access=mmap.ACCESS_READ) as data,
    ):
        objects, root = _objects(data)
    catalog = objects[root]
    tree = re.search(rb"/Pages\s+(\d+)\s+\d+\s+R", catalog)
    waiting, seen, leaves = [int(tree[1])] if tree else [], set(), []
    while waiting:
        number = waiting.pop()
        if number in seen or number not in objects:
            continue
        seen.add(number)
        node = objects[number]
        if re.search(rb"/Kids\b", node):
            kids = _array(node, rb"/Kids", objects)
            waiting += [int(n) for n in re.findall(rb"(\d+)\s+\d+\s+R", kids)]
        else:
            leaves.append(node)
    if len(leaves) != pages:
        raise Unavailable("the PDF page tree could not be read")
    kinds: Counter = Counter()
    for leaf in leaves:
        text = _array(leaf, rb"/Annots", objects)
        # A mixed array holds inline dictionaries and indirect refs; both
        # count. The indirect refs are read at the array's top level only:
        # a /Parent-style ref inside an inline dict is that dict's own
        # structure, not another entry (#216).
        subtypes = re.findall(rb"/Subtype\s*/([A-Za-z0-9]+)", text)
        for number in re.findall(rb"(\d+)\s+\d+\s+R", _top_level(text)):
            subtypes += re.findall(
                rb"/Subtype\s*/([A-Za-z0-9]+)", objects.get(int(number), b"")
            )
        kinds.update(kind.decode("ascii") for kind in subtypes)
    for kind in _IGNORED_ANNOTATIONS:
        kinds.pop(kind, None)
    layers = catalog
    if found := re.search(rb"/OCProperties\s+(\d+)\s+\d+\s+R", catalog):
        layers = objects.get(int(found[1]), b"")
    return kinds, len(re.findall(rb"\d+\s+\d+\s+R", _array(layers, rb"/OCGs", objects)))


def compare_structure(probe, original: Path, candidate: Path, pages: int) -> dict:
    """What the candidate lost, and what could not be checked."""
    lost: list[str] = []
    unchecked: list[str] = []

    def bookmarks():
        before, after = _bookmarks(probe, original), _bookmarks(probe, candidate)
        gone = Counter(t for t, _ in before) - Counter(t for t, _ in after)
        if gone:
            lost.append(f"{gone.total()} of {len(before)} bookmark(s)")
        elif Counter(before) - Counter(after):
            moved = (Counter(before) - Counter(after)).total()
            lost.append(f"the target page of {moved} bookmark(s)")

    def web_links():
        before = _web_links(probe, original)
        if gone := (before - _web_links(probe, candidate)).total():
            lost.append(f"{gone} of {before.total()} web link(s)")

    def annotations():
        before, layers = _annotations_and_layers(original, pages)
        after, kept = _annotations_and_layers(candidate, pages)
        for kind, gone in sorted((before - after).items()):
            lost.append(f"{gone} of {before[kind]} {kind} annotation(s)")
        if kept < layers:
            lost.append(f"{layers - kept} of {layers} layer(s)")

    for name, check in (
        ("bookmarks", bookmarks),
        ("web links", web_links),
        ("annotations and layers", annotations),
    ):
        try:
            check()
        except (Unavailable, ValueError, OSError) as exc:
            unchecked.append(f"{name} ({exc})")
    return {"lost": lost, "not_checked": unchecked}
