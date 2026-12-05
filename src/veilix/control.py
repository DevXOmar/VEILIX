import os
import sqlite3
from collections.abc import Generator
from contextlib import contextmanager
from pathlib import Path

from veilix.discovery import Catalogue
from veilix.domain import Error
from veilix.policy import Policy

DDL = """
CREATE TABLE IF NOT EXISTS principals (
    id TEXT PRIMARY KEY, profile TEXT NOT NULL, password TEXT NOT NULL, enabled INTEGER NOT NULL
);
CREATE TABLE IF NOT EXISTS sessions (
    id TEXT PRIMARY KEY, principal TEXT NOT NULL REFERENCES principals(id), expiry INTEGER NOT NULL
);
CREATE INDEX IF NOT EXISTS sessions_expiry ON sessions(expiry);
CREATE TABLE IF NOT EXISTS catalogues (
    source TEXT NOT NULL, version INTEGER NOT NULL, document TEXT NOT NULL,
    PRIMARY KEY(source, version)
);
CREATE TABLE IF NOT EXISTS benchmark_runs (
    id INTEGER PRIMARY KEY, document TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS policies (
    version INTEGER PRIMARY KEY, document TEXT NOT NULL
);
"""


class Control:
    def __init__(self, path: Path) -> None:
        self.path = path

    def initialize(self) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        flags = os.O_CREAT | os.O_RDWR | getattr(os, "O_NOFOLLOW", 0)
        try:
            with os.fdopen(os.open(self.path, flags, 0o600), "rb") as file:
                if os.name != "nt" and os.fstat(file.fileno()).st_mode & 0o077:
                    raise Error("control_permissions_invalid", 503)
        except OSError:
            raise Error("control_unavailable", 503) from None
        with self.connection() as conn:
            conn.execute("PRAGMA journal_mode=WAL")
            conn.executescript(DDL)
            conn.execute(
                "INSERT OR IGNORE INTO policies VALUES (?, ?)", (1, Policy().model_dump_json())
            )

    @contextmanager
    def connection(self) -> Generator[sqlite3.Connection]:
        try:
            conn = sqlite3.connect(self.path.resolve().as_uri() + "?mode=rw", uri=True, timeout=3)
            try:
                conn.execute("PRAGMA foreign_keys=ON")
                conn.execute("PRAGMA synchronous=FULL")
                conn.row_factory = sqlite3.Row
                with conn:
                    yield conn
            finally:
                conn.close()
        except (sqlite3.Error, OSError):
            raise Error("control_unavailable", 503) from None

    def policy(self) -> Policy:
        with self.connection() as conn:
            row = conn.execute(
                "SELECT document FROM policies ORDER BY version DESC LIMIT 1"
            ).fetchone()
        if row is None:
            raise Error("policy_unavailable", 503)
        return Policy.model_validate_json(row["document"])

    def catalogue(self, source: str) -> Catalogue | None:
        with self.connection() as conn:
            row = conn.execute(
                "SELECT document FROM catalogues WHERE source=? ORDER BY version DESC LIMIT 1",
                (source,),
            ).fetchone()
        return Catalogue.model_validate_json(row["document"]) if row else None

    def save_catalogue(
        self,
        catalogue: Catalogue,
        transaction: sqlite3.Connection | None = None,
    ) -> Catalogue:
        if transaction is None:
            with self.connection() as conn:
                conn.execute("BEGIN IMMEDIATE")
                return self.save_catalogue(catalogue, conn)
        version = transaction.execute(
            "SELECT COALESCE(MAX(version),0) + 1 FROM catalogues WHERE source=?",
            (catalogue.source,),
        ).fetchone()[0]
        saved = catalogue.model_copy(update={"revision": version})
        transaction.execute(
            "INSERT INTO catalogues VALUES (?, ?, ?)",
            (saved.source, version, saved.model_dump_json()),
        )
        return saved
