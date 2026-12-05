"""Verify a pinned public release independently of the latest Viewer index."""

import argparse
import json
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import httpx
from datasets import load_dataset
from huggingface_hub import HfApi

from veilix.dataset.inventory import inventory, resolve_mappings, viewer_status
from veilix.dataset.publish import REPO, changed_files


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--repo", default=REPO)
    parser.add_argument("--revision", default="main")
    parser.add_argument("--root", type=Path, default=Path("data/bankbench"))
    parser.add_argument("--extension", type=Path, default=Path("data/privacy-challenge-extension"))
    parser.add_argument("--require-viewer", action="store_true")
    args = parser.parse_args()
    api = HfApi(token=False)
    local = inventory(args.root, args.extension)
    remote = api.dataset_info(args.repo, revision=args.revision, files_metadata=True)
    files = {f.rfilename: f for f in remote.siblings or []}
    if remote.private or set(files) != local.files.keys() | {"README.md", ".gitattributes"}:
        raise ValueError("public file inventory mismatch")
    if differences := changed_files(local.files, files):
        raise ValueError(f"published checksum or size mismatch: {differences}")
    parquet = {name for name in files if name.endswith(".parquet")}
    configs = remote.card_data.get("configs", [])
    mapped = resolve_mappings(configs, parquet)
    if mapped != local.mappings:
        raise ValueError("published mappings differ from the release manifests")
    counts = local.counts
    print(f"{remote.sha}: verified {sum(counts.values()):,} physical and mapped rows", flush=True)

    def stream(config: dict) -> int:
        name = config["config_name"]
        splits = load_dataset(args.repo, name, revision=remote.sha, streaming=True, token=False)
        if set(splits) != {split for c, split in counts if name == c}:
            raise ValueError(f"stream split mismatch: {name}")
        for split in splits.values():
            next(iter(split))
        return len(splits)

    with ThreadPoolExecutor(max_workers=4) as pool:
        streamed = sum(pool.map(stream, configs))
    current = api.dataset_info(args.repo).sha
    with httpx.Client(timeout=30) as client:
        responses = {}
        for endpoint in ("size", "splits", "parquet", "is-valid"):
            response = client.get(
                f"https://datasets-server.huggingface.co/{endpoint}",
                params={"dataset": args.repo},
            )
            responses[endpoint] = response.json() | {"http_status": response.status_code}
    still_current = api.dataset_info(args.repo).sha == current == remote.sha
    status = viewer_status(counts, responses, still_current=still_current)
    print(
        json.dumps(
            {
                "revision": remote.sha,
                "configs": len(configs),
                "splits": streamed,
                "physical_rows": sum(counts.values()),
                "mapped_rows": sum(counts.values()),
                "parquet_files": len(parquet),
                "viewer": status,
            },
            indent=2,
        )
    )
    if args.require_viewer and not status["ready"]:
        raise SystemExit(2)


if __name__ == "__main__":
    main()
