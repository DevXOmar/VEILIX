"""Read committed release and evaluation records without network access."""

import json
from collections import Counter
from functools import lru_cache
from pathlib import Path
from typing import Any

REPOSITORY = "XOmar/VEILIX-BankBench"
EDITIONS = ("smoke", "standard", "large", "stress")


@lru_cache(maxsize=8)
def research_record(docs: Path) -> dict[str, Any]:
    def read(path: str) -> Any:
        try:
            return json.loads((docs / path).read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return None

    audit = (read("bankbench/viewer-audit.json") or {}).get(REPOSITORY)
    editions: list[dict[str, Any]] = []
    for edition in EDITIONS:
        manifest = read(f"bankbench/manifests/manifest-{edition}.json")
        if manifest is None:
            continue
        splits: Counter[str] = Counter()
        for shard in manifest["shards"]:
            splits[shard["split"]] += shard["rows"]
        editions.append(
            {
                "edition": edition,
                "rows": manifest["generated_rows"],
                "counts": manifest["counts"],
                "splits": dict(splits),
            }
        )
    published = None
    if audit:
        published = {
            "repository": REPOSITORY,
            "revision": audit["revision"],
            "records": audit["physical_rows"],
            "parquet_files": audit["parquet_files"],
            "configs": audit["configs"],
            "config_splits": audit["splits"],
            "viewer": audit["viewer"],
            "indexed_config_counts": audit["visible_config_counts"],
            "challenge_records": audit["visible_config_counts"].get("privacy_challenge"),
            "relational_rows": sum(edition["rows"] for edition in editions)
            if len(editions) == len(EDITIONS)
            else None,
            "transactions": sum(edition["counts"]["transactions"] for edition in editions)
            if len(editions) == len(EDITIONS)
            else None,
        }
    return {
        "published": published,
        "release_editions": editions,
        "structured_evaluation": read("results-bankbench.json"),
        "entity_evaluation": read("results-entities.json"),
        "contextual_evaluation": read("er/paired-pilot.json"),
    }
