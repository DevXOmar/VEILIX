from collections import Counter, defaultdict

from veilix.er.spans import Prediction


def counts(tp: int, fp: int, fn: int) -> dict:
    return {
        "tp": tp,
        "fp": fp,
        "fn": fn,
        "support": tp + fn,
        "precision": tp / max(1, tp + fp),
        "recall": tp / max(1, tp + fn),
        "f1": 2 * tp / max(1, 2 * tp + fp + fn),
        "fnr": fn / max(1, tp + fn),
    }


def evaluate(documents, predictions, threshold: float, baseline=None) -> dict:
    by_class = defaultdict(Counter)
    languages = defaultdict(Counter)
    totals: Counter = Counter()
    boundary = hard_negatives = negative_documents = 0
    calibration = [Counter() for _ in range(10)]
    for doc, found in zip(documents, predictions, strict=True):
        gold = {(e["start"], e["end"], e["label"]) for e in doc["entities"]}
        proposed = {(a.start, a.end, a.label) for a in found if a.confidence >= threshold}
        if baseline:
            rules = baseline(doc["text"])
            proposed = rules | {
                span
                for span in proposed
                if not any(span[0] < end and span[1] > start for start, end, _ in rules)
            }
        for source, key in (
            (gold & proposed, "tp"),
            (proposed - gold, "fp"),
            (gold - proposed, "fn"),
        ):
            totals[key] += len(source)
            languages[doc["language"]][key] += len(source)
            for _, _, label in source:
                by_class[label][key] += 1
        boundary += sum(
            any(a < y and x < b and label == other for x, y, other in gold)
            for a, b, label in proposed - gold
        )
        if not gold:
            negative_documents += 1
            hard_negatives += bool(proposed)
        for item in found:
            bucket = calibration[min(9, int(item.confidence * 10))]
            bucket["count"] += 1
            bucket["confidence"] += item.confidence
            bucket["correct"] += (item.start, item.end, item.label) in gold
    classes = {
        label: counts(**{k: c[k] for k in ("tp", "fp", "fn")})
        for label, c in sorted(by_class.items())
    }
    return {
        "micro": counts(**{k: totals[k] for k in ("tp", "fp", "fn")}),
        "macro": {
            key: sum(c[key] for c in classes.values()) / max(1, len(classes))
            for key in ("precision", "recall", "f1")
        },
        "classes": classes,
        "languages": {
            lang: counts(**{k: c[k] for k in ("tp", "fp", "fn")}) for lang, c in languages.items()
        },
        "boundary_errors": boundary,
        "negative_documents": negative_documents,
        "negative_documents_flagged": hard_negatives,
        "span_confidence_bins": [dict(c) for c in calibration],
    }


def choose_threshold(
    documents: list[dict], predictions: list[list[Prediction]]
) -> tuple[float, dict]:
    choices = [
        (threshold, evaluate(documents, predictions, threshold))
        for threshold in (0.5, 0.65, 0.8, 0.9)
    ]
    return max(choices, key=lambda pair: (pair[1]["micro"]["f1"], pair[1]["micro"]["recall"]))
