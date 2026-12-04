import hashlib
import json
import os
import re
from collections import Counter
from dataclasses import asdict
from pathlib import Path

import pyarrow as pa
import pyarrow.parquet as pq
from sqlalchemy import URL, BigInteger, create_engine
from sqlalchemy.dialects import postgresql, sqlite
from sqlalchemy.schema import CreateTable

from veilix.dataset.challenges import examples
from veilix.dataset.fixture import metadata
from veilix.dataset.generator import (
    CHANNELS,
    EDITIONS,
    GENERATION,
    SPLITS,
    TABLES,
    Partition,
    column_labels,
    dictionary,
    partitions,
    record,
    rows,
)
from veilix.dataset.policy_cases import cases

CHUNK = 25_000
SAFE_FIELDS = {
    "email": r"vx-(?:dev|vld|tst)-[0-9]{7}@example\.invalid",
    "phone": r"00[0-2][0-9]{7}",
    "aadhaar": r"VX-A-(?:dev|vld|tst)-[0-9]{7}",
    "pan": r"VX-P-(?:dev|vld|tst)-[0-9]{7}",
    "account_number": r"VX-ACCOUNT-(?:dev|vld|tst)-[0-9]{7}",
    "card_number": r"VX-CARD-(?:dev|vld|tst)-[0-9]{7}",
    "upi_id": r"vx-vpa-(?:dev|vld|tst)-[0-9]{7}@example\.invalid",
    "ifsc": r"VX![0-2][0-9]{5}",
}
RELATIONSHIPS = [
    {
        "from_table": "customers",
        "from_column": "full_name",
        "to_table": "transactions",
        "to_column": "payer_name",
        "expected": True,
        "basis": "transactions.account_id -> accounts.customer_id -> customers.id",
    },
    {
        "from_table": "customers",
        "from_column": "full_name",
        "to_table": "support_tickets",
        "to_column": "requester",
        "expected": True,
        "basis": "support_tickets.customer_id -> customers.id",
    },
    {
        "from_table": "customers",
        "from_column": "full_name",
        "to_table": "beneficiaries",
        "to_column": "full_name",
        "expected": False,
        "basis": "Independently generated beneficiary names",
    },
]
WORKED = (
    "SELECT t.payer_name AS client, a.balance FROM transactions t "
    "JOIN accounts a ON t.account_id = a.id"
)


def json_out(file: Path, data: object) -> None:
    file.parent.mkdir(parents=True, exist_ok=True)
    temporary = file.with_suffix(file.suffix + ".partial")
    temporary.write_text(json.dumps(data, ensure_ascii=False, indent=2, sort_keys=True) + "\n")
    temporary.replace(file)


def sha(path: Path) -> str:
    with path.open("rb") as file:
        return hashlib.file_digest(file, "sha256").hexdigest()


def arrow_schema(table: str) -> pa.Schema:
    return pa.schema(
        [
            pa.field(
                col.name,
                pa.int64() if isinstance(col.type, BigInteger) else pa.string(),
                nullable=col.nullable,
            )
            for col in metadata.tables[table].c
        ]
    )


def write_shard(path: Path, records: list[dict], schema: pa.Schema | None = None) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".partial")
    pq.write_table(pa.Table.from_pylist(records, schema=schema), tmp, compression="zstd")
    tmp.replace(path)


def supplement(root: Path) -> None:
    for dialect, engine in (("sqlite", sqlite.dialect()), ("postgresql", postgresql.dialect())):
        statements = [
            str(CreateTable(table).compile(dialect=engine)).strip()
            for table in metadata.sorted_tables
        ]
        (root / f"{dialect}.sql").write_text(";\n\n".join(statements) + ";\n")
    json_out(root / "dictionary.json", dictionary())
    write_shard(root / "labels" / "columns.parquet", column_labels())
    write_shard(root / "labels" / "relationships.parquet", RELATIONSHIPS)
    policy = [
        {"case": "worked-example", "role": role, "sql": WORKED, "actions": actions, "allowed": True}
        for role, actions in {
            "SUPPORT": ["PARTIAL_MASK", "REDACT"],
            "ANALYST": ["HASH", "ALLOW"],
            "AUDITOR": ["ALLOW", "ALLOW"],
            "DBA": ["REDACT", "REDACT"],
        }.items()
    ]
    policy.append(
        {
            "case": "restricted-balance",
            "role": "SUPPORT",
            "allowed": False,
            "sql": "SELECT id FROM accounts WHERE balance > 42500",
            "actions": [],
        }
    )
    write_shard(root / "labels" / "query_policy.parquet", policy)
    write_shard(root / "labels" / "policy_evaluation.parquet", [asdict(case) for case in cases()])
    for split, templates in {
        "train": ["Email for receipts", "Write to", "Account correspondence"],
        "validation": ["ईमेल संपर्क", "पत्र प्राप्त करने हेतु", "पुष्टि भेजें"],
        "test": ["വിവരങ്ങൾക്ക് ഇമെയിൽ", "രസീത് അയയ്ക്കുക", "അറിയിപ്പുകൾക്കായി"],
    }.items():
        annotations = []
        for i in range(120):
            value = f"vx-text-{split}-{i:03d}@example.invalid"
            prefix = templates[i % len(templates)] + " "
            text = prefix + value + "."
            annotations.append(
                {
                    "id": f"vx-text-{split}-{i:03d}",
                    "text": text,
                    "template": i % len(templates),
                    "entities": [
                        {"start": len(prefix), "end": len(prefix) + len(value), "label": "EMAIL"}
                    ],
                }
            )
        annotations.extend(
            {
                "id": f"vx-negative-{split}-{i}",
                "text": f"{example} [code VX!{i:05d}]",
                "template": i,
                "entities": [],
            }
            for i, example in enumerate(templates)
        )
        write_shard(root / "labels" / "text" / f"{split}.parquet", annotations)
        write_shard(root / "labels" / "relational" / f"{split}.parquet", examples(split))


def generate(
    root: Path,
    edition: str,
    seed: int = 790,
    transactions: int | None = None,
    provenance: Path | None = None,
) -> dict:
    root.mkdir(parents=True, exist_ok=True)
    source_hash = sha(provenance) if provenance else None
    specification = {
        "edition": edition,
        "seed": seed,
        "generation": GENERATION,
        "transaction_override": transactions,
        "upstream_metadata_sha256": source_hash,
    }
    build_file = root / ".build" / f"{edition}.json"
    if build_file.exists() and json.loads(build_file.read_text()) != specification:
        raise ValueError("build specification differs from the existing release")
    json_out(build_file, specification)
    entries = []
    for part in partitions(edition, seed, transactions):
        for table, count in part.counts.items():
            for shard, start in enumerate(range(1, count + 1, CHUNK)):
                stop = min(count + 1, start + CHUNK)
                relative = Path("editions", edition, table, part.name, f"part-{shard:05d}.parquet")
                target = root / relative
                checkpoint = root / ".build" / relative.with_suffix(".json")
                saved = json.loads(checkpoint.read_bytes()) if checkpoint.exists() else None
                if not target.exists() or not saved or sha(target) != saved["sha256"]:
                    write_shard(target, list(rows(part, table, start, stop)), arrow_schema(table))
                    saved = {
                        "path": relative.as_posix(),
                        "rows": stop - start,
                        "sha256": sha(target),
                        "bytes": target.stat().st_size,
                        "table": table,
                        "split": part.name,
                    }
                    json_out(checkpoint, saved)
                entries.append(saved)
    counter: Counter[str] = Counter()
    for item in entries:
        counter[str(item["table"])] += int(item["rows"])
    manifest = {
        **specification,
        "counts": dict(counter),
        "generated_rows": sum(counter.values()),
        "upstream_rows_accepted": 0,
        "upstream_rows_ingested": 0,
        "shards": entries,
    }
    json_out(root / f"manifest-{edition}.json", manifest)
    if provenance is not None:
        (root / "sources.json").write_bytes(provenance.read_bytes())
    supplement(root)
    return manifest


def safe_data(table: str, row: dict, part: Partition) -> None:
    for column, regexp in SAFE_FIELDS.items():
        value = row.get(column)
        if value is not None and not re.fullmatch(regexp, value):
            raise ValueError(f"{table}.{column}: unsafe identifier namespace")
    if (
        "full_name" in row
        and not row["full_name"].startswith("Fictional beneficiary")
        and f" {part.label}-" not in row["full_name"]
    ):
        raise ValueError(f"{table}: unexpected identity namespace")
    for column in ("body", "narration"):
        text = row.get(column)
        if text is None:
            continue
        if any(
            not word.rstrip(").,").endswith("@example.invalid")
            for word in text.split()
            if "@" in word
        ):
            raise ValueError(f"{table}.{column}: text contains an unexpected address")
        if re.search(r"[0-9]{8,}", text):
            raise ValueError(f"{table}.{column}: text contains an unexpected numeric identifier")


def verify(root: Path, edition: str, *, reproducible: bool = False) -> dict:
    if edition not in EDITIONS:
        raise ValueError("unknown edition")
    manifest = json.loads((root / f"manifest-{edition}.json").read_text())
    if manifest.get("edition") != edition or manifest.get("generation") != GENERATION:
        raise ValueError("manifest generation mismatch")
    if (
        manifest["upstream_metadata_sha256"]
        and sha(root / "sources.json") != manifest["upstream_metadata_sha256"]
    ):
        raise ValueError("source provenance hash mismatch")
    if manifest["upstream_rows_ingested"] != 0 or manifest["upstream_rows_accepted"] != 0:
        raise ValueError("release must contain only original generated records")
    parts = partitions(edition, manifest["seed"], manifest["transaction_override"])
    total: Counter[str] = Counter()
    checked_paths = set()
    for part in parts:
        running_balances = {}
        opening_balances = {}
        for table in TABLES:
            expected_id = part.offset + 1
            relevant = [
                entry
                for entry in manifest["shards"]
                if entry["split"] == part.name and entry["table"] == table
            ]
            for number, entry in enumerate(relevant):
                required = f"editions/{edition}/{table}/{part.name}/part-{number:05d}.parquet"
                if entry["path"] != required or required in checked_paths:
                    raise ValueError("unexpected or repeated shard path")
                checked_paths.add(required)
                path = root / required
                if (
                    not path.is_file()
                    or not path.resolve().is_relative_to(root.resolve())
                    or path.is_symlink()
                    or sha(path) != entry["sha256"]
                ):
                    raise ValueError("shard hash mismatch")
                reader = pq.ParquetFile(path)
                if (
                    reader.schema_arrow != arrow_schema(table)
                    or reader.metadata.num_rows != entry["rows"]
                ):
                    raise ValueError("shard shape mismatch")
                for batch in reader.iter_batches(batch_size=8192):
                    for row in batch.to_pylist():
                        if row["id"] != expected_id:
                            raise ValueError("PK continuity or uniqueness check failed")
                        if reproducible and record(part, table, expected_id - part.offset) != row:
                            raise ValueError(
                                "shard row differs from the documented synthetic generator"
                            )
                        expected_id += 1
                        for foreign in metadata.tables[table].foreign_keys:
                            key = row[foreign.parent.name]
                            if (
                                not part.offset
                                < key
                                <= part.offset + part.counts[foreign.column.table.name]
                            ):
                                raise ValueError(
                                    "FK points outside its split or references a missing row"
                                )
                        safe_data(table, row, part)
                        if table == "accounts":
                            opening_balances[row["id"]] = row["opening_balance"]
                            running_balances[row["id"]] = row["balance"]
                        if table == "transactions":
                            account = row["account_id"]
                            if row["channel"] not in CHANNELS or not part.start.year == int(
                                row["transaction_date"][:4]
                            ):
                                raise ValueError("transaction channel or date invalid")
                            if row["amount"] <= 0 or row["direction"] not in {"CREDIT", "DEBIT"}:
                                raise ValueError("transaction direction or amount invalid")
                            sign = 1 if row["direction"] == "CREDIT" else -1
                            opening_balances[account] += sign * row["amount"]
                            if opening_balances[account] < 0:
                                raise ValueError("transaction unexpectedly overdraws its account")
                total[table] += entry["rows"]
            if expected_id - 1 - part.offset != part.counts[table]:
                raise ValueError("partition count mismatch")
        if opening_balances != running_balances:
            raise ValueError("account balance reconciliation failed")
    if len(checked_paths) != len(manifest["shards"]) or total != manifest["counts"]:
        raise ValueError("manifest counts or unexpected shards")
    return {
        "edition": edition,
        "status": "verified",
        "tables": len(total),
        "shards": len(checked_paths),
        "counts": dict(total),
        "generated_rows": sum(total.values()),
        "checks": [
            "schema",
            "sha256",
            "row_counts",
            "primary_keys",
            "foreign_keys",
            "identifier_namespaces",
            "split_isolation",
            "account_reconciliation",
        ],
    }


def load_bank(
    root: Path,
    edition: str,
    split: str,
    location: Path | str,
    namespace: str = "public",
) -> dict[str, int]:
    validate = verify(root, edition)
    if split not in SPLITS:
        raise ValueError("unknown split")
    manifest = json.loads((root / f"manifest-{edition}.json").read_text())
    local = isinstance(location, Path)
    if isinstance(location, Path):
        location.parent.mkdir(parents=True, mode=0o700, exist_ok=True)
        with os.fdopen(os.open(location, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), "wb"):
            pass
        url: str | URL = URL.create("sqlite", database=str(location))
    else:
        url = location
    engine = create_engine(url, hide_parameters=True)
    loaded = Counter()
    try:
        with engine.begin() as conn:
            if local:
                conn.exec_driver_sql("PRAGMA foreign_keys=ON")
            else:
                conn = conn.execution_options(schema_translate_map={None: namespace})
            metadata.create_all(conn, checkfirst=False)
            for table in metadata.sorted_tables:
                for entry in manifest["shards"]:
                    if entry["table"] != table.name or entry["split"] != split:
                        continue
                    file = pq.ParquetFile(root / entry["path"])
                    for group in file.iter_batches(batch_size=4096):
                        conn.execute(table.insert(), group.to_pylist())
                        loaded[table.name] += group.num_rows
            if local and conn.exec_driver_sql("PRAGMA foreign_key_check").first() is not None:
                raise ValueError("database foreign key verification failed")
    finally:
        engine.dispose()
    if len(loaded) != validate["tables"]:
        raise ValueError("database import table count mismatch")
    return dict(loaded)
