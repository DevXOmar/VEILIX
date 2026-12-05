"""Build token-labelled documents from public synthetic tables and lexical templates."""

import argparse
import hashlib
import itertools
import json
import random
import re
import unicodedata
from collections import Counter
from decimal import Decimal
from pathlib import Path

import pyarrow as pa
import pyarrow.parquet as pq

from veilix.er.spans import SEMANTICS, validate_spans

SPLITS = ("train", "validation", "test")
REVISION = "7a5350a495d6a91cb271cce6e8c903ab5b0bca25"
REPO = "XOmar/VEILIX-BankBench"
TABLES = (
    "customers",
    "kyc",
    "accounts",
    "cards",
    "beneficiaries",
    "transactions",
    "support_tickets",
)
FIELDS = {
    "en": (
        "customer name",
        "postal address",
        "email",
        "phone",
        "date of birth",
        "Aadhaar",
        "PAN",
        "account number",
        "card number",
        "UPI handle",
        "customer ID",
        "closing balance",
    ),
    "hi": (
        "ग्राहक का नाम",
        "डाक का पता",
        "ईमेल",
        "फ़ोन",
        "जन्म की तारीख",
        "आधार",
        "पैन",
        "खाता संख्या",
        "कार्ड नंबर",
        "यूपीआई पता",
        "ग्राहक क्रमांक",
        "खाते की शेष राशि",
    ),
    "te": (
        "ఖాతాదారు పేరు",
        "తపాలా చిరునామా",
        "ఇమెయిల్",
        "ఫోన్",
        "పుట్టిన తేదీ",
        "ఆధార్",
        "పాన్",
        "ఖాతా సంఖ్య",
        "కార్డు సంఖ్య",
        "యూపీఐ చిరునామా",
        "ఖాతాదారు ఐడి",
        "ఖాతా నిల్వ",
    ),
    "ml": (
        "ഉപഭോക്താവിന്റെ പേര്",
        "തപാൽ വിലാസം",
        "ഇമെയിൽ",
        "ഫോൺ",
        "ജനന തീയതി",
        "ആധാർ",
        "പാൻ",
        "അക്കൗണ്ട് നമ്പർ",
        "കാർഡ് നമ്പർ",
        "യുപിഐ വിലാസം",
        "ഉപഭോക്തൃ ഐഡി",
        "നീക്കിയിരിപ്പ്",
    ),
    "mixed": (
        "ग्राहक name",
        "postal पता",
        "email",
        "ఫోన్",
        "जन्म date",
        "आधार",
        "PAN",
        "ఖాతా number",
        "कार्ड number",
        "यूपीआई handle",
        "ग्राहक ID",
        "closing शेष",
    ),
}
# Language-specific frames are assigned by split before any model is fit.
FRAMES = {
    "en": (
        "Please confirm {field}: ",
        "I updated my {field} to ",
        "For the statement, the {field} was ",
    ),
    "hi": ("कृपया जाँचें, {field}: ", "मैंने {field} बदल दिया है: ", "विवरण में दर्ज {field} है "),
    "te": ("దయచేసి తనిఖీ చేయండి, {field}: ", "నేను సవరించిన {field}: ", "నివేదిక ప్రకారం {field} "),
    "ml": ("ദയവായി പരിശോധിക്കുക, {field}: ", "ഞാൻ തിരുത്തിയ {field}: ", "സ്റ്റേറ്റ്മെന്റിലെ {field} "),
    "mixed": ("Please check {field}: ", "Update करें {field} to ", "Statement में {field} था "),
}
NEGATIVE = {
    "en": ("Batch reference", "Public catalogue price", "Scheduled date", "Branch IFSC"),
    "hi": ("बैच क्रमांक", "सार्वजनिक कीमत", "निर्धारित तारीख", "शाखा का आईएफएससी"),
    "te": ("బ్యాచ్ సంఖ్య", "ప్రజలకు ధర", "నిర్ణీత తేదీ", "శాఖ ఐఎఫ్ఎస్సీ"),
    "ml": ("ബാച്ച് നമ്പർ", "പൊതു വില", "നിശ്ചയിച്ച തീയതി", "ശാഖാ ഐഎഫ്എസ്‌സി"),
    "mixed": ("Batch क्रमांक", "Public कीमत", "Scheduled తేదీ", "Branch IFSC"),
}
FOLLOWUP = {
    "en": (" is on file", " should replace the old value", " appeared on the receipt"),
    "hi": (" दर्ज है", " पुरानी जानकारी की जगह लिखें", " रसीद पर दिखाई दिया"),
    "te": (" నమోదైంది", " పాత విలువ స్థానంలో నమోదు చేయండి", " రసీదులో కనిపించింది"),
    "ml": (" രേഖപ്പെടുത്തിയിട്ടുണ്ട്", " പഴയ വിവരത്തിന് പകരം ചേർക്കുക", " രസീതിൽ കാണുന്നു"),
    "mixed": (" file में है", " old value की जगह डालें", " receipt में दिखा"),
}


def remote(root: Path) -> None:
    from huggingface_hub import snapshot_download

    snapshot_download(
        REPO,
        repo_type="dataset",
        revision=REVISION,
        token=False,
        local_dir=root,
        allow_patterns=[
            *(f"editions/standard/{t}/*/*.parquet" for t in TABLES),
            "labels/text/*.parquet",
            "labels/privacy_challenge/*/*.parquet",
            "manifest-standard.json",
            "labels/privacy_challenge/manifest.json",
        ],
    )


def rows(folder: Path):
    for path in sorted(folder.glob("*.parquet")):
        for batch in pq.ParquetFile(path).iter_batches(batch_size=512):
            yield from batch.to_pylist()


def checksum(path: Path) -> str:
    with path.open("rb") as handle:
        return hashlib.file_digest(handle, "sha256").hexdigest()


def source_check(root: Path, challenge: Path, reports: Path | None) -> dict:
    manifest = json.loads((root / "manifest-standard.json").read_text())
    for item in manifest["shards"]:
        if item["table"] in TABLES and checksum(root / item["path"]) != item["sha256"]:
            raise ValueError("Standard source checksum mismatch")
    extension = json.loads((challenge / "manifest.json").read_text())
    for item in extension["shards"]:
        if checksum(challenge / item["path"]) != item["sha256"]:
            raise ValueError("privacy challenge source checksum mismatch")
    # Reports is optional local provenance. Public pull pins the complete Hub tree.
    return {
        "dataset": REPO,
        "revision": REVISION,
        "license": "CC-BY-4.0",
        "standard_manifest": checksum(root / "manifest-standard.json"),
        "challenge_manifest": checksum(challenge / "manifest.json"),
        "text_shards": {s: checksum(root / "labels/text" / f"{s}.parquet") for s in SPLITS},
        "reference_inventory": checksum(reports) if reports else None,
    }


def safe_values(examples: dict, marker: str, rng: random.Random) -> dict[str, str]:
    customer = examples["customers"]
    names = (
        customer["full_name"],
        examples["transactions"]["payer_name"],
        examples["beneficiaries"]["full_name"],
        examples["support_tickets"]["requester"],
    )
    name = re.sub(r"\s+(?:dev|vld|tst)-[0-9]+$", "", rng.choice(names)).strip()
    # Only non-routable formats and masked fragments are used for banking identifiers.
    uid = int(marker[:10], 16)

    def fragment(table: str) -> str:
        # Render new non-operational fragments without copying source identifiers.
        field = "customer_id" if table == "kyc" else "id"
        return f"{(uid ^ examples[table][field]) % 10000:04d}"

    masked = fragment("customers")
    prefix = rng.choice(("sample", "case", "entry", "ref"))
    return {
        "PERSON_NAME": name,
        "ADDRESS": customer["address"]
        .replace("Fictional Block dev", "Fictional Block")
        .replace("Fictional Block vld", "Fictional Block")
        .replace("Fictional Block tst", "Fictional Block"),
        "EMAIL": f"{prefix}.{uid % 10000000}@example.invalid",
        "PHONE": f"000-***-{masked}",
        "DATE_OF_BIRTH": customer["dob"],
        "AADHAAR": f"XXXX XXXX {fragment('kyc')}",
        "PAN": f"XXXXXX{fragment('kyc')}",
        "BANK_ACCOUNT": f"••••{fragment('accounts')}",
        "CARD": f"**** **** **** {fragment('cards')}",
        "UPI": f"{prefix}{uid % 10000000}@test.invalid",
        "CUSTOMER_ID": f"{prefix}-{masked}-{uid % 999}",
        "FINANCIAL_AMOUNT": f"₹{Decimal(examples['transactions']['amount']) / 100:,.2f}",
    }


def derived(root: Path, split: str, amount: int):
    index = SPLITS.index(split)
    rng = random.Random(42 + index)
    pools = {
        table: list(itertools.islice(rows(root / "editions/standard" / table / split), 768))
        for table in TABLES
    }
    if not all(pools.values()):
        raise ValueError("missing relational input")
    for i in range(amount):
        lang = tuple(FIELDS)[i % len(FIELDS)]
        marker = hashlib.sha256(f"relational/{split}/{i}".encode()).hexdigest()
        selected = {table: rng.choice(pool) for table, pool in pools.items()}
        values = safe_values(selected, marker, rng)
        gold = []
        parts = []
        for slot in range(rng.randint(1, 3)):
            label = tuple(SEMANTICS)[(i + slot + rng.randrange(12)) % len(SEMANTICS)]
            value = values[label]
            positive = bool(value) and i % 7 != 0 and (i % 5 != 0 or slot != 0)
            field = FIELDS[lang][tuple(SEMANTICS).index(label)]
            if not positive:
                case = (i + slot) % 4
                field = NEGATIVE[lang][case]
                value = (
                    values["CUSTOMER_ID"],
                    f"₹{i % 500}.{i % 99:02}",
                    values["DATE_OF_BIRTH"],
                    f"TEST!{i % 1000:03}",
                )[case]
            prefix = FRAMES[lang][index].format(field=field)
            if i % 11 == 0:
                prefix = prefix.replace(": ", "  →  ")
            if slot:
                parts.append(rng.choice((". ", "\n", " / ")))
            parts.append(prefix)
            start = sum(map(len, parts))
            parts.append(value)
            if positive:
                gold.append({"start": start, "end": start + len(value), "label": label})
            if i % 3 == 0:
                parts.append(FOLLOWUP[lang][index])
        yield {
            "text": "".join(parts),
            "entities": gold,
            "language": lang,
            "family": f"rendered/{split}/{lang}",
            "origin": "standard-relational",
        }


def annotated(root: Path, challenge: Path, split: str, limit: int):
    path = root / "labels/text" / f"{split}.parquet"
    for row in pq.read_table(path).to_pylist():
        lang = {"train": "en", "validation": "hi", "test": "ml"}[split]
        yield {
            "text": row["text"],
            "entities": row["entities"],
            "language": lang,
            "family": f"text-entities/{split}/{row['template']}",
            "origin": "text_entities",
        }
    accepted = 0
    for row in rows(challenge / split):
        if row["category"] != "unstructured_multilingual":
            continue
        text = json.loads(row["input_json"])["samples"][0]
        annotations = json.loads(row["spans_json"])
        if len(annotations) != 1 or annotations[0]["kind"] != "email":
            continue
        span = annotations[0]
        if not text[span["start"] : span["end"]].endswith("@example.invalid"):
            raise ValueError("invalid challenge email span")
        yield {
            "text": text,
            "entities": [{"start": span["start"], "end": span["end"], "label": "EMAIL"}],
            "language": row["language"],
            "family": f"challenge/{row['template_family']}",
            "origin": "privacy_challenge_spans",
        }
        accepted += 1
        if accepted == limit:
            break


def prepare(
    root: Path,
    challenge: Path,
    output: Path,
    size: int,
    reports: Path | None,
    holdout: str | None = None,
) -> dict:
    source = source_check(root, challenge, reports)
    output.mkdir(parents=True, exist_ok=True)
    seen = set()
    skeletons = {}
    families = {}
    metadata = {"source": source, "splits": {}, "labels": list(SEMANTICS), "seed": 42}
    if holdout:
        metadata["held_out_language"] = holdout
    for split, amount in zip(
        SPLITS, (size, max(250, size // 10), max(250, size // 10)), strict=True
    ):
        batch = []
        labels: Counter = Counter()
        languages: Counter = Counter()
        origins: Counter = Counter()
        pairs = itertools.chain(
            annotated(root, challenge, split, max(30, amount // 10)),
            derived(root, split, amount * (10 if holdout else 4)),
        )
        schema = pa.schema(
            [
                ("text", pa.string()),
                (
                    "entities",
                    pa.list_(
                        pa.struct(
                            [
                                ("start", pa.int64()),
                                ("end", pa.int64()),
                                ("label", pa.string()),
                            ]
                        )
                    ),
                ),
                ("language", pa.string()),
                ("family", pa.string()),
                ("origin", pa.string()),
            ]
        )
        count = 0
        with pq.ParquetWriter(output / f"{split}.parquet", schema, compression="zstd") as writer:
            for row in pairs:
                if holdout and (
                    row["language"] != holdout
                    if split == "test"
                    else row["language"] in {holdout, "mixed"}
                ):
                    continue
                text = row["text"]
                validate_spans(text, row["entities"])
                normalized = " ".join(unicodedata.normalize("NFKC", text).casefold().split())
                key = hashlib.sha256(normalized.encode()).digest()
                if key in seen:
                    continue
                skeleton = text
                for annotation in reversed(row["entities"]):
                    a, b = annotation["start"], annotation["end"]
                    skeleton = skeleton[:a] + "<entity>" + skeleton[b:]
                shape = re.sub(r"\d+", "#", " ".join(skeleton.casefold().split()))
                shape_key = hashlib.sha256(shape.encode()).digest()
                if skeletons.setdefault(shape_key, split) != split:
                    continue
                if families.setdefault(row["family"], split) != split:
                    raise ValueError("template family crossed splits")
                seen.add(key)
                labels.update(span["label"] for span in row["entities"])
                languages[row["language"]] += 1
                origins[row["origin"]] += 1
                batch.append(row)
                count += 1
                if len(batch) == 512 or count == amount:
                    writer.write_table(pa.Table.from_pylist(batch, schema=schema))
                    batch.clear()
                if count == amount:
                    break
        if count != amount or set(labels) != set(SEMANTICS):
            raise ValueError("insufficient documents or label coverage")
        metadata["splits"][split] = {
            "documents": count,
            "labels": dict(labels),
            "languages": dict(languages),
            "origins": dict(origins),
            "sha256": checksum(output / f"{split}.parquet"),
        }
    (output / "manifest.json").write_text(json.dumps(metadata, indent=2) + "\n")
    return metadata


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--bank", type=Path, default=Path("data/bankbench"))
    parser.add_argument("--challenge", type=Path, default=Path("data/privacy-challenge-extension"))
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--train-documents", type=int, default=2000)
    parser.add_argument("--download", action="store_true")
    parser.add_argument("--holdout-language", choices=("hi", "te", "ml"))
    args = parser.parse_args()
    if args.download:
        remote(args.bank)
        args.challenge = args.bank / "labels/privacy_challenge"
    print(
        json.dumps(
            prepare(
                args.bank,
                args.challenge,
                args.output,
                args.train_documents,
                None,
                args.holdout_language,
            )
        )
    )


if __name__ == "__main__":
    main()
