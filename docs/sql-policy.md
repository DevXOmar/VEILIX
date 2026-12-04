# SQL and policy contract

Submit one read-only SELECT in the configured source dialect. The compiler supports named projections and authorized wildcards, FROM with a base table, verified single-column FK INNER JOIN, AND-connected typed predicates and integer LIMIT. It supports bounded nonrecursive CTEs and FROM subqueries with direct lineage, compatible UNION ALL branches, authorized DISTINCT and ORDER BY, and integer ABS. ORDER BY uses NULLS LAST. COUNT over public columns is available for a single base table with authorized GROUP BY and a restricted HAVING comparison. The compiler suppresses groups smaller than five rows. Names must fit the ASCII identifier contract. The gateway rejects ambiguous names, duplicate output labels, unrecognized tables, metadata access, functions and unsupported syntax.

Each base column needs both an authorized use and an authorized representation. Projecting a redacted value does not grant permission to filter it. Structural joins require reflected foreign keys and permission on both columns. Support is restricted to its assigned customer. The gateway derives customer scope from the verified customer/account/transaction relationships and refuses queries when the necessary relationship is absent.

| Role | Names | Phones | Balances | Government and payment IDs |
| --- | --- | --- | --- | --- |
| Support | First letter | Last four | Redacted | KYC unavailable |
| Analyst | Scoped HMAC | Redacted | Allowed | Redacted or denied |
| Auditor with audit-case purpose | Allowed | Redacted | Allowed | Redacted |
| DBA | Redacted | Redacted | Redacted | Redacted or denied |

These are the built-in rules. Authorized versioned overrides affect eligible columns. Unclassified columns remain restricted. Scoped hashes depend on key version, principal, role, purpose and semantic field. For audited identity and policy operations, only fixed reason codes and administrative metadata enter the ledger.

Validation and explanation prepare and authorize the statement using reflected metadata. Only Run executes the compiled query. The release guard checks result columns and sizes, applies masking, and waits for SQLite to commit its audit event. Raw database rows remain within the gateway. SQL literals are omitted from audit records. A keyed request digest supports exact-attempt correlation.

SQLite runs with a read-only URI and query-only mode. PostgreSQL uses a restricted role and a read-only repeatable-read transaction. Fixture creation is separate. SQL timeouts, row caps, statement limits and response caps constrain workloads. The supported SQL surface still permits timing, repeated-query, correlation and authorized row-existence inference. A tamper-evident audit chain detects invalid history when verified. Retain the returned sequence and digest independently to detect a rollback of the control database and its local head.
