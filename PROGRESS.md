# Progress

## Phase 1 — Initialization

- Added the Python package, versioned liveness endpoint, Compose and CI definitions, and initial architecture and licensing documentation.
- Verified locked installation, Ruff, ty, the API smoke test and a live Uvicorn request on Python 3.12.
- Compose configuration validated. Container startup was unverified because the local Docker daemon was unavailable.

Next phase: read-only adapters, discovery, masking and authentication.

## Phase 2 — Core foundations

- Implemented read-only adapters, synthetic fixture generation and provisioning, deterministic classification, control storage, scoped masking, policy evaluation and Argon2id/JWT identity management.
- Ruff and ty passed. All five tests passed on Python 3.12 with an isolated PostgreSQL 14 instance. SQLite tests checked unchanged source bytes across discovery and a denied write. PostgreSQL tests used a dedicated read-only role.
- Discovery remains sample-based. Query enforcement and the three user interfaces are Phase 3 work.

Next phase: query and release guards, audit and authenticated interfaces.

## Phase 3 — Authenticated application

- Added the allowlisted query compiler, customer scope, release guard, versioned API, tamper-evident audit, Streamlit console, CLI and Postman collection.
- Cross-engine API checks covered the four role representations, denied computation, preview without statement execution, and withholding results during an audit failure.
- The live interface smoke test verified all four roles on SQLite and PostgreSQL through CLI and Streamlit AppTest. Newman passed 48 requests and 82 assertions, including engine parity. Canonical source row digests matched before and after both runs.
- Generated and read a nine-table SQLite fixture with 100,000 transactions. This is a functional fixture. BankBench's larger entity counts and held-out benchmark are Phase 5 work.

Next phase: relationship evidence, expanded SQL lineage and security regressions.

## Phase 4 — Relationship evidence and SQL lineage

- Inferred `transactions.payer_name` and `support_tickets.requester` from keyed overlap and FK row correspondence. A permuted-name test retained full value overlap but correctly failed propagation without row agreement.
- SQLGlot scope and independent output lineage checks now cover approved wildcard, nested, UNION ALL and aggregation forms. Computation policy remains independent of masking. Added SQLite statement authorization and stricter schema drift checks.
- Both engines passed 29 tests, including Hypothesis, the exact worked example, denied indirect dependencies, concurrent audit writes, tamper detection, drift and release-shape failure. The live Streamlit, CLI and 82-assertion Newman smoke passed again, with unchanged canonical source data.
- SQL intentionally rejects recursive CTEs, joins on derived relations, arbitrary functions and unverified set operations.

Next phase: verify upstream dataset provenance and build BankBench releases.

## Phase 5 — BankBench

- Verified eight pinned upstream dataset repositories and documented their licenses, schemas and disposition. The release uses zero upstream records.
- Generated and reproduced Smoke (120 transactions, 264 total rows), Standard (100,000, 150,100), Large (1,000,000, 1,250,400) and Stress (5,000,000, 5,500,800). Type, checksum, PK/FK, partition, identifier and balance reconciliation checks passed for each edition. The local release is under `data/bankbench`.
- Passed 31 tests with PostgreSQL enabled, including release import and interrupted shard recovery.
- Hugging Face confirmed account `ShaikOmar97` with a read-only token. Private staging failed and the repository lookup still returned 404. No saved alternate credential exists. A write-capable token is required before publishing.

Next phase: evaluate the gateway and dataset, inspect the browser workflow and finalize release documentation.

## Phase 6 — Integration and evaluation

- Added reproducible BankBench evaluation, CI PostgreSQL service coverage, BankBench API/dashboard metadata and a Chrome smoke test.
- Combined held-out sensitive-tag macro-F1 was 0.957. Four-class macro-F1 was 0.797. IndiaPII-Bench and OpenPII exact-span scores were reported separately.
- Both engines matched 284 of 284 expected policy outcomes with complete case audit coverage, canonical parity and unchanged source digests. The output-only baseline allowed all 84 forbidden computations per engine.
- Ruff, ty and all 35 tests passed locally. Newman passed 49 requests and 84 assertions. Playwright verified the running dashboard and captured desktop and mobile screenshots.
- Runtime container startup remains unverified because the local Docker daemon is unavailable. Hugging Face publication remains blocked by the read-only token.
- The first release CI run built the image but raced Uvicorn startup. Compose now probes the API inside its container and CI waits for both services to report healthy before testing the host port.


## BankBench Hub reconciliation

- Verified 7,003,133 physical and mapped rows in 383 Parquet files for both pinned Hub revisions. The repositories differ only in their cards.
- The canonical Viewer reported 6,200,000 indexed rows and 39 pending configurations. The comparison Viewer reported 5,075,044 indexed rows and 40 pending configurations. Both recognized 121 splits, with zero failed jobs in the audit.
- Integrated the privacy challenge into the release inventory and separated physical, streaming, and Viewer checks. The publisher leaves matching remote files and mappings untouched.

## Privacy console overhaul

- Replaced radio navigation with a grouped sidebar and authenticated account menu. Modularized the eight Streamlit pages and added the locked shadcn dependency and shared Plotly theme.
- Confirmed the original joined query behaves as designed across all four roles on SQLite and PostgreSQL. Added a public-column preset and guarded CSV downloads with live session, policy, catalogue and schema checks.
- Moved catalogue filters before pagination. Added durable session-local policy previews and version-checked policy drafts that can only restrict existing permissions. Added graph provenance, audit paging, offline BankBench publication and evaluation records, and sanitized runtime diagnostics.
- Ruff and ty passed. All 46 tests passed with PostgreSQL enabled. Live CLI and Streamlit AppTest matched role results on both engines. Newman passed 49 requests and 84 assertions, and both source digests remained unchanged.
- Chrome Playwright verified all eight pages at 1440, 1280, 768 and 390 pixels, plus sign-in, switching, revocation, policy publication and conflicts, all four CSV representations, and maintenance actions. Screenshots are under `artifacts/browser/before` and `artifacts/browser/after`.

## CLI workspace enhancements

- Added schema and catalogue summaries, server-side catalogue and audit filters, clearer SQL and export feedback, and command help. JSON responses retain their existing structure.
- Added a version-checked redaction command through the policy API and a demo comparison that authenticates, verifies and revokes four separate sessions while preserving the saved login.
- `make lint test` passed with disposable PostgreSQL enabled. Ruff, formatting and ty passed. Pytest reported 58 passed and one POSIX permissions check skipped on Windows.
- The live interface suite verified the four CLI and Streamlit roles across SQLite and PostgreSQL, masked CSV export, audit verification and unchanged source digests. Newman passed 49 requests and 84 assertions.

## Direct CLI launch

- Verified that `uv sync --locked` installs the existing entry point in the project environment. PowerShell activation resolves `veilix` to the project executable, and `veilix --version` reads the installed package metadata.
- Updated the live interface test to execute the installed launcher from its disposable working directory. Ruff, formatting and ty passed. Pytest reported 59 passed with PostgreSQL enabled and one POSIX permissions check skipped on Windows.
- The live launcher and Streamlit matched all four roles across SQLite and PostgreSQL. Newman passed 84 assertions, and the source digests matched before and after the suite.
- Tested the optional isolated `uv tool install` on Windows. The installed launcher authenticated, ran a masked query, verified the audit ledger and logged out against a synthetic gateway from outside the checkout.

## VEILIX-ER corpus and training pipeline

- Generated 120,000 token-labelled synthetic documents from pinned BankBench sources, including 9,000 challenge documents with verified text spans. The tracked manifest records split membership, counts, class coverage and digests.
- Ran the first frozen-encoder Mac MPS pilot through checkpoint selection and held-out scoring. Corrected an ambiguous negative template before building the main corpus.
- Submitted private Kaggle version 1 for one T4. Hugging Face release status remains gated by evaluation and corpus review.

## VEILIX-ER pilot evaluation

- Completed four all-layer DistilBERT epochs on MPS with 2,500 training documents. Held-out BankBench-ER exact-span F1 was 0.714 for rules, 0.905 for the model and 0.909 for the hybrid.
- Reproduced both external rules baselines on pinned public evaluation samples. Hybrid F1 decreased on IndiaPII-Bench, and four-class structured macro F1 also decreased. The publication gate rejected the pilot.
- The main corpus regenerated with identical manifests and all 120,000 documents aligned successfully with the pinned tokenizer. Kaggle accepted private notebook version 1 and was still queued when checked.

## VEILIX-ER gateway integration

- Added optional digest-pinned offline inference during discovery with aggregate-only evidence, sticky restrictions and catalogue compatibility checks. The gateway remains rules-only by default.
- Added authenticated health, CLI and Streamlit status and recorded evaluation views. Tests confirm model evidence only restricts access across arbitrary policy overrides and all four roles.
- Ruff and ty passed. Both-engine pytest passed 72 checks including Hypothesis. Live CLI and Streamlit matched all role outputs on SQLite and PostgreSQL, Newman passed 84 assertions, canonical source digests remained unchanged, and Chrome verified detector controls, CSV authorization and existing workflows.
- Verified the actual pinned pilot weights in a disposable SQLite gateway, including lazy loading, contextual discovery, all-role permission monotonicity, source digest and audit-chain checks. Separately reproduced the original external baselines and reran paired scoring with explicit contextual label mappings.
