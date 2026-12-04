import argparse
import json
import os
from pathlib import Path

from sqlalchemy import BigInteger, Column, ForeignKey, MetaData, String, Table, create_engine, event
from sqlalchemy.engine import URL
from sqlalchemy.pool import NullPool

metadata = MetaData()


def key(name: str = "id") -> Column:
    return Column(name, BigInteger, primary_key=True, autoincrement=False)


def ref(name: str, table: str) -> Column:
    return Column(name, BigInteger, ForeignKey(f"{table}.id"), nullable=False)


def text(name: str, length: int = 128, *, nullable: bool = False) -> Column:
    return Column(name, String(length), nullable=nullable)


def number(name: str) -> Column:
    return Column(name, BigInteger, nullable=False)


branches = Table("branches", metadata, key(), text("ifsc", 11), text("city"))
customers = Table(
    "customers",
    metadata,
    key(),
    text("full_name"),
    text("email"),
    text("phone"),
    text("address"),
    text("dob", 10),
    number("salary"),
)
kyc = Table(
    "kyc",
    metadata,
    key(),
    ref("customer_id", "customers"),
    text("aadhaar", nullable=True),
    text("pan", nullable=True),
)
accounts = Table(
    "accounts",
    metadata,
    key(),
    ref("customer_id", "customers"),
    ref("branch_id", "branches"),
    text("account_number"),
    number("opening_balance"),
    number("balance"),
)
cards = Table(
    "cards",
    metadata,
    key(),
    ref("account_id", "accounts"),
    text("card_number"),
    number("credit_limit"),
)
transactions = Table(
    "transactions",
    metadata,
    key(),
    ref("account_id", "accounts"),
    text("payer_name"),
    number("amount"),
    text("channel"),
    text("direction"),
    text("transaction_date", 10),
    text("narration", 1024, nullable=True),
)
beneficiaries = Table(
    "beneficiaries",
    metadata,
    key(),
    ref("customer_id", "customers"),
    text("full_name"),
    text("upi_id"),
)
support_tickets = Table(
    "support_tickets",
    metadata,
    key(),
    ref("customer_id", "customers"),
    text("requester"),
    text("body", 1024),
)
loans = Table(
    "loans",
    metadata,
    key(),
    ref("customer_id", "customers"),
    number("loan_amount"),
    number("emi"),
)

NAMES = ("Anaya", "Ishaan", "Sara", "माया", "Neel", "Zoya", "Ravi", "Ami")


def fixture(transaction_count: int = 8) -> dict[str, list[dict]]:
    records: dict[str, list[dict]] = {name: [] for name in metadata.tables}
    records["branches"] = [{"id": 1, "ifsc": "TEST0000001", "city": "Demo City"}]
    for i, name in enumerate(NAMES, 1):
        records["customers"].append(
            dict(
                id=i,
                full_name=name,
                email=f"demo-{i}@example.invalid",
                phone=f"000000{i:04}",
                address=f"{i} Fictional Lane",
                dob="1995-04-15",
                salary=60000 + i * 1000,
            )
        )
        records["kyc"].append(dict(id=i, customer_id=i, aadhaar=f"TEST-A-{i}", pan=f"TEST-P-{i}"))
        records["accounts"].append(
            dict(
                id=i,
                customer_id=i,
                branch_id=1,
                account_number=f"TEST-AC-{i}",
                opening_balance=42000,
                balance=42000 + 500 * i,
            )
        )
        records["cards"].append(
            dict(
                id=i,
                account_id=i,
                card_number=f"TEST-C-{i}",
                credit_limit=20000,
            )
        )
        records["transactions"].append(
            dict(
                id=i,
                account_id=i,
                payer_name=name,
                amount=500 * i,
                channel="UPI",
                direction="CREDIT",
                transaction_date="2026-01-02",
                narration="Synthetic credit",
            )
        )
        records["beneficiaries"].append(
            dict(
                id=i,
                customer_id=i,
                full_name=f"Demo Beneficiary {i}",
                upi_id=f"test-{i}@invalid",
            )
        )
        records["support_tickets"].append(
            dict(
                id=i,
                customer_id=i,
                requester=name,
                body="Demo account statement request",
            )
        )
        records["loans"].append(dict(id=i, customer_id=i, loan_amount=100000, emi=5000))
    if transaction_count < len(NAMES) or transaction_count > 100_000:
        raise ValueError("fixture transaction count out of range")
    for transaction_id in range(len(NAMES) + 1, transaction_count + 1):
        pair, side = divmod(transaction_id - len(NAMES) - 1, 2)
        account = pair % len(NAMES)
        if side == 0 and transaction_id == transaction_count:
            records["accounts"][account]["balance"] += 1
        records["transactions"].append(
            {
                "id": transaction_id,
                "account_id": account + 1,
                "payer_name": NAMES[account],
                "amount": 1,
                "channel": "IMPS",
                "direction": "CREDIT" if side == 0 else "DEBIT",
                "transaction_date": "2026-01-03",
                "narration": "Synthetic activity",
            }
        )
    return records


def provision(location: Path | str, records: dict[str, list[dict]], schema: str = "public") -> None:
    sqlite = isinstance(location, Path)
    if sqlite:
        assert isinstance(location, Path)
        location.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        # Exclusive creation keeps provisioning from modifying an existing source.
        with os.fdopen(os.open(location, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600), "wb"):
            pass
        url: str | URL = URL.create("sqlite", database=str(location))
    else:
        assert isinstance(location, str)
        url = location
    engine = create_engine(url, poolclass=NullPool, hide_parameters=True)
    if sqlite:

        @event.listens_for(engine, "connect")
        def foreign_keys(conn, _) -> None:
            conn.execute("PRAGMA foreign_keys = ON")

    with engine.begin() as conn:
        if not sqlite:
            conn = conn.execution_options(schema_translate_map={None: schema})
        metadata.create_all(conn, checkfirst=False)
        for table in metadata.sorted_tables:
            if records[table.name]:
                conn.execute(table.insert(), records[table.name])


def main() -> None:
    parser = argparse.ArgumentParser(
        description="Generate or provision the synthetic VEILIX fixture."
    )
    commands = parser.add_subparsers(dest="operation", required=True)
    generate = commands.add_parser("generate")
    generate.add_argument("output", type=Path)
    generate.add_argument(
        "--transactions", type=int, choices=range(8, 100001), metavar="8-100000", default=8
    )
    load = commands.add_parser("provision")
    load.add_argument("input", type=Path)
    group = load.add_mutually_exclusive_group(required=True)
    group.add_argument("--sqlite", type=Path)
    group.add_argument("--postgres", action="store_true")
    load.add_argument("--schema", default="public")
    args = parser.parse_args()
    if args.operation == "generate":
        with args.output.open("x", encoding="utf-8") as file:
            json.dump(fixture(args.transactions), file, ensure_ascii=False, indent=2)
        return
    location = args.sqlite or os.getenv("VEILIX_PROVISION_URL")
    if not location:
        parser.error("set VEILIX_PROVISION_URL for PostgreSQL provisioning")
    try:
        provision(location, json.loads(args.input.read_text()), args.schema)
    except Exception:
        parser.exit(1, "Fixture provisioning failed. Confirm the target is empty and writable.\n")


if __name__ == "__main__":
    main()
