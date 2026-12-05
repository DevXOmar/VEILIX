#!/usr/bin/env python3
"""Exercise a live gateway through CLI, Streamlit AppTest and Newman using temporary credentials."""

import csv
import json
import os
import shutil
import subprocess
import sys
import sysconfig
import tempfile
import time
from importlib.metadata import version
from pathlib import Path

import httpx
from sqlalchemy import create_engine, make_url
from streamlit.testing.v1 import AppTest

from veilix.config import Settings
from veilix.dataset.fixture import fixture, provision
from veilix.db.source import ReadSource, integrity_digest
from veilix.demo import initialize

ROOT = Path(__file__).resolve().parents[1]
SQL = (
    "SELECT c.full_name AS client, a.balance FROM customers c "
    "JOIN accounts a ON a.customer_id = c.id WHERE a.id = 1"
)
PORT = 18752


def main() -> None:
    owner_url = os.environ["VEILIX_TEST_PG"]
    engine = create_engine(owner_url, hide_parameters=True)
    with engine.begin() as connection:
        connection.exec_driver_sql("CREATE SCHEMA interface_test")
        connection.exec_driver_sql("CREATE ROLE interface_reader LOGIN")
        connection.exec_driver_sql("GRANT USAGE ON SCHEMA interface_test TO interface_reader")
    try:
        provision(owner_url, fixture(), "interface_test")
        with engine.begin() as connection:
            connection.exec_driver_sql(
                "GRANT SELECT ON ALL TABLES IN SCHEMA interface_test TO interface_reader"
            )
        os.environ["VEILIX_DEMO_PG_READER"] = (
            make_url(owner_url)
            .set(username="interface_reader")
            .render_as_string(hide_password=False)
        )
        os.environ["VEILIX_DEMO_PG_SCHEMA"] = "interface_test"
        os.environ["VEILIX_API"] = f"http://127.0.0.1:{PORT}"
        os.environ["VEILIX_TOKEN_STORE"] = "file"
        with tempfile.TemporaryDirectory(prefix="veilix-interfaces-") as directory:
            os.environ["XDG_STATE_HOME"] = directory
            cwd = Path(directory)
            initialize(cwd / "data", cwd / ".env")
            configured = Settings(_env_file=cwd / ".env")
            sources = [ReadSource(source) for source in configured.sources]
            before = [integrity_digest(source) for source in sources]
            assert len(before) == 2 and before[0] == before[1]
            passwords = json.loads((cwd / "data" / "credentials.json").read_text())
            with subprocess.Popen(
                [
                    sys.executable,
                    "-m",
                    "uvicorn",
                    "veilix.api.main:app",
                    "--port",
                    str(PORT),
                    "--no-access-log",
                ],
                cwd=cwd,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
            ) as server:
                try:
                    for _ in range(60):
                        try:
                            if httpx.get(
                                f"http://127.0.0.1:{PORT}/v1/readiness", timeout=1
                            ).is_success:
                                break
                        except (httpx.ConnectError, httpx.ConnectTimeout):
                            pass
                        time.sleep(0.1)
                    else:
                        raise RuntimeError("Gateway did not become ready")
                    verify(cwd, passwords)
                    assert [integrity_digest(source) for source in sources] == before
                    print("Canonical source rows unchanged across both engines", flush=True)
                finally:
                    server.terminate()
    finally:
        with engine.begin() as connection:
            connection.exec_driver_sql("DROP SCHEMA interface_test CASCADE")
            connection.exec_driver_sql("DROP ROLE interface_reader")


def verify(cwd: Path, passwords: dict[str, str]) -> None:
    executable = Path(sysconfig.get_path("scripts")) / (
        "veilix.exe" if os.name == "nt" else "veilix"
    )
    assert subprocess.check_output([executable, "--version"], cwd=cwd, text=True).strip() == (
        f"veilix {version('veilix')}"
    )
    cli = [str(executable), "--json"]

    def command(*args: str, data: str = ""):
        result = subprocess.run([*cli, *args], input=data, cwd=cwd, text=True, capture_output=True)
        if result.returncode:
            raise RuntimeError(f"CLI command failed ({result.returncode}): {args[0]}")
        return json.loads(result.stdout)

    compared = {}
    command("login", "dba", data=passwords["dba"] + "\n")
    assert {s["id"] for s in command("sources", "list")} == {"sqlite", "postgres"}
    for source in ("sqlite", "postgres"):
        assert len(command("discover", source)["columns"]) > 30
        assert command("sources", "health", source)["catalogue_state"] == "current"
        assert command("schema", "inspect", source)["tables"]
        assert command("catalogue", "list", source, "--table", "customers")["columns"]
        assert command("catalogue", "explain", source, "customers", "phone")["evidence"]
        assert command("graph", "inspect", source)["edges"]
        assert command("policy", "explain", source, "customers", "phone")["action"]
        assert command("policy", "list")["version"] >= 1
        for operation in ("validate", "explain"):
            assert command("query", operation, source, data=SQL)["decision"] == "ALLOW"
        comparison = command(
            "demo",
            "role-comparison",
            "--source",
            source,
            data="".join(
                passwords[name] + "\n" for name in ("support", "analyst", "auditor", "dba")
            ),
        )
        assert command("whoami")["username"] == "dba"
        assert [s["identity"]["username"] for s in comparison["sessions"]] == [
            "support",
            "analyst",
            "auditor",
            "dba",
        ]
        for session in comparison["sessions"]:
            compared[source, session["identity"]["username"]] = session["result"]["rows"][0]
    command("logout")
    expected = {
        "support": ["A***", "REDACTED"],
        "analyst": [None, 42500],
        "auditor": ["Anaya", 42500],
        "dba": ["REDACTED", "REDACTED"],
    }
    for role, values in expected.items():
        assert command("login", role, data=passwords[role] + "\n")["role"] == role.upper()
        results = [
            command("query", "run", source, data=SQL)["rows"][0]
            for source in ("sqlite", "postgres")
        ]
        assert results[0] == results[1]
        assert results[0] == compared["sqlite", role] == compared["postgres", role]
        assert results[0][1] == values[1]
        assert results[0][0] == values[0] if values[0] else results[0][0].startswith("v1_")
        if role == "support":
            (cwd / "comparison.sql").write_text(SQL, encoding="utf-8")
            export = command(
                "query", "run", "sqlite", "--file", "comparison.sql", "--export", "comparison.csv"
            )
            assert export["rows"] == [values]
            with (cwd / "comparison.csv").open(encoding="utf-8", newline="") as handle:
                assert list(csv.reader(handle)) == [["client", "balance"], values]
            rejection = subprocess.run(
                [*cli, "query", "run", "sqlite"],
                input="SELECT id FROM accounts WHERE balance > 1",
                cwd=cwd,
                text=True,
                capture_output=True,
            )
            assert rejection.returncode == 3 and "filter_denied" in rejection.stderr
            assert not rejection.stdout
        command("logout")
    print("CLI verified four authenticated roles on SQLite and PostgreSQL", flush=True)
    command("login", "auditor", data=passwords["auditor"] + "\n")
    assert command("audit", "verify")["sequence"] > 0
    assert command("audit", "list", "--decision", "DENY", "--operation", "run")["events"]
    command("logout")

    for role, values in expected.items():
        ui = AppTest.from_file(str(ROOT / "src/veilix/dashboard.py"), default_timeout=20).run()
        ui.text_input[0].set_value(role)
        ui.text_input[1].set_value(passwords[role])
        ui.button[0].click().run()
        assert not ui.exception, "Streamlit sign-in failed"
        ui.button(key="nav_terminal").click().run()
        for source in ("sqlite", "postgres"):
            ui.selectbox[0].set_value(source).run()
            next(button for button in ui.button if button.label == "Run query").click().run()
            assert not ui.exception and not ui.error
            expected_cell = [
                cell.strip("` ") if isinstance(cell, str) else cell
                for cell in ui.table[-1].value.iloc[0].tolist()
            ]
            assert expected_cell[1] == values[1]
            assert (
                expected_cell[0] == values[0] if values[0] else expected_cell[0].startswith("v1_")
            )
    print("Streamlit verified four authenticated roles on SQLite and PostgreSQL", flush=True)

    environment = json.loads((ROOT / "postman/VEILIX.postman_environment.json").read_text())
    for variable in environment["values"]:
        key = variable["key"]
        if key == "baseUrl":
            variable["value"] = f"http://127.0.0.1:{PORT}"
        if key.endswith("Password"):
            variable["value"] = passwords[key.removesuffix("Password")]
    env_path = cwd / "postman.environment.json"
    with os.fdopen(os.open(env_path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), "w") as file:
        json.dump(environment, file)
    subprocess.run(
        [
            shutil.which("npx.cmd" if os.name == "nt" else "npx") or "npx",
            "--yes",
            "newman@6.2.3",
            "run",
            str(ROOT / "postman/VEILIX.postman_collection.json"),
            "-e",
            str(env_path),
        ],
        cwd=cwd,
        check=True,
    )


if __name__ == "__main__":
    main()
