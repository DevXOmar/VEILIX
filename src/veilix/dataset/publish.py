import os
import re
from pathlib import Path

from datasets import load_dataset
from huggingface_hub import HfApi, get_token, hf_hub_download
from huggingface_hub.errors import RepositoryNotFoundError

from veilix.dataset.generator import SPLITS, TABLES
from veilix.dataset.release import sha, supplement, verify
from veilix.domain import Error

MARKER = "VEILIX BankBench original synthetic release"


def dataset_card(editions: list[str], reports: list[dict]) -> str:
    lines = [
        "---",
        "license: cc-by-4.0",
        "tags:",
        "- synthetic",
        "- privacy",
        "- banking",
        "configs:",
    ]
    configs = {
        f"{edition}_{table}": {
            split: f"editions/{edition}/{table}/{split}/*.parquet" for split in SPLITS
        }
        for edition in editions
        for table in TABLES
    }
    configs.update(
        {
            "column_labels": {"train": "labels/columns.parquet"},
            "relationship_labels": {"train": "labels/relationships.parquet"},
            "query_policy": {"train": "labels/query_policy.parquet"},
            "policy_evaluation": {"train": "labels/policy_evaluation.parquet"},
            "text_entities": {split: f"labels/text/{split}.parquet" for split in SPLITS},
            "relational_challenges": {
                split: f"labels/relational/{split}.parquet" for split in SPLITS
            },
        }
    )
    for config, files in configs.items():
        lines.extend([f"- config_name: {config}", "  data_files:"])
        for split, path in files.items():
            lines.extend([f"  - split: {split}", f'    path: "{path}"'])
    lines.extend(
        [
            "---",
            "",
            "# VEILIX BankBench",
            "",
            MARKER,
            "",
            "A referentially consistent banking privacy and access-policy benchmark by Perhaps.v4.",
            "Use it to evaluate discovery, relationship evidence, masked SQL and audit trails.",
            "",
            "## Editions",
            "",
            "| Edition | Tables | Transactions | Total rows |",
            "| --- | ---: | ---: | ---: |",
        ]
    )
    lines.extend(
        f"| {r['edition']} | {r['tables']} | "
        f"{r['counts']['transactions']:,} | {r['generated_rows']:,} |"
        for r in reports
    )
    lines.extend(
        [
            "",
            "## Generation and safety",
            "",
            "Banks, branches, customers and financial activity are fictional.",
            "The corpus uses test namespaces, example.invalid addresses and labelled sentinels.",
            "Use these identifiers only in synthetic workloads.",
            "All records are generated. The source inventory documents references.",
            "Money fields in the relational tables are integer INR minor units.",
            "Partitions use disjoint IDs and separate narrative templates.",
            "Coverage of Indian names and transaction patterns is limited.",
            "The release excludes operational identifier formats.",
            "This corpus is for evaluation of synthetic workloads and is not regulatory evidence.",
            "",
            "## Loading",
            "",
            "```python",
            "from datasets import load_dataset",
            'rows = load_dataset("REPLACE_REPO", "standard_transactions", split="test")',
            'labels = load_dataset("REPLACE_REPO", "column_labels", split="train")',
            "```",
            "",
            "See the JSON manifests for hashes, independent labels and versioned methodology.",
            "The original BankBench data is licensed separately under CC BY 4.0.",
            "Credit Perhaps.v4 and link to this dataset. Upstream terms are separate.",
            "",
            "Source code and import utility: https://github.com/DevXOmar/VEILIX",
            "",
        ]
    )
    return "\n".join(lines)


def publish(root: Path, make_public: bool = False) -> dict:
    token = get_token()
    if not token:
        raise Error("hugging_face_authentication_required", 401)
    api = HfApi(token=token)
    identity = api.whoami()
    if identity.get("auth", {}).get("accessToken", {}).get("role") == "read":
        raise Error("hugging_face_write_permission_required", 403)
    repo_id = os.getenv("HF_DATASET_REPO") or f"{identity['name']}/VEILIX-BankBench"
    if not re.fullmatch(r"[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+", repo_id):
        raise ValueError("HF_DATASET_REPO must be namespace/repository")
    editions = [
        edition
        for edition in ("smoke", "standard", "large", "stress")
        if (root / f"manifest-{edition}.json").is_file()
    ]
    if not {"standard", "large"} <= set(editions):
        raise ValueError("validated standard and large editions are required")
    if not (root / "sources.json").is_file():
        raise ValueError("upstream metadata inventory is required")
    reports = [verify(root, edition, reproducible=True) for edition in editions]
    supplement(root)
    card = dataset_card(editions, reports).replace("REPLACE_REPO", repo_id)
    card_path = root / "README.md"
    card_path.write_text(card)
    try:
        existing = api.dataset_info(repo_id)
    except RepositoryNotFoundError:
        api.create_repo(repo_id, repo_type="dataset", private=True)
        api.upload_file(
            path_or_fileobj=card_path,
            path_in_repo="README.md",
            repo_id=repo_id,
            repo_type="dataset",
            commit_message="Initialize private BankBench staging",
        )
        existing = api.dataset_info(repo_id)
    else:
        remote_card = Path(hf_hub_download(repo_id, "README.md", repo_type="dataset", token=token))
        if MARKER not in remote_card.read_text():
            raise ValueError("refusing to update a repository without the BankBench release marker")
    paths = [
        "README.md",
        "dictionary.json",
        "sources.json",
        "sqlite.sql",
        "postgresql.sql",
        "labels/columns.parquet",
        "labels/relationships.parquet",
        "labels/query_policy.parquet",
        "labels/policy_evaluation.parquet",
        *(f"labels/text/{split}.parquet" for split in SPLITS),
        *(f"labels/relational/{split}.parquet" for split in SPLITS),
    ]
    import json

    for edition in editions:
        relative = f"manifest-{edition}.json"
        paths.append(relative)
        paths.extend(entry["path"] for entry in json.loads((root / relative).read_text())["shards"])
    if existing.private:
        api.upload_folder(
            repo_id=repo_id,
            folder_path=root,
            repo_type="dataset",
            allow_patterns=paths,
            commit_message="Upload validated BankBench editions",
        )
    remote = api.dataset_info(repo_id, files_metadata=True)
    inventory = {sibling.rfilename: sibling for sibling in remote.siblings or []}
    if set(paths) != set(inventory) - {".gitattributes"}:
        raise ValueError("remote file inventory differs from the validated release")
    for relative in paths:
        local = root / relative
        sibling = inventory[relative]
        if sibling.size != local.stat().st_size:
            raise ValueError("remote artifact size mismatch")
        if sibling.lfs is not None:
            if sibling.lfs.sha256 != sha(local):
                raise ValueError("remote artifact checksum mismatch")
        elif sha(
            Path(
                hf_hub_download(
                    repo_id,
                    relative,
                    revision=remote.sha,
                    repo_type="dataset",
                    token=token,
                )
            )
        ) != sha(local):
            raise ValueError("remote artifact checksum mismatch")
    for edition in ("standard", "large"):
        transactions = load_dataset(
            repo_id,
            f"{edition}_transactions",
            split="test",
            revision=remote.sha,
            streaming=True,
            token=token,
        )
        item = next(iter(transactions))
        if "payer_name" not in item or "amount" not in item:
            raise ValueError("remote dataset load failed")
    if make_public and remote.private:
        api.update_repo_settings(repo_id, repo_type="dataset", private=False)
    visibility = api.dataset_info(repo_id, token=False if make_public else token)
    if make_public and visibility.private:
        raise ValueError("public visibility could not be confirmed")
    return {
        "repo": repo_id,
        "revision": visibility.sha,
        "public": not visibility.private,
        "files": len(paths),
        "editions": editions,
    }
