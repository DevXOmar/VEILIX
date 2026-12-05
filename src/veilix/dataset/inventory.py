"""Shared physical inventory and mapping checks for BankBench releases."""

import json
from collections import Counter
from dataclasses import dataclass
from pathlib import Path, PurePosixPath

import pyarrow.parquet as pq

from veilix.dataset.generator import EDITIONS, SPLITS, partitions
from veilix.dataset.release import sha

EXTENSION = "labels/privacy_challenge"
SUPPLEMENTS = {
    "column_labels": {"train": "labels/columns.parquet"},
    "relationship_labels": {"train": "labels/relationships.parquet"},
    "query_policy": {"train": "labels/query_policy.parquet"},
    "policy_evaluation": {"train": "labels/policy_evaluation.parquet"},
    "text_entities": {split: f"labels/text/{split}.parquet" for split in SPLITS},
    "relational_challenges": {split: f"labels/relational/{split}.parquet" for split in SPLITS},
}


@dataclass(frozen=True)
class Inventory:
    files: dict[str, Path]
    mappings: dict[tuple[str, str], list[str]]
    counts: dict[tuple[str, str], int]


def resolve_mappings(configs: list[dict], parquet: set[str]) -> dict[tuple[str, str], list[str]]:
    mapping = {}
    used: Counter[str] = Counter()
    names = set()
    for config in configs:
        name = config["config_name"]
        if name in names:
            raise ValueError(f"duplicate configuration: {name}")
        names.add(name)
        for entry in config["data_files"]:
            key = (name, entry["split"])
            if key in mapping:
                raise ValueError(f"duplicate split: {key}")
            patterns = entry["path"] if isinstance(entry["path"], list) else [entry["path"]]
            matches = []
            for pattern in patterns:
                selected = sorted(
                    path
                    for path in parquet
                    if len(PurePosixPath(path).parts) == len(PurePosixPath(pattern).parts)
                    and PurePosixPath(path).match(pattern)
                )
                if not selected:
                    raise ValueError(f"unmatched Parquet mapping: {pattern}")
                matches.extend(selected)
            used.update(matches)
            mapping[key] = sorted(matches)
    if duplicate := sorted(path for path, count in used.items() if count != 1):
        raise ValueError(f"duplicate Parquet mappings: {duplicate}")
    if unmapped := sorted(parquet - used.keys()):
        raise ValueError(f"unmapped Parquet files: {unmapped}")
    return mapping


def inventory(root: Path, extension: Path) -> Inventory:
    files = {
        name: root / name
        for name in ("dictionary.json", "sources.json", "sqlite.sql", "postgresql.sql")
    }
    mapping: dict[tuple[str, str], list[str]] = {}
    counts: Counter[tuple[str, str]] = Counter()
    editions = [(edition, root / f"manifest-{edition}.json") for edition in EDITIONS]
    for edition, path in [*editions, ("privacy_challenge", extension / "manifest.json")]:
        extra = edition == "privacy_challenge"
        manifest = json.loads(path.read_text())
        files[f"{EXTENSION}/manifest.json" if extra else path.name] = path
        for shard in manifest["shards"]:
            relative = shard["path"]
            parsed = PurePosixPath(relative)
            if parsed.is_absolute() or ".." in parsed.parts or parsed.suffix != ".parquet":
                raise ValueError(f"invalid manifest path: {relative}")
            name = f"{EXTENSION}/{relative}" if extra else relative
            local = (extension if extra else root) / relative
            if (
                name in files
                or local.stat().st_size != shard["bytes"]
                or sha(local) != shard["sha256"]
            ):
                raise ValueError(f"duplicate or corrupt shard: {name}")
            rows = pq.ParquetFile(local).metadata.num_rows
            if rows != shard["rows"]:
                raise ValueError(f"manifest row count differs: {name}")
            files[name] = local
            key = (edition if extra else f"{edition}_{shard['table']}", shard["split"])
            mapping.setdefault(key, []).append(name)
            counts[key] += rows
        if extra:
            observed = {split: counts[edition, split] for split in SPLITS}
            if observed != manifest["counts"] or sum(observed.values()) != manifest["total_rows"]:
                raise ValueError("privacy challenge totals differ from manifest")
        else:
            expected = {
                (f"{edition}_{table}", part.name): count
                for part in partitions(edition, manifest["seed"])
                for table, count in part.counts.items()
            }
            actual = {
                key: count for key, count in counts.items() if key[0].startswith(edition + "_")
            }
            if actual != expected:
                raise ValueError(f"edition split totals differ from generator: {edition}")
    for config, splits in SUPPLEMENTS.items():
        for split, pattern in splits.items():
            matched = sorted(root.glob(pattern))
            if not matched:
                raise ValueError(f"missing supplementary files: {pattern}")
            key = (config, split)
            for local in matched:
                name = local.relative_to(root).as_posix()
                if name in files:
                    raise ValueError(f"duplicate supplementary path: {name}")
                files[name] = local
                mapping.setdefault(key, []).append(name)
                counts[key] += pq.ParquetFile(local).metadata.num_rows
    declared = {path.resolve() for name, path in files.items() if name.endswith(".parquet")}
    observed_files = {
        path.resolve() for folder in (root, extension) for path in folder.rglob("*.parquet")
    }
    if declared != observed_files:
        raise ValueError("local Parquet inventory contains unmapped files")
    for key, paths in mapping.items():
        schemas = [pq.ParquetFile(files[path]).schema_arrow for path in paths]
        if any(schema != schemas[0] for schema in schemas):
            raise ValueError(f"inconsistent schema: {key}")
    return Inventory(files, {key: sorted(paths) for key, paths in mapping.items()}, dict(counts))


def viewer_status(expected: dict[tuple[str, str], int], responses: dict, *, still_current: bool):
    size = responses["size"].get("size", {}) or {}
    reported = {
        (entry["config"], entry["split"]): entry["num_rows"] for entry in size.get("splits", [])
    }
    listed = {(entry["config"], entry["split"]) for entry in responses["splits"].get("splits", [])}
    parquet_splits = {
        (entry["config"], entry["split"]) for entry in responses["parquet"].get("parquet_files", [])
    }
    pending = {
        endpoint: data.get("pending", [])
        for endpoint, data in responses.items()
        if data.get("pending")
    }
    failed = {
        endpoint: data.get("failed", [])
        for endpoint, data in responses.items()
        if data.get("failed")
    }
    partial = [endpoint for endpoint, data in responses.items() if data.get("partial")]
    errors = {
        endpoint: {"status": data.get("http_status"), "error": data.get("error")}
        for endpoint, data in responses.items()
        if data.get("http_status", 200) != 200 or data.get("error")
    }
    total = size.get("dataset", {}).get("num_rows")
    return {
        "ready": bool(
            still_current
            and not (pending or failed or partial or errors)
            and reported == expected
            and total == sum(expected.values())
            and listed == parquet_splits == expected.keys()
            and responses["is-valid"].get("viewer")
        ),
        "tracks_current_revision": still_current,
        "indexed_rows": total,
        "missing_counts": [list(pair) for pair in sorted(expected.keys() - reported.keys())],
        "unexpected_counts": [list(pair) for pair in sorted(reported.keys() - expected.keys())],
        "wrong_counts": [
            {"config": c, "split": s, "expected": expected[c, s], "indexed": reported[c, s]}
            for c, s in sorted(expected.keys() & reported.keys())
            if expected[c, s] != reported[c, s]
        ],
        "recognized_splits": len(listed),
        "indexed_parquet_splits": len(parquet_splits),
        "pending": pending,
        "failed": failed,
        "partial": partial,
        "errors": errors,
    }
