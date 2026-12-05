import hashlib
import hmac
import json
import sqlite3
from datetime import UTC, datetime

from veilix.control import Control
from veilix.domain import Error, Model, canonical

GENESIS = "0" * 64


class Event(Model):
    request_id: str
    operation: str
    decision: str
    reason: str
    principal: str | None = None
    role: str | None = None
    source: str | None = None
    policy_version: int | None = None
    schema_version: str | None = None
    catalogue_revision: int | None = None
    fingerprint: str | None = None
    columns: tuple[tuple[str, str, str], ...] = ()
    actions: tuple[str, ...] = ()
    rows: int | None = None
    latency_ms: float | None = None


class Checkpoint(Model):
    sequence: int
    digest: str


class Ledger:
    def __init__(self, control: Control, keys: dict[str, bytes], active: str) -> None:
        self.control = control
        self.keys = keys
        self.active = active

    def initialize(self) -> None:
        with self.control.connection() as conn:
            conn.executescript(
                """
                CREATE TABLE IF NOT EXISTS audit (
                    sequence INTEGER PRIMARY KEY, previous TEXT NOT NULL, digest TEXT NOT NULL,
                    version TEXT NOT NULL, document TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS audit_head (
                    id INTEGER PRIMARY KEY CHECK (id=1),
                    sequence INTEGER NOT NULL, digest TEXT NOT NULL
                );
                INSERT OR IGNORE INTO audit_head VALUES (1, 0, '"""
                + GENESIS
                + """');
                CREATE INDEX IF NOT EXISTS audit_decision
                    ON audit(json_extract(document, '$.decision'));
                CREATE INDEX IF NOT EXISTS audit_principal
                    ON audit(json_extract(document, '$.principal'));
                """
            )

    def digest(self, sequence: int, previous: str, version: str, document: str) -> str:
        key = self.keys.get(version)
        if key is None:
            raise Error("audit_key_unavailable", 503)
        data = canonical(["veilix:audit", sequence, previous, version, document]).encode()
        return hmac.new(key, data, hashlib.sha256).hexdigest()

    def append(self, event: Event, transaction: sqlite3.Connection | None = None) -> Checkpoint:
        if transaction is None:
            with self.control.connection() as conn:
                conn.execute("BEGIN IMMEDIATE")
                return self.append(event, conn)
        head = transaction.execute("SELECT sequence,digest FROM audit_head WHERE id=1").fetchone()
        tail = transaction.execute("SELECT * FROM audit ORDER BY sequence DESC LIMIT 1").fetchone()
        if head is None or (tail is None and (head["sequence"], head["digest"]) != (0, GENESIS)):
            raise Error("audit_integrity_failed", 503)
        if tail is not None and (
            (head["sequence"], head["digest"]) != (tail["sequence"], tail["digest"])
            or not hmac.compare_digest(
                tail["digest"],
                self.digest(tail["sequence"], tail["previous"], tail["version"], tail["document"]),
            )
        ):
            raise Error("audit_integrity_failed", 503)
        sequence = head["sequence"] + 1
        document = canonical(
            {**event.model_dump(mode="json"), "timestamp": datetime.now(UTC).isoformat()}
        )
        digest = self.digest(sequence, head["digest"], self.active, document)
        transaction.execute(
            "INSERT INTO audit VALUES (?,?,?,?,?)",
            (sequence, head["digest"], digest, self.active, document),
        )
        transaction.execute(
            "UPDATE audit_head SET sequence=?,digest=? WHERE id=1", (sequence, digest)
        )
        return Checkpoint(sequence=sequence, digest=digest)

    def verify(self, checkpoint: Checkpoint | None = None) -> Checkpoint:
        with self.control.connection() as conn:
            conn.execute("BEGIN")
            head = conn.execute("SELECT sequence,digest FROM audit_head WHERE id=1").fetchone()
            expected = Checkpoint(sequence=0, digest=GENESIS)
            matched = checkpoint is None or checkpoint == expected
            for row in conn.execute("SELECT * FROM audit ORDER BY sequence"):
                sequence = expected.sequence + 1
                digest = self.digest(sequence, expected.digest, row["version"], row["document"])
                if (
                    row["sequence"] != sequence
                    or row["previous"] != expected.digest
                    or not hmac.compare_digest(row["digest"], digest)
                ):
                    raise Error("audit_integrity_failed", 503)
                expected = Checkpoint(sequence=sequence, digest=digest)
                matched = matched or expected == checkpoint
        if not matched or head is None or tuple(head) != (expected.sequence, expected.digest):
            raise Error("audit_integrity_failed", 503)
        return expected

    def search(
        self,
        *,
        limit: int,
        before: int,
        decision: str | None = None,
        principal: str | None = None,
        operation: str | None = None,
        source: str | None = None,
    ) -> list[dict]:
        clauses = ["sequence < ?"]
        args: list[int | str] = [before]
        if decision:
            clauses.append("json_extract(document, '$.decision') = ?")
            args.append(decision)
        if principal:
            clauses.append("json_extract(document, '$.principal') = ?")
            args.append(principal)
        if operation:
            clauses.append("json_extract(document, '$.operation') = ?")
            args.append(operation)
        if source:
            clauses.append("json_extract(document, '$.source') = ?")
            args.append(source)
        args.append(limit)
        with self.control.connection() as conn:
            rows = conn.execute(
                "SELECT * FROM audit WHERE "
                + " AND ".join(clauses)
                + " ORDER BY sequence DESC LIMIT ?",
                args,
            ).fetchall()
        return [
            {"sequence": row["sequence"], "digest": row["digest"], **json.loads(row["document"])}
            for row in rows
        ]
