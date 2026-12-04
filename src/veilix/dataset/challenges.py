from dataclasses import dataclass

from veilix.dataset.generator import NARRATIONS, SPLITS, names


@dataclass(frozen=True)
class Challenge:
    field: str
    tag: str
    case: str


def specification(split: str) -> tuple[Challenge, ...]:
    index = SPLITS.index(split)
    obfuscated = ("contact_echo", "opaque_reference", "zeta_payload")[index]
    return (
        Challenge("full_name", "PII_HIGH", "known_name"),
        Challenge(obfuscated, "PII_HIGH", "renamed_copy_with_verified_correspondence"),
        Challenge("service_code", "PUBLIC", "low_cardinality_non_personal_control"),
        Challenge("permuted_alias", "PUBLIC", "unrelated_high_overlap_without_correspondence"),
        Challenge("support_note", "PII_HIGH", "sparse_embedded_multilingual_pii"),
        Challenge("pan", "PII_HIGH", "sparse_malformed_identifier"),
        Challenge("id_number", "FINANCIAL_CONFIDENTIAL", "misleading_financial_column_name"),
        Challenge("mixed_note", "PII_HIGH", "mixed_personal_and_financial_content"),
        Challenge("drift_value", "UNKNOWN", "new_column_with_no_trusted_semantics"),
    )


def examples(split: str) -> list[dict]:
    index = SPLITS.index(split)
    docs = []
    for number in range(1, 33):
        owner = names(index, 9991 + index * 17113, number + 90_000)
        alias = names(index, 9991 + index * 17113, (number % 32) + 90_001)
        reference = f"challenge-{split}-{number}"
        data = {
            "known_name": owner,
            "renamed_copy_with_verified_correspondence": owner,
            "low_cardinality_non_personal_control": ("queued", "ready")[number % 2],
            "unrelated_high_overlap_without_correspondence": alias,
            "sparse_embedded_multilingual_pii": (
                f"{NARRATIONS[index][2]} {owner}, {reference}@example.invalid"
                if number % 7 == 0
                else None
            ),
            "sparse_malformed_identifier": f"VX-P-CHALLENGE-{number}" if number % 9 == 0 else None,
            "misleading_financial_column_name": str(42_500 + number * 13),
            "mixed_personal_and_financial_content": (
                f"{owner} INR {1_000 + number} {reference}@example.invalid"
            ),
            "new_column_with_no_trusted_semantics": None,
        }
        docs.extend(
            {
                "id": index * 1000 + number,
                "table": "subjects" if item.case == "known_name" else "observations",
                "column": item.field,
                "value": data[item.case],
                "case": item.case,
                "expected_tag": item.tag,
                "partition": split,
            }
            for item in specification(split)
        )
    return docs
