# VEILIX-ER pilot evaluation

The all-layer DistilBERT pilot trained on 2,500 corrected synthetic documents and used 250 validation documents and 250 held-out test documents. Four epochs ran on Apple MPS with PyTorch 2.15. The validation-selected threshold was 0.50 and the final epoch reached 0.959 validation exact-span F1. The first and final checkpoint saves were 174 seconds apart. The test report was written after resuming from the completed checkpoint. An earlier frozen-encoder pilot reached 0.106 model F1 on an earlier corpus, which included incorrectly contextualized negatives and was superseded.

| Paired test set | Documents | Rules F1 | Model F1 | Hybrid F1 |
|---|---:|---:|---:|---:|
| BankBench-ER pilot | 250 | 0.7140 | 0.9054 | 0.9088 |
| IndiaPII-Bench, pinned | 2,000 | 0.3758 | 0.0071 | 0.3736 |
| OpenPII, pinned validation prefix | 500 | 0.0941 | 0.0058 | 0.0944 |

All three methods see the same documents and are scored on exact character boundaries. A secondary mapping aligns masked Aadhaar, Indian bank accounts and addresses, and given and family names while preserving exact span boundaries. The original rules-supported scores reproduced at 0.6699 for IndiaPII-Bench and 0.4600 for OpenPII. Common-label metrics use the intersection of the detectors’ label inventories. Expanded-label metrics use their union. The all-label metrics also count missed upstream classes. The [paired report](paired-pilot.json) includes per-class and per-language precision, recall, micro/macro F1, support, false-negative rates, boundary errors and confidence buckets. The [training report](training-pilot.json) records all epochs and the validation-selected checkpoint.

On BankBench-ER, hybrid recall increased from 56.5% to 84.7% and precision increased from 97.1% to 98.0%. The test partition had 166 email spans among its 294 positive spans and only 23 fully negative documents. Neither rules nor hybrid flagged any of those negative documents. The hybrid missed all held-out customer IDs, financial amounts and UPIs. Its name recall was 64.3%, phone recall 60.0% and date-of-birth recall 57.1%.

## Structured discovery and runtime

[Structured results](structured-pilot.json) cover the existing 44 Standard test columns and nine independently labelled challenge columns. Sensitive-tag macro F1 held at 0.957. Four-class macro F1 decreased from 0.784 to 0.756. Median discovery latency rose from 25.1 ms to 496.5 ms on Standard and from 4.6 ms to 281.7 ms on the challenge database. Each mode ran three times with a warm local model, where applicable.

The 539,025,580-byte checkpoint processed 184 test documents per second on four Mac CPU threads, with p50/p95 batch latency of 73/148 ms. [MPS](mps-pilot.json) processed 213 documents per second, with p50/p95 of 42/324 ms. The comparisons used batches of up to 16 documents with internal microbatches of eight. Timings include tokenization and decoding on a shared Mac host. The CPU evaluation process peaked at 1.44 GB RSS across all suites. These measurements describe this corpus, checkpoint and host.

## Release decision

The full T4 notebook was submitted privately and still queued at the pilot milestone. The pilot failed release gates for full-run size, external hybrid F1 on IndiaPII-Bench and four-class structured discovery F1. The Hub model and derived corpus have no published revisions. The corpus also needs independent language and privacy review. The gateway defaults to rules-only. The optional XLM-R challenger was deferred while the primary backbone’s external performance remains a blocker.

## Telugu held out from fine-tuning

A separate four-epoch pilot excluded Telugu and code-mixed corpus rows from training and validation and evaluated 250 Telugu-only documents. Exact-span micro F1 was 0.163 for rules, 0.626 for the model and 0.616 for the hybrid, with hybrid recall of 46.5%. This measures a language held out of fine-tuning and checkpoint selection. The pretrained backbone can already represent Telugu, and the test remains synthetic. See the [split and score report](telugu-holdout.json).

```sh
uv run --locked --group er python -m veilix.er.prepare \
  --output data/er-holdout-te --train-documents 2000 --holdout-language te
uv run --locked --group er python -m veilix.er.train \
  data/er-holdout-te artifacts/er-holdout-te --base-dir artifacts/er-base
```
