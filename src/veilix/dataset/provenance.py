import hashlib
import json
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime
from pathlib import Path

import httpx
from huggingface_hub import HfApi, hf_hub_download

VIEWER = "https://datasets-server.huggingface.co"
CANDIDATES = {
    "adwaith06/indic-synthetic-profiles": (
        "schema_reference",
        "Synthetic Indian identity field inventory. Do not reuse identifiers.",
    ),
    "AgamiAI/Indian-Bank-Statements": (
        "schema_reference",
        "Indian statement structure and payments vocabulary. Do not reuse statement rows.",
    ),
    "PolyAI/banking77": (
        "intent_reference",
        "Banking support intents. Does not provide a relational financial corpus.",
    ),
    "maskflow-ai/indiapii-bench": (
        "independent_evaluation",
        "Synthetic Indian entity spans and hard negatives. No generation or rule tuning.",
    ),
    "ai4privacy/pii-masking-openpii-1.5m": (
        "independent_evaluation",
        "Multilingual labelled text. No release ingestion and no identity joins.",
    ),
    "EpiphanyTech/SynSEPA": (
        "rejected",
        "European payment formats and geography are outside the Indian relational release.",
    ),
    "TARizvi/indian-bank-txn-parsing": (
        "format_reference",
        "Synthetic Indian statement and SMS format reference. No copied samples.",
    ),
    "efimdg/ru-banking-100k-synthetic": (
        "rejected",
        "Russian banking distribution and language mismatch.",
    ),
}
SYNTHETIC_CLAIMS = {
    "adwaith06/indic-synthetic-profiles": "Card describes Faker-generated records.",
    "AgamiAI/Indian-Bank-Statements": "Card identifies generated synthetic statements.",
    "PolyAI/banking77": "Intent-labelled utterances without established synthetic origins.",
    "maskflow-ai/indiapii-bench": "Card describes seeded entities and valid checksums.",
    "ai4privacy/pii-masking-openpii-1.5m": "Card describes synthetic examples and labels.",
    "EpiphanyTech/SynSEPA": "Card describes synthetic SEPA payment data.",
    "TARizvi/indian-bank-txn-parsing": "Card describes seeded statement and SMS generation.",
    "efimdg/ru-banking-100k-synthetic": "Repository is described as synthetic by its publisher.",
}


def inspect_source(dataset_id: str) -> dict:
    disposition, reason = CANDIDATES[dataset_id]
    item = {
        "id": dataset_id,
        "url": f"https://huggingface.co/datasets/{dataset_id}",
        "disposition": disposition,
        "reason": reason,
        "synthetic_status": SYNTHETIC_CLAIMS[dataset_id],
        "accepted_rows": 0,
        "redistribution": "Upstream terms apply. No upstream records are redistributed.",
    }
    try:
        api = HfApi(token=False)
        info = api.dataset_info(dataset_id, files_metadata=True)
        if not info.sha:
            return {**item, "availability": "revision_unavailable"}
        item.update(
            availability="verified",
            revision=info.sha,
            gated=info.gated,
            private=info.private,
            license=(info.card_data.get("license") if info.card_data else None),
            files=[{"path": entry.rfilename, "bytes": entry.size} for entry in info.siblings or []],
            card=f"{item['url']}/blob/{info.sha}/README.md",
        )
        card = Path(
            hf_hub_download(
                dataset_id, "README.md", repo_type="dataset", revision=info.sha, token=False
            )
        )
        item["card_sha256"] = hashlib.sha256(card.read_bytes()).hexdigest()
        with httpx.Client(timeout=15, trust_env=False) as client:
            response = client.get(f"{VIEWER}/splits", params={"dataset": dataset_id})
            if not response.is_success:
                return {**item, "viewer_status": response.status_code}
            splits = response.json().get("splits", [])
            item["splits"] = [{"config": x["config"], "split": x["split"]} for x in splits]
            if splits:
                sample = splits[0]
                features = client.get(
                    f"{VIEWER}/first-rows",
                    params={
                        "dataset": dataset_id,
                        "config": sample["config"],
                        "split": sample["split"],
                    },
                )
                item["viewer_status"] = features.status_code
                if features.is_success:
                    item["viewer_features"] = features.json().get("features", [])
            size = client.get(f"{VIEWER}/size", params={"dataset": dataset_id})
            if size.is_success:
                item["viewer_size"] = size.json().get("size", {}).get("dataset", {}).get("num_rows")
    except Exception as error:
        item["inspection_error"] = type(error).__name__
    return item


def prepare(path: Path) -> list[dict]:
    with ThreadPoolExecutor(max_workers=4) as pool:
        sources = list(pool.map(inspect_source, CANDIDATES))
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        json.dumps(
            {
                "format": 1,
                "checked_at": datetime.now(UTC).isoformat(),
                "sources": sources,
            },
            indent=2,
            ensure_ascii=False,
        )
        + "\n"
    )
    return sources
