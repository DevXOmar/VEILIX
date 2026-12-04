"""Evaluate pinned upstream text locally and save only aggregate span statistics."""

import argparse
import itertools
import json
from collections import Counter
from pathlib import Path

from datasets import load_dataset

from veilix.entities import LABELS, detect_entities

SOURCES = {
    "maskflow-ai/indiapii-bench": ("train", "text", "entities", 2000),
    "ai4privacy/pii-masking-openpii-1.5m": ("validation", "source_text", "privacy_mask", 500),
}
MAPPING = {
    "MOBILE": "PHONE",
    "MOBILE_NUMBER": "PHONE",
    "INDIAN_MOBILE": "PHONE",
    "PHONE_NUMBER": "PHONE",
    "TELEPHONENUM": "PHONE",
    "CREDITCARDNUMBER": "CARD",
    "CREDIT_CARD": "CARD",
    "UPI_VPA": "UPI",
    "VPA": "UPI",
    "AADHAAR_NUMBER": "AADHAAR",
    "PAN_NUMBER": "PAN",
    "IFSC_CODE": "IFSC",
    "EMAIL_ADDRESS": "EMAIL",
}


def measures(tp: int, fp: int, fn: int) -> dict:
    return {
        "tp": tp,
        "fp": fp,
        "fn": fn,
        "precision": round(tp / (tp + fp), 6) if tp + fp else 0.0,
        "recall": round(tp / (tp + fn), 6) if tp + fn else 0.0,
        "f1": round(2 * tp / (2 * tp + fp + fn), 6) if 2 * tp + fp + fn else 0.0,
    }


def evaluate(dataset: str, revision: str) -> dict:
    split, text_field, annotation_field, cap = SOURCES[dataset]
    stream = load_dataset(dataset, split=split, revision=revision, streaming=True, token=False)
    all_counts = Counter()
    supported = Counter()
    count = 0
    observed_labels = Counter()
    for row in itertools.islice(iter(stream), cap):
        count += 1
        labels = set()
        for item in row[annotation_field]:
            label = item["label"].upper().replace("-", "_")
            observed_labels[label] += 1
            if label.startswith(("NEGATIVE", "NON_PII")) or item.get("value_class") in {
                "negative",
                "hard_negative",
            }:
                continue
            labels.add((item["start"], item["end"], MAPPING.get(label, label)))
        predicted = detect_entities(row[text_field])
        known = {span for span in labels if span[2] in LABELS.values()}
        all_counts.update(
            tp=len(predicted & labels), fp=len(predicted - labels), fn=len(labels - predicted)
        )
        supported.update(
            tp=len(predicted & known), fp=len(predicted - known), fn=len(known - predicted)
        )
    return {
        "source": dataset,
        "revision": revision,
        "split": split,
        "sample_rule": "first documents in pinned upstream split",
        "documents": count,
        "all_classes_exact_span_micro": measures(**dict(all_counts)),
        "supported_classes_exact_span_micro": measures(**dict(supported)),
        "observed_labels": dict(sorted(observed_labels.items())),
    }


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--inventory", type=Path, default=Path("docs/bankbench/sources.json"))
    parser.add_argument("--output", type=Path, default=Path("docs/results-entities.json"))
    args = parser.parse_args()
    inventory = {item["id"]: item for item in json.loads(args.inventory.read_text())["sources"]}
    results = []
    for dataset in SOURCES:
        revision = inventory[dataset]["revision"]
        try:
            results.append(evaluate(dataset, revision))
            print(dataset, results[-1]["documents"], "documents evaluated", flush=True)
        except Exception as error:
            results.append({"source": dataset, "revision": revision, "error": type(error).__name__})
            print(dataset, type(error).__name__, flush=True)
    args.output.write_text(json.dumps(results, indent=2, ensure_ascii=False) + "\n")


if __name__ == "__main__":
    main()
