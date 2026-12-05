from enum import StrEnum

from pydantic import model_validator

from veilix.discovery import Classification
from veilix.domain import Action, Kind, Model, Role, Tag


class Operation(StrEnum):
    PROJECT = "project"
    JOIN = "join"
    FILTER = "filter"
    TRANSFORM = "transform"
    SORT = "sort"
    GROUP = "group"
    AGGREGATE = "aggregate"
    DISTINCT = "distinct"


class Rule(Model):
    role: Role
    source: str = "*"
    table: str = "*"
    column: str = "*"
    action: Action | None = None
    computation: tuple[Operation, ...] | None = None
    restrictive: bool = False

    @model_validator(mode="after")
    def validate_restriction(self) -> "Rule":
        if self.restrictive and (
            any(not value or value == "*" for value in (self.source, self.table, self.column))
            or self.action not in {None, Action.REDACT, Action.DENY}
            or (self.action is None and self.computation is None)
        ):
            raise ValueError("restrictions require an exact scope and restrictive decisions")
        return self

    def matches(self, role: Role, source: str, table: str, column: str) -> bool:
        return (
            self.role == role
            and self.source in {"*", source}
            and self.table in {"*", table}
            and self.column in {"*", column}
        )


class Policy(Model):
    version: int = 1
    overrides: tuple[Rule, ...] = ()


class Principal(Model):
    id: str
    role: Role
    purpose: str
    sources: tuple[str, ...]
    customer_id: int | None = None
    permissions: tuple[str, ...] = ()


class Permission(Model):
    action: Action
    computation: tuple[Operation, ...]


SCOPED = {"customers": "id", "accounts": "customer_id"}


def decide(policy: Policy, principal: Principal, source: str, entry: Classification) -> Permission:
    if entry.rule_tags is None:
        return deterministic_permission(policy, principal, source, entry)
    base = deterministic_permission(
        policy, principal, source, entry.model_copy(update={"tags": entry.rule_tags})
    )
    return Permission(
        action=Action.DENY if base.action == Action.DENY else Action.REDACT,
        computation=tuple(
            operation for operation in base.computation if operation == Operation.PROJECT
        ),
    )


def deterministic_permission(
    policy: Policy, principal: Principal, source: str, entry: Classification
) -> Permission:
    role, kind, tags = principal.role, entry.kind, entry.tags
    if source not in principal.sources or (entry.table == "kyc" and role != Role.AUDITOR):
        return Permission(action=Action.DENY, computation=())
    if role == Role.SUPPORT and entry.table not in {"customers", "accounts", "transactions"}:
        return Permission(action=Action.DENY, computation=())
    matches = [
        rule for rule in policy.overrides if rule.matches(role, source, entry.table, entry.column)
    ]
    if Tag.UNKNOWN in tags:
        if any(rule.action == Action.DENY for rule in matches):
            return Permission(action=Action.DENY, computation=())
        return restrict(Action.REDACT, (Operation.PROJECT,), matches)
    restricted = {
        Kind.AADHAAR,
        Kind.PAN,
        Kind.CARD,
        Kind.ACCOUNT,
        Kind.ADDRESS,
        Kind.DATE_OF_BIRTH,
        Kind.EMAIL,
        Kind.PHONE,
        Kind.UPI,
        Kind.FREE_TEXT,
    }
    operations = (Operation.PROJECT,)
    if role == Role.DBA:
        action = Action.REDACT if tags != (Tag.PUBLIC,) else Action.ALLOW
    elif kind in restricted:
        action = Action.PARTIAL if kind == Kind.PHONE and role == Role.SUPPORT else Action.REDACT
    elif Tag.PII in tags and Tag.FINANCIAL in tags:
        action = Action.REDACT
    elif Tag.PII in tags:
        if role == Role.AUDITOR and principal.purpose == "audit-case":
            action = Action.ALLOW
        elif role == Role.ANALYST:
            action = Action.HASH
        else:
            action = Action.PARTIAL if kind == Kind.NAME else Action.REDACT
    elif Tag.FINANCIAL in tags:
        action = Action.ALLOW if role in {Role.ANALYST, Role.AUDITOR} else Action.REDACT
    else:
        action = Action.ALLOW
    if tags == (Tag.PUBLIC,):
        operations += (
            Operation.FILTER,
            Operation.SORT,
            Operation.GROUP,
            Operation.DISTINCT,
            Operation.AGGREGATE,
            Operation.TRANSFORM,
        )
    if kind in {Kind.PERSON_KEY, Kind.STRUCTURAL}:
        operations += (Operation.JOIN,)
    # Stable order preserves deterministic precedence for equally specific rules.
    for rule in sorted(
        (rule for rule in matches if not rule.restrictive),
        key=lambda item: (item.source, item.table, item.column).count("*"),
        reverse=True,
    ):
        if rule.action is not None:
            action = rule.action
        if rule.computation is not None:
            operations = rule.computation
    return restrict(action, operations, matches)


def restrict(action: Action, operations: tuple[Operation, ...], matches: list[Rule]) -> Permission:
    for rule in matches:
        if not rule.restrictive:
            continue
        if rule.action == Action.DENY or (rule.action == Action.REDACT and action != Action.DENY):
            action = rule.action
        if rule.computation is not None:
            operations = tuple(
                operation for operation in operations if operation in rule.computation
            )
    return Permission(action=action, computation=operations)
