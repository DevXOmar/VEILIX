import re
import unicodedata
from collections import Counter
from datetime import date
from typing import Literal

from veilix.db.models import Column
from veilix.db.source import Scalar, SourceSnapshot
from veilix.domain import Kind, Model, Tag
from veilix.er.runtime import Recognizer

VERSION = "rules-1"
type Ablation = Literal["schema", "regex", "checksum", "regex-only"]

ALIASES = {
    Kind.NAME: {"name", "full_name", "first_name", "last_name", "customer_name"},
    Kind.ADDRESS: {"address", "street_address", "residential_address", "postal_address"},
    Kind.DATE_OF_BIRTH: {"dob", "birth_date", "date_of_birth"},
    Kind.EMAIL: {"email", "email_address"},
    Kind.PHONE: {"phone", "phone_number", "mobile", "mobile_number"},
    Kind.AADHAAR: {"aadhaar", "aadhar", "aadhaar_number", "uidai"},
    Kind.PAN: {"pan", "pan_number", "tax_id"},
    Kind.UPI: {"upi", "upi_id", "vpa"},
    Kind.ACCOUNT: {"account_number", "bank_account", "iban"},
    Kind.CARD: {"card_number", "card_pan", "payment_card"},
    Kind.IFSC: {"ifsc", "ifsc_code"},
    Kind.MONEY: {
        "amount",
        "balance",
        "salary",
        "income",
        "loan_amount",
        "principal",
        "credit_limit",
        "opening_balance",
        "amount_minor",
        "balance_minor",
        "emi",
        "outstanding_balance",
    },
    Kind.PERSON_KEY: {"customer_id", "person_id", "client_id"},
    Kind.STRUCTURAL: {
        "channel",
        "direction",
        "transaction_date",
        "opened_on",
        "branch_code",
        "city",
    },
    Kind.FREE_TEXT: {"narration", "body", "message", "description", "notes", "remarks"},
}
PII = {
    Kind.NAME,
    Kind.ADDRESS,
    Kind.DATE_OF_BIRTH,
    Kind.EMAIL,
    Kind.PHONE,
    Kind.AADHAAR,
    Kind.PAN,
    Kind.UPI,
    Kind.ACCOUNT,
    Kind.CARD,
    Kind.PERSON_KEY,
}
PUBLIC = {Kind.STRUCTURAL, Kind.IFSC}
PATTERNS = {
    Kind.EMAIL: re.compile(r"[a-z0-9.!#$%&'*+/=?^_`{|}~-]+@[a-z0-9-]+(?:\.[a-z0-9-]+)+", re.I),
    Kind.AADHAAR: re.compile(r"[2-9][0-9]{11}"),
    Kind.PAN: re.compile(r"[A-Z]{3}[ABCFGHLJPT][A-Z][0-9]{4}[A-Z]"),
    Kind.PHONE: re.compile(r"(?:\+?91)?[6-9][0-9]{9}"),
    Kind.UPI: re.compile(r"[a-z0-9][a-z0-9._-]{1,62}@[a-z][a-z0-9]{1,19}", re.I),
    Kind.IFSC: re.compile(r"[A-Z]{4}0[A-Z0-9]{6}"),
    Kind.CARD: re.compile(r"[0-9]{13,19}"),
}
VERHOEFF_D = (
    "0123456789",
    "1234067895",
    "2340178956",
    "3401289567",
    "4012395678",
    "5987604321",
    "6598710432",
    "7659821043",
    "8765932104",
    "9876543210",
)
VERHOEFF_P = (
    "0123456789",
    "1576283094",
    "5803796142",
    "8916043527",
    "9453126870",
    "4286573901",
    "2793806415",
    "7046913258",
)


class Evidence(Model):
    rule: str
    count: int
    total: int


class Relationship(Model):
    origin: tuple[str, str, str, str]
    target: tuple[str, str, str, str]
    kind: str
    support: int = 0
    containment: float | None = None
    matched_rows: int = 0
    comparable_rows: int = 0


class Classification(Model):
    table: str
    column: str
    tags: tuple[Tag, ...]
    kind: Kind
    confidence: float
    evidence: tuple[Evidence, ...]
    sample_size: int
    distinct: int
    nulls: int
    review: bool = False
    provenance: tuple[str, ...] = ()
    rule_tags: tuple[Tag, ...] | None = None


class ContextProfile(Model):
    mode: Literal["rules", "hybrid"] = "rules"
    revision: str | None = None
    threshold: float = 0.8
    evidence_version: str = "context-1"


class Catalogue(Model):
    source: str
    schema_version: str
    detector_version: str = VERSION
    context: ContextProfile = ContextProfile()
    revision: int = 0
    columns: tuple[Classification, ...]
    relationships: tuple[Relationship, ...] = ()


def clean(value: str) -> str:
    return unicodedata.normalize("NFKC", value).strip()


def digits(value: str) -> str:
    return clean(value).translate(str.maketrans("", "", " -()"))


def luhn(value: str) -> bool:
    if not re.fullmatch(r"[0-9]{13,19}", value) or len(set(value)) == 1:
        return False
    total = 0
    for index, character in enumerate(reversed(value)):
        n = int(character)
        doubled = n * 2 if index % 2 else n
        total += doubled - 9 if doubled > 9 else doubled
    return total % 10 == 0


def verhoeff(value: str) -> bool:
    if not re.fullmatch(r"[0-9]{2,32}", value) or len(set(value)) == 1:
        return False
    state = 0
    for index, character in enumerate(reversed(value)):
        state = int(VERHOEFF_D[state][int(VERHOEFF_P[index % 8][int(character)])])
    return state == 0


def sample_kind(value: str, context: Kind, ablation: Ablation) -> set[Kind]:
    result = set()
    for kind, pattern in PATTERNS.items():
        candidate = digits(value) if kind in {Kind.PHONE, Kind.CARD, Kind.AADHAAR} else value
        if kind in {Kind.PAN, Kind.IFSC}:
            candidate = candidate.upper()
        if not pattern.fullmatch(candidate):
            continue
        if (
            kind == Kind.UPI
            and context != Kind.UPI
            and candidate.split("@")[1]
            not in {
                "upi",
                "ybl",
                "okaxis",
                "okhdfcbank",
                "oksbi",
                "paytm",
                "ibl",
                "axl",
            }
        ):
            continue
        if kind == Kind.PHONE and context not in {Kind.PHONE, Kind.OTHER}:
            continue
        if ablation == "checksum" and (
            (kind == Kind.CARD and not luhn(candidate))
            or (kind == Kind.AADHAAR and not verhoeff(candidate))
        ):
            continue
        result.add(kind)
    if context == Kind.DATE_OF_BIRTH and re.fullmatch(r"[0-9]{4}-[0-9]{2}-[0-9]{2}", value):
        try:
            date.fromisoformat(value)
            result.add(context)
        except ValueError:
            pass
    return result


def classify(
    table: str,
    column: Column,
    samples: list[Scalar],
    *,
    structural: bool = False,
    ablation: Ablation = "checksum",
) -> Classification:
    semantic = re.sub(r"[^a-z0-9]+", "_", clean(column.name).lower()).strip("_")
    context = next((kind for kind, names in ALIASES.items() if semantic in names), Kind.OTHER)
    if semantic == "id" and table == "customers":
        context = Kind.PERSON_KEY
    elif context == Kind.OTHER and structural:
        context = Kind.STRUCTURAL
    if ablation == "regex-only":
        context = Kind.OTHER
    nonnull = [clean(str(value)) for value in samples if value is not None and str(value).strip()]
    distinct = len(set(nonnull))
    evidence = []
    if context != Kind.OTHER:
        evidence.append(Evidence(rule=f"schema:{context}", count=1, total=1))
    hits: Counter[Kind] = Counter()
    embedded = 0
    if ablation != "schema":
        from veilix.entities import LABELS, detect_entities

        entity_kinds = {label: kind for kind, label in LABELS.items()}
        for value in nonnull:
            direct = sample_kind(value, context, ablation)
            hits.update(direct)
            if not direct and any(char.isspace() for char in value):
                entities = {
                    entity_kinds[label]
                    for _, _, label in detect_entities(value, ablation == "checksum")
                    if entity_kinds[label] in PII
                }
                if entities:
                    embedded += 1
                    hits.update(entities)
    if embedded:
        evidence.append(
            Evidence(rule="sample:embedded_entities", count=embedded, total=len(nonnull))
        )
    evidence.extend(
        Evidence(rule=f"sample:{kind}:{ablation}", count=count, total=len(nonnull))
        for kind, count in sorted(hits.items())
    )
    kinds = {context} if context != Kind.OTHER else set()
    for kind, count in hits.items():
        if kind in PII and (count >= 2 or kind in {Kind.EMAIL, Kind.PAN, Kind.UPI}):
            kinds.add(kind)
    if Kind.IFSC in hits and context == Kind.IFSC:
        kinds.add(Kind.IFSC)
    tags = set()
    if kinds & PII:
        tags.add(Tag.PII)
    if Kind.MONEY in kinds:
        tags.add(Tag.FINANCIAL)
    if not tags:
        tags.add(Tag.PUBLIC if kinds & PUBLIC and column.family != "unsupported" else Tag.UNKNOWN)
    detected = sorted(kinds & PII, key=lambda kind: (-hits[kind], kind))
    kind = detected[0] if detected and context not in PII else context
    mixed = len(kinds & PII) > 1 or len(tags) > 1
    if (mixed or embedded) and Tag.PII in tags:
        kind = Kind.FREE_TEXT
    review = Tag.UNKNOWN in tags or mixed or (context in PATTERNS and not hits[context])
    confidence = 0.90 if context != Kind.OTHER else 0.45
    if hits[kind]:
        confidence = min(0.99, confidence + 0.1) if context == kind else 0.84
    return Classification(
        table=table,
        column=column.name,
        tags=tuple(sorted(tags)),
        kind=kind,
        confidence=confidence,
        evidence=tuple(evidence),
        sample_size=len(samples),
        distinct=distinct,
        nulls=len(samples) - len(nonnull),
        review=review,
    )


def profile(
    snapshot: SourceSnapshot,
    ablation: Ablation = "checksum",
    *,
    relationship_key: bytes | None = None,
    context: ContextProfile | None = None,
    recognizer: Recognizer | None = None,
) -> Catalogue:
    schema = snapshot.schema()
    entries = []
    samples = {}
    for table in schema.tables:
        columns = snapshot.sample(table)
        samples[table.name] = columns
        fk_columns = {name for fk in table.foreign_keys for name in fk.columns}
        entries.extend(
            classify(
                table.name,
                column,
                columns.get(column.name, []),
                structural=column.name in table.primary_key or column.name in fk_columns,
                ablation=ablation,
            )
            for column in table.columns
        )
    catalogue = Catalogue(
        source=schema.source, schema_version=schema.version, columns=tuple(entries)
    )
    if relationship_key is not None:
        from veilix.relationships import enrich

        catalogue = enrich(schema, catalogue, samples, relationship_key)
    if context is not None and context.mode == "hybrid":
        if recognizer is None:
            raise ValueError("hybrid discovery requires a recognizer")
        from veilix.er.context import annotate

        text_columns = {
            (table.name, column.name)
            for table in schema.tables
            for column in table.columns
            if column.family == "text"
        }
        catalogue = annotate(catalogue, samples, context, recognizer, text_columns)
    return catalogue
