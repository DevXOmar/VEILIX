# BFSI-01 requirement traceability

| Requirement or presentation claim | Implementation | Verified evidence |
| --- | --- | --- |
| Automatically discover PII_HIGH and FINANCIAL_CONFIDENTIAL | Deterministic schema rules, format checks, Luhn and Verhoeff, and the versioned catalogue in `discovery.py` | Detector tests, dataset labels and the structured ablation report |
| Discover renamed sensitive copies | NetworkX graph with reflected FK paths, keyed containment and matched-row evidence in `relationships.py` | `payer_name` and `requester` promoted from customer name evidence. A deliberately permuted overlap stayed unknown |
| Apply role-specific masking | Argon2id/JWT identities, policy rules and release-time ALLOW, REDACT, PARTIAL_MASK, HASH and DENY in `auth.py`, `policy.py` and `masking.py` | Four authenticated outputs on both engines. CLI, Streamlit AppTest and Newman passed. Browser export contained only authorized Support values |
| Govern use of sensitive data in SQL | Closed SQL compiler, SQLGlot scopes, verified lineage and separate computation permissions in `sql_guard.py` | Blocked filtering, sorting, grouping and derived computations before execution. 284 labelled policy cases on each engine |
| Support two engines without altering source data | Read-only SQLite and PostgreSQL adapters in `db/source.py`, with separate provisioning | Matching canonical source digests and schema versions before and after allowed and denied queries. BankBench smoke import matched across adapters |
| Trace access and policy decisions | Persistent keyed HMAC ledger in `audit.py`, event emission before release in `api/service.py` | 284 of 284 evaluated attempts audited per engine. Concurrent append, record deletion, checkpoint and audit failure tests |
| Nine-table fictional banking workload at about 100,000 transactions | Standard Parquet generation and SQL loaders in `dataset/release.py` | 100,000 Standard transactions across nine tables and 150,100 total relational rows. Shard, key and account reconciliation checks passed |
| Deterministic and locally runnable | uv lockfile and explicit fixture/data setup, with no inference engine | Offline development verification after installation, without GPU or paid API |
| Same query, four authorized representations | Exact join over inferred payer and account balance in Streamlit and gateway tests | Support received `A***` and `REDACTED`. Analyst received a scoped token and `42500`. Auditor received `Anaya` and `42500`. DBA received two redactions |
| Streamlit, CLI and Postman | One authenticated HTTP contract and three clients | Live gateway interface checks, Newman collection and browser screenshots |
| PPT metric targets | [BankBench report](evaluation.md) | Sensitive-tag macro-F1 met the 0.95 threshold in the labelled combined corpus. Four-class performance and remaining errors are disclosed separately |

## Contextual discovery extension

| Claim | Implementation | Verification |
|---|---|---|
| Training uses independent span annotations with isolated splits | `veilix.er.prepare` and `veilix.er.spans` | [Corpus manifest](er/corpus-manifest.json), repeated generation with equal shard digests, alignment on 120,000 documents |
| Contextual evidence can only tighten deterministic release decisions | `veilix.er.context`, `veilix.policy.decide` and `Service.query` | Hypothesis monotonicity test, four-role SQLite and PostgreSQL catalogue-pinning and masking test |
| Model inputs and entity strings stay inside discovery | `veilix.er.runtime` and aggregate-only catalogue evidence | Invalid input, unknown label, model failure and evidence sanitization tests |
| Detector status and comparison results are available to operators | Authenticated detector endpoints, CLI and Streamlit Settings | API authorization tests and live browser checks |
| Benefits and regressions are reported on paired datasets | `veilix.er.evaluate` and `scripts/er-evaluate-discovery.py` | [Pilot evaluation](er/evaluation.md) and [Telugu holdout](er/telugu-holdout.json) |
