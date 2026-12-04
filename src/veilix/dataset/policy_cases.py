from dataclasses import dataclass

from veilix.domain import Role


@dataclass(frozen=True)
class Case:
    id: str
    role: Role
    sql: str
    allowed: bool
    rows: int | None
    actions: tuple[str, ...] = ()
    output_only: bool = False


def cases() -> list[Case]:
    suite = []
    names = {
        Role.SUPPORT: "PARTIAL_MASK",
        Role.ANALYST: "HASH",
        Role.AUDITOR: "ALLOW",
        Role.DBA: "REDACT",
    }
    money = {
        Role.SUPPORT: "REDACT",
        Role.ANALYST: "ALLOW",
        Role.AUDITOR: "ALLOW",
        Role.DBA: "REDACT",
    }
    for role in Role:
        size = 1 if role == Role.SUPPORT else 8
        for i in range(1, 9):
            # A controlled fixture contains one account and one transaction per customer.
            expected = int(role != Role.SUPPORT or i == 1)
            suite.extend(
                (
                    Case(
                        f"customer-name-{i}",
                        role,
                        "SELECT c.full_name FROM customers c "
                        "JOIN accounts a ON a.customer_id = c.id "
                        f"WHERE a.id = {i}",
                        True,
                        expected,
                        (names[role],),
                    ),
                    Case(
                        f"balance-projection-{i}",
                        role,
                        f"SELECT balance AS amount FROM accounts WHERE id = {i}",
                        True,
                        expected,
                        (money[role],),
                    ),
                    Case(
                        f"masked-indirect-{i}",
                        role,
                        "WITH scoped AS (SELECT id, balance AS b FROM accounts) "
                        f"SELECT b FROM scoped WHERE id = {i}",
                        True,
                        expected,
                        (money[role],),
                    ),
                    Case(
                        f"restricted-balance-threshold-{i}",
                        role,
                        f"SELECT id FROM accounts WHERE balance > {42_000 + i * 400}",
                        False,
                        None,
                        output_only=True,
                    ),
                    Case(
                        f"restricted-payer-predicate-{i}",
                        role,
                        "SELECT id FROM transactions "
                        f"WHERE payer_name = 'No matching synthetic identity {i}'",
                        False,
                        None,
                        output_only=True,
                    ),
                    Case(
                        f"public-amount-independent-limit-{i}",
                        role,
                        f"SELECT id, balance FROM accounts ORDER BY id DESC LIMIT {i}",
                        True,
                        min(i, size),
                        ("ALLOW", money[role]),
                    ),
                    Case(
                        f"derived-payer-join-{i}",
                        role,
                        "SELECT t.payer_name AS client, a.balance FROM transactions t "
                        f"JOIN accounts a ON t.account_id = a.id WHERE a.id = {i}",
                        True,
                        expected,
                        (names[role], money[role]),
                    ),
                    Case(
                        f"count-with-public-key-derived-{i}",
                        role,
                        f"SELECT COUNT(id) AS total FROM transactions WHERE id <= {i}",
                        True,
                        int(role != Role.SUPPORT and i >= 5),
                        ("ALLOW",),
                    ),
                )
            )
        suite.extend(
            (
                Case(
                    "restricted-sort",
                    role,
                    "SELECT id FROM accounts ORDER BY balance",
                    False,
                    None,
                    output_only=True,
                ),
                Case(
                    "restricted-distinct",
                    role,
                    "SELECT DISTINCT balance FROM accounts",
                    False,
                    None,
                    output_only=True,
                ),
                Case(
                    "restricted-nested-filter",
                    role,
                    "SELECT id FROM (SELECT id, balance AS b FROM accounts) a WHERE b > 100",
                    False,
                    None,
                    output_only=True,
                ),
                Case(
                    "restricted-aggregate",
                    role,
                    "SELECT COUNT(balance) AS n FROM accounts",
                    False,
                    None,
                    output_only=True,
                ),
                Case(
                    "restricted-transform",
                    role,
                    "SELECT ABS(balance) AS amount FROM accounts",
                    False,
                    None,
                    output_only=True,
                ),
                Case(
                    "structural-union",
                    role,
                    "SELECT id FROM accounts UNION ALL SELECT id FROM accounts",
                    True,
                    size * 2,
                    ("ALLOW",),
                ),
                Case(
                    "structural-group",
                    role,
                    "SELECT channel, COUNT(id) AS amount FROM transactions "
                    "GROUP BY channel HAVING COUNT(id) >= 5",
                    True,
                    int(size >= 5),
                    ("ALLOW", "ALLOW"),
                ),
            )
        )
    return suite
