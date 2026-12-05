"""Aggregate contextual evidence without retaining any sample text or entity offsets."""

from collections import Counter
from math import isfinite

from veilix.db.source import Scalar
from veilix.discovery import Catalogue, Classification, ContextProfile, Evidence
from veilix.domain import Kind, Tag
from veilix.er.runtime import MAX_CHARS, Recognizer
from veilix.er.spans import SEMANTICS, Prediction

CONTEXT_KINDS = {Kind.OTHER, Kind.FREE_TEXT, Kind.NAME, Kind.ADDRESS}
PER_COLUMN = 12
TOTAL_DOCUMENTS = 256


def restricted(entry: Classification, tags: set[Tag], evidence: list[Evidence]) -> Classification:
    return entry.model_copy(
        update={
            "rule_tags": entry.tags if entry.rule_tags is None else entry.rule_tags,
            "tags": tuple(sorted((set(entry.tags) | tags) - {Tag.PUBLIC})),
            "review": True,
            "evidence": (*entry.evidence, *evidence),
        }
    )


def retain_restriction(entry: Classification, previous: Classification) -> Classification:
    if previous.rule_tags is None:
        return entry
    return restricted(
        entry, set(previous.tags), [Evidence(rule="model:retained", count=1, total=1)]
    )


def credible(
    documents: list[str], predictions: list[list[Prediction]], threshold: float
) -> tuple[Counter, bool]:
    labels: Counter = Counter()
    uncertain = False
    for document, detected in zip(documents, predictions, strict=True):
        seen = set()
        for item in detected:
            if (
                item.label not in SEMANTICS
                or not 0 <= item.start < item.end <= len(document)
                or not isfinite(item.confidence)
                or not threshold <= item.confidence <= 1
            ):
                uncertain = True
            else:
                seen.add(item.label)
        labels.update(seen)
    return labels, uncertain


def annotate(
    catalogue: Catalogue,
    samples: dict[str, dict[str, list[Scalar]]],
    config: ContextProfile,
    recognizer: Recognizer,
    text_columns: set[tuple[str, str]],
) -> Catalogue:
    remaining = TOTAL_DOCUMENTS
    columns = []
    for entry in catalogue.columns:
        if entry.kind not in CONTEXT_KINDS or (entry.table, entry.column) not in text_columns:
            columns.append(entry)
            continue
        picked = list(
            dict.fromkeys(
                value
                for value in samples[entry.table].get(entry.column, [])
                if isinstance(value, str) and value.strip()
            )
        )[:PER_COLUMN]
        if not picked:
            columns.append(entry)
            continue
        documents = [value for value in picked[:remaining] if len(value) <= MAX_CHARS]
        remaining -= len(documents)
        labels: Counter = Counter()
        evidence = []
        if len(documents) != len(picked):
            evidence.append(
                Evidence(
                    rule="model:input_limit", count=len(picked) - len(documents), total=len(picked)
                )
            )
        if documents:
            try:
                labels, uncertain = credible(
                    documents, recognizer.predict(documents), config.threshold
                )
                if uncertain:
                    evidence.append(Evidence(rule="model:review", count=0, total=len(documents)))
            except Exception:
                evidence.append(Evidence(rule="model:unavailable", count=0, total=len(documents)))
        evidence.extend(
            Evidence(rule=f"model:{label}", count=count, total=len(documents))
            for label, count in sorted(labels.items())
        )
        tags = {SEMANTICS[label][1] for label in labels}
        if evidence:
            columns.append(restricted(entry, tags or {Tag.UNKNOWN}, evidence))
        else:
            columns.append(entry)
    return catalogue.model_copy(update={"columns": tuple(columns), "context": config})
