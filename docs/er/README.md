# BankBench-ER and VEILIX-ER

BankBench-ER is a derived synthetic token-recognition corpus from Perhaps.v4. The reproducible source is the CC BY 4.0 [VEILIX-BankBench release](https://huggingface.co/datasets/XOmar/VEILIX-BankBench/tree/7a5350a495d6a91cb271cce6e8c903ab5b0bca25). The proposed derived data license is CC BY 4.0 with the same attribution. The original public dataset is independent of this experiment.

The main corpus contains 120,000 documents across train (100,000), validation (10,000) and test (10,000). The [manifest](corpus-manifest.json) records document counts, span composition, source checksums and per-split Parquet digests. Rows contain text, Python Unicode character offsets, BIO-compatible entity labels and language, template family and origin metadata. The tokenizer receives only text. Gold spans come from template insertion offsets and verified source annotations. The pipeline excludes challenge cases about columns and relationships, and uses only the multilingual challenge records with verified email spans. Operational identifiers are replaced with masked fragments or non-routable domains in new templates. The original text subset retains its documented synthetic test formats.

Source partitioning, cross-split template family checks, normalized exact deduplication and an entity-masked numeric-normalized template check protect the split boundary. These checks measure exact uniqueness and a specific form of near duplication. Some templates share linguistic constructions across splits. Language labels and templates still need independent review by native speakers, and masking and domain markers can create synthetic shortcuts. Treat this corpus as an experiment in synthetic banking contexts, with no production generalization claim.

## Reproduce

```sh
uv sync --locked --group er
uv run --locked --group er python -m veilix.er.prepare \
  --download --bank data/er-source --output data/er-main --train-documents 100000
uv run --locked --group er python -m veilix.er.prepare \
  --bank data/er-source --challenge data/er-source/labels/privacy_challenge \
  --output data/er-pilot --train-documents 2500
uv run --locked --group er python -m veilix.er.train \
  data/er-pilot artifacts/er-pilot --pilot
uv run --locked --group er python -m veilix.er.evaluate \
  artifacts/er-pilot/best --corpus data/er-pilot --external --output artifacts/er-pilot/paired.json
```

Mac execution selects MPS when Accelerate detects it. Use `--base-dir` for a locally downloaded copy of the pinned backbone. The frozen-encoder pilot tests the data and training loop at reduced cost. The full configuration fine-tunes all layers, uses dynamic padding and chooses its checkpoint and confidence threshold using validation exact spans. The separate test and external suites run after selection.

Generate the private Kaggle notebook from the same source:

```sh
uv run --locked python scripts/er-kaggle.py artifacts/er-kaggle \
  --kernel YOUR_KAGGLE_ACCOUNT/veilix-er --documents 100000
kaggle kernels push -p artifacts/er-kaggle --accelerator NvidiaTeslaT4 -t 10800
```

Enable Internet for pinned public downloads. The notebook checks CUDA, selects one GPU and stages output under `/kaggle/working/veilix-er/checkpoint`. To resume locally on the same hardware profile, restore the previous output including `best/` and `resume/` and repeat the training command with `--resume`. On Kaggle, mount the saved run and copy these directories into the working tree before running the training cell. Dataset data, cached downloads and weights stay under ignored directories.

## Recorded results and promotion

The [pilot report](evaluation.md) covers the all-layer MPS run and compares deterministic, model-only and hybrid detection. To run the publication checks against a full checkpoint, keep `best/`, `evaluation.json`, `paired.json` and `discovery.json` in the same run directory. Generate `discovery.json` with `scripts/er-evaluate-discovery.py`.

```sh
uv run --locked --group er python -m veilix.er.publish artifacts/er-run
```

A qualifying run can use the same command with `--publish --token-name NAME` to stage a private model under the authenticated XOmar account, verify its pinned weights by downloading and running it, then check anonymous access. The pilot's gate checks failed. A private staging failure leaves the repository private for explicit reconciliation. The derived corpus stays local pending separate language, privacy and licensing review.

## Gateway configuration

Install the optional group on the gateway host with `uv sync --locked --group er`. The default `VEILIX_ER_MODE=rules` runs without these dependencies. For an evaluated local checkpoint, configure the trusted gateway environment:

```sh
VEILIX_ER_MODE=hybrid
VEILIX_ER_MODEL_PATH=/absolute/path/to/run/best
VEILIX_ER_REVISION=ARTIFACT_SHA256_FROM_VALIDATION_JSON
VEILIX_ER_THRESHOLD=SELECTED_VALIDATION_THRESHOLD
```

Restart the gateway and run authorized discovery for each source. A catalogue created under a different detector configuration expires for queries and checked CSV exports until discovery succeeds. The gateway verifies the pinned configuration, tokenizer and safetensors before its first local inference. It runs inference on CPU in bounded batches during discovery only. It records aggregate evidence, preserves deterministic classifications and retains contextual restrictions across later discovery runs. Lower confidence, malformed model output, skipped samples and failures trigger review and conservative whole-field redaction on affected fields. Deterministic computation permissions are intersected with projection for contextual restrictions, and deterministic denials survive. Existing read-only execution, audit and release checks apply to every query.

System Settings shows mode, threshold, artifact revision and model state. Authorized operators with `catalogue:manage` can run a synthetic health check and refresh catalogues. Model path and detector mode are deployment settings controlled by the gateway host. Report these separately from pilot research metrics:

```sh
uv run --locked veilix detector status
uv run --locked veilix detector check
uv run --locked veilix detector evaluation
```

A model that becomes unavailable remains offline in that gateway process until restart. Validate a repaired artifact and run discovery before using its results. Model limits include 12 sampled documents per eligible column, 256 per discovery, and bounded overlapping windows. Database sampling may cap each field before inference. The pilot's scores favor leaving the deployed service in rules-only mode.
