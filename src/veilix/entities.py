import re

from veilix.discovery import PATTERNS, luhn, verhoeff
from veilix.domain import Kind

type Span = tuple[int, int, str]

LABELS = {
    Kind.EMAIL: "EMAIL",
    Kind.PHONE: "PHONE",
    Kind.AADHAAR: "AADHAAR",
    Kind.PAN: "PAN",
    Kind.UPI: "UPI",
    Kind.IFSC: "IFSC",
    Kind.CARD: "CARD",
}
CONTEXT = re.compile(r"[\s:()\[\],.;'=<>/]", re.UNICODE)


def detect_entities(text: str, checksum: bool = True) -> set[Span]:
    candidates = []
    for kind, label in LABELS.items():
        for match in PATTERNS[kind].finditer(text):
            begin, end = match.span()
            previous = text[begin - 1] if begin else None
            following = text[end] if end < len(text) else None
            if (previous and not CONTEXT.fullmatch(previous)) or (
                following and not CONTEXT.fullmatch(following)
            ):
                continue
            value = match.group()
            if kind == Kind.UPI and value.lower().split("@")[1] not in {
                "upi",
                "ybl",
                "okaxis",
                "okhdfcbank",
                "oksbi",
                "paytm",
                "ibl",
                "axl",
            }:
                continue
            if checksum and (
                (kind == Kind.CARD and not luhn(value))
                or (kind == Kind.AADHAAR and not verhoeff(value))
            ):
                continue
            candidates.append((begin, end, label))
    accepted: set[Span] = set()
    for begin, end, label in sorted(candidates, key=lambda item: (item[0], item[0] - item[1])):
        if all(end <= left or begin >= right for left, right, _ in accepted):
            accepted.add((begin, end, label))
    return accepted
