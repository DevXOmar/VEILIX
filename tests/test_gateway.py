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


def test_cli_policy_restriction(gateway, monkeypatch, tmp_path):
    from typer.testing import CliRunner

    from veilix import cli

    client, tokens, _ = gateway
    monkeypatch.setenv("VEILIX_TOKEN_STORE", "file")
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path))

    def request(method, path, *, token, timeout, payload=None):
        reply = client.request(
            method, "/v1" + path, headers={"Authorization": "Bearer " + token}, json=payload
        )
        if reply.is_error:
            raise Error(reply.json()["error"]["code"], reply.status_code)
        return reply.json()

    monkeypatch.setattr(cli, "request", request)
    runner = CliRunner()
    args = [
        "--json",
        "policy",
        "restrict",
        "bank",
        "accounts",
        "balance",
        "ANALYST",
        "--expected-version",
        "1",
    ]
    cli.save_token(tokens[Role.ANALYST]["Authorization"].removeprefix("Bearer "))
    assert runner.invoke(cli.app, args).exit_code == 3
    cli.save_token(tokens[Role.DBA]["Authorization"].removeprefix("Bearer "))
    measured = runner.invoke(cli.app, ["--json", "benchmark", "run", "bank", "--repetitions", "1"])
    assert measured.exit_code == 0 and '"p50_ms"' in measured.stdout
    result = runner.invoke(cli.app, args)
    assert result.exit_code == 0 and '"version": 2' in result.stdout
    assert "policy_version_conflict" in runner.invoke(cli.app, args).stderr
    events = client.get(
        "/v1/audit", params={"operation": "policy_update"}, headers=tokens[Role.DBA]
    )
    assert len(events.json()["events"]) == 1
    assert client.get("/v1/auth/me").status_code == 401
    assert client.get("/v1/auth/me", headers={"Authorization": "Bearer invalid"}).status_code == 401


def test_cli_denials_and_expiry(gateway, monkeypatch, tmp_path):
    from typer.testing import CliRunner

    from veilix import cli

    client, tokens, runtime = gateway
    monkeypatch.setenv("VEILIX_TOKEN_STORE", "file")
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path))

    def request(method, path, *, token, timeout, payload=None):
        reply = client.request(
            method, "/v1" + path, headers={"Authorization": "Bearer " + token}, json=payload
        )
        if reply.is_error:
            raise Error(reply.json()["error"]["code"], reply.status_code)
        return reply.json()

    monkeypatch.setattr(cli, "request", request)
    cli.save_token(tokens[Role.ANALYST]["Authorization"].removeprefix("Bearer "))
    runner = CliRunner()
    args = ["--json", "query", "run", "bank"]
    for sql, code in (
        ("SELECT aadhaar FROM kyc", "project_denied"),
        ("SELECT balance, COUNT(id) AS n FROM accounts GROUP BY balance", "group_denied"),
        ("SELECT balance FROM accounts ORDER BY balance", "sort_denied"),
        (
            "SELECT a.id FROM accounts a JOIN customers c ON a.id = c.id",
            "verified_fk_join_required",
        ),
    ):
        rejected = runner.invoke(cli.app, args, input=sql)
        assert rejected.exit_code == 3 and code in rejected.stderr and not rejected.stdout, (
            sql,
            rejected.stderr,
        )
    with runtime.control.connection() as conn:
        conn.execute("UPDATE sessions SET expiry=0 WHERE principal='analyst'")
    expired = runner.invoke(cli.app, ["--json", "whoami"])
    assert expired.exit_code == 3 and "invalid_session" in expired.stderr and not expired.stdout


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
    public = run("SELECT id, channel FROM transactions ORDER BY id", Role.DBA)
    assert [column["action"] for column in public["columns"]] == ["ALLOW", "ALLOW"]
    assert public["rows"] == [[index, "UPI"] for index in range(1, 9)]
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


def test_catalogue_filters_precede_pagination(gateway) -> None:
    client, tokens, _ = gateway
    endpoint = "/v1/sources/bank/catalogue"
    auth = tokens[Role.SUPPORT]
    first = client.get(endpoint, params={"tag": "PII_HIGH", "limit": 1}, headers=auth).json()
    second = client.get(
        endpoint, params={"tag": "PII_HIGH", "offset": 1, "limit": 1}, headers=auth
    ).json()
    assert first["total"] == second["total"] == first["tag_assignments"]["PII_HIGH"]
    assert first["total"] < first["source_total"]
    assert first["columns"] != second["columns"]
    assert all("PII_HIGH" in entry["tags"] for entry in first["columns"] + second["columns"])
    focused = client.get(
        endpoint,
        params={"tag": "PII_HIGH", "table": "transactions", "search": "PAYER_NAME"},
        headers=auth,
    ).json()
    assert focused["total"] == 1
    assert focused["columns"][0]["provenance"]
    graph = client.get("/v1/sources/bank/graph", headers=auth).json()
    assert graph["classifications"]["transactions.payer_name"]["tags"] == ["PII_HIGH"]


def test_studio_restriction_updates_effective_results_and_audit(gateway) -> None:
    client, tokens, _ = gateway
    rule = {
        "role": "ANALYST",
        "source": "bank",
        "table": "accounts",
        "column": "balance",
        "action": "REDACT",
        "restrictive": True,
    }
    payload = {"expected_version": 1, "overrides": [rule], "studio": True}
    admin = tokens[Role.DBA]
    analyst = tokens[Role.ANALYST]
    endpoint = "/v1/policies"
    assert client.put(endpoint, json=payload, headers=analyst).status_code == 403
    for changed in ({"source": "*"}, {"action": "ALLOW"}):
        invalid = {**payload, "overrides": [{**rule, **changed}]}
        assert client.put(endpoint, json=invalid, headers=admin).status_code == 422
    protected = {**payload, "overrides": [{**rule, "restrictive": False, "action": "ALLOW"}]}
    assert client.put(endpoint, json=protected, headers=admin).status_code == 403
    saved = client.put(endpoint, json=payload, headers=admin)
    assert saved.status_code == 200, saved.json()
    assert saved.json()["version"] == 2
    assert client.get(endpoint, headers=admin).json() == saved.json()
    assert client.put(endpoint, json=payload, headers=admin).status_code == 409
    explanation = client.get(
        f"{endpoint}/explain",
        params={"source": "bank", "table": "accounts", "column": "balance"},
        headers=analyst,
    ).json()
    assert explanation["action"] == "REDACT"
    assert explanation["overrides"] == saved.json()["overrides"]
    result = client.post(
        "/v1/query/run", json={"source": "bank", "sql": PRESENTATION}, headers=analyst
    ).json()
    assert result["rows"][0][0].startswith("v1_")
    assert result["rows"][0][1] == "REDACTED"
    assert result["policy_version"] == 2
    events = client.get("/v1/audit", params={"operation": "policy_update"}, headers=admin).json()
    assert [event["policy_version"] for event in events["events"]] == [2]


def test_browser_export_rejects_incompatible_versions_and_revoked_session(gateway, monkeypatch):
    from veilix.client import csv_export
    from veilix.console import workspace

    client, tokens, runtime = gateway
    admin = tokens[Role.DBA]
    headers = tokens[Role.AUDITOR]
    token = headers["Authorization"].removeprefix("Bearer ")
    response = client.post(
        "/v1/query/run", json={"source": "bank", "sql": PRESENTATION}, headers=headers
    )
    saved = {"source": "bank", "result": response.json()}

    def request(method, path, *, token):
        assert method == "GET"
        response = client.get("/v1" + path, headers={"Authorization": f"Bearer {token}"})
        if response.is_error:
            raise Error(response.json()["error"]["code"], response.status_code)
        return response.json()

    monkeypatch.setattr(workspace, "request", request)
    assert workspace.checked_csv(saved, token) == "client,balance\r\nAnaya,42500\r\n"
    assert csv_export(["=heading"], [[" +value"], [-1]]) == "'=heading\r\n' +value\r\n-1\r\n"
    client.put("/v1/policies", json={"expected_version": 1, "overrides": []}, headers=admin)
    with pytest.raises(Error, match="export_no_longer_available"):
        workspace.checked_csv(saved, token)
    with runtime.control.connection() as conn:
        conn.execute("UPDATE sessions SET expiry=0 WHERE principal='auditor'")
    with pytest.raises(Error, match="invalid_session"):
        workspace.checked_csv(saved, token)


def test_hybrid_detector_only_caps_release_and_pins_catalogue(gateway, monkeypatch, tmp_path):
    from veilix.discovery import ContextProfile
    from veilix.er.runtime import LocalRecognizer
    from veilix.er.spans import Prediction

    client, tokens, runtime = gateway
    path = "/v1/sources/bank"
    query = {"sql": PRESENTATION, "source": "bank"}
    assert client.get("/v1/detector").status_code == 401
    assert client.get("/v1/detector", headers=tokens[Role.SUPPORT]).json()["mode"] == "rules"
    assert client.post("/v1/detector/check", headers=tokens[Role.SUPPORT]).status_code == 403
    baseline = client.post("/v1/query/run", json=query, headers=tokens[Role.AUDITOR]).json()
    assert baseline["rows"][0][0] == "Anaya"
    runtime.context = ContextProfile(mode="hybrid", revision="a" * 64, threshold=0.8)
    runtime.recognizer = LocalRecognizer(tmp_path, "a" * 64, 0.8)

    def fake_predict(_self, documents):
        return [[Prediction(0, 1, "PERSON_NAME", 0.99)] for _ in documents]

    monkeypatch.setattr(LocalRecognizer, "predict", fake_predict)
    response = client.post("/v1/query/run", json=query, headers=tokens[Role.AUDITOR])
    assert response.status_code == 409
    assert (
        client.get(f"{path}/health", headers=tokens[Role.DBA]).json()["catalogue_state"] == "stale"
    )
    result = client.post(f"{path}/discover", headers=tokens[Role.DBA]).json()
    evidence = next(item for item in result["columns"] if item["column"] == "full_name")
    assert evidence["rule_tags"] == ["PII_HIGH"]
    assert any(e["rule"] == "model:PERSON_NAME" for e in evidence["evidence"])
    for role in Role:
        response = client.post("/v1/query/run", json=query, headers=tokens[role])
        assert response.status_code == 200, response.json()
        assert response.json()["rows"][0][0] == "REDACTED"
    runtime.context = ContextProfile()
    runtime.recognizer = None
    result = client.post(f"{path}/discover", headers=tokens[Role.DBA]).json()
    assert result["context"]["mode"] == "rules"
    response = client.post("/v1/query/run", json=query, headers=tokens[Role.AUDITOR])
    assert response.json()["rows"][0][0] == "REDACTED"
