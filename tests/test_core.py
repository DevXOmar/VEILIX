import sqlite3
from pathlib import Path

import pytest
from pydantic import SecretStr

from veilix.auth import Auth
from veilix.config import SourceConfig
from veilix.control import Control
from veilix.dataset.fixture import fixture, provision
from veilix.db.models import Column
from veilix.db.source import ReadSource
from veilix.discovery import classify, luhn, profile, verhoeff
from veilix.domain import Action, Error, Kind, Role, Tag
from veilix.masking import mask
from veilix.policy import Operation, Policy, Principal, decide


@pytest.fixture
def bank(tmp_path: Path) -> Path:
    path = tmp_path / "bank.sqlite"
    provision(path, fixture())
    return path


def test_discovery_and_sqlite_read_only(bank: Path, tmp_path: Path) -> None:
    before = bank.read_bytes()
    source = ReadSource(
        SourceConfig(
            id="bank",
            dialect="sqlite",
            namespace="main",
            location=SecretStr(str(bank)),
        )
    )
    with source.snapshot() as snapshot:
        schema = snapshot.schema()
        assert len(schema.tables) == 9
        table = schema.table("transactions")
        assert table is not None
        assert table.foreign_keys[0].table == "accounts"
        assert snapshot.sample(table, 1)["payer_name"] == ["Anaya"]
        catalogue = profile(snapshot)
        entries = {(column.table, column.column): column for column in catalogue.columns}
        assert entries["customers", "full_name"].tags == (Tag.PII,)
        assert entries["accounts", "balance"].tags == (Tag.FINANCIAL,)
        assert entries["branches", "ifsc"].tags == (Tag.PUBLIC,)
        assert entries["transactions", "payer_name"].tags == (Tag.UNKNOWN,)
    with pytest.raises(Error, match="source_operation_failed"), source.snapshot() as snapshot:
        snapshot.connection.exec_driver_sql("DELETE FROM transactions")
    assert bank.read_bytes() == before
    with sqlite3.connect(bank) as connection:
        assert connection.execute("PRAGMA foreign_key_check").fetchall() == []
    control = Control(tmp_path / "state" / "control.sqlite")
    control.initialize()
    assert control.save_catalogue(catalogue).revision == 1
    stored = control.catalogue("bank")
    assert stored is not None
    assert "Anaya" not in stored.model_dump_json()


def test_detectors_and_masking() -> None:
    assert luhn("4111111111111111")
    assert not luhn("4111111111111112")
    assert verhoeff("2363")
    assert not verhoeff("2364")
    context = Column(name="aadhaar", declared_type="TEXT", family="text", nullable=True)
    assert classify("kyc", context, ["234567890124", None]).tags == (Tag.PII,)
    assert mask("Anaya", Action.PARTIAL, Kind.NAME, key=b"k", version="1", scope=()) == "A***"
    assert (
        mask("0000000012", Action.PARTIAL, Kind.PHONE, key=b"k", version="1", scope=())
        == "******0012"
    )
    first = mask("0001", Action.HASH, Kind.ACCOUNT, key=b"k", version="1", scope=("support",))
    second = mask("0001", Action.HASH, Kind.ACCOUNT, key=b"k", version="1", scope=("audit",))
    assert first != second


def test_identity_and_computation(tmp_path: Path) -> None:
    control = Control(tmp_path / "control.sqlite")
    control.initialize()
    auth = Auth(control, b"a" * 32)
    support = Principal(
        id="agent", role=Role.SUPPORT, purpose="case", sources=("bank",), customer_id=1
    )
    auth.create(support, "test passphrase only")
    with pytest.raises(Error, match="invalid_credentials"):
        auth.login("agent", "incorrect")
    token = auth.login("agent", "test passphrase only")
    principal, session = auth.resolve(token)
    assert principal == support
    balance = classify(
        "accounts",
        Column(name="balance", declared_type="BIGINT", family="integer", nullable=False),
        [42500],
    )
    permission = decide(Policy(), principal, "bank", balance)
    assert permission.action == Action.REDACT
    assert Operation.FILTER not in permission.computation
    auth.logout(session)
    with pytest.raises(Error, match="invalid_session"):
        auth.resolve(token)
