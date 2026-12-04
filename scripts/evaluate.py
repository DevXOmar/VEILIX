"""Reproduce BankBench detection, policy, integrity and performance measurements."""

import argparse
import json
import os
import platform
import resource
import tempfile
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from statistics import median
from time import monotonic

from pydantic import SecretStr
from sqlalchemy import create_engine, make_url

from veilix.admin import DEMO_PERMISSIONS, PURPOSES
from veilix.api.service import Service
from veilix.audit import Event
from veilix.config import Settings, SourceConfig
from veilix.dataset.challenges import examples, specification
from veilix.dataset.fixture import fixture, provision
from veilix.dataset.generator import column_labels
from veilix.dataset.policy_cases import cases
from veilix.dataset.release import load_bank
from veilix.db.source import ReadSource, integrity_digest
from veilix.discovery import profile
from veilix.domain import Error, Role, canonical
from veilix.policy import Principal

TEST_KEY = b"bankbench evaluation overlap key"
TAGS = ("PII_HIGH", "FINANCIAL_CONFIDENTIAL", "PUBLIC", "UNKNOWN")
EDITIONS = ("smoke", "standard", "large", "stress")


def score(gold: dict, actual: dict) -> dict:
    metrics = {}
    for label in TAGS:
        actual_set = {col for col, tags in actual.items() if label in tags}
        true = {col for col, tags in gold.items() if label in tags}
        tp, fp, fn = len(actual_set & true), len(actual_set - true), len(true - actual_set)
        metrics[label] = {
            "tp": tp,
            "fp": fp,
            "fn": fn,
            "precision": round(tp / (tp + fp), 6) if tp + fp else 0.0,
            "recall": round(tp / (tp + fn), 6) if tp + fn else 0.0,
            "f1": round(2 * tp / (2 * tp + fp + fn), 6) if 2 * tp + fp + fn else 0.0,
        }
    return {
        "labels": metrics,
        "exact_match": sum(set(gold[key]) == set(actual.get(key, ())) for key in gold),
        "total": len(gold),
        "macro_sensitive_f1": round(sum(metrics[label]["f1"] for label in TAGS[:2]) / 2, 6),
        "macro_f1": round(sum(metrics[label]["f1"] for label in TAGS) / len(TAGS), 6),
    }


def sqlite_source(path: Path, id_: str = "sqlite") -> ReadSource:
    return ReadSource(
        SourceConfig(id=id_, dialect="sqlite", namespace="main", location=SecretStr(str(path))),
        timeout_ms=10_000,
    )


def challenge_db(path: Path) -> dict:
    from sqlite3 import connect

    with os.fdopen(os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), "wb"):
        pass
    fields = [item.field for item in specification("test") if item.field != "full_name"]
    quoted = ", ".join(
        f'"{field}" {"INTEGER" if field == "id_number" else "TEXT"}' for field in fields
    )
    with connect(path) as db:
        db.execute("PRAGMA foreign_keys=ON")
        db.execute("CREATE TABLE subjects (id INTEGER PRIMARY KEY, full_name TEXT)")
        db.execute(
            "CREATE TABLE observations (id INTEGER PRIMARY KEY REFERENCES subjects(id), "
            + quoted
            + ")"
        )
        groups: dict[int, dict] = {}
        for item in examples("test"):
            groups.setdefault(item["id"], {})[item["column"]] = item["value"]
        db.executemany(
            "INSERT INTO subjects VALUES (?, ?)",
            [(index, row["full_name"]) for index, row in groups.items()],
        )
        db.executemany(
            "INSERT INTO observations VALUES ("
            + ",".join("?" for _ in range(len(fields) + 1))
            + ")",
            [(index, *(row[field] for field in fields)) for index, row in groups.items()],
        )
    return {
        ("subjects" if item.field == "full_name" else "observations", item.field): (item.tag,)
        for item in specification("test")
    }


def discovery_results(directory: Path, release: Path) -> tuple[dict, dict]:
    dedicated = directory / "challenge.sqlite"
    hard_truth = challenge_db(dedicated)
    hard_source = sqlite_source(dedicated, "challenge")
    base_truth = {(item["table"], item["column"]): (item["label"],) for item in column_labels()}
    scale = {}
    outcomes = {}
    for edition in EDITIONS:
        file = directory / f"{edition}.sqlite"
        split_counts = load_bank(release, edition, "test", file)
        source = sqlite_source(file)
        durations = []
        for _ in range(3):
            stamp = monotonic()
            with source.snapshot() as snapshot:
                profile(snapshot, relationship_key=TEST_KEY)
            durations.append((monotonic() - stamp) * 1000)
        scale[edition] = {
            "split": "test",
            "transactions": split_counts["transactions"],
            "rows": sum(split_counts.values()),
            "file_bytes": file.stat().st_size,
            **timings(durations),
        }
        if edition != "standard":
            continue
        for label, mode, relationships in (
            ("isolated_regex", "regex-only", None),
            ("schema", "schema", None),
            ("schema_regex", "regex", None),
            ("schema_regex_checksum", "checksum", None),
            ("full", "checksum", TEST_KEY),
        ):
            with source.snapshot() as snapshot:
                current = profile(snapshot, mode, relationship_key=relationships)
            with hard_source.snapshot() as snapshot:
                challenge = profile(snapshot, mode, relationship_key=relationships)
            tags = {(item.table, item.column): item.tags for item in current.columns}
            hard_tags = {
                (item.table, item.column): item.tags
                for item in challenge.columns
                if (item.table, item.column) in hard_truth
            }
            outcomes[label] = {
                "standard_test": score(base_truth, tags),
                "challenge_test": score(hard_truth, hard_tags),
                "combined": score({**base_truth, **hard_truth}, {**tags, **hard_tags}),
            }
    return outcomes, scale


def timings(values: list[float]) -> dict:
    ordered = sorted(values)
    return {
        "samples": len(values),
        "p50_ms": round(median(ordered), 3),
        "p95_ms": round(ordered[(95 * len(ordered) + 99) // 100 - 1], 3),
    }


def setup(directory: Path, pg_owner: str) -> tuple[Service, object]:
    sqlite = directory / "fixture.sqlite"
    provision(sqlite, fixture())
    owner = create_engine(pg_owner, hide_parameters=True)
    with owner.begin() as conn:
        conn.exec_driver_sql("CREATE SCHEMA evaluation")
        conn.exec_driver_sql("CREATE ROLE bankbench_reader LOGIN")
        conn.exec_driver_sql("GRANT USAGE ON SCHEMA evaluation TO bankbench_reader")
    provision(pg_owner, fixture(), "evaluation")
    with owner.begin() as conn:
        conn.exec_driver_sql("GRANT SELECT ON ALL TABLES IN SCHEMA evaluation TO bankbench_reader")
    url = make_url(pg_owner).set(username="bankbench_reader").render_as_string(hide_password=False)
    runtime = Service(
        Settings(
            control_path=directory / "control.sqlite",
            sources=(
                sqlite_source(sqlite).config,
                SourceConfig(
                    id="postgres",
                    dialect="postgres",
                    namespace="evaluation",
                    location=SecretStr(url),
                ),
            ),
            jwt_key=SecretStr("j" * 32),
            overlap_key=SecretStr("o" * 32),
            masking_keys={"1": SecretStr("m" * 32)},
            audit_keys={"1": SecretStr("a" * 32)},
        )
    )
    return runtime, owner


def benchmark_engine(
    runtime: Service, engine: str, principals: dict[Role, Principal]
) -> tuple[dict, list]:
    source = runtime.sources[engine]
    pre_digest, pre_counts = integrity_digest(source)
    with source.snapshot() as snapshot:
        pre_schema = snapshot.schema().version
    runtime.discover(engine, principals[Role.DBA], f"discover-{engine}")
    start = runtime.ledger.verify().sequence
    suite = cases()
    outcomes = []
    failures = []
    reasons: Counter[str] = Counter()
    gateway_times = []
    baseline_times = []
    false_allows = 0
    for number, case in enumerate(suite, 1):
        request_id = f"{engine}-{number}"
        principal = principals[case.role]
        try:
            response = runtime.query("run", engine, case.sql, principal, request_id)
            actions = tuple(col.action for col in response.columns)
            result = response.rows or []
            correct = case.allowed and case.actions == actions and case.rows == len(result)
            ordered = result if "ORDER BY" in case.sql else sorted(result, key=canonical)
            outcomes.append(("ALLOW", actions, ordered))
            gateway_times.append(response.latency_ms)
        except Error as error:
            reasons[error.code] += 1
            correct = not case.allowed and error.status == 403
            outcomes.append(("DENY", error.code))
        if not correct:
            failures.append({"case": case.id, "role": case.role})
        if case.output_only:
            # Fixed synthetic statements with no side effects. The lab baseline only masks output.
            statement = case.sql.replace(
                "FROM accounts", f"FROM {source.config.namespace}.accounts"
            ).replace("FROM transactions", f"FROM {source.config.namespace}.transactions")
            stamp = monotonic()
            with source.snapshot() as snapshot:
                snapshot.execute(statement, (), 200, 524288)
            baseline_times.append((monotonic() - stamp) * 1000)
            false_allows += int(not case.allowed)
    verified = runtime.ledger.verify()
    post_digest, post_counts = integrity_digest(source)
    with source.snapshot() as snapshot:
        post_schema = snapshot.schema().version
    own = {
        row["request_id"]
        for before in range(verified.sequence + 1, start + 1, -100)
        for row in runtime.ledger.search(limit=100, before=before)
        if start < row["sequence"] <= verified.sequence and row["operation"] == "run"
    }
    throughput_sql = "SELECT id, balance FROM accounts WHERE id = 1"
    matched_raw = []
    matched_gateway = []
    direct_sql = f'SELECT id, balance FROM "{source.config.namespace}"."accounts" WHERE id = 1'
    for i in range(25):
        stamp = monotonic()
        with source.snapshot() as snapshot:
            snapshot.execute(direct_sql, (), 200, 524288)
        matched_raw.append((monotonic() - stamp) * 1000)
        stamp = monotonic()
        runtime.query(
            "run", engine, throughput_sql, principals[Role.ANALYST], f"matched-{engine}-{i}"
        )
        matched_gateway.append((monotonic() - stamp) * 1000)
    start_throughput = monotonic()
    with ThreadPoolExecutor(4) as pool:
        list(
            pool.map(
                lambda i: runtime.query(
                    "run",
                    engine,
                    throughput_sql,
                    principals[Role.ANALYST],
                    f"throughput-{engine}-{i}",
                ),
                range(32),
            )
        )
    throughput = 32 / (monotonic() - start_throughput)
    append_times = []
    for i in range(20):
        stamp = monotonic()
        runtime.ledger.append(
            Event(
                request_id=f"append-{engine}-{i}",
                operation="audit_measurement",
                decision="ALLOW",
                reason="benchmark",
            )
        )
        append_times.append((monotonic() - stamp) * 1000)
    return {
        "cases": len(suite),
        "correct": len(suite) - len(failures),
        "failures": failures,
        "source_rows": sum(pre_counts.values()),
        "source_unchanged": (pre_digest, pre_counts, pre_schema)
        == (post_digest, post_counts, post_schema),
        "audited_attempts": len(own),
        "denial_reasons": dict(reasons),
        "gateway_authorized": timings(gateway_times),
        "matched_query": {
            "direct_read": timings(matched_raw),
            "authenticated_gateway": timings(matched_gateway),
            "median_delta_ms": round(median(matched_gateway) - median(matched_raw), 3),
        },
        "audit_append": timings(append_times),
        "throughput": {"requests": 32, "workers": 4, "queries_per_second": round(throughput, 2)},
        "output_only": {
            "tested_restricted_computations": len(baseline_times),
            "false_allows": false_allows,
        },
    }, outcomes


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--bankbench", type=Path, default=Path("data/bankbench"))
    parser.add_argument("--output", type=Path, default=Path("docs/results-bankbench.json"))
    args = parser.parse_args()
    with tempfile.TemporaryDirectory(prefix="veilix-eval-") as folder:
        directory = Path(folder)
        discovery, scaling = discovery_results(directory, args.bankbench)
        pg = os.environ["VEILIX_TEST_PG"]
        runtime, owner = setup(directory, pg)
        principal_by_role = {
            role: Principal(
                id=role.value.lower(),
                role=role,
                purpose=PURPOSES[role],
                sources=("sqlite", "postgres"),
                customer_id=1 if role == Role.SUPPORT else None,
                permissions=DEMO_PERMISSIONS[role],
            )
            for role in Role
        }
        policy = {}
        outputs = {}
        try:
            for engine in runtime.sources:
                policy[engine], outputs[engine] = benchmark_engine(
                    runtime, engine, principal_by_role
                )
                print(engine, policy[engine]["correct"], "/", policy[engine]["cases"], flush=True)
        finally:
            with owner.begin() as conn:
                conn.exec_driver_sql("DROP SCHEMA evaluation CASCADE")
                conn.exec_driver_sql("DROP ROLE bankbench_reader")
            owner.dispose()
    rss = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
    report = {
        "environment": {
            "platform": platform.platform(),
            "python": platform.python_version(),
            "architecture": platform.machine(),
            "cpu_count": os.cpu_count(),
            "process_peak_rss_bytes": rss if platform.system() == "Darwin" else rss * 1024,
        },
        "structured_discovery": discovery,
        "sqlite_scaling": scaling,
        "policy": policy,
        "canonical_parity": {
            "matched": sum(
                a == b for a, b in zip(outputs["sqlite"], outputs["postgres"], strict=True)
            ),
            "total": len(outputs["sqlite"]),
        },
    }
    args.output.write_text(json.dumps(report, indent=2, ensure_ascii=False) + "\n")


if __name__ == "__main__":
    main()
