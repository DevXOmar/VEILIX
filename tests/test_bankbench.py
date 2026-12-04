import os
import sqlite3
from pathlib import Path

import pytest
from pydantic import SecretStr

from veilix.config import SourceConfig
from veilix.dataset.release import generate, load_bank, verify
from veilix.db.source import ReadSource, integrity_digest


def test_generated_release_reproducible_and_loadable(tmp_path: Path) -> None:
    root = tmp_path / "release"
    first = generate(root, "smoke", seed=45)
    assert first == generate(root, "smoke", seed=45)
    result = verify(root, "smoke", reproducible=True)
    assert result["counts"]["transactions"] == 120
    assert result["tables"] == 9
    bank = tmp_path / "bank.sqlite"
    counts = load_bank(root, "smoke", "test", bank)
    assert counts["transactions"] == 12
    source = ReadSource(
        SourceConfig(
            id="bank",
            dialect="sqlite",
            namespace="main",
            location=SecretStr(str(bank)),
        )
    )
    assert integrity_digest(source)[1] == counts
    with sqlite3.connect(bank) as connection:
        assert not connection.execute("PRAGMA foreign_key_check").fetchall()


def test_invalid_shard_is_rejected_and_resumable(tmp_path: Path) -> None:
    root = tmp_path / "release"
    manifest = generate(root, "smoke")
    path = root / manifest["shards"][0]["path"]
    path.write_bytes(b"damaged")
    with pytest.raises(ValueError, match="shard hash mismatch"):
        verify(root, "smoke")
    assert generate(root, "smoke") == manifest
    assert verify(root, "smoke")["status"] == "verified"
    with pytest.raises(ValueError, match="build specification"):
        generate(root, "smoke", seed=45)


@pytest.mark.skipif(not os.getenv("VEILIX_TEST_PG"), reason="requires PostgreSQL")
def test_bankbench_postgres_and_sqlite_parity(tmp_path: Path) -> None:
    from sqlalchemy import create_engine, make_url

    owner_url = os.environ["VEILIX_TEST_PG"]
    release = tmp_path / "release"
    generate(release, "smoke")
    local = tmp_path / "bank.sqlite"
    load_bank(release, "smoke", "test", local)
    engine = create_engine(owner_url, hide_parameters=True)
    with engine.begin() as conn:
        conn.exec_driver_sql("CREATE SCHEMA bankbench_test")
        conn.exec_driver_sql("CREATE ROLE bankbench_test_reader LOGIN")
        conn.exec_driver_sql("GRANT USAGE ON SCHEMA bankbench_test TO bankbench_test_reader")
    try:
        load_bank(release, "smoke", "test", owner_url, "bankbench_test")
        with engine.begin() as conn:
            conn.exec_driver_sql(
                "GRANT SELECT ON ALL TABLES IN SCHEMA bankbench_test TO bankbench_test_reader"
            )
        location = (
            make_url(owner_url)
            .set(username="bankbench_test_reader")
            .render_as_string(hide_password=False)
        )
        postgres = SourceConfig(
            id="pg",
            dialect="postgres",
            namespace="bankbench_test",
            location=SecretStr(location),
        )
        sqlite = SourceConfig(
            id="local",
            dialect="sqlite",
            namespace="main",
            location=SecretStr(str(local)),
        )
        assert integrity_digest(ReadSource(postgres)) == integrity_digest(ReadSource(sqlite))
    finally:
        with engine.begin() as conn:
            conn.exec_driver_sql("DROP SCHEMA bankbench_test CASCADE")
            conn.exec_driver_sql("DROP ROLE bankbench_test_reader")
        engine.dispose()


def test_hub_configuration_mappings() -> None:
    from huggingface_hub import DatasetCard
    from hypothesis import given
    from hypothesis import strategies as st

    from veilix.dataset.generator import EDITIONS, SPLITS, TABLES
    from veilix.dataset.publish import configurations, dataset_card

    @given(st.permutations(tuple(EDITIONS)))
    def check(ordered):
        configs = configurations(ordered)
        card = DatasetCard(dataset_card(ordered, [], {})).data
        assert len(configs) == len(EDITIONS) * len(TABLES) + 6
        assert [item["config_name"] for item in card.get("configs") if item.get("default")] == [
            "standard_transactions"
        ]
        assert len({path for splits in configs.values() for path in splits.values()}) == sum(
            len(splits) for splits in configs.values()
        )
        for edition in ordered:
            for table in TABLES:
                assert tuple(configs[f"{edition}_{table}"]) == SPLITS

    check()
