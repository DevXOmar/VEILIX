#!/usr/bin/env python3
"""Standalone synthetic BankBench extension. Generate first; publish explicitly.
Does not change the existing VEILIX repository or original dataset artifacts.
"""

import argparse
import hashlib
import json
import random
from collections import Counter
from pathlib import Path

REPO = "XOmar/VEILIX-BankBench"
CONFIG = "privacy_challenge"
PREFIX = "labels/privacy_challenge/"
CATEGORIES = {
    "identity_pii": 20000,
    "financial": 20000,
    "obfuscated_columns": 15000,
    "relationship": 15000,
    "unstructured_multilingual": 10000,
    "hard_negative": 10000,
    "mixed_ambiguous": 10000,
}
SPLITS = {"train": 80, "validation": 10, "test": 10}
PII, FIN, PUB, UNK = "PII_HIGH", "FINANCIAL_CONFIDENTIAL", "PUBLIC", "UNKNOWN"
SEED = 20261205
FAMILIES = {
    "train": ["customer_service", "onboarding", "payments"],
    "validation": ["account_review", "settlement_review"],
    "test": ["reconciliation", "case_resolution"],
}
NAMES = {
    "train": ["Aarav", "Meera", "Ishaan", "Diya"],
    "validation": ["Kavya", "Vihaan", "Ira"],
    "test": ["Anaya", "Rohan", "Tara"],
}
ALIASES = {
    "train": ["field_", "xcol_", "attr_"],
    "validation": ["vref_", "aux_"],
    "test": ["zeta_", "slot_"],
}
TEXT = {
    "train": [
        ("Customer requests a response at {v}.", "en"),
        ("कृपया {v} पर जवाब दें।", "hi"),
        ("దయచేసి {v} వద్ద స్పందించండి.", "te"),
    ],
    "validation": [
        ("Send the case update to {v}, please.", "en"),
        ("अपडेट {v} पर भेजें।", "hi"),
        ("నవీకరణను {v} కు పంపండి.", "te"),
    ],
    "test": [
        ("For follow-up, the contact on file is {v}.", "en"),
        ("संपर्क के लिए {v} दर्ज है।", "hi"),
        ("సంప్రదింపు చిరునామా {v}.", "te"),
    ],
}


def canonical(x):
    return json.dumps(x, ensure_ascii=False, sort_keys=True, separators=(",", ":"))


def digest(x):
    return hashlib.sha256(x.encode()).hexdigest()


def file_sha(path):
    h = hashlib.sha256()
    with path.open("rb") as f:
        for b in iter(lambda: f.read(1024 * 1024), b""):
            h.update(b)
    return h.hexdigest()


def cases(split):
    rng = random.Random(SEED + list(SPLITS).index(split) * 1000003)
    for category, total in CATEGORIES.items():
        for i in range(total * SPLITS[split] // 100):
            family = rng.choice(FAMILIES[split])
            uid = f"{split}-{category}-{i:05d}"
            # Independent split namespaces; values deliberately cannot be real identifiers.
            email = f"vx-{uid}@example.invalid"
            name = f"{rng.choice(NAMES[split])} VX-{uid}"
            person = f"VX-PERSON-{uid}"
            account = f"VX-ACCOUNT-{uid}"
            card = f"VX-CARD-{uid}"
            amount = rng.randrange(100, 100000000)
            alias = rng.choice(ALIASES[split]) + str(rng.randrange(100, 9999))
            inp = {}
            ctx = {"table_family": family}
            spans = []
            lang = "none"
            if category == "identity_pii":
                kind, column, value = rng.choice(
                    [
                        ("email", "email", email),
                        ("name", "full_name", name),
                        ("person_key", "customer_ref", person),
                        ("phone", "contact_number", f"VX-PHONE-{uid}"),
                        ("aadhaar", "identity_ref", f"VX-AADHAAR-{uid}"),
                        ("pan", "tax_ref", f"VX-PAN-{uid}"),
                    ]
                )
                inp = {"column": column, "samples": [value]}
                ctx["semantic_role"] = "individual contact or identity"
                label = PII
                reason = "Synthetic individual identifier; assigned by generation semantics."
            elif category == "financial":
                kind, column, value = rng.choice(
                    [
                        ("account", "account_ref", account),
                        ("card", "card_ref", card),
                        ("money", "balance_minor", amount),
                        ("money", "loan_amount_minor", amount),
                        ("upi", "payment_handle", f"vx-upi-{uid}@example.invalid"),
                    ]
                )
                # Match BankBench: account/card numbers and UPI are PII; money is financial.
                label = FIN if kind == "money" else PII
                inp = {"column": column, "samples": [value]}
                ctx.update(
                    currency="INR",
                    unit="minor units for money",
                    semantic_role="customer financial record",
                )
                reason = "Label assigned from the declared customer financial field semantics."
            elif category == "obfuscated_columns":
                kind, value, label, role = rng.choice(
                    [
                        ("email", email, PII, "individual contact"),
                        ("name", name, PII, "person name"),
                        ("account", account, PII, "customer account reference"),
                        ("money", amount, FIN, "individual balance"),
                        ("structural", f"VX-BATCH-{uid}", PUB, "non-personal processing batch"),
                    ]
                )
                inp = {"column": alias, "samples": [value]}
                ctx["semantic_role"] = role
                reason = "Opaque column name; contextual semantics establish the label."
            elif category == "relationship":
                kind, base, source, source_label = rng.choice(
                    [
                        ("email", email, "customer_email", PII),
                        ("person_key", person, "customer_ref", PII),
                        ("account", account, "account_ref", PII),
                    ]
                )
                source_values = [
                    f"{base}:{j}" if kind != "email" else f"vx-{uid}-{j}@example.invalid"
                    for j in range(4)
                ]
                if rng.randrange(4) == 0:
                    target = [f"VX-BATCH-{uid}-{j}" for j in range(4)]
                    label = PUB
                    kind = "structural"
                    relation = "same table group, no value overlap or FK"
                    reason = "Unrelated structural batches do not inherit sensitivity."
                else:
                    target = source_values[:]
                    rng.shuffle(target)
                    label = source_label
                    relation = "declared matching reference and complete sample overlap"
                    reason = "Corroborated copied identifier values preserve source sensitivity."
                inp = {"column": alias, "samples": target}
                ctx.update(
                    source_column=source,
                    source_samples=source_values,
                    source_label=source_label,
                    relationship_evidence=relation,
                    target_semantics="non-personal batch"
                    if label == PUB
                    else "copy of source identifier",
                )
            elif category == "unstructured_multilingual":
                template, lang = rng.choice(TEXT[split])
                value = template.format(v=email)
                inp = {"column": "case_note", "samples": [value]}
                ctx["semantic_role"] = "support case free text"
                kind = "free_text"
                label = PII
                spans = [
                    {
                        "start": value.index(email),
                        "end": value.index(email) + len(email),
                        "kind": "email",
                    }
                ]
                reason = "A synthetic personal contact occurs in the annotated text span."
            elif category == "hard_negative":
                kind = "structural"
                label = PUB
                column, value, role = rng.choice(
                    [
                        (
                            "account_count",
                            rng.randrange(1, 999999),
                            "aggregate count, not account identifier",
                        ),
                        ("phone_status", f"VX-STATUS-{uid}", "non-personal service status"),
                        ("pan_batch", f"VX-BATCH-{uid}", "processing batch"),
                        (
                            "card_inventory",
                            f"VX-STOCK-{uid}",
                            "stock batch, not individual payment card",
                        ),
                        ("reference_number", f"VX-RUN-{uid}", "non-personal run reference"),
                    ]
                )
                inp = {"column": column, "samples": [value]}
                ctx.update(semantic_role=role)
                reason = "Misleading field name; declared non-personal structural meaning."
            else:
                variant = rng.randrange(3)
                if variant == 0:
                    kind = "free_text"
                    label = PII
                    value = f"Case {uid}: amount minor units {amount}; contact {email}"
                    spans = [
                        {
                            "start": value.index(email),
                            "end": value.index(email) + len(email),
                            "kind": "email",
                        }
                    ]
                    role = "mixed case note with personal contact"
                    reason = (
                        "Personal contact is present alongside financial information; "
                        "highest sensitivity applies."
                    )
                elif variant == 1:
                    kind = "other"
                    label = UNK
                    value = f"VX-OPAQUE-{uid}"
                    role = "unresolved opaque identifier, no corroborating evidence"
                    reason = "Insufficient evidence to establish public or sensitive semantics."
                else:
                    kind = "money"
                    label = FIN
                    value = amount
                    role = "individual financial amount"
                    reason = (
                        "Declared individual amount is confidential despite generic field name."
                    )
                inp = {"column": alias, "samples": [value]}
                ctx.update(semantic_role=role)
            yield {
                "case_id": uid,
                "split": split,
                "category": category,
                "template_family": family,
                "language": lang,
                "input_json": canonical(inp),
                "context_json": canonical(ctx),
                "expected_label": label,
                "expected_kind": kind,
                "spans_json": canonical(spans),
                "explanation": reason,
            }


def validate():
    ids = set()
    content = set()
    families = {}
    counts = Counter()
    labels = Counter()
    for split in SPLITS:
        families[split] = set()
        for r in cases(split):
            assert r["case_id"] not in ids
            ids.add(r["case_id"])
            families[split].add(r["template_family"])
            h = digest(r["input_json"] + "\n" + r["context_json"])
            assert h not in content, "duplicate input/context"
            content.add(h)
            counts[split, r["category"]] += 1
            labels[r["expected_label"]] += 1
            for span in json.loads(r["spans_json"]):
                sample = json.loads(r["input_json"])["samples"][0]
                assert sample[span["start"] : span["end"]].endswith("@example.invalid")
            assert r["expected_label"] in {PII, FIN, PUB, UNK}
    for split, pct in SPLITS.items():
        for cat, n in CATEGORIES.items():
            assert counts[split, cat] == n * pct // 100
    assert len(ids) == 100000 and sum(labels.values()) == 100000
    assert sum(map(len, families.values())) == len(set.union(*families.values()))
    print("Validated quotas, unique inputs/context, labels, spans and split-family isolation.")
    print("Labels:", dict(labels))
    return dict(labels)


def generate(root, *, verify_only=False):
    import pyarrow as pa
    import pyarrow.parquet as pq

    labels = validate()
    root.mkdir(parents=True, exist_ok=True)
    entries = []
    for split in SPLITS:
        rows = list(cases(split))
        random.Random(SEED + len(split)).shuffle(rows)
        for i in range(0, len(rows), 10000):
            relative = f"{split}/part-{i // 10000:05d}.parquet"
            path = root / relative
            path.parent.mkdir(parents=True, exist_ok=True)
            batch = rows[i : i + 10000]
            table = pa.Table.from_pylist(batch)
            try:
                valid = path.exists() and pq.read_table(path).equals(table)
            except (pa.ArrowInvalid, OSError):
                valid = False
            if not valid and verify_only:
                raise ValueError(f"shard differs from deterministic generation: {relative}")
            if not valid:
                temp = path.with_suffix(".partial")
                pq.write_table(table, temp, compression="zstd")
                temp.replace(path)
            actual = pq.ParquetFile(path).metadata.num_rows
            assert actual == len(batch)
            entries.append(
                {
                    "path": relative,
                    "split": split,
                    "rows": actual,
                    "sha256": file_sha(path),
                    "bytes": path.stat().st_size,
                }
            )
    manifest = {
        "configuration": CONFIG,
        "seed": SEED,
        "synthetic": True,
        "counts": {s: 100000 * p // 100 for s, p in SPLITS.items()},
        "categories": CATEGORIES,
        "labels": labels,
        "shards": entries,
        "total_rows": 100000,
        "license": "CC BY 4.0",
        "limitations": (
            "Template-based synthetic semantic cases, not real identifiers or a measure of "
            "real-world detector accuracy. Reserved namespaces and sentinels intentionally "
            "exclude operational identifier formats. Split families and IDs are disjoint; "
            "some generation logic is shared."
        ),
    }
    path = root / "manifest.json"
    expected = json.dumps(manifest, indent=2) + "\n"
    if not path.exists() or path.read_text() != expected:
        if verify_only:
            raise ValueError("extension manifest differs from generated inventory")
        path.write_text(expected)
    print("Verified", len(entries), "Parquet shards in", root)


def publish(root):
    from veilix.dataset.publish import publish as publish_release

    print(publish_release(Path("data/bankbench"), make_public=True, extension=root))


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("action", choices=["self-test", "generate", "verify", "publish"])
    parser.add_argument("--output", type=Path, default=Path("data/privacy-challenge-extension"))
    args = parser.parse_args()
    if args.action == "self-test":
        validate()
    elif args.action in {"generate", "verify"}:
        generate(args.output, verify_only=args.action == "verify")
    else:
        publish(args.output)


if __name__ == "__main__":
    main()
