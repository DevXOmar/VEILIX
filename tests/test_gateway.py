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
        with TestClient(create_app(config)) as client:
            runtime = client.app.state.service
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
