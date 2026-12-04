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
