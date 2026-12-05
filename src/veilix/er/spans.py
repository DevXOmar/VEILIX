from dataclasses import dataclass

from veilix.domain import Kind, Tag

SEMANTICS = {
    "PERSON_NAME": (Kind.NAME, Tag.PII),
    "ADDRESS": (Kind.ADDRESS, Tag.PII),
    "EMAIL": (Kind.EMAIL, Tag.PII),
    "PHONE": (Kind.PHONE, Tag.PII),
    "DATE_OF_BIRTH": (Kind.DATE_OF_BIRTH, Tag.PII),
    "AADHAAR": (Kind.AADHAAR, Tag.PII),
    "PAN": (Kind.PAN, Tag.PII),
    "BANK_ACCOUNT": (Kind.ACCOUNT, Tag.PII),
    "CARD": (Kind.CARD, Tag.PII),
    "UPI": (Kind.UPI, Tag.PII),
    "CUSTOMER_ID": (Kind.PERSON_KEY, Tag.PII),
    "FINANCIAL_AMOUNT": (Kind.MONEY, Tag.FINANCIAL),
}
# Routing metadata is excluded from model classes and stays under deterministic policy.
LABELS = ("O", *(f"{prefix}-{name}" for name in SEMANTICS for prefix in ("B", "I")))


@dataclass(frozen=True)
class Prediction:
    start: int
    end: int
    label: str
    confidence: float


def decode(tokens: dict[tuple[int, int], tuple[str, float]]) -> list[Prediction]:
    spans = []
    active = None
    for (start, end), (bio, score) in sorted(tokens.items()):
        prefix, _, label = bio.partition("-")
        if active is not None and prefix == "I" and label == active.label and start >= active.end:
            active = Prediction(active.start, end, label, min(active.confidence, score))
            continue
        if active is not None:
            spans.append(active)
        active = (
            Prediction(start, end, label, score)
            if prefix == "B" and label in SEMANTICS and 0 <= start < end
            else None
        )
    if active is not None:
        spans.append(active)
    return spans


def validate_spans(text: str, spans: list[dict]) -> None:
    previous = 0
    for span in spans:
        start, end = span["start"], span["end"]
        if not previous <= start < end <= len(text) or span["label"] not in SEMANTICS:
            raise ValueError("invalid annotation")
        previous = end


def encode_document(
    tokenizer, text: str, spans: list[dict], length: int, stride: int
) -> list[dict]:
    validate_spans(text, spans)
    data = tokenizer(
        text,
        max_length=length,
        stride=stride,
        truncation=True,
        return_offsets_mapping=True,
        return_overflowing_tokens=True,
    )
    covered = set()
    rows = []
    for index, offsets in enumerate(data["offset_mapping"]):
        tags = []
        bounds = {tuple(offset) for offset in offsets}
        for item, span in enumerate(spans):
            start, end = span["start"], span["end"]
            inside = [(left, right) for left, right in bounds if start <= left < right <= end]
            if (
                inside
                and min(left for left, _ in inside) == start
                and max(right for _, right in inside) == end
            ):
                covered.add(item)
        for start, end in offsets:
            label = "O"
            if start == end:
                tags.append(-100)
                continue
            for span in spans:
                if start < span["end"] and end > span["start"]:
                    if not span["start"] <= start < end <= span["end"]:
                        raise ValueError("token crosses annotation boundary")
                    label = ("B-" if start == span["start"] else "I-") + span["label"]
                    break
            tags.append(LABELS.index(label))
        rows.append(
            {
                "input_ids": data["input_ids"][index],
                "attention_mask": data["attention_mask"][index],
                "labels": tags,
            }
        )
    if len(covered) != len(spans):
        raise ValueError("an entity is not fully represented in any tokenizer window")
    return rows
