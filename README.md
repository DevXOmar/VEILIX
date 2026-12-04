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
