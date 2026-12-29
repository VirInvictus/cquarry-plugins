"""Scale covers with Calibre's Qt. Runs under calibre-debug, never in the host."""

import json
import sys

from qt.core import QBuffer, QByteArray, QImage, QIODevice, Qt


def _resize(job, quality):
    image = QImage()
    with open(job["source"], "rb") as stream:
        if not image.loadFromData(stream.read()):
            return {"error": "Qt could not decode the cover"}
    if image.hasAlphaChannel():
        # Upstream's QPixmap premultiplies, which turns transparency black.
        image = image.convertToFormat(QImage.Format.Format_ARGB32_Premultiplied)
    image = image.scaled(
        job["width"],
        job["height"],
        Qt.AspectRatioMode.IgnoreAspectRatio,
        Qt.TransformationMode.SmoothTransformation,
    )
    # Qt records the screen's density. Use 96 DPI whatever the machine has.
    image.setDotsPerMeterX(3780)
    image.setDotsPerMeterY(3780)
    data = QByteArray()
    buffer = QBuffer(data)
    buffer.open(QIODevice.OpenModeFlag.WriteOnly)
    if not image.save(buffer, "JPEG", quality=quality):
        return {"error": "Qt could not encode the resized cover"}
    with open(job["output"], "wb") as stream:
        stream.write(bytes(data.data()))
    return {}


def main():
    request, response = sys.argv[-2:]
    with open(request, encoding="utf-8") as stream:
        payload = json.load(stream)
    results = []
    for job in payload["jobs"]:
        try:
            results.append(_resize(job, payload["quality"]))
        except Exception as exc:
            results.append({"error": str(exc) or type(exc).__name__})
    with open(response, "w", encoding="utf-8") as stream:
        json.dump(results, stream)


main()
