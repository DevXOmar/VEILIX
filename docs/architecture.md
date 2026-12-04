# Architecture

VEILIX is a modular Python application. Streamlit, CLI and Postman authenticate against the same FastAPI gateway. The gateway owns source credentials and releases only authorized representations.

The query guard resolves source columns, checks computation permissions and applies customer scope. SQLite and PostgreSQL adapters use read-only connections and restrict execution. The release guard checks the result shape, applies disclosure policy and commits an audit event before returning the response.

Discovery uses source metadata and bounded samples. Catalogue entries store evidence summaries without sample values. A separate control database stores identities, catalogue versions, policies and the tamper-evident ledger. Fixture provisioning uses separate writable connections and is explicitly invoked.

Trust extends to the gateway, its credentials and the control store. Native database superusers and privileged host administrators can act outside this boundary. The application enforces only its documented SQL subset.

## Source setup

A SQLite source uses `main` and a filesystem path accessible to the gateway account. Restrict parent directory and file access to authorized local users. The adapter uses the SQLite read-only URI and query-only mode.

A PostgreSQL source uses a `postgresql+psycopg` URL and one schema. Create a dedicated login with `USAGE` on that schema and `SELECT` on its intended tables. The runtime role must have no ownership or privileges to change data, create objects, execute custom functions or assume other roles. The adapter excludes elevated roles, relations with detected write privileges, views, foreign tables and partitioned or inherited tables from discovery. The connection enters a read-only repeatable-read transaction with a statement timeout and a restricted search path.

Set `VEILIX_SOURCES` to a JSON array of objects with `id`, `dialect`, `namespace` and `location`. Keep the configuration private. Use separate random secrets for JWT, overlap, masking and audit. Masking and audit accept version-to-key maps.

## Threat model

Users can submit arbitrary text to the SQL entry point. The gateway treats it as untrusted, resolves only admitted grammar, re-emits approved identifiers and parameters, and checks both computation and disclosure. The adapters treat schema metadata as untrusted input when constructing statements. SQLite's read-only URI, restricted authorizer and progress deadline complement SQL validation. PostgreSQL uses restricted credentials, a read-only transaction and a fixed search path. The control store and deployment configuration are trusted.

The controls apply to the identified source namespace and database snapshot. A catalogue is tied to an engine-specific schema version and each request pins the selected policy and catalogue. The gateway refuses a stale catalogue until a fresh one has been saved. Schema-based discovery is heuristic and bounded. A source owner can change the meaning or sensitive contents of an existing column without a schema change, so catalogue review and re-profiling remain operational responsibilities.

A permitted query can reveal result counts, structural relationships, associations, timing and information combined across repeated requests. The minimum group size and computation rules constrain selected inference paths within the supported grammar. Deterministic tokens remain linkable within their declared scope. Treat exports with the same access restrictions as their underlying disclosure.

The ledger's HMAC protects recorded sequence and contents when verified with trusted keys. A user controlling both SQLite storage and the HMAC keys can forge a ledger. Retain checkpoints independently to detect deletion of valid suffixes or restoration of earlier snapshots. The gateway denies release during audit persistence failure. Native database superusers, boundary bypass through direct database credentials, and privileged host administrators are outside this guarantee.
