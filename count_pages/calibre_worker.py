"""Count Pages calculations executed by calibre-debug in a scratch process."""

import json
import sys
from pathlib import Path
from types import ModuleType


def main():

    namespace = "calibre_plugins.count_pages"
    package = ModuleType(namespace)
    package.__path__ = [str(Path(__file__).resolve().parent / "_calibre_vendor")]
    sys.modules[namespace] = package

    from calibre_plugins.count_pages import statistics

    request = json.loads(Path(sys.argv[1]).read_text(encoding="utf-8"))
    results = []
    for job in request["jobs"]:
        try:
            results.append({"metrics": measure(statistics, request, job)})
        except Exception as exc:
            results.append({"error": str(exc) or type(exc).__name__})
    Path(sys.argv[2]).write_text(json.dumps(results), encoding="utf-8")


def measure(statistics, request, job):
    path = job["path"]
    fmt = job["format"]
    metrics = job["metrics"]
    result = {}
    iterator = None
    try:
        if "pages" in metrics:
            if fmt == "PDF":
                result["pages"] = statistics.get_pdf_page_count(path)
            elif fmt == "CBR":
                result["pages"] = statistics.get_cbr_page_count(path)
            elif fmt == "CBZ":
                result["pages"] = statistics.get_cbz_page_count(path)
            else:
                iterator, result["pages"] = statistics.get_page_count(
                    iterator, path, request["algorithm"], request["chars"]
                )
        if fmt not in ("CBR", "CBZ"):
            if "words" in metrics:
                iterator, result["words"] = statistics.get_word_count(
                    iterator, path, request["icu"]
                )
            if set(metrics) & {"ease", "grade", "fog"}:
                import hashlib
                import zipfile

                model = Path(request["model"])
                if model.suffix.lower() == ".zip":
                    with zipfile.ZipFile(model) as archive:
                        with archive.open("nltk_lite/english.pickle") as stream:
                            payload = stream.read(500_000)
                else:
                    with model.open("rb") as stream:
                        payload = stream.read(500_000)
                # Only the exact published upstream model may reach the
                # legacy tokenizer's pickle loader. Never unpickle user data.
                expected = (
                    "155daf6d1f5442bafdaf95b55476bfa92ec3fed72f244350c1a2437412003e84"
                )
                if hashlib.sha256(payload).hexdigest() != expected:
                    raise ValueError(
                        "expected the pinned Count Pages 1.15.3 English model"
                    )
                iterator, analysis = statistics.get_text_analysis(
                    iterator, path, payload
                )
                if "ease" in metrics:
                    result["ease"] = statistics.get_flesch_reading_ease(
                        analysis, iterator.opf.language
                    )
                if "grade" in metrics:
                    result["grade"] = statistics.get_flesch_kincaid_grade_level(
                        analysis
                    )
                if "fog" in metrics:
                    result["fog"] = statistics.get_gunning_fog_index(analysis)
    finally:
        if iterator is not None:
            iterator.__exit__()
    return result


if __name__ == "__main__":
    main()
