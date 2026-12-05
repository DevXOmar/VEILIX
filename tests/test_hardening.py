from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import pytest
from hypothesis import given
from hypothesis import strategies as st
from pydantic import SecretStr

from veilix.audit import Event, Ledger
from veilix.config import SourceConfig
from veilix.control import Control
from veilix.dataset.fixture import fixture, provision
from veilix.db.source import ReadSource
from veilix.discovery import profile
from veilix.domain import Action, Error, Kind, Tag
from veilix.masking import REDACTED, mask
from veilix.policy import Operation, Policy, Principal, Role, Rule, restrict
from veilix.sql_guard import QueryGuard


@given(st.text(), st.sampled_from(tuple(Kind)))
def test_redaction_is_independent_of_input(text: str, kind: Kind) -> None:
    assert mask(text, Action.REDACT, kind, key=b"test", version="1", scope=()) == REDACTED


@given(st.text(), st.sampled_from(tuple(Kind)))
def test_mask_hash_is_stable_only_in_the_same_scope(text: str, kind: Kind) -> None:
    def digest(scope: str, version: str) -> str:
        value = mask(text, Action.HASH, kind, key=b"test", version=version, scope=(scope,))
        assert isinstance(value, str)
        assert value.startswith(f"v{version}_")
        return value

    first = digest("a", "1")
    assert first == digest("a", "1")
    assert first[3:] != digest("b", "1")[3:]
    assert first[3:] != digest("a", "2")[3:]


@given(st.text(alphabet="0123456789", min_size=8, max_size=15))
def test_phone_partial_retains_only_four_digits(phone: str) -> None:
    assert (
        mask(phone, Action.PARTIAL, Kind.PHONE, key=b"test", version="1", scope=())
        == "******" + phone[-4:]
    )


def test_correspondence_accepts_copies_and_rejects_permuted_overlap(tmp_path: Path) -> None:
    path = tmp_path / "bank.sqlite"
    rows = fixture()
    values = [row["requester"] for row in rows["support_tickets"]]
    for i, row in enumerate(rows["support_tickets"]):
        row["requester"] = values[(i + 1) % len(values)]
    provision(path, rows)
    source = ReadSource(
        SourceConfig(
            id="bank",
            dialect="sqlite",
            namespace="main",
            location=SecretStr(str(path)),
        )
    )
    with source.snapshot() as snapshot:
        catalogue = profile(snapshot, relationship_key=b"test-overlap")
    entries = {(entry.table, entry.column): entry for entry in catalogue.columns}
    assert entries["transactions", "payer_name"].tags == (Tag.PII,)
    assert entries["transactions", "payer_name"].provenance == ("bank.main.customers.full_name",)
    assert entries["support_tickets", "requester"].tags == (Tag.UNKNOWN,)
    assert "Anaya" not in catalogue.model_dump_json()


@pytest.fixture
def support_source(tmp_path: Path):
    filename = tmp_path / "bank.sqlite"
    provision(filename, fixture())
    source = ReadSource(
        SourceConfig(
            id="bank",
            dialect="sqlite",
            namespace="main",
            location=SecretStr(str(filename)),
        )
    )
    with source.snapshot() as snapshot:
        schema = snapshot.schema()
        catalogue = profile(snapshot, relationship_key=b"test-overlap")
    principal = Principal(
        id="support", role=Role.SUPPORT, purpose="case", sources=("bank",), customer_id=1
    )
    return schema, catalogue, principal


@given(
    st.sampled_from(("WHERE", "where", "Where")),
    st.sampled_from(("=", ">", "<=", "<>", "<", ">=")),
    st.integers(min_value=0, max_value=999_999),
    st.sampled_from(("accounts.balance", "balance", '"accounts"."balance"')),
)
def test_predicate_spelling_cannot_change_policy(keyword, operator, amount, column):
    # Compile a minimal metadata model so generated inputs never touch the source.
    from veilix.db.models import Column, ForeignKey, Schema, Table
    from veilix.discovery import Catalogue, classify

    identifier = Column(name="id", declared_type="BIGINT", family="integer", nullable=False)
    balance = identifier.model_copy(update={"name": "balance"})
    table = Table(
        name="accounts",
        columns=(identifier, balance),
        primary_key=("id",),
        unique=(),
        checks=0,
        foreign_keys=(
            ForeignKey(columns=("customer_id",), table="customers", target_columns=("id",)),
        ),
    )
    schema = Schema(source="bank", namespace="main", tables=(table,))
    catalogue = Catalogue(
        source="bank",
        schema_version=schema.version,
        columns=(
            classify("accounts", identifier, [1], structural=True),
            classify("accounts", balance, [42500]),
        ),
    )
    principal = Principal(
        id="support", role=Role.SUPPORT, purpose="case", sources=("bank",), customer_id=1
    )
    guard = QueryGuard(schema, catalogue, Policy(), principal, "sqlite", 50)
    with pytest.raises(Error, match="filter_denied"):
        guard.compile(f"SELECT id FROM accounts {keyword} {column} {operator} {amount}")


@pytest.mark.parametrize(
    ("sql", "reason"),
    [
        ("SELECT balance FROM accounts ORDER BY balance", "sort_denied"),
        ("SELECT DISTINCT balance FROM accounts", "distinct_denied"),
        ("SELECT ABS(balance) AS b FROM accounts", "transform_denied"),
        ("SELECT COUNT(balance) AS b FROM accounts", "aggregate_denied"),
        (
            "WITH x AS (SELECT balance AS b FROM accounts) SELECT b FROM x WHERE b > 1",
            "filter_denied",
        ),
        ("SELECT x.b FROM (SELECT balance AS b FROM accounts) x ORDER BY x.b", "sort_denied"),
        ("SELECT id AS item, id AS item FROM accounts", "duplicate_output_name"),
        ("SELECT id FROM accounts UNION SELECT id FROM accounts", "only_union_all_supported"),
        ("SELECT id FROM sqlite_schema", "unknown_table"),
        ("SELECT id FROM accounts; SELECT id FROM accounts", "select_required"),
    ],
)
def test_restrict_indirect_computation(sql: str, reason: str, support_source) -> None:
    schema, catalogue, principal = support_source
    guard = QueryGuard(schema, catalogue, Policy(), principal, "sqlite", 50)
    with pytest.raises(Error, match=reason):
        guard.compile(sql)


def test_ledger_concurrency_and_external_checkpoint(tmp_path: Path) -> None:
    control = Control(tmp_path / "ledger.sqlite")
    control.initialize()
    ledger = Ledger(control, {"1": b"audit" * 8}, "1")
    ledger.initialize()
    with ThreadPoolExecutor(4) as pool:
        list(
            pool.map(
                lambda i: ledger.append(
                    Event(request_id=str(i), operation="run", decision="ALLOW", reason="test")
                ),
                range(32),
            )
        )
    anchor = ledger.verify()
    assert anchor.sequence == 32
    with control.connection() as conn:
        conn.execute("DELETE FROM audit WHERE sequence=18")
    with pytest.raises(Error, match="audit_integrity_failed"):
        ledger.verify(anchor)


def test_sqlite_statement_deadline(tmp_path: Path) -> None:
    path = tmp_path / "deadline.sqlite"
    provision(path, fixture())
    source = ReadSource(
        SourceConfig(id="bank", dialect="sqlite", namespace="main", location=SecretStr(str(path))),
        timeout_ms=100,
    )
    # This internal adapter test performs only bounded reads against the synthetic fixture.
    from_clause = ", ".join(f"transactions AS t{i}" for i in range(8))
    with pytest.raises(Error, match="source_operation_failed"), source.snapshot() as snapshot:
        snapshot.execute("SELECT COUNT(*) FROM " + from_clause, (), 1, 1024)
    with source.snapshot() as snapshot:
        assert snapshot.execute("SELECT COUNT(*) FROM transactions", (), 1, 1024)[1] == [(8,)]


@given(
    st.sampled_from(list(Action)),
    st.lists(st.sampled_from(list(Operation)), unique=True).map(tuple),
    st.lists(st.sampled_from(list(Operation)), unique=True).map(tuple),
    st.sampled_from([None, Action.REDACT, Action.DENY]),
)
def test_studio_restrictions_cannot_expand_effective_permissions(
    original, existing_operations, retained_operations, action
):
    rule = Rule(
        role=Role.ANALYST,
        source="bank",
        table="accounts",
        column="balance",
        action=action,
        computation=retained_operations,
        restrictive=True,
    )
    restricted = restrict(original, existing_operations, [rule])
    assert set(restricted.computation) == set(existing_operations) & set(retained_operations)
    assert restricted.action in {original, Action.REDACT, Action.DENY}
    if original == Action.DENY:
        assert restricted.action == Action.DENY
