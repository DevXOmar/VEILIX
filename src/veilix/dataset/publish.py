import hashlib
import json
import os
from pathlib import Path

from huggingface_hub import HfApi, get_token, hf_hub_download
from huggingface_hub.utils import get_stored_tokens

from veilix.dataset.generator import EDITIONS, TABLES
from veilix.dataset.inventory import inventory, resolve_mappings
from veilix.dataset.release import sha, verify
from veilix.domain import Error

REPO = "XOmar/VEILIX-BankBench"
MARKER = "VEILIX BankBench original synthetic release"


def dataset_card(
    editions: list[str],
    reports: list[dict],
    supplementary: dict[str, int],
    mappings: dict[tuple[str, str], list[str]],
) -> str:
    lines = [
        "---",
        "license: cc-by-4.0",
        "tags:",
        "- synthetic",
        "- privacy",
        "- banking",
        "configs:",
    ]
    configs: dict[str, dict[str, list[str]]] = {}
    for (config, split), paths in mappings.items():
        configs.setdefault(config, {})[split] = paths
    for config, files in configs.items():
        lines.append(f"- config_name: {config}")
        if config == "standard_transactions":
            lines.append("  default: true")
        lines.append("  data_files:")
        for split, path in files.items():
            lines.extend([f"  - split: {split}", f"    path: {json.dumps(path)}"])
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


def changed_files(files, siblings) -> list[str]:
    return [name for name, local in files.items() if not file_matches(local, siblings.get(name))]


def publish(root: Path, make_public: bool = False, *, extension: Path | None = None) -> dict:
    from huggingface_hub import CommitOperationAdd

    if os.getenv("HF_DATASET_REPO", REPO).casefold() != REPO.casefold():
        raise ValueError("use the canonical BankBench repository")
    local = inventory(root, extension or root.parent / "privacy-challenge-extension")
    api = publication_api()
    before = api.dataset_info(REPO, files_metadata=True)
    if not before.sha:
        raise ValueError("missing Hub revision")
    card = Path(
        hf_hub_download(
            REPO,
            "README.md",
            repo_type="dataset",
            revision=before.sha,
            token=api.token,
        )
    )
    if MARKER not in card.read_text():
        raise ValueError("unrelated Hub repository")
    remote = {f.rfilename: f for f in before.siblings or []}
    parquet = {path for path in local.files if path.endswith(".parquet")}
    try:
        mappings_ok = (
            resolve_mappings((before.card_data or {}).get("configs", []), parquet) == local.mappings
        )
    except (ValueError, KeyError, AttributeError):
        mappings_ok = False
    if set(remote) - local.files.keys() - {"README.md", ".gitattributes"}:
        raise ValueError("unexpected remote files require review")
    changes = changed_files(local.files, remote)
    if not changes and mappings_ok:
        return {
            "repo": REPO,
            "revision": before.sha,
            "changed": False,
            "public": not before.private,
        }
    reports = [verify(root, edition, reproducible=True) for edition in EDITIONS]
    supplementary: dict[str, int] = {}
    for (config, _), count in local.counts.items():
        if not any(config.startswith(edition + "_") for edition in EDITIONS):
            supplementary[config] = supplementary.get(config, 0) + count
    updates: dict[str, Path | bytes] = {name: local.files[name] for name in changes}
    if not mappings_ok:
        body = dataset_card(list(EDITIONS), reports, supplementary, local.mappings)
        updates["README.md"] = body.replace("REPLACE_REPO", REPO).encode()
    branch = f"bankbench-stage-{before.sha[:12]}"
    api.create_branch(REPO, repo_type="dataset", branch=branch, revision=before.sha, exist_ok=True)

    def apply(revision: str, parent: str | None):
        return api.create_commit(
            REPO,
            repo_type="dataset",
            revision=revision,
            parent_commit=parent,
            operations=[
                CommitOperationAdd(path_in_repo=name, path_or_fileobj=value)
                for name, value in updates.items()
            ],
            commit_message="Reconcile BankBench release artifacts",
        )

    staged = api.dataset_info(REPO, revision=branch, files_metadata=True)
    staged_files = {f.rfilename: f for f in staged.siblings or []}
    if changed_files(local.files, staged_files) or (
        not mappings_ok and staged_files["README.md"].blob_id == remote["README.md"].blob_id
    ):
        apply(branch, staged.sha)
        staged = api.dataset_info(REPO, revision=branch, files_metadata=True)
        staged_files = {f.rfilename: f for f in staged.siblings or []}
    if (
        changed_files(local.files, staged_files)
        or resolve_mappings(
            (staged.card_data or {}).get("configs", []),
            parquet,
        )
        != local.mappings
    ):
        raise ValueError("staging verification failed")
    if not make_public:
        return {"repo": REPO, "revision": staged.sha, "branch": branch, "promoted": False}
    apply("main", before.sha)
    if before.private:
        api.update_repo_settings(REPO, repo_type="dataset", private=False)
    published = api.dataset_info(REPO, files_metadata=True, token=False)
    if changed_files(local.files, {f.rfilename: f for f in published.siblings or []}) or (
        resolve_mappings((published.card_data or {}).get("configs", []), parquet) != local.mappings
    ):
        raise ValueError("public release verification failed")
    return {
        "repo": REPO,
        "revision": published.sha,
        "changed": True,
        "public": not published.private,
    }
