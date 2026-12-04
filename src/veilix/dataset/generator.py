from collections.abc import Iterator
from dataclasses import dataclass
from datetime import date, timedelta
from functools import lru_cache

from faker import Faker

from veilix.dataset.fixture import metadata

GENERATION = "bankbench-1"
CHANNELS = ("UPI", "NEFT", "IMPS", "RTGS", "CARD", "CASH")
SPLITS = ("train", "validation", "test")
EDITIONS = {
    "smoke": (24, 24, 36, 18, 120, 12, 12, 9, 9),
    "standard": (10_000, 10_000, 15_000, 8_000, 100_000, 4_000, 2_000, 1_000, 100),
    "large": (50_000, 50_000, 75_000, 40_000, 1_000_000, 20_000, 10_000, 5_000, 400),
    "stress": (100_000, 100_000, 150_000, 80_000, 5_000_000, 40_000, 20_000, 10_000, 800),
}
TABLES = (
    "customers",
    "kyc",
    "accounts",
    "cards",
    "transactions",
    "beneficiaries",
    "support_tickets",
    "loans",
    "branches",
)
NARRATIONS = (
    ("Scheduled credit for", "Settlement return for", "Customer reference"),
    ("जमा प्राप्तकर्ता", "वापसी प्रेषक", "सहायता पहचान"),
    ("പണമിടപാട് സ്വീകരിച്ചവർ", "തിരികെ ലഭിച്ചത്", "വിവര ആവശ്യത്തിനായി"),
)
SPLIT_LABELS = ("dev", "vld", "tst")
CITIES = ("Fictional East District", "Fictional South District", "Fictional West District")


@dataclass(frozen=True)
class Partition:
    name: str
    seed: int
    counts: dict[str, int]

    @property
    def number(self) -> int:
        return SPLITS.index(self.name)

    @property
    def offset(self) -> int:
        return self.number * 100_000_000

    @property
    def label(self) -> str:
        return SPLIT_LABELS[self.number]

    @property
    def start(self) -> date:
        return date(2024 + self.number, 1, 1)

    def ref(self, table: str, i: int) -> int:
        return self.offset + ((i - 1) % self.counts[table]) + 1


def partitions(edition: str, seed: int, transactions: int | None = None) -> list[Partition]:
    totals = dict(zip(TABLES, EDITIONS[edition], strict=True))
    if transactions is not None:
        if edition != "stress" or not 30 <= transactions <= 10_000_000:
            raise ValueError("transaction overrides are supported only for the stress edition")
        totals["transactions"] = transactions
    partitioned: list[dict[str, int]] = [{}, {}, {}]
    for table, count in totals.items():
        held = max(count // 10, 1)
        for dest, size in zip(partitioned, (count - 2 * held, held, held), strict=True):
            dest[table] = size
    return [
        Partition(name, seed + sequence * 17113, sizes)
        for sequence, (name, sizes) in enumerate(zip(SPLITS, partitioned, strict=True))
    ]


@lru_cache(maxsize=3)
def name_provider(split: int) -> Faker:
    return Faker(("en_IN", "hi_IN", "en_IN")[split])


@lru_cache(maxsize=131072)
def names(split: int, seed: int, index: int) -> str:
    # Independent namespaces make full identifiers disjoint across partitions.
    fake = name_provider(split)
    fake.seed_instance(seed * 1_000_003 + index)
    return f"{fake.first_name()} {SPLIT_LABELS[split]}-{index:06d}"


def name(part: Partition, identifier: int) -> str:
    return names(part.number, part.seed, identifier - part.offset)


def account_customer(part: Partition, account_id: int) -> int:
    return part.ref("customers", account_id - part.offset)


def opening(i: int) -> int:
    return 4_000_000 + i % 110_000


def pair_amount(part: Partition, pair: int) -> int:
    return 100 + ((pair * 137 + part.seed) % 99_901)


def record(part: Partition, table: str, index: int) -> dict:
    identifier = part.offset + index
    safe_id = f"{part.label}-{index:07d}"
    customer = part.ref("customers", index)
    account = part.ref("accounts", index)
    narrative = NARRATIONS[part.number]
    if table == "customers":
        return dict(
            id=identifier,
            full_name=name(part, identifier),
            email=f"vx-{safe_id}@example.invalid",
            phone=f"00{part.number}{index % 10_000_000:07d}",
            address=f"{index} Fictional Block {part.label}",
            dob=(date(1960, 1, 1) + timedelta(days=(index * 73) % 16_000)).isoformat(),
            salary=5_000_000 + (index * 193) % 6_000_000,
        )
    if table == "kyc":
        return dict(
            id=identifier,
            customer_id=customer,
            aadhaar=None if index % 8 else f"VX-A-{safe_id}",
            pan=None if index % 17 else f"VX-P-{safe_id}",
        )
    if table == "accounts":
        initial = opening(index)
        last = part.counts["transactions"]
        pair = (last - 1) // 2
        extra = (
            pair_amount(part, pair) if last % 2 and account == part.ref("accounts", pair + 1) else 0
        )
        return dict(
            id=identifier,
            customer_id=customer,
            branch_id=part.ref("branches", index),
            account_number=f"VX-ACCOUNT-{safe_id}",
            opening_balance=initial,
            balance=initial + extra,
        )
    if table == "branches":
        return dict(id=identifier, ifsc=f"VX!{part.number}{index:05d}", city=CITIES[part.number])
    if table == "cards":
        return dict(
            id=identifier,
            account_id=account,
            card_number=f"VX-CARD-{safe_id}",
            credit_limit=1_500_000 + index % 1_000_000,
        )
    if table == "transactions":
        pair, side = divmod(index - 1, 2)
        account = part.ref("accounts", pair + 1)
        payer = name(part, account_customer(part, account))
        return dict(
            id=identifier,
            account_id=account,
            payer_name=payer,
            amount=pair_amount(part, pair),
            channel=CHANNELS[pair % len(CHANNELS)],
            direction="CREDIT" if side == 0 else "DEBIT",
            transaction_date=(
                part.start + timedelta(days=pair * 360 // max(1, part.counts[table] // 2 + 1))
            ).isoformat(),
            narration=f"{narrative[side]} {payer}" if index % 13 == 0 else None,
        )
    if table == "beneficiaries":
        return dict(
            id=identifier,
            customer_id=customer,
            full_name=f"Fictional beneficiary {safe_id}",
            upi_id=f"vx-vpa-{safe_id}@example.invalid",
        )
    if table == "support_tickets":
        requester = name(part, customer)
        email = f"vx-{part.label}-{customer - part.offset:07d}@example.invalid"
        return dict(
            id=identifier,
            customer_id=customer,
            requester=requester,
            body=f"{narrative[2]} {requester} ({email})",
        )
    if table == "loans":
        return dict(
            id=identifier,
            customer_id=customer,
            loan_amount=25_000_000 + index * 19,
            emi=245000 + index * 7,
        )
    raise ValueError("unknown BankBench table")


def rows(part: Partition, table: str, start: int, stop: int) -> Iterator[dict]:
    for index in range(start, stop):
        yield record(part, table, index)


def dictionary() -> list[dict]:
    return [
        {
            "table": table.name,
            "column": col.name,
            "type": str(col.type),
            "nullable": col.nullable,
            "primary_key": col.primary_key,
            "foreign_keys": sorted(foreign.target_fullname for foreign in col.foreign_keys),
            "unit": "INR minor units" if (table.name, col.name) in MONEY else None,
        }
        for table in metadata.sorted_tables
        for col in table.c
    ]


PII = (
    {
        ("customers", field)
        for field in (
            "id",
            "full_name",
            "email",
            "phone",
            "address",
            "dob",
        )
    }
    | {
        ("kyc", "aadhaar"),
        ("kyc", "pan"),
        ("accounts", "account_number"),
        ("cards", "card_number"),
        ("transactions", "payer_name"),
        ("transactions", "narration"),
        ("beneficiaries", "full_name"),
        ("beneficiaries", "upi_id"),
        ("support_tickets", "requester"),
        ("support_tickets", "body"),
    }
    | {
        (table, "customer_id")
        for table in ("kyc", "accounts", "beneficiaries", "support_tickets", "loans")
    }
)
MONEY = {
    ("customers", "salary"),
    ("accounts", "opening_balance"),
    ("accounts", "balance"),
    ("cards", "credit_limit"),
    ("transactions", "amount"),
    ("loans", "loan_amount"),
    ("loans", "emi"),
}


def column_labels() -> list[dict]:
    return [
        {
            "table": item["table"],
            "column": item["column"],
            "label": "PII_HIGH"
            if (item["table"], item["column"]) in PII
            else "FINANCIAL_CONFIDENTIAL"
            if (item["table"], item["column"]) in MONEY
            else "PUBLIC",
            "label_origin": "bankbench-generation-spec",
        }
        for item in dictionary()
    ]
