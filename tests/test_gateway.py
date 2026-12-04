import os
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from pydantic import SecretStr
from sqlalchemy import create_engine, make_url

from veilix.admin import DEMO_PERMISSIONS, PURPOSES
from veilix.api.main import create_app
from veilix.config import Settings, SourceConfig
from veilix.dataset.fixture import fixture, provision
from veilix.db.source import SourceSnapshot
from veilix.domain import Error, Role
from veilix.policy import Principal

PRESENTATION = (
    "SELECT c.full_name AS client, a.balance FROM customers c "
    "JOIN accounts a ON a.customer_id = c.id WHERE a.id = 1"
)
PASSWORD = "only used for synthetic tests"


@pytest.fixture(params=["sqlite", "postgres"])
def gateway(request: pytest.FixtureRequest, tmp_path: Path):
    dialect = request.param
    ns = "main" if dialect == "sqlite" else "phase3_test"
    if dialect == "sqlite":
        filename = tmp_path / "bank.sqlite"
        provision(filename, fixture())
        location = str(filename)
        postgres = None
    else:
        url = os.getenv("VEILIX_TEST_PG")
        if not url:
            pytest.skip("set VEILIX_TEST_PG for PostgreSQL gateway coverage")
        postgres = create_engine(url, hide_parameters=True)
        with postgres.begin() as conn:
            conn.exec_driver_sql("CREATE SCHEMA phase3_test")
            conn.exec_driver_sql("CREATE ROLE phase3_reader LOGIN")
            conn.exec_driver_sql("GRANT USAGE ON SCHEMA phase3_test TO phase3_reader")
        provision(url, fixture(), ns)
        with postgres.begin() as conn:
            conn.exec_driver_sql(
                "GRANT SELECT ON ALL TABLES IN SCHEMA phase3_test TO phase3_reader"
            )
        location = make_url(url).set(username="phase3_reader").render_as_string(hide_password=False)
    config = Settings(
        control_path=tmp_path / "control.sqlite",
        sources=(
            SourceConfig(id="bank", dialect=dialect, namespace=ns, location=SecretStr(location)),
        ),
        jwt_key=SecretStr("j" * 32),
        overlap_key=SecretStr("o" * 32),
        masking_keys={"1": SecretStr("m" * 32)},
        audit_keys={"1": SecretStr("a" * 32)},
    )
    try:
        application = create_app(config)
        with TestClient(application) as client:
            runtime = application.state.service
            tokens = {}
            for role in Role:
                runtime.auth.create(
                    Principal(
                        id=role.value.lower(),
                        role=role,
                        purpose=PURPOSES[role],
                        sources=("bank",),
                        permissions=DEMO_PERMISSIONS[role],
                        customer_id=1 if role == Role.SUPPORT else None,
                    ),
                    PASSWORD,
                )
                response = client.post(
                    "/v1/auth/login", json={"username": role.value.lower(), "password": PASSWORD}
                )
                assert response.status_code == 200, response.json()
                tokens[role] = {"Authorization": "Bearer " + response.json()["access_token"]}
            discovered = client.post("/v1/sources/bank/discover", json={}, headers=tokens[Role.DBA])
            assert discovered.status_code == 200, discovered.json()
            yield client, tokens, runtime
    finally:
        if postgres:
            with postgres.begin() as conn:
                conn.exec_driver_sql("DROP SCHEMA phase3_test CASCADE")
                conn.exec_driver_sql("DROP ROLE phase3_reader")
            postgres.dispose()


def test_four_roles(gateway, monkeypatch: pytest.MonkeyPatch) -> None:
    client, tokens, runtime = gateway
    payload = {"source": "bank", "sql": PRESENTATION}
    expected = {
        Role.SUPPORT: ("A***", "REDACTED"),
        Role.ANALYST: (None, 42500),
        Role.AUDITOR: ("Anaya", 42500),
        Role.DBA: ("REDACTED", "REDACTED"),
    }
    for role, (client_value, balance) in expected.items():
        response = client.post("/v1/query/run", json=payload, headers=tokens[role])
        assert response.status_code == 200, response.json()
        row = response.json()["rows"][0]
        assert row[1] == balance
        assert row[0] == client_value if client_value else row[0].startswith("v1_")

    def do_not_execute(*_args, **_kwargs):
        pytest.fail("source statement should not execute")

    monkeypatch.setattr(SourceSnapshot, "execute", do_not_execute)
    for operation in ("validate", "explain"):
        result = client.post(f"/v1/query/{operation}", json=payload, headers=tokens[Role.SUPPORT])
        assert result.status_code == 200
        assert result.json()["rows"] is None
    denied = client.post(
        "/v1/query/run",
        json={"source": "bank", "sql": "SELECT id FROM accounts WHERE balance > 42500"},
        headers={**tokens[Role.SUPPORT], "X-Role": "AUDITOR"},
    )
    assert denied.status_code == 403
    assert denied.json()["error"]["code"] == "filter_denied"
    assert client.get("/v1/audit/verify", headers=tokens[Role.DBA]).json()["sequence"] == 8
    with runtime.control.connection() as conn:
        docs = str([tuple(row) for row in conn.execute("SELECT document FROM audit")])
    for secret in ("Anaya", "42500", "SELECT", PASSWORD):
        assert secret not in docs


def test_audit_failure_and_policy_state(gateway, monkeypatch: pytest.MonkeyPatch) -> None:
    client, tokens, runtime = gateway
    payload = {"expected_version": 1, "overrides": []}
    assert client.put("/v1/policies", json=payload, headers=tokens[Role.SUPPORT]).status_code == 403
    assert client.put("/v1/policies", json=payload, headers=tokens[Role.DBA]).json()["version"] == 2
    assert client.put("/v1/policies", json=payload, headers=tokens[Role.DBA]).status_code == 409

    matrix = client.get(
        "/v1/policies/explain",
        params={"source": "bank", "table": "accounts", "column": "balance", "matrix": "true"},
        headers=tokens[Role.DBA],
    )
    assert matrix.status_code == 200
    assert len(matrix.json()["roles"]) == 4
    review = client.post(
        "/v1/sources/bank/catalogue/review",
        json={"expected_revision": 1, "table": "branches", "column": "city", "tag": "UNKNOWN"},
        headers=tokens[Role.DBA],
    )
    assert review.status_code == 200
    assert next(entry for entry in review.json()["columns"] if entry["column"] == "city")[
        "tags"
    ] == ["UNKNOWN"]

    def fail_audit(*_args, **_kwargs):
        raise Error("control_unavailable", 503)

    monkeypatch.setattr(runtime.ledger, "append", fail_audit)
    result = client.post(
        "/v1/query/run",
        headers=tokens[Role.AUDITOR],
        json={"source": "bank", "sql": PRESENTATION},
    )
    assert result.status_code == 503
    assert "Anaya" not in result.text
    assert result.json()["error"]["code"] == "audit_unavailable"


def test_expanded_sql_and_worked_example(gateway) -> None:
    client, tokens, _runtime = gateway
    sql = (
        "SELECT t.payer_name AS client, a.balance FROM transactions t "
        "JOIN accounts a ON t.account_id = a.id"
    )

    def run(statement: str, role: Role = Role.SUPPORT):
        response = client.post(
            "/v1/query/run",
            json={"source": "bank", "sql": statement},
            headers=tokens[role],
        )
        assert response.status_code == 200, response.json()
        return response.json()

    worked = run(sql)
    assert worked["rows"] == [["A***", "REDACTED"]]
    assert worked["columns"][0]["lineage"] == [["transactions", "payer_name"]]
    assert ["Anaya", 42500] in run(sql, Role.AUDITOR)["rows"]
    assert any(
        row[0].startswith("v1_") and row[1] == 42500 for row in run(sql, Role.ANALYST)["rows"]
    )
    assert run(sql, Role.DBA)["rows"] == [["REDACTED", "REDACTED"]] * 8
    assert run(
        "WITH selected AS (SELECT balance AS amount FROM accounts) SELECT amount FROM selected"
    )["rows"] == [["REDACTED"]]
    assert run("SELECT x.amount FROM (SELECT balance AS amount FROM accounts) x")["rows"] == [
        ["REDACTED"]
    ]
    assert run("SELECT a.* FROM accounts a")["rows"][0][0] == 1
    result = run(
        "SELECT channel, COUNT(id) AS total FROM transactions "
        "GROUP BY channel HAVING COUNT(id) >= 5",
        Role.AUDITOR,
    )
    assert result["rows"] == [["UPI", 8]]
    assert run("SELECT COUNT(id) AS n FROM transactions")["rows"] == []
    assert run("SELECT id FROM accounts UNION ALL SELECT id FROM accounts")["rows"] == [[1], [1]]
    assert run("SELECT ABS(id) AS absolute_id FROM accounts ORDER BY id DESC", Role.AUDITOR)[
        "rows"
    ][0] == [8]


def test_drift_and_malformed_release(gateway, monkeypatch: pytest.MonkeyPatch) -> None:
    client, tokens, runtime = gateway
    payload = {"source": "bank", "sql": PRESENTATION}
    original = SourceSnapshot.execute

    def wrong_shape(self, *args, **kwargs):
        _columns, rows = original(self, *args, **kwargs)
        return ("wrong", "balance"), rows

    monkeypatch.setattr(SourceSnapshot, "execute", wrong_shape)
    response = client.post("/v1/query/run", json=payload, headers=tokens[Role.AUDITOR])
    assert response.json()["error"]["code"] == "result_shape_mismatch"
    assert "Anaya" not in response.text
    monkeypatch.setattr(SourceSnapshot, "execute", original)
    config = runtime.sources["bank"].config
    if config.dialect == "sqlite":
        import sqlite3

        with sqlite3.connect(config.location.get_secret_value()) as conn:
            conn.execute("ALTER TABLE accounts ADD COLUMN introduced TEXT")
    else:
        owner = create_engine(os.environ["VEILIX_TEST_PG"])
        with owner.begin() as conn:
            conn.exec_driver_sql("ALTER TABLE phase3_test.accounts ADD COLUMN introduced TEXT")
        owner.dispose()

    response = client.post("/v1/query/run", json=payload, headers=tokens[Role.AUDITOR])
    assert response.status_code == 409
    assert response.json()["error"]["code"] == "schema_drift"


def test_audit_rejected_request_bodies(gateway) -> None:
    client, tokens, runtime = gateway
    partial = client.post(
        "/v1/query/run",
        headers=tokens[Role.SUPPORT],
        json={"source": "bank"},
    )
    oversized = client.post(
        "/v1/query/run",
        headers=tokens[Role.SUPPORT],
        json={"source": "bank", "sql": " " * 65536},
    )
    assert partial.status_code == 422
    assert oversized.status_code == 413
    events = runtime.ledger.search(limit=2, before=2**63 - 1)
    assert [(event["principal"], event["operation"], event["reason"]) for event in events] == [
        ("support", "run", "request_size_limit"),
        ("support", "run", "invalid_request"),
    ]
