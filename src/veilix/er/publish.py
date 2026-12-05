"""Stage and verify a qualifying VEILIX-ER model on the Hugging Face Hub."""

import argparse
import json
import shutil
import tempfile
from pathlib import Path

from huggingface_hub import HfApi, snapshot_download
from huggingface_hub.errors import RepositoryNotFoundError
from huggingface_hub.utils import get_stored_tokens

from veilix.er.evaluate import EXTERNAL
from veilix.er.runtime import LocalRecognizer, artifact_revision

REPOSITORY = "XOmar/VEILIX-ER"
FILES = ("config.json", "tokenizer.json", "tokenizer_config.json", "model.safetensors")


def promotion_failures(training: dict, paired: dict, discovery: dict) -> list[str]:
    failures = []
    revision = training["validation"]["revision"]
    if paired["revision"] != revision or discovery["revision"] != revision:
        failures.append("evaluation revisions differ")
    if training["pilot"] or training["corpus"]["splits"]["train"]["documents"] < 100_000:
        failures.append("full training run required")
    if paired["threshold"] != training["validation"]["threshold"]:
        failures.append("selection threshold differs")
    metrics = paired["suites"]
    bank = metrics["bankbench-er"]["all_labels"]
    if bank["hybrid"]["micro"]["f1"] < bank["rules"]["micro"]["f1"]:
        failures.append("held-out hybrid F1 regressed")
    if bank["hybrid"]["micro"]["recall"] <= bank["rules"]["micro"]["recall"]:
        failures.append("no held-out recall gain")
    if any(
        item["recall"] < 0.8 for item in bank["hybrid"]["classes"].values() if item["support"] >= 30
    ):
        failures.append("held-out recall below 80% for a sufficiently represented class")
    if bank["hybrid"]["negative_documents_flagged"] > bank["rules"]["negative_documents_flagged"]:
        failures.append("more held-out hard negatives were flagged")
    for name, expected_revision, _, _, _, expected_count in EXTERNAL:
        report = metrics.get(name)
        if not report or (report["revision"], report["documents"]) != (
            expected_revision,
            expected_count,
        ):
            failures.append(f"incomplete external suite: {name}")
            continue
        comparison = report["all_labels"]
        if comparison["hybrid"]["micro"]["f1"] < comparison["rules"]["micro"]["f1"]:
            failures.append(f"external hybrid F1 regressed: {name}")
    combined = discovery["suites"]["combined"]
    if any(
        combined["hybrid"][metric] < combined["rules"][metric]
        for metric in ("macro_f1", "macro_sensitive_f1")
    ):
        failures.append("structured hybrid F1 regressed")
    return failures


def card(training: dict, paired: dict) -> str:
    source = training["corpus"]["source"]
    base = training["config"]["base"]
    heading = f"""---
license: apache-2.0
library_name: transformers
pipeline_tag: token-classification
base_model: {base}
datasets:
- {source["dataset"]}
language: [en, hi, te, ml]
---
# VEILIX-ER

VEILIX-ER provides optional, local entity evidence for structured banking privacy discovery.
The [VEILIX gateway](https://github.com/DevXOmar/VEILIX) keeps deterministic disclosure
and computation policies and uses contextual evidence to add restrictions.

Training used `{base}` at revision `{training["config"]["base_revision"]}`.
Training inputs were derived from [BankBench](https://huggingface.co/datasets/{source["dataset"]})
at revision `{source["revision"]}`, attributed to Perhaps.v4 under CC BY 4.0.
Datasets used for external comparisons remained outside training and model selection.

## Paired exact-span micro F1

| Dataset | Documents | Rules | Model | Hybrid |
|---|---:|---:|---:|---:|
"""
    for name, suite in paired["suites"].items():
        f1 = [
            f"{suite['all_labels'][mode]['micro']['f1']:.4f}"
            for mode in ("rules", "model", "hybrid")
        ]
        heading += f"| {name} | {suite['documents']} | {' | '.join(f1)} |\n"
    return (
        heading
        + f"""
Validation selected the span confidence threshold {paired["threshold"]}.
See `evaluation.json`, `training.json` and `discovery.json` for class support,
confidence bins, provenance and measurements.

## Use

```python
from transformers import AutoModelForTokenClassification, AutoTokenizer
model_id = "{REPOSITORY}"
revision = "REPLACE_WITH_VERIFIED_COMMIT_SHA"
tokenizer = AutoTokenizer.from_pretrained(model_id, revision=revision, trust_remote_code=False)
model = AutoModelForTokenClassification.from_pretrained(
    model_id, revision=revision, use_safetensors=True, trust_remote_code=False
)
```

For gateway use, download a pinned revision, then configure the local artifact path and digest.
The checkpoint may miss sensitive entities or flag benign text in unfamiliar languages,
templates, identifier formats and domains. Synthetic data and two existing external benchmarks
cannot establish production generalization. Keep computation and disclosure policy in the gateway.
"""
    )


def publish(
    checkpoint: Path, training: dict, paired: dict, discovery: dict, token_name: str
) -> str:
    token = get_stored_tokens().get(token_name)
    api = HfApi(token=token)
    if not token or str(api.whoami()["name"]).casefold() != "xomar":
        raise ValueError("authorized XOmar credential required")
    try:
        api.repo_info(REPOSITORY, repo_type="model")
    except RepositoryNotFoundError:
        pass
    else:
        raise ValueError("existing model requires explicit repository reconciliation")
    revision = training["validation"]["revision"]
    threshold = paired["threshold"]
    LocalRecognizer(checkpoint, revision, threshold).predict(["Synthetic verification example."])
    api.create_repo(REPOSITORY, repo_type="model", private=True)
    with tempfile.TemporaryDirectory(prefix="veilix-er-publish-") as dirname:
        stage = Path(dirname) / "staged"
        stage.mkdir()
        for name in FILES:
            shutil.copyfile(checkpoint / name, stage / name)
        (stage / "README.md").write_text(card(training, paired))
        for name, report in (
            ("training.json", training),
            ("evaluation.json", paired),
            ("discovery.json", discovery),
        ):
            (stage / name).write_text(json.dumps(report, indent=2) + "\n")
        uploaded = api.upload_folder(
            repo_id=REPOSITORY,
            repo_type="model",
            folder_path=stage,
            commit_message="Publish evaluated VEILIX-ER checkpoint",
        )
        remote = snapshot_download(
            REPOSITORY,
            repo_type="model",
            revision=uploaded.oid,
            token=token,
            allow_patterns=list(FILES),
            local_dir=Path(dirname) / "verified",
        )
        if artifact_revision(Path(remote)) != revision:
            raise ValueError("staged Hub digest differs")
        LocalRecognizer(Path(remote), revision, threshold).predict(
            ["Synthetic verification example."]
        )
    api.update_repo_settings(REPOSITORY, repo_type="model", private=False)
    public = HfApi(token=False).model_info(REPOSITORY, revision=uploaded.oid)
    if public.private or public.sha != uploaded.oid:
        raise ValueError("public pinned revision unavailable")
    return uploaded.oid


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("run", type=Path)
    parser.add_argument("--token-name", help="Name of an authorized saved Hugging Face token")
    parser.add_argument("--publish", action="store_true")
    args = parser.parse_args()
    reports = [
        json.loads((args.run / filename).read_text())
        for filename in ("evaluation.json", "paired.json", "discovery.json")
    ]
    failures = promotion_failures(*reports)
    if failures:
        parser.exit(2, "\n".join(failures) + "\n")
    if not args.publish:
        print("Promotion checks passed")
        return
    if not args.token_name:
        parser.error("--publish requires --token-name")
    try:
        revision = publish(args.run / "best", *reports, args.token_name)
    except Exception as error:
        parser.exit(1, f"Publication failed ({type(error).__name__}). Check private staging.\n")
    print(f"https://huggingface.co/{REPOSITORY}/tree/{revision}")


if __name__ == "__main__":
    main()
