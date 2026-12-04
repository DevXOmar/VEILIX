"""Independently check the public BankBench revision and Viewer index."""

import json
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import httpx
import pyarrow.parquet as pq
from datasets import load_dataset
from huggingface_hub import HfApi, hf_hub_download

from veilix.dataset.generator import EDITIONS
from veilix.dataset.publish import REPO, configurations
from veilix.dataset.release import sha


def main() -> None:
    root = Path("data/bankbench")
    api = HfApi(token=False)
    remote = api.dataset_info(REPO, files_metadata=True, token=False)
    assert not remote.private and remote.sha
    configs = configurations(list(EDITIONS))
    card = list(remote.card_data.get("configs"))
    assert {entry["config_name"] for entry in card} == configs.keys()
    assert [entry["config_name"] for entry in card if entry.get("default")] == [
        "standard_transactions"
    ]
    files = {file.rfilename: file for file in remote.siblings or []}
    expected = {"README.md", "dictionary.json", "postgresql.sql", "sqlite.sql", "sources.json"}
    expected.update(f"manifest-{edition}.json" for edition in EDITIONS)

    def fetch(path: str) -> Path:
        return Path(
            hf_hub_download(
                REPO,
                path,
                repo_type="dataset",
                revision=remote.sha,
                token=False,
            )
        )

    def check(path: str) -> tuple[int, object]:
        local = root / path
        copied = fetch(path)
        assert copied.stat().st_size == files[path].size == local.stat().st_size, path
        assert sha(copied) == sha(local), path
        if path.endswith(".parquet"):
            parquet = pq.ParquetFile(copied)
            return parquet.metadata.num_rows, parquet.schema_arrow
        return 0, None

    paths_by_split = {
        (config, split): sorted(p.relative_to(root).as_posix() for p in root.glob(glob))
        for config, splits in configs.items()
        for split, glob in splits.items()
    }
    mapped = [path for paths in paths_by_split.values() for path in paths]
    assert len(set(mapped)) == len(mapped)
    expected.update(mapped)
    assert set(files) == expected | {".gitattributes"}
    with ThreadPoolExecutor(max_workers=6) as pool:
        metadata = dict(zip(sorted(expected), pool.map(check, sorted(expected)), strict=True))
    for edition in EDITIONS:
        manifest = json.loads((root / f"manifest-{edition}.json").read_text())
        for shard in manifest["shards"]:
            assert metadata[shard["path"]][0] == shard["rows"], shard["path"]
    default_row = next(
        iter(
            load_dataset(
                REPO,
                split="train",
                revision=remote.sha,
                streaming=True,
                token=False,
            )
        )
    )
    assert {"payer_name", "amount"} <= default_row.keys()
    counts = {}
    for (config, split), paths in paths_by_split.items():
        assert paths and all(metadata[path][1] == metadata[paths[0]][1] for path in paths)
        counts[config, split] = sum(metadata[path][0] for path in paths)
    for config, splits in configs.items():
        streamed = load_dataset(REPO, config, revision=remote.sha, streaming=True, token=False)
        assert set(streamed) == set(splits), config
        for split in splits:
            next(iter(streamed[split]))
    with httpx.Client(timeout=25) as client:

        def viewer(endpoint: str, **params):
            return client.get(
                f"https://datasets-server.huggingface.co/{endpoint}",
                params={"dataset": REPO, **params},
            )

        discovered = viewer("splits").json()
        indexed = {(item["config"], item["split"]) for item in discovered.get("splits", [])}
        sizes = viewer("size").json().get("size", {})
        viewer_counts = {
            (entry["config"], entry["split"]): entry["num_rows"]
            for entry in sizes.get("splits", [])
        }
        with ThreadPoolExecutor(max_workers=6) as pool:
            first_rows = sum(
                pool.map(
                    lambda pair: viewer("first-rows", config=pair[0], split=pair[1]).is_success,
                    sorted(counts),
                )
            )
        parquet_index = viewer("parquet")
        parquet_files = parquet_index.json().get("parquet_files", [])

    print(
        json.dumps(
            {
                "revision": remote.sha,
                "configs": len(configs),
                "splits": len(counts),
                "parquet_files": len(mapped),
                "files": len(files),
                "storage_bytes": sum(f.size or 0 for f in files.values()),
                "records": sum(counts.values()),
                "transactions": sum(
                    n for (c, _), n in counts.items() if c.endswith("_transactions")
                ),
                "streamed_splits": len(counts),
                "viewer_splits": len(indexed),
                "viewer_first_rows_ok": first_rows,
                "viewer_counts_match": viewer_counts == counts,
                "viewer_parquet_files": len(parquet_files),
                "viewer_pending": len(discovered.get("pending", [])),
                "viewer_failed": len(discovered.get("failed", [])),
            },
            indent=2,
        )
    )


if __name__ == "__main__":
    main()
