# VEILIX

VEILIX is a relationship-aware SQL privacy gateway for ZENITH 2K26 BFSI-01, built by Perhaps.v4.

**Dataset:** [VEILIX-BankBench on Hugging Face](https://huggingface.co/datasets/XOmar/VEILIX-BankBench)

## Local development

Install Python 3.12 and uv. From the repository root, sync the locked dependencies and install VEILIX into the project's `.venv`.

```sh
uv sync --locked
```

If PowerShell can't find `uv` and you installed it under `$env:USERPROFILE\.local\bin`, add that folder to your Windows user Path and restart VS Code. For the current terminal, you can run:

```powershell
$env:Path = "$env:USERPROFILE\.local\bin;$env:Path"
uv sync --locked
```

Activate the environment in each terminal that will run VEILIX. On Windows PowerShell:

```powershell
. .\.venv\Scripts\Activate.ps1
(Get-Command veilix).Source
veilix --version
```

The command path should end in `.venv\Scripts\veilix.exe`. If PowerShell blocks the local activation script, allow local scripts for this terminal only and retry:

```powershell
Set-ExecutionPolicy -Scope Process -ExecutionPolicy RemoteSigned
. .\.venv\Scripts\Activate.ps1
```

If an organization policy still blocks activation, you can run `.\.venv\Scripts\veilix.exe --help` directly.

On Linux or macOS:

```sh
source .venv/bin/activate
command -v veilix
veilix --version
```

The command path should end in `.venv/bin/veilix`. Run `deactivate` when finished on either platform. The Makefile still provides `make lint test` for repository checks.

For Compose, copy `.env.example` to `.env`, set a local PostgreSQL password, and run `docker compose up --build`. The API binds to localhost and PostgreSQL stays on the Compose network.

See [architecture](docs/architecture.md), [licensing](docs/licensing.md) and [progress](PROGRESS.md).

## Run the synthetic demo

From the repository root, activate the environment and initialize the synthetic demo once. If you already have a demo `.env`, skip the initializer and start the API.

```sh
python -m veilix.demo
python -m uvicorn veilix.api.main:app --host 127.0.0.1 --port 8000 --no-access-log
```

Leave the API running. In a second terminal, activate the same environment and start the dashboard with `python -m streamlit run src/veilix/dashboard.py`. Use another activated terminal for the [CLI walkthrough](#command-line-workspace).

Open Streamlit at `http://127.0.0.1:8501`. Generated demo credentials are stored in the owner-only file `data/demo/credentials.json`. Sign in as Support, run the SQL Workspace example, then switch accounts and repeat as Analyst, Auditor and DBA. Test a denied query with `SELECT id FROM accounts WHERE balance > 42500` as Support. Use Audit Explorer as Auditor or DBA to verify the ledger.

For both engines, provision PostgreSQL separately with an owner and configure a dedicated reader. [Source configuration](docs/architecture.md#source-setup) and [SQL and policy contract](docs/sql-policy.md) describe the required grants, roles and supported queries.

Import [the collection](postman/VEILIX.postman_collection.json) and [environment](postman/VEILIX.postman_environment.json) into Postman. Set the four secret password values locally. The full collection requires both engines and creates a policy version, so run it against a disposable synthetic demo. To run the same checks from CI or a shell with PostgreSQL binaries available:

```sh
bash scripts/test-interfaces.sh
```

Generate a 100,000-transaction synthetic fixture without connecting to any database:

```sh
mkdir -p data
python -m veilix.dataset.fixture generate data/bank.json --transactions 100000
python -m veilix.dataset.fixture provision data/bank.json --sqlite data/bank.sqlite
```

## Command-line workspace

With the API running, activate `.venv` in a separate terminal and run the commands below from the repository root. The default API address is `http://127.0.0.1:8000`. Set `VEILIX_API` to the gateway's base URL for another installation. Remote addresses require HTTPS. Put global options such as `--json` and `--timeout 60` before the command group.

```sh
veilix --help
veilix --version
veilix login dba
veilix whoami
veilix --json sources list
veilix sources health sqlite
veilix schema inspect sqlite
veilix discover sqlite
veilix catalogue list sqlite --table customers --limit 10
veilix catalogue explain sqlite customers phone
veilix graph inspect sqlite
veilix policy list
veilix policy explain sqlite customers phone
```

Enter the generated account password at the hidden prompt. The CLI verifies the identity with the gateway and saves the token in the system keyring, with a per-gateway file fallback. On Windows, protect the fallback directory and any exports with your user account's filesystem ACLs. Keep the demo credentials and environment file private.

```sh
veilix query validate sqlite --file examples/customer_query.sql
veilix query explain sqlite --file examples/customer_query.sql
veilix query run sqlite --file examples/customer_query.sql --export results.csv
echo "SELECT id FROM accounts" | veilix --json query run sqlite
veilix audit list --operation run --decision ALLOW --limit 5
veilix audit verify
veilix benchmark run sqlite --repetitions 1
veilix demo role-comparison --source sqlite
veilix logout
```

The query table shows each output column's masking action. CSV contains the returned rows and formula-safe headers and values. Choose a fresh output filename for each export. SQL input accepts up to 8,192 characters. JSON output preserves the response structure on stdout. Errors go to stderr. Exit code 3 indicates authentication or authorization failure, 2 indicates a request or input problem, and 1 indicates a service or local I/O failure.

The comparison prompts for Support, Analyst, Auditor and DBA passwords in that order. It checks the gateway's demo setting and each account's verified identity, runs the same fixture query four times, and revokes each temporary session. Your saved login stays active. After configuring and discovering the synthetic PostgreSQL fixture, use `--source postgres` for the same comparison. The live interface test compares canonical source contents before and after the exercise.

To **change policy** in a disposable demo, sign in as DBA, read the version with `policy list`, and substitute that version for `1` below. This adds a redaction restriction on Analyst access to the balance and affects subsequent queries. The gateway checks permissions and the expected version, audits the change, and returns the updated policy.

```sh
veilix login dba
veilix policy list
veilix policy restrict sqlite accounts balance ANALYST --expected-version 1
veilix logout
```

Generate and verify a local synthetic dataset independently of the gateway.

```sh
veilix dataset generate smoke
veilix dataset verify smoke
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

### Optional user-wide CLI installation

If you want `veilix` available from other directories without activating the project, install it as a uv tool from the checkout:

```sh
uv tool install --python 3.12 .
uv tool update-shell
```

Open a new terminal and run `veilix --version`. The tool uses its own environment and resolves dependencies separately from `uv.lock`. Use the project `.venv` for locked development and testing.

Start the API separately from its configured directory. The CLI connects to the default local address or to the URL set in `VEILIX_API` in your terminal. Set it with `$env:VEILIX_API = "https://your-gateway.example"` in PowerShell or `export VEILIX_API=https://your-gateway.example` in a POSIX shell. When working outside the checkout, pass absolute paths for SQL files and CSV destinations. Local dataset commands resolve their default paths relative to the current directory.

## BankBench and evidence

```sh
which make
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
