# Architecture

VEILIX is a modular Python application. Streamlit, CLI and Postman authenticate against the same FastAPI gateway. The gateway owns source credentials and releases only authorized representations.

The query guard resolves source columns, checks computation permissions and applies customer scope. SQLite and PostgreSQL adapters use read-only connections and restrict execution. The release guard checks the result shape, applies disclosure policy and commits an audit event before returning the response.

Discovery uses source metadata and bounded samples. Catalogue entries store evidence summaries without sample values. A separate control database stores identities, catalogue versions, policies and the tamper-evident ledger. Fixture provisioning uses separate writable connections and is explicitly invoked.

Trust extends to the gateway, its credentials and the control store. Native database superusers and privileged host administrators can act outside this boundary. The application enforces only its documented SQL subset.
