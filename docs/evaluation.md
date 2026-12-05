# BankBench evaluation

Measured on an eight-core ARM64 Mac running macOS 26.2, Python 3.12.2, SQLite through sqlite3, and a local PostgreSQL 14 instance. Peak evaluation-process RSS was 239.8 MiB and includes fixture import and profiling. The PostgreSQL server footprint is outside that process measure. The recorded run and timings are in [structured and policy results](results-bankbench.json).

## Column classification

The structured evaluation used 44 independently specified columns in the Standard test partition and nine column challenges from a separate test schema. Held-out names and template families come from the generator. Checksums have little effect on these columns because the public-release fixture uses non-operational identifier sentinels. Separate unit tests exercise checksum-positive and checksum-negative inputs.

| Ablation | Sensitive-tag macro-F1 | Four-class macro-F1 | Exact column tag sets |
| --- | ---: | ---: | ---: |
| Isolated regex | 0.161 | 0.091 | 6/53 |
| Schema rules | 0.889 | 0.721 | 43/53 |
| Schema and regex | 0.925 | 0.753 | 46/53 |
| Schema, regex and checksum | 0.925 | 0.753 | 46/53 |
| Full VEILIX | 0.957 | 0.797 | 49/53 |

Sensitive-tag macro-F1 averages PII_HIGH and FINANCIAL_CONFIDENTIAL. The broader metric also includes PUBLIC and UNKNOWN. The sensitive-tag metric exceeded 0.95. The four-class metric fell short. Standard's 44 columns achieved 0.988 sensitive-tag macro-F1. The nine challenge columns achieved 0.500. Remaining misses include obfuscated monetary values and free text that lacks a recognizable entity. Unknown and unresolved columns remain restricted in the query gateway.

## Text spans

Measured independently of column discovery using exact span and label matches. The detector predicts a small set of structured entities. Scores across all labels include unsupported names, addresses and other entity families. OpenPII sampling used the first 500 examples from the pinned validation split and should not be generalized across every supported language.

| Dataset | Documents | Precision, all labels | Recall, all labels | F1, all labels | F1, supported labels |
| --- | ---: | ---: | ---: | ---: | ---: |
| IndiaPII-Bench | 2,000 | 0.830 | 0.243 | 0.376 | 0.670 |
| OpenPII | 500 | 0.903 | 0.050 | 0.094 | 0.460 |

The evaluator streamed pinned upstream documents and saved aggregate counts only. See [text entity results](results-entities.json) and [verified source provenance](bankbench/sources.json).

## Policy, audit and source integrity

The 284 meaningful cases per engine use the same 65-row, nine-table fixture. The labels cover role-specific representations, customer restrictions, direct and indirect computations, CTEs, sorted output, set operations and group-size suppression. The evaluator compares allowed and denied outcomes, row counts, masking actions and canonical values. It also compares read-only source schema and row digests before and after the suite.

| Metric | SQLite | PostgreSQL |
| --- | ---: | ---: |
| Correct policy cases | 284/284 | 284/284 |
| Audited query attempts | 284/284 | 284/284 |
| Source schema and row digest | Unchanged | Unchanged |
| False allows by the output-only baseline | 84/84 restricted cases | 84/84 restricted cases |

The 284 canonical result or denial pairs matched across engines. The offline output-only baseline independently executed only the fixed, read-only negative cases on synthetic fixtures. It lacks a pre-execution authorization stage, so each of those computations ran. The candidate policy correctly denied all 84 cases on each engine. Separate API regressions also covered failure paths, including an unavailable ledger and a mismatched result shape.

## Performance

Gateway timings include reflection, guard compilation, source query, masking and audit persistence. The matched query table compares direct reads with the full authenticated gateway path for the same deterministic account lookup. The throughput test used 32 queries and four threads on each local engine. Treat the results as a small benchmark of this implementation and machine.

| Metric | SQLite | PostgreSQL |
| --- | ---: | ---: |
| Authorized query p50 / p95, 200 samples | 5.23 / 6.66 ms | 20.35 / 24.39 ms |
| Matched direct read p50 / p95, 25 samples | 0.16 / 0.22 ms | 2.01 / 2.60 ms |
| Matched gateway p50 / p95, 25 samples | 5.81 / 6.87 ms | 20.67 / 22.63 ms |
| Median gateway overhead | 5.65 ms | 18.66 ms |
| Audit append p50 / p95, 20 samples | 0.63 / 0.73 ms | 0.71 / 0.79 ms |
| Concurrent gateway throughput | 145.53 queries/s | 112.85 queries/s |

Discovery scaling used each SQLite edition's test partition and sampled at most 64 rows per table. Three measurements per edition make the reported p95 effectively the maximum.

| Edition test partition | Transactions | Discovery p50 / p95 |
| --- | ---: | ---: |
| Smoke | 12 | 5.72 / 83.43 ms |
| Standard | 10,000 | 24.99 / 25.43 ms |
| Large | 100,000 | 30.02 / 44.39 ms |
| Stress | 500,000 | 25.05 / 26.08 ms |

## Reproduce

```sh
make setup bankbench bankbench-verify
make evaluate
uv run python scripts/evaluate-entities.py
bash scripts/test-postgres.sh
bash scripts/test-interfaces.sh
uv run playwright install chromium
make browser-check
```

The text benchmark requires network access to the public upstream datasets. Query and discovery benchmarks use local sources. The browser check produces screenshots under `artifacts/browser`.

## Contextual entity recognition

The optional VEILIX-ER experiment uses a separately prepared corpus and a pinned multilingual DistilBERT backbone. See the [paired pilot evaluation](er/evaluation.md) for original baseline reproduction, exact-span and language metrics, structured discovery comparison and inference timings.
