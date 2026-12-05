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


def test_release_mappings_reject_orphans_and_duplicate_patterns() -> None:
    from veilix.dataset.inventory import resolve_mappings

    shard = "labels/privacy_challenge/train/part-00000.parquet"
    wildcard = "labels/privacy_challenge/train/*.parquet"
    configs: list[dict] = [
        {
            "config_name": "privacy_challenge",
            "data_files": [
                {"split": "train", "path": wildcard},
            ],
        }
    ]
    assert resolve_mappings(configs, {shard}) == {("privacy_challenge", "train"): [shard]}
    with pytest.raises(ValueError, match="unmapped"):
        resolve_mappings(configs, {shard, "unrelated.parquet"})
    configs[0]["data_files"] = [{"split": "train", "path": [wildcard, shard]}]
    with pytest.raises(ValueError, match="duplicate"):
        resolve_mappings(configs, {shard})


def test_incomplete_viewer_keeps_physical_counts_separate() -> None:
    from veilix.dataset.inventory import viewer_status

    entry = {"config": "column_labels", "split": "train", "num_rows": 44}
    pending = {"config": "privacy_challenge"}
    response = {
        "size": {
            "size": {"dataset": {"num_rows": 44}, "splits": [entry]},
            "pending": [pending],
            "partial": False,
        },
        "splits": {"splits": [entry]},
        "parquet": {"parquet_files": [entry]},
        "is-valid": {"viewer": True},
    }
    status = viewer_status(
        {("column_labels", "train"): 44, ("privacy_challenge", "train"): 80000},
        response,
        still_current=True,
    )
    assert status["indexed_rows"] == 44
    assert status["missing_counts"] == [["privacy_challenge", "train"]]
    assert not status["ready"]
    expected = {("column_labels", "train"): 44}
    response["size"]["pending"] = []
    assert viewer_status(expected, response, still_current=True)["ready"]
    assert not viewer_status(expected, response, still_current=False)["ready"]


def test_unchanged_remote_files_are_not_queued(tmp_path: Path) -> None:
    import hashlib
    from types import SimpleNamespace

    from veilix.dataset.publish import changed_files

    local = tmp_path / "shard"
    local.write_bytes(b"verified")
    digest = hashlib.sha256(b"verified").hexdigest()
    remote = SimpleNamespace(size=8, lfs=SimpleNamespace(sha256=digest))
    files = {"verified.parquet": local}
    assert changed_files(files, {"verified.parquet": remote}) == []
    assert changed_files(files, {}) == ["verified.parquet"]


def test_manifest_inventory_includes_extension(tmp_path: Path, monkeypatch) -> None:
    import json

    import pyarrow as pa
    import pyarrow.parquet as pq

    from veilix.dataset import inventory
    from veilix.dataset.release import sha

    monkeypatch.setattr(inventory, "EDITIONS", {})
    monkeypatch.setattr(inventory, "SUPPLEMENTS", {})
    counts = dict.fromkeys(("train", "validation", "test"), 1)
    entries = []
    for split in counts:
        path = tmp_path / split / "part-00000.parquet"
        path.parent.mkdir()
        pq.write_table(pa.table({"case_id": [split]}), path)
        entries.append(
            {
                "split": split,
                "path": path.relative_to(tmp_path).as_posix(),
                "rows": 1,
                "bytes": path.stat().st_size,
                "sha256": sha(path),
            }
        )
    (tmp_path / "manifest.json").write_text(
        json.dumps(
            {
                "shards": entries,
                "counts": counts,
                "total_rows": sum(counts.values()),
            }
        )
    )
    release = inventory.inventory(tmp_path / "base", tmp_path)
    assert release.counts == {("privacy_challenge", split): 1 for split in counts}
    assert len(release.mappings) == 3
