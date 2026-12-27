"""Count Pages calculations executed by calibre-debug in a scratch process."""

import hashlib
import json
import sys
import zipfile
from pathlib import Path
from types import ModuleType


def main():

    namespace = "calibre_plugins.count_pages"
    package = ModuleType(namespace)
    package.__path__ = [str(Path(__file__).resolve().parent / "_calibre_vendor")]
    sys.modules[namespace] = package

    from calibre_plugins.count_pages import statistics

    request = json.loads(Path(sys.argv[1]).read_text(encoding="utf-8"))
    results = measure_batch(statistics, request)
    Path(sys.argv[2]).write_text(json.dumps(results), encoding="utf-8")


_READABILITY = frozenset(("ease", "grade", "fog"))


def _readability_analyzer(statistics, path):
    model = Path(path)
    if model.suffix.lower() == ".zip":
        with (
            zipfile.ZipFile(model) as archive,
            archive.open("nltk_lite/english.pickle") as stream,
        ):
            payload = stream.read(500_000)
    else:
        with model.open("rb") as stream:
            payload = stream.read(500_000)
    # Only the exact published upstream model may reach the pickle loader.
    expected = "155daf6d1f5442bafdaf95b55476bfa92ec3fed72f244350c1a2437412003e84"
    if hashlib.sha256(payload).hexdigest() != expected:
        raise ValueError("expected the pinned Count Pages 1.15.3 English model")
    return statistics.TextAnalyzer(payload)


def measure_batch(statistics, request):
    results = []
    analyzer = None
    model_error = None
    for job in request["jobs"]:
        try:
            if job["format"] not in ("CBR", "CBZ") and _READABILITY.intersection(
                job["metrics"]
            ):
                if analyzer is None and model_error is None:
                    try:
                        analyzer = _readability_analyzer(statistics, request["model"])
                    except Exception as exc:
                        model_error = str(exc) or type(exc).__name__
                if model_error is not None:
                    results.append({"error": model_error})
                    continue
            results.append({"metrics": measure(statistics, request, job, analyzer)})
        except Exception as exc:
            results.append({"error": str(exc) or type(exc).__name__})
    return results


def measure(statistics, request, job, analyzer):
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
            if _READABILITY.intersection(metrics):
                iterator, analysis = statistics.get_text_analysis(
                    iterator, path, analyzer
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
