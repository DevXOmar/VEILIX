import hashlib
import json
import os
from pathlib import Path
from tempfile import TemporaryDirectory

import pyarrow.parquet as pq
from datasets import load_dataset
from huggingface_hub import HfApi, get_token, hf_hub_download
from huggingface_hub.utils import get_stored_tokens

from veilix.dataset.generator import EDITIONS, SPLITS, TABLES
from veilix.dataset.release import sha, supplement, verify
from veilix.domain import Error

REPO = "XOmar/VEILIX-BankBench"
MARKER = "VEILIX BankBench original synthetic release"


def configurations(editions: list[str]) -> dict[str, dict[str, str]]:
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
    return configs


def dataset_card(editions: list[str], reports: list[dict], supplementary: dict[str, int]) -> str:
    lines = [
        "---",
        "license: cc-by-4.0",
        "tags:",
        "- synthetic",
        "- privacy",
        "- banking",
        "configs:",
    ]
    configs = configurations(editions)
    for config, files in configs.items():
        lines.append(f"- config_name: {config}")
        if config == "standard_transactions":
            lines.append("  default: true")
        lines.append("  data_files:")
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
    lines.extend(["", "## Rows by relational table", ""])
    lines.append("| Table | " + " | ".join(editions) + " |")
    lines.append("|" + " --- |" * (len(editions) + 1))
    for table in TABLES:
        lines.append(
            f"| {table} | " + " | ".join(f"{r['counts'][table]:,}" for r in reports) + " |"
        )
    relational = sum(r["generated_rows"] for r in reports)
    transactions = sum(r["counts"]["transactions"] for r in reports)
    supplements = sum(supplementary.values())
    lines.extend(
        [
            "",
            f"**{transactions:,} transactions** across four editions.",
            f"**{relational:,} relational rows** and **{supplements:,} supplementary records**.",
            f"The release contains **{relational + supplements:,} records** in total.",
            "",
            "Supplementary configurations and their record counts:",
            "",
            *(f"- `{name}` has {count:,} records." for name, count in supplementary.items()),
            "",
            "## Schema and splits",
            "",
            "Customers link to KYC, accounts, beneficiaries, tickets and loans.",
            "Accounts link to branches, cards and transactions through foreign keys.",
            "Each edition exposes nine separate tables with train, validation and test splits.",
            "The data dictionary and both SQL schema files describe column types and foreign keys.",
            "",
            "## Reproduction and validation",
            "",
            "Run `make bankbench bankbench-verify` in the linked VEILIX repository.",
            "The manifests record seeds, SHA-256 checksums, shard sizes and row counts.",
            "Verification checks schemas, keys, partition isolation, safe identifiers "
            "and balances.",
            "The source inventory identifies pinned references and evaluation-only corpora.",
            "The release redistributes zero upstream data records.",
        ]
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
            'stream = load_dataset("REPLACE_REPO", split="train", streaming=True)',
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


def publication_api() -> HfApi:
    for token in dict.fromkeys([get_token(), *get_stored_tokens().values()]):
        if not token:
            continue
        api = HfApi(token=token)
        try:
            identity = api.whoami()
        except Exception:
            continue
        access = identity.get("auth", {}).get("accessToken", {})
        if identity["name"].casefold() == "xomar" and access.get("role") in {
            "write",
            "fineGrained",
        }:
            return api
    raise Error("authorized_xomar_write_credential_required", 403)


def file_matches(local: Path, sibling) -> bool:
    if sibling is None or sibling.size != local.stat().st_size:
        return False
    if sibling.lfs is not None:
        return sibling.lfs.sha256 == sha(local)
    digest = hashlib.sha1(f"blob {sibling.size}\0".encode(), usedforsecurity=False)
    with local.open("rb") as file:
        while chunk := file.read(65536):
            digest.update(chunk)
    return sibling.blob_id == digest.hexdigest()


def publish(root: Path, make_public: bool = False) -> dict:
    if os.getenv("HF_DATASET_REPO", REPO).casefold() != REPO.casefold():
        raise ValueError("use the canonical BankBench repository")
    api = publication_api()
    existing = api.dataset_info(REPO, files_metadata=True)
    if not existing.sha:
        raise ValueError("missing current Hub revision")
    remote_card = Path(hf_hub_download(REPO, "README.md", repo_type="dataset", token=api.token))
    if MARKER not in remote_card.read_text():
        raise ValueError("refusing to update an unrelated repository")
    editions = list(EDITIONS)
    reports = [verify(root, edition, reproducible=True) for edition in editions]
    with TemporaryDirectory(prefix="bankbench-supplements-") as directory:
        generated = Path(directory)
        supplement(generated)
        for source in generated.rglob("*"):
            if source.is_file():
                target = root / source.relative_to(generated)
                if not target.exists() or sha(target) != sha(source):
                    target.parent.mkdir(parents=True, exist_ok=True)
                    target.write_bytes(source.read_bytes())
    configs = configurations(editions)
    supplementary = {
        name: sum(pq.ParquetFile(root / path).metadata.num_rows for path in splits.values())
        for name, splits in configs.items()
        if name not in {f"{edition}_{table}" for edition in editions for table in TABLES}
    }
    card_path = root / "README.md"
    card_path.write_text(
        dataset_card(editions, reports, supplementary).replace("REPLACE_REPO", REPO)
    )
    paths = ["README.md", "dictionary.json", "sources.json", "sqlite.sql", "postgresql.sql"]
    for edition in editions:
        manifest = f"manifest-{edition}.json"
        paths.append(manifest)
        paths.extend(item["path"] for item in json.loads((root / manifest).read_text())["shards"])
    paths.extend(path for name in supplementary for path in configs[name].values())
    current = {s.rfilename: s for s in existing.siblings or []}
    if set(current) - set(paths) - {".gitattributes"}:
        raise ValueError("unexpected remote files require review")
    changed = [path for path in paths if not file_matches(root / path, current.get(path))]
    if changed:
        branch = f"bankbench-stage-{existing.sha[:12]}"
        api.create_branch(
            REPO, repo_type="dataset", branch=branch, revision=existing.sha, exist_ok=True
        )
        stage = api.dataset_info(REPO, revision=branch, files_metadata=True)
        staged = {s.rfilename: s for s in stage.siblings or []}
        pending = [path for path in changed if not file_matches(root / path, staged.get(path))]
        if pending:
            api.upload_folder(
                repo_id=REPO,
                folder_path=root,
                repo_type="dataset",
                revision=branch,
                allow_patterns=pending,
                commit_message="Stage complete BankBench release",
            )
        stage = api.dataset_info(REPO, revision=branch, files_metadata=True)
        inventory = {s.rfilename: s for s in stage.siblings or []}
        if set(paths) != set(inventory) - {".gitattributes"} or any(
            not file_matches(root / path, inventory[path]) for path in paths
        ):
            raise ValueError("staged inventory verification failed")
        for config, splits in configs.items():
            streamed = load_dataset(
                REPO,
                config,
                revision=stage.sha,
                streaming=True,
                token=api.token,
            )
            if set(streamed) != set(splits):
                raise ValueError(f"staged splits differ for {config}")
            for split in splits:
                next(iter(streamed[split]))
        if not make_public:
            return {
                "repo": REPO,
                "revision": stage.sha,
                "branch": branch,
                "promoted": False,
                "verified": True,
                "files": len(paths),
                "editions": editions,
            }
        api.upload_folder(
            repo_id=REPO,
            folder_path=root,
            repo_type="dataset",
            parent_commit=existing.sha,
            allow_patterns=changed,
            commit_message="Complete and verify BankBench dataset",
        )
    if make_public and existing.private:
        api.update_repo_settings(REPO, repo_type="dataset", private=False)
    remote = api.dataset_info(REPO, files_metadata=True, token=False if make_public else api.token)
    inventory = {s.rfilename: s for s in remote.siblings or []}
    checked = set(paths) == set(inventory) - {".gitattributes"} and all(
        file_matches(root / path, inventory[path]) for path in paths
    )
    if make_public and (remote.private or not checked):
        raise ValueError("public inventory verification failed")
    return {
        "repo": REPO,
        "revision": remote.sha,
        "public": not remote.private,
        "verified": checked,
        "files": len(paths),
        "editions": editions,
    }
