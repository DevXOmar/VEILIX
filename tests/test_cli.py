import csv
import json
import os
from importlib.metadata import version

import pytest
from typer.testing import CliRunner

from veilix import cli
from veilix.domain import Error

runner = CliRunner()


@pytest.fixture(autouse=True)
def isolated_state(monkeypatch, tmp_path):
    monkeypatch.setenv("VEILIX_TOKEN_STORE", "file")
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path))
    monkeypatch.setenv("VEILIX_API", "http://localhost:8000")


def test_help_and_missing_session():
    assert "query" in runner.invoke(cli.app, ["--help"]).stdout
    result = runner.invoke(cli.app, ["--json", "whoami"])
    assert result.exit_code == 3 and not result.stdout and "login_required" in result.stderr


def test_version_exits_without_a_subcommand():
    result = runner.invoke(cli.app, ["--version"])
    assert result.exit_code == 0
    assert result.stdout.strip() == f"veilix {version('veilix')}"
    assert not result.stderr


def test_dataset_workflow(tmp_path):
    args = ["--json", "dataset"]
    generated = runner.invoke(cli.app, [*args, "generate", "smoke", "--output", str(tmp_path)])
    assert generated.exit_code == 0 and json.loads(generated.stdout)["edition"] == "smoke"
    verified = runner.invoke(cli.app, [*args, "verify", "smoke", "--folder", str(tmp_path)])
    assert verified.exit_code == 0 and json.loads(verified.stdout)["status"] == "verified"


def test_sql_export(tmp_path, monkeypatch):
    cli.save_token("synthetic")
    sql = tmp_path / "query.sql"
    sql.write_text("SELECT a FROM b", encoding="utf-8-sig")
    destination = tmp_path / "export.csv"
    answer = {
        "decision": "ALLOW",
        "policy_version": 1,
        "catalogue_revision": 1,
        "latency_ms": 1,
        "columns": [{"name": "=name", "action": "PARTIAL_MASK"}],
        "rows": [[" +masked"]],
    }

    def respond(method, path, *, token, timeout, payload):
        assert (method, path, token) == ("POST", "/query/run", "synthetic")
        assert payload == {"source": "bank", "sql": "SELECT a FROM b"}
        return answer

    monkeypatch.setattr(cli, "request", respond)
    args = ["query", "run", "bank", "--file", str(sql), "--export", str(destination)]
    result = runner.invoke(cli.app, ["--json", *args])
    assert result.exit_code == 0 and json.loads(result.stdout) == answer
    with destination.open(encoding="utf-8", newline="") as stream:
        assert list(csv.reader(stream)) == [["'=name"], ["' +masked"]]
    assert "export_path_exists" in runner.invoke(cli.app, args).stderr
    assert destination.read_bytes() == b"'=name\r\n' +masked\r\n"
    if os.name != "nt":
        assert destination.stat().st_mode & 0o077 == 0
    result = runner.invoke(cli.app, args[:-2])
    assert result.exit_code == 0 and "PARTIAL_MASK" in result.stdout


@pytest.mark.parametrize("sql", [" ", "a" * 8193])
def test_input_limit(sql):
    result = runner.invoke(cli.app, ["--json", "query", "run", "bank"], input=sql)
    assert result.exit_code == 2 and not result.stdout and "statement_size_invalid" in result.stderr


@pytest.mark.skipif(os.name == "nt", reason="POSIX file modes")
def test_session_permissions():
    cli.save_token("synthetic")
    assert cli.token_path().stat().st_mode & 0o077 == 0
    cli.token_path().chmod(0o644)
    with pytest.raises(Error, match="token_file_permissions_invalid"):
        cli.read_token()


@pytest.mark.parametrize(
    "demo,role,reason",
    [
        (False, "SUPPORT", "demo_mode_required"),
        (True, "DBA", "demo_identity_mismatch"),
        (True, "SUPPORT", "filter_denied"),
    ],
)
def test_demo_failure_revokes_only_temporary_session(monkeypatch, demo, role, reason):
    cli.save_token("original")
    calls = []

    def respond(method, path, *, token=None, timeout, payload=None):
        calls.append(path)
        if path == "/auth/login":
            assert payload == {"username": "support", "password": "test password"}
            return {"access_token": "temporary"}
        assert token == "temporary"
        if path == "/auth/me":
            return {"username": "support", "role": role}
        if path == "/runtime":
            return {"demo_mode": demo}
        if path == "/query/run":
            raise Error("filter_denied", 403)
        assert path == "/auth/logout"

    monkeypatch.setattr(cli, "request", respond)
    result = runner.invoke(cli.app, ["--json", "demo", "role-comparison"], input="test password\n")
    assert result.exit_code == 3 and not result.stdout and reason in result.stderr
    assert calls[-1] == "/auth/logout" and cli.read_token() == "original"
