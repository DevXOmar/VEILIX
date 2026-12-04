import re
from dataclasses import dataclass, field

import sqlglot
from sqlglot import exp
from sqlglot.errors import SqlglotError

from veilix.db.models import Schema, Table
from veilix.db.source import Scalar
from veilix.discovery import Catalogue, Classification
from veilix.domain import Action, Error, Role
from veilix.policy import Operation, Permission, Policy, Principal, decide

SAFE_NAME = re.compile(r"[A-Za-z_][A-Za-z_0-9]{0,62}", re.ASCII)
COMPARISONS = {exp.EQ: "=", exp.NEQ: "<>", exp.GT: ">", exp.GTE: ">=", exp.LT: "<", exp.LTE: "<="}


def fail(code: str = "unsupported_sql", status: int = 422) -> None:
    raise Error(code, status)


def identifier(node: object) -> str:
    if not isinstance(node, exp.Identifier) or not SAFE_NAME.fullmatch(node.name):
        raise Error("unsupported_identifier", 422)
    return node.name


def quote(name: str) -> str:
    return '"' + name.replace('"', '""') + '"'


def check_args(node: exp.Expr, keys: set[str]) -> None:
    if any(
        value is not None and value is not False and value != []
        for key, value in node.args.items()
        if key not in keys
    ):
        fail()


def parse(sql: str, dialect: str) -> exp.Select:
    if len(sql) > 8192:
        raise Error("statement_limit", 422)
    try:
        statements = sqlglot.parse(sql, read=dialect)
    except (SqlglotError, RecursionError, ValueError):
        raise Error("invalid_sql", 422) from None
    if len(statements) != 1 or not isinstance(statements[0], exp.Select):
        raise Error("select_required", 422)
    statement = statements[0]
    if sum(1 for _ in statement.walk()) > 256:
        raise Error("statement_limit", 422)
    return statement


@dataclass(frozen=True)
class Reference:
    relation: str
    table: str
    column: str

    @property
    def sql(self) -> str:
        return f"{quote(self.relation)}.{quote(self.column)}"


@dataclass(frozen=True)
class Output:
    label: str
    reference: Reference
    classification: Classification
    permission: Permission


@dataclass(frozen=True)
class Plan:
    sql: str = field(repr=False)
    parameters: tuple[Scalar, ...] = field(repr=False)
    outputs: tuple[Output, ...]
    uses: tuple[tuple[str, str, str], ...]


class QueryGuard:
    def __init__(
        self,
        schema: Schema,
        catalogue: Catalogue,
        policy: Policy,
        principal: Principal,
        dialect: str,
        max_rows: int,
    ) -> None:
        self.schema = schema
        self.catalogue = {(column.table, column.column): column for column in catalogue.columns}
        self.policy = policy
        self.principal = principal
        self.dialect = dialect
        self.max_rows = max_rows
        self.relations: dict[str, Table] = {}
        self.parameters: list[Scalar] = []
        self.uses: set[tuple[str, str, str]] = set()

    def bound(self, value: Scalar) -> str:
        self.parameters.append(value)
        return "%s" if self.dialect == "postgres" else "?"

    def has_fk(
        self, source: Table, columns: tuple[str, ...], target: str, targets: tuple[str, ...]
    ) -> bool:
        return any(
            (fk.columns, fk.table, fk.target_columns) == (columns, target, targets)
            for fk in source.foreign_keys
        )

    def relation(self, node: object) -> tuple[str, str]:
        if not isinstance(node, exp.Table):
            raise Error("unsupported_relation", 422)
        check_args(node, {"this", "db", "alias"})
        name = identifier(node.this)
        namespace = node.args.get("db")
        if namespace is not None and identifier(namespace) != self.schema.namespace:
            raise Error("source_schema_denied", 403)
        name = name if node.this.quoted else name.lower()
        table = self.schema.table(name)
        if table is None:
            raise Error("unknown_table", 422)
        alias_node = node.args.get("alias")
        alias = name
        if isinstance(alias_node, exp.TableAlias):
            check_args(alias_node, {"this"})
            alias = identifier(alias_node.this).lower()
        if alias in self.relations or len(self.relations) >= 6:
            raise Error("relation_limit_or_duplicate_alias", 422)
        self.relations[alias] = table
        relation = f"{quote(self.schema.namespace)}.{quote(name)}"
        if self.principal.role == Role.SUPPORT:
            customer = self.principal.customer_id
            if customer is None:
                raise Error("customer_scope_required", 403)
            if name in {"customers", "accounts"}:
                scope = "id" if name == "customers" else "customer_id"
                if name == "customers" and table.primary_key != ("id",):
                    raise Error("customer_scope_unavailable", 403)
                if name == "accounts" and not self.has_fk(table, (scope,), "customers", ("id",)):
                    raise Error("customer_scope_unavailable", 403)
                condition = f"{quote(scope)} = {self.bound(customer)}"
            elif name == "transactions":
                accounts = self.schema.table("accounts")
                if (
                    accounts is None
                    or not self.has_fk(table, ("account_id",), "accounts", ("id",))
                    or not self.has_fk(accounts, ("customer_id",), "customers", ("id",))
                ):
                    raise Error("customer_scope_unavailable", 403)
                account_relation = f"{quote(self.schema.namespace)}.{quote('accounts')}"
                condition = (
                    f'"account_id" IN (SELECT "id" FROM {account_relation} '
                    f'WHERE "customer_id" = {self.bound(customer)})'
                )
            else:
                raise Error("table_denied", 403)
            # Only build scope predicates from verified schema coordinates and a bound principal ID.
            relation = f"(SELECT * FROM {relation} WHERE {condition})"
        return alias, f"{relation} AS {quote(alias)}"

    def reference(self, node: object) -> Reference:
        if not isinstance(node, exp.Column):
            raise Error("column_required", 422)
        check_args(node, {"this", "table"})
        name = identifier(node.this)
        name = name if node.this.quoted else name.lower()
        qualifier = node.args.get("table")
        matches = [
            Reference(alias, table.name, name)
            for alias, table in self.relations.items()
            if (qualifier is None or identifier(qualifier).lower() == alias)
            and any(col.name == name for col in table.columns)
        ]
        if len(matches) != 1:
            raise Error("unresolved_or_ambiguous_column", 422)
        return matches[0]

    def authorize(self, ref: Reference, operation: Operation) -> tuple[Classification, Permission]:
        entry = self.catalogue.get((ref.table, ref.column))
        if entry is None:
            raise Error("classification_required", 403)
        permission = decide(self.policy, self.principal, self.schema.source, entry)
        if operation not in permission.computation or permission.action == Action.DENY:
            raise Error(f"{operation.value}_denied", 403)
        self.uses.add((ref.table, ref.column, operation.value))
        return entry, permission

    def join(self, join: exp.Join) -> str:
        check_args(join, {"this", "on", "kind"})
        if str(join.args.get("kind") or "").upper() not in {"", "INNER"}:
            fail("unsupported_join")
        alias, relation = self.relation(join.this)
        condition = join.args.get("on")
        if not isinstance(condition, exp.EQ):
            raise Error("verified_fk_join_required", 422)
        left, right = self.reference(condition.this), self.reference(condition.expression)
        if (left.relation == alias) == (right.relation == alias):
            raise Error("verified_fk_join_required", 422)
        left_table, right_table = self.relations[left.relation], self.relations[right.relation]
        if not (
            self.has_fk(left_table, (left.column,), right.table, (right.column,))
            or self.has_fk(right_table, (right.column,), left.table, (left.column,))
        ):
            raise Error("verified_fk_join_required", 403)
        self.authorize(left, Operation.JOIN)
        self.authorize(right, Operation.JOIN)
        return f"JOIN {relation} ON {left.sql} = {right.sql}"

    def predicate(self, node: exp.Expr) -> str:
        if isinstance(node, exp.Paren):
            return f"({self.predicate(node.this)})"
        if isinstance(node, exp.And):
            return f"({self.predicate(node.this)} AND {self.predicate(node.expression)})"
        operator = COMPARISONS.get(type(node))
        literal = node.expression
        if operator is None or not isinstance(literal, exp.Literal):
            raise Error("unsupported_predicate", 422)
        check_args(node, {"this", "expression"})
        ref = self.reference(node.this)
        self.authorize(ref, Operation.FILTER)
        family = next(
            col.family for col in self.relations[ref.relation].columns if col.name == ref.column
        )
        if family == "text" and literal.is_string and len(literal.this.encode()) <= 256:
            return f"{ref.sql} {operator} {self.bound(literal.this)}"
        if family == "integer" and literal.is_int and re.fullmatch(r"-?[0-9]{1,18}", literal.this):
            return f"{ref.sql} {operator} {self.bound(int(literal.this))}"
        raise Error("predicate_type_mismatch", 422)

    def projections(self, expressions: list[exp.Expr]) -> tuple[Output, ...]:
        outputs: list[Output] = []
        labels: set[str] = set()
        for expression in expressions:
            source = expression.this if isinstance(expression, exp.Alias) else expression
            ref = self.reference(source)
            label = (
                identifier(expression.args["alias"])
                if isinstance(expression, exp.Alias)
                else ref.column
            )
            if label.lower() in labels:
                raise Error("duplicate_output_name", 422)
            labels.add(label.lower())
            entry, permission = self.authorize(ref, Operation.PROJECT)
            outputs.append(Output(label, ref, entry, permission))
        if not 1 <= len(outputs) <= 64:
            raise Error("projection_limit", 422)
        return tuple(outputs)

    def compile(self, text: str) -> Plan:
        statement = parse(text, self.dialect)
        check_args(statement, {"expressions", "from_", "joins", "where", "limit"})
        source = statement.args.get("from_")
        if not isinstance(source, exp.From):
            raise Error("source_required", 422)
        _, relation = self.relation(source.this)
        joins = [self.join(join) for join in statement.args.get("joins", [])]
        outputs = self.projections(statement.expressions)
        projections = ", ".join(
            f"{output.reference.sql} AS {quote(output.label)}" for output in outputs
        )
        clauses = [f"SELECT {projections} FROM {relation}", *joins]
        where = statement.args.get("where")
        if isinstance(where, exp.Where):
            clauses.append(f"WHERE {self.predicate(where.this)}")
        limit = statement.args.get("limit")
        maximum = self.max_rows + 1
        if isinstance(limit, exp.Limit):
            check_args(limit, {"expression"})
            count = limit.expression
            if (
                not isinstance(count, exp.Literal)
                or not count.is_int
                or not re.fullmatch(r"[0-9]{1,6}", count.this)
            ):
                raise Error("invalid_limit", 422)
            maximum = min(maximum, int(count.this))
        clauses.append(f"LIMIT {maximum}")
        return Plan(" ".join(clauses), tuple(self.parameters), outputs, tuple(sorted(self.uses)))
