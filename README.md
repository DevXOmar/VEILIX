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
