import os

import pytest
from pydantic import SecretStr
from sqlalchemy import create_engine, make_url

from veilix.config import SourceConfig
from veilix.dataset.fixture import fixture, provision
from veilix.db.source import ReadSource
from veilix.discovery import profile
from veilix.domain import Error, Tag

OWNER_URL = os.environ.get("VEILIX_TEST_PG")


@pytest.mark.skipif(not OWNER_URL, reason="set VEILIX_TEST_PG to an isolated fixture database")
def test_postgres_read_only() -> None:
    assert OWNER_URL is not None
    owner = create_engine(OWNER_URL, hide_parameters=True)
    with owner.begin() as conn:
        conn.exec_driver_sql("CREATE SCHEMA phase2_test")
        conn.exec_driver_sql("CREATE ROLE phase2_reader LOGIN")
        conn.exec_driver_sql("GRANT USAGE ON SCHEMA phase2_test TO phase2_reader")
    try:
        provision(OWNER_URL, fixture(), "phase2_test")
        with owner.begin() as conn:
            conn.exec_driver_sql(
                "GRANT SELECT ON ALL TABLES IN SCHEMA phase2_test TO phase2_reader"
            )
        reader_url = (
            make_url(OWNER_URL).set(username="phase2_reader").render_as_string(hide_password=False)
        )
        source = ReadSource(
            SourceConfig(
                id="bank",
                dialect="postgres",
                namespace="phase2_test",
                location=SecretStr(reader_url),
            )
        )
        with source.snapshot() as snapshot:
            assert len(snapshot.schema().tables) == 9
            catalogue = profile(snapshot)
            balance = next(
                c for c in catalogue.columns if (c.table, c.column) == ("accounts", "balance")
            )
            assert balance.tags == (Tag.FINANCIAL,)
            names, rows = snapshot.execute(
                'SELECT "balance" FROM "phase2_test"."accounts" WHERE "id" = %s', (1,), 1, 1024
            )
            assert names == ("balance",)
            assert rows == [(42500,)]
        with pytest.raises(Error, match="source_operation_failed"), source.snapshot() as snapshot:
            snapshot.connection.exec_driver_sql("DELETE FROM phase2_test.accounts")
        with source.snapshot() as snapshot:
            assert snapshot.execute("SELECT count(*) FROM phase2_test.accounts", (), 1, 1024)[
                1
            ] == [(8,)]
        source.timeout_ms = 100
        with pytest.raises(Error, match="source_operation_failed"), source.snapshot() as snapshot:
            snapshot.connection.exec_driver_sql("SELECT pg_sleep(0.25)")
        with source.snapshot() as snapshot:
            assert snapshot.execute("SELECT 1", (), 1, 1024)[1] == [(1,)]
    finally:
        with owner.begin() as conn:
            conn.exec_driver_sql("DROP SCHEMA phase2_test CASCADE")
            conn.exec_driver_sql("DROP ROLE phase2_reader")
        owner.dispose()
