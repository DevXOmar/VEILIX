# Architecture

VEILIX is a modular Python application. Streamlit, CLI and Postman authenticate against the same FastAPI gateway. The gateway owns source credentials and releases only authorized representations.

The query guard resolves source columns, checks computation permissions and applies customer scope. SQLite and PostgreSQL adapters use read-only connections and restrict execution. The release guard checks the result shape, applies disclosure policy and commits an audit event before returning the response.

Discovery uses source metadata and bounded samples. Catalogue entries store evidence summaries without sample values. A separate control database stores identities, catalogue versions, policies and the tamper-evident ledger. Fixture provisioning uses separate writable connections and is explicitly invoked.

Trust extends to the gateway, its credentials and the control store. Native database superusers and privileged host administrators can act outside this boundary. The application enforces only its documented SQL subset.

## Source setup

A SQLite source uses `main` and a filesystem path accessible to the gateway account. Restrict parent directory and file access to authorized local users. The adapter uses the SQLite read-only URI and query-only mode.

A PostgreSQL source uses a `postgresql+psycopg` URL and one schema. Create a dedicated login with `USAGE` on that schema and `SELECT` on its intended tables. The runtime role must have no ownership or privileges to change data, create objects, execute custom functions or assume other roles. The adapter excludes elevated roles, relations with detected write privileges, views, foreign tables and partitioned or inherited tables from discovery. The connection enters a read-only repeatable-read transaction with a statement timeout and a restricted search path.

Set `VEILIX_SOURCES` to a JSON array of objects with `id`, `dialect`, `namespace` and `location`. Keep the configuration private. Use separate random secrets for JWT, overlap, masking and audit. Masking and audit accept version-to-key maps.
