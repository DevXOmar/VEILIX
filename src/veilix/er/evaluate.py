"""Evaluate a local checkpoint with aggregate-only, paired exact-span metrics."""

import argparse
import itertools
import json
import platform
import resource
import sys
from importlib import import_module
from pathlib import Path
from time import perf_counter

import pyarrow.parquet as pq
from datasets import load_dataset

from veilix.entities import LABELS, detect_entities
from veilix.er.metrics import evaluate
from veilix.er.runtime import LocalRecognizer, predict_windows
from veilix.er.spans import SEMANTICS

EXTERNAL = (
    (
        "maskflow-ai/indiapii-bench",
        "eca9abbc42000198d8ad32c450b3e34a0d4b4171",
        "train",
        "text",
        "entities",
        2000,
    ),
    (
        "ai4privacy/pii-masking-openpii-1.5m",
        "a785eb528e28be2693c3718a27e066970de5dadb",
        "validation",
        "source_text",
        "privacy_mask",
        500,
    ),
)
ALIASES = {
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
# Keep ambiguous dates, currencies, generic account strings and address fragments distinct.
CONTEXT_ALIASES = {
    "AADHAAR_MASKED": "AADHAAR",
    "BANK_ACCOUNT_IN": "BANK_ACCOUNT",
    "INDIAN_ADDRESS": "ADDRESS",
    "GIVENNAME": "PERSON_NAME",
    "SURNAME": "PERSON_NAME",
}
COMMON = set(LABELS.values()) & set(SEMANTICS)
EXPANDED = set(LABELS.values()) | set(SEMANTICS)


def external_documents(source, revision, split, text_field, annotation_field, limit):
    stream = load_dataset(source, split=split, revision=revision, streaming=True, token=False)
    for row in itertools.islice(stream, limit):
        entities = []
        for item in row[annotation_field]:
            label = item["label"].upper().replace("-", "_")
            if label.startswith(("NEGATIVE", "NON_PII")) or item.get("value_class") in {
                "negative",
                "hard_negative",
            }:
                continue
            label = ALIASES.get(label, label)
            entities.append(
                {
                    "start": item["start"],
                    "end": item["end"],
                    "label": CONTEXT_ALIASES.get(label, label),
                    "baseline_label": label,
                }
            )
        yield {
            "text": row[text_field],
            "entities": entities,
            "language": str(row.get("language") or row.get("locale") or "unspecified"),
        }


def compare(documents, predictions, threshold, allowed=None):
    if allowed is not None:
        documents = [
            dict(row, entities=[e for e in row["entities"] if e["label"] in allowed])
            for row in documents
        ]
        predictions = [[p for p in row if p.label in allowed] for row in predictions]

    def baseline(text):
        return {e for e in detect_entities(text) if allowed is None or e[2] in allowed}

    return {
        "rules": evaluate(documents, [[] for _ in documents], 1, baseline),
        "model": evaluate(documents, predictions, threshold),
        "hybrid": evaluate(documents, predictions, threshold, baseline),
    }


def run(model_dir: Path, corpus: Path | None, external: bool, device: str) -> dict:
    torch = import_module("torch")

    torch.set_num_threads(4)
    validation = json.loads((model_dir / "validation.json").read_text())
    revision, threshold = validation["revision"], validation["threshold"]
    recognizer = LocalRecognizer(model_dir, revision, threshold)
    started = perf_counter()
    tokenizer, model = recognizer.load_artifact(attention="eager" if device == "mps" else None)
    model.to(device)
    loading = perf_counter() - started
    reports = {}
    for name, metadata, records in suites(corpus, external):
        docs, predictions = [], []
        times = []
        skipped = 0
        for group in itertools.batched(records, 16):
            batch = [row for row in group if len(row["text"]) <= 4096]
            skipped += len(group) - len(batch)
            if not batch:
                continue
            t0 = perf_counter()
            predictions.extend(
                predict_windows(tokenizer, model, [row["text"] for row in batch], device)
            )
            times.append(perf_counter() - t0)
            docs.extend(batch)
        if not docs:
            raise ValueError("no eligible evaluation documents")
        lengths = sorted(len(row["text"]) for row in docs)
        times.sort()
        baseline_docs = [
            dict(
                row,
                entities=[
                    dict(e, label=e.get("baseline_label", e["label"])) for e in row["entities"]
                ],
            )
            for row in docs
        ]
        no_model = [[] for _ in docs]
        legacy_supported = compare(baseline_docs, no_model, 1, set(LABELS.values()))["rules"]
        legacy_all = evaluate(baseline_docs, no_model, 1, detect_entities)
        reports[name] = {
            **metadata,
            "documents": len(docs),
            "documents_above_inference_cap": skipped,
            "chars_p50": lengths[len(lengths) // 2],
            "chars_max": lengths[-1],
            "inference_seconds": sum(times),
            "documents_per_second": len(docs) / sum(times),
            "batch_p50_ms": times[len(times) // 2] * 1000,
            "batch_p95_ms": times[min(len(times) - 1, int(len(times) * 0.95))] * 1000,
            "all_labels": compare(docs, predictions, threshold),
            "common_labels": compare(docs, predictions, threshold, COMMON),
            "expanded_labels": compare(docs, predictions, threshold, EXPANDED),
            "original_rules_supported": legacy_supported["micro"],
            "original_rules_all": legacy_all["micro"],
        }
    return {
        "revision": revision,
        "threshold": threshold,
        "device": device,
        "platform": platform.platform(),
        "torch": torch.__version__,
        "batch_size": 16,
        "local_load_seconds": loading,
        "weight_bytes": (model_dir / "model.safetensors").stat().st_size,
        "process_peak_rss_bytes": resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
        * (1 if sys.platform == "darwin" else 1024),
        "suites": reports,
    }


def suites(corpus: Path | None, external: bool):
    if corpus:
        records = (
            row
            for batch in pq.ParquetFile(corpus / "test.parquet").iter_batches(batch_size=256)
            for row in batch.to_pylist()
        )
        yield "bankbench-er", {"split": "test"}, records
    if external:
        for source, revision, split, text, labels, limit in EXTERNAL:
            yield (
                source,
                {"revision": revision, "split": split},
                external_documents(source, revision, split, text, labels, limit),
            )


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("checkpoint", type=Path)
    parser.add_argument("--corpus", type=Path)
    parser.add_argument("--external", action="store_true")
    parser.add_argument("--device", choices=("cpu", "mps", "cuda"), default="cpu")
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    if not (args.corpus or args.external):
        parser.error("choose --corpus or --external")
    report = run(args.checkpoint, args.corpus, args.external, args.device)
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(json.dumps(report, indent=2) + "\n")


if __name__ == "__main__":
    main()
