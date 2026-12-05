# VEILIX

VEILIX is a relationship-aware SQL privacy gateway for ZENITH 2K26 BFSI-01, built by Perhaps.v4.

## Local development

Install Python 3.12 and uv, then run:

```sh
make setup lint test
make api
curl http://127.0.0.1:8000/v1/health
```

For Compose, copy `.env.example` to `.env`, set a local PostgreSQL password, and run `docker compose up --build`. The API binds to localhost and PostgreSQL stays on the Compose network.

See [architecture](docs/architecture.md), [licensing](docs/licensing.md) and [progress](PROGRESS.md).

## Run the synthetic demo

```sh
make setup demo
make api
```

In a second terminal:

```sh
make dashboard
uv run veilix login dba
uv run veilix discover sqlite
uv run veilix logout
```

Open Streamlit at `http://127.0.0.1:8501`. Generated demo credentials are stored in the owner-only file `data/demo/credentials.json`. Sign in as Support, run the SQL Workspace example, then switch accounts and repeat as Analyst, Auditor and DBA. Test a denied query with `SELECT id FROM accounts WHERE balance > 42500` as Support. Use Audit Explorer as Auditor or DBA to verify the ledger.

Each demo role uses an independently authenticated account. For CLI, `uv run veilix --help` lists commands and `--json` enables machine-readable output. Pipe SQL to `uv run veilix query run sqlite` or use `--file`. Use `--export` to save an authorized CSV to a new file.

For both engines, provision PostgreSQL separately with an owner and configure a dedicated reader. [Source configuration](docs/architecture.md#source-setup) and [SQL and policy contract](docs/sql-policy.md) describe the required grants, roles and supported queries.

Import [the collection](postman/VEILIX.postman_collection.json) and [environment](postman/VEILIX.postman_environment.json) into Postman. Set the four secret password values locally. The full collection requires both engines and creates a policy version, so run it against a disposable synthetic demo. To run the same checks from CI or a shell with PostgreSQL binaries available:

```sh
bash scripts/test-interfaces.sh
```

Generate a 100,000-transaction synthetic fixture without connecting to any database:

```sh
mkdir -p data
uv run python -m veilix.dataset.fixture generate data/bank.json --transactions 100000
uv run python -m veilix.dataset.fixture provision data/bank.json --sqlite data/bank.sqlite
```

## Command-line workspace

From the repository root, install Python 3.12 and uv, then run the following commands. Run the demo initializer once in a fresh checkout to create the synthetic SQLite bank, independent accounts and local configuration. If the demo is already configured, go straight to the API command.

```sh
uv sync --locked
uv run --locked python -m veilix.demo
uv run --locked uvicorn veilix.api.main:app --host 127.0.0.1 --port 8000 --no-access-log
```

Leave that terminal running. In a second terminal, use the commands below. The default API address is `http://127.0.0.1:8000`. Set `VEILIX_API` to the gateway's base URL for another installation. Remote addresses require HTTPS. Put global options such as `--json` and `--timeout 60` before the command group.

```sh
uv run veilix --help
uv run veilix login dba
uv run veilix whoami
uv run veilix --json sources list
uv run veilix sources health sqlite
uv run veilix schema inspect sqlite
uv run veilix discover sqlite
uv run veilix catalogue list sqlite --table customers --limit 10
uv run veilix catalogue explain sqlite customers phone
uv run veilix graph inspect sqlite
uv run veilix policy list
uv run veilix policy explain sqlite customers phone
```

Enter the generated account password at the hidden prompt. The CLI verifies the identity with the gateway and saves the token in the system keyring, with a per-gateway file fallback. On Windows, protect the fallback directory and any exports with your user account's filesystem ACLs. Keep the demo credentials and environment file private.

```sh
uv run veilix query validate sqlite --file examples/customer_query.sql
uv run veilix query explain sqlite --file examples/customer_query.sql
uv run veilix query run sqlite --file examples/customer_query.sql --export results.csv
echo "SELECT id FROM accounts" | uv run veilix --json query run sqlite
uv run veilix audit list --operation run --decision ALLOW --limit 5
uv run veilix audit verify
uv run veilix benchmark run sqlite --repetitions 1
uv run veilix demo role-comparison --source sqlite
uv run veilix logout
```

The query table shows each output column's masking action. CSV contains the returned rows and formula-safe headers and values. Choose a fresh output filename for each export. SQL input accepts up to 8,192 characters. JSON output preserves the response structure on stdout. Errors go to stderr. Exit code 3 indicates authentication or authorization failure, 2 indicates a request or input problem, and 1 indicates a service or local I/O failure.

The comparison prompts for Support, Analyst, Auditor and DBA passwords in that order. It checks the gateway's demo setting and each account's verified identity, runs the same fixture query four times, and revokes each temporary session. Your saved login stays active. After configuring and discovering the synthetic PostgreSQL fixture, use `--source postgres` for the same comparison. The live interface test compares canonical source contents before and after the exercise.

To **change policy** in a disposable demo, sign in as DBA, read the version with `policy list`, and substitute that version for `1` below. This adds a redaction restriction on Analyst access to the balance and affects subsequent queries. The gateway checks permissions and the expected version, audits the change, and returns the updated policy.

```sh
uv run veilix login dba
uv run veilix policy list
uv run veilix policy restrict sqlite accounts balance ANALYST --expected-version 1
uv run veilix logout
```

Generate and verify a local synthetic dataset independently of the gateway.

```sh
uv run veilix dataset generate smoke
uv run veilix dataset verify smoke
```

| Message | What to do |
| --- | --- |
| `api_unavailable` | Check the gateway address, process and timeout. |
| `login_required` or `invalid_session` | Sign in again and check the account with `whoami`. |
| `catalogue_required` or `schema_drift` | Have a catalogue manager run discovery on the named source. |
| `filter_denied` or `permission_denied` | Inspect the account and its effective policy. |
| `policy_version_conflict` | Read the latest policy and review the intended change before retrying. |
| `export_path_exists` | Choose a new destination. |
| `audit_unavailable` | Have the gateway administrator restore the audit store before retrying. The gateway withholds results. |

## BankBench and evidence

```sh
make bankbench
make bankbench-verify
make evaluate
make browser-check
```

The local release includes Smoke, Standard, Large and Stress. Generation and runtime work offline after dependencies are installed. Cross-engine evaluation uses a temporary PostgreSQL server unless `VEILIX_TEST_PG` points to an isolated evaluation database. Run `uv run playwright install chromium` before the browser check.

[VEILIX-BankBench on Hugging Face](https://huggingface.co/datasets/XOmar/VEILIX-BankBench) provides four editions and the privacy challenge extension, with 7,003,133 verified physical records. The Hub Viewer total can lag while configurations are pending. The [dataset documentation](docs/bankbench/README.md) describes local imports, source provenance, and release verification. See the [benchmark report](docs/evaluation.md), [requirement traceability](docs/traceability.md), and [demo script](docs/demo.md).

For Compose, use `/sources` paths for any SQLite source and the `postgres` service hostname for PostgreSQL. The container runs as UID 10001. Grant it read access to source files and their directories. Configure the dedicated PostgreSQL reader in `VEILIX_SOURCES`; use the Compose database owner only for explicit provisioning. The named control volume is separate from source storage.

## Optional contextual entity recognition

VEILIX-ER adds local entity evidence to discovery. The gateway defaults to deterministic rules and keeps disclosure, computation, release and audit controls in force. The [corpus and setup guide](docs/er/README.md) documents optional installation and Kaggle training. The [pilot report](docs/er/evaluation.md) records synthetic gains, external regressions and the resulting publication decision.
