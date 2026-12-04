import logging
import re
from dataclasses import dataclass, field

import sqlglot
from sqlglot import exp
from sqlglot.errors import SqlglotError
from sqlglot.lineage import lineage
from sqlglot.optimizer.scope import build_scope

from veilix.db.models import Schema, Table
from veilix.db.source import Scalar
from veilix.discovery import Catalogue, Classification
from veilix.domain import Action, Error, Role, Tag
from veilix.policy import Operation, Permission, Policy, Principal, decide

logging.getLogger("sqlglot").disabled = True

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


def parse(sql: str, dialect: str) -> exp.Select | exp.Union:
    if len(sql) > 8192:
        raise Error("statement_limit", 422)
    try:
        statements = sqlglot.parse(sql, read=dialect)
    except (SqlglotError, RecursionError, ValueError):
        raise Error("invalid_sql", 422) from None
    if len(statements) != 1 or not isinstance(statements[0], (exp.Select, exp.Union)):
        raise Error("select_required", 422)
    statement = statements[0]
    if sum(1 for _ in statement.walk()) > 256:
        raise Error("statement_limit", 422)
    if build_scope(statement) is None:
        raise Error("unresolved_scope", 422)
    return statement


@dataclass(frozen=True)
class Reference:
    relation: str
    table: str
    column: str
    relation_column: str | None = None

    @property
    def sql(self) -> str:
        return f"{quote(self.relation)}.{quote(self.relation_column or self.column)}"


@dataclass(frozen=True)
class Output:
    label: str
    reference: Reference
    classification: Classification
    permission: Permission
    expression: str
    family: str
    dependencies: tuple[tuple[str, str], ...]
    aggregate: bool = False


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
        depth: int = 0,
    ) -> None:
        self.schema = schema
        self.pinned = catalogue
        self.depth = depth
        self.nested: dict[str, tuple[Output, ...]] = {}
        self.derived: dict[str, tuple[Output, ...]] = {}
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

    def alias(self, node: object, fallback: str | None = None) -> str:
        if isinstance(node, exp.TableAlias):
            check_args(node, {"this"})
            return identifier(node.this).lower()
        if fallback is None or node is not None:
            raise Error("relation_alias_required", 422)
        return fallback

    def child(self, query: object) -> Plan:
        if self.depth >= 3 or not isinstance(query, exp.Select):
            raise Error("nested_scope_unsupported", 422)
        guard = QueryGuard(
            self.schema,
            self.pinned,
            self.policy,
            self.principal,
            self.dialect,
            self.max_rows,
            self.depth + 1,
        )
        guard.nested.update(self.nested)
        plan = guard.select(query, bounded=False)
        if any(out.aggregate or len(out.dependencies) != 1 for out in plan.outputs):
            raise Error("nested_projection_unsupported", 422)
        self.parameters.extend(plan.parameters)
        self.uses.update(plan.uses)
        return plan

    def bind_derived(self, alias: str, outputs: tuple[Output, ...]) -> None:
        if (
            alias in self.relations
            or alias in self.derived
            or len(self.relations) + len(self.derived) >= 6
        ):
            raise Error("relation_limit_or_duplicate_alias", 422)
        self.derived[alias] = outputs

    def relation(self, node: object) -> tuple[str, str]:
        if isinstance(node, exp.Subquery):
            check_args(node, {"this", "alias"})
            alias = self.alias(node.args.get("alias"))
            plan = self.child(node.this)
            self.bind_derived(alias, plan.outputs)
            return alias, f"({plan.sql}) AS {quote(alias)}"
        if not isinstance(node, exp.Table):
            raise Error("unsupported_relation", 422)
        check_args(node, {"this", "db", "alias"})
        name = identifier(node.this)
        namespace = node.args.get("db")
        if namespace is not None and identifier(namespace) != self.schema.namespace:
            raise Error("source_schema_denied", 403)
        name = name if node.this.quoted else name.lower()
        alias = self.alias(node.args.get("alias"), name)
        if namespace is None and name in self.nested:
            self.bind_derived(alias, self.nested[name])
            return alias, f"{quote(name)} AS {quote(alias)}"
        table = self.schema.table(name)
        if table is None:
            raise Error("unknown_table", 422)
        if (
            alias in self.relations
            or alias in self.derived
            or len(self.relations) + len(self.derived) >= 6
        ):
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
        matches.extend(
            Reference(alias, output.reference.table, output.reference.column, output.label)
            for alias, outputs in self.derived.items()
            if qualifier is None or identifier(qualifier).lower() == alias
            for output in outputs
            if output.label == name
        )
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

    def column_family(self, ref: Reference) -> str:
        if ref.relation in self.derived:
            return next(
                output.family
                for output in self.derived[ref.relation]
                if output.label == ref.relation_column
            )
        return next(
            col.family for col in self.relations[ref.relation].columns if col.name == ref.column
        )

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
        if left.relation in self.derived or right.relation in self.derived:
            raise Error("derived_join_unsupported", 422)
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
        family = self.column_family(ref)
        if family == "text" and literal.is_string and len(literal.this.encode()) <= 256:
            return f"{ref.sql} {operator} {self.bound(literal.this)}"
        if family == "integer" and literal.is_int and re.fullmatch(r"-?[0-9]{1,18}", literal.this):
            return f"{ref.sql} {operator} {self.bound(int(literal.this))}"
        raise Error("predicate_type_mismatch", 422)

    def expand(self, expressions: list[exp.Expr]) -> list[exp.Expr]:
        expanded = []
        for expression in expressions:
            if isinstance(expression, exp.Star):
                check_args(expression, set())
                names = [*self.relations, *self.derived]
            elif isinstance(expression, exp.Column) and isinstance(expression.this, exp.Star):
                check_args(expression, {"this", "table"})
                check_args(expression.this, set())
                names = [identifier(expression.args.get("table")).lower()]
            else:
                expanded.append(expression)
                continue
            for name in names:
                if name in self.relations:
                    columns = [column.name for column in self.relations[name].columns]
                elif name in self.derived:
                    columns = [column.label for column in self.derived[name]]
                else:
                    raise Error("unknown_relation", 422)
                expanded.extend(exp.column(column, table=name, quoted=True) for column in columns)
        return expanded

    def aggregate(self, expression: exp.Expr) -> tuple[Reference, str]:
        if not isinstance(expression, exp.Count):
            raise Error("unsupported_aggregate", 422)
        check_args(expression, {"this", "big_int"})
        ref = self.reference(expression.this)
        entry, permission = self.authorize(ref, Operation.AGGREGATE)
        if entry.tags != (Tag.PUBLIC,) or permission.action != Action.ALLOW:
            raise Error("aggregate_denied", 403)
        return ref, f"COUNT({ref.sql})"

    def projections(self, expressions: list[exp.Expr]) -> tuple[Output, ...]:
        outputs: list[Output] = []
        labels: set[str] = set()
        for expression in self.expand(expressions):
            source = expression.this if isinstance(expression, exp.Alias) else expression
            aggregate = isinstance(source, exp.Count)
            if aggregate:
                ref, rendered = self.aggregate(source)
                family = "integer"
            elif isinstance(source, exp.Abs):
                check_args(source, {"this"})
                ref = self.reference(source.this)
                family = self.column_family(ref)
                _, transform = self.authorize(ref, Operation.TRANSFORM)
                if family != "integer" or transform.action != Action.ALLOW:
                    raise Error("transform_denied", 403)
                rendered = f"ABS({ref.sql})"
            else:
                ref = self.reference(source)
                family = self.column_family(ref)
                rendered = ref.sql
            if family == "unsupported":
                raise Error("unsupported_result_type", 422)
            label = (
                identifier(expression.args["alias"])
                if isinstance(expression, exp.Alias)
                else (ref.relation_column or ref.column)
            )
            if label.lower() in labels:
                raise Error("duplicate_output_name", 422)
            labels.add(label.lower())
            entry, permission = self.authorize(ref, Operation.PROJECT)
            outputs.append(
                Output(
                    label,
                    ref,
                    entry,
                    permission,
                    rendered,
                    family,
                    ((ref.table, ref.column),),
                    aggregate,
                )
            )
        if not 1 <= len(outputs) <= 64:
            raise Error("projection_limit", 422)
        return tuple(outputs)

    def grouping(self, statement: exp.Select, outputs: tuple[Output, ...]) -> list[str]:
        group = statement.args.get("group")
        has_aggregate = any(item.aggregate for item in outputs)
        if group is None and not has_aggregate:
            if statement.args.get("having"):
                raise Error("having_requires_aggregate", 422)
            return []
        if self.depth or self.derived or len(self.relations) != 1:
            raise Error("aggregate_requires_single_base_table", 422)
        if not has_aggregate:
            raise Error("group_requires_aggregate", 422)
        clauses = []
        keys = set()
        if isinstance(group, exp.Group):
            check_args(group, {"expressions"})
            for node in group.expressions:
                ref = self.reference(node)
                self.authorize(ref, Operation.GROUP)
                keys.add(ref)
            clauses.append("GROUP BY " + ", ".join(sorted(ref.sql for ref in keys)))
        if any(not column.aggregate and column.reference not in keys for column in outputs):
            raise Error("ungrouped_projection", 422)
        restriction = "COUNT(*) >= 5"
        having = statement.args.get("having")
        if isinstance(having, exp.Having):
            node = having.this
            operator = COMPARISONS.get(type(node))
            value = node.expression
            if (
                operator is None
                or not isinstance(value, exp.Literal)
                or not value.is_int
                or not re.fullmatch(r"[0-9]{1,8}", value.this)
            ):
                raise Error("unsupported_having", 422)
            _, count = self.aggregate(node.this)
            restriction += f" AND ({count} {operator} {self.bound(int(value.this))})"
        clauses.append(f"HAVING {restriction}")
        return clauses

    def ordering(self, expression: exp.Order) -> str:
        check_args(expression, {"expressions"})
        clauses = []
        for item in expression.expressions:
            if not isinstance(item, exp.Ordered):
                raise Error("unsupported_order", 422)
            check_args(item, {"this", "desc", "nulls_first"})
            reference = self.reference(item.this)
            self.authorize(reference, Operation.SORT)
            direction = "DESC" if item.args.get("desc") else "ASC"
            clauses.append(f"{reference.sql} {direction} NULLS LAST")
        return "ORDER BY " + ", ".join(clauses)

    def limit(self, node: object, bounded: bool) -> str:
        max_rows = self.max_rows + 1
        if node is None:
            return f"LIMIT {max_rows}" if bounded else ""
        if not isinstance(node, exp.Limit):
            raise Error("invalid_limit", 422)
        check_args(node, {"expression"})
        count = node.expression
        if (
            not isinstance(count, exp.Literal)
            or not count.is_int
            or not re.fullmatch(r"[0-9]{1,6}", count.this)
        ):
            raise Error("invalid_limit", 422)
        if not bounded:
            raise Error("nested_limit_unsupported", 422)
        return f"LIMIT {min(max_rows, int(count.this))}"

    def ctes(self, with_clause: exp.With) -> str:
        check_args(with_clause, {"expressions"})
        definitions = []
        for expression in with_clause.expressions:
            if not isinstance(expression, exp.CTE) or len(definitions) >= 3:
                raise Error("unsupported_cte", 422)
            check_args(expression, {"this", "alias"})
            name = self.alias(expression.args.get("alias"))
            if name.startswith("sqlite_") or name in self.nested or self.schema.table(name):
                raise Error("duplicate_cte_name", 422)
            child = self.child(expression.this)
            self.nested[name] = child.outputs
            definitions.append(f"{quote(name)} AS ({child.sql})")
        return "WITH " + ", ".join(definitions)

    def select(self, statement: exp.Select, *, bounded: bool) -> Plan:
        check_args(
            statement,
            {
                "expressions",
                "from_",
                "joins",
                "where",
                "limit",
                "with_",
                "distinct",
                "order",
                "group",
                "having",
            },
        )
        clauses = []
        with_clause = statement.args.get("with_")
        if isinstance(with_clause, exp.With):
            clauses.append(self.ctes(with_clause))
        source = statement.args.get("from_")
        if not isinstance(source, exp.From):
            raise Error("source_required", 422)
        _, relation = self.relation(source.this)
        joins = [self.join(join) for join in statement.args.get("joins", [])]
        outputs = self.projections(statement.expressions)
        prefix = "SELECT"
        distinct = statement.args.get("distinct")
        if isinstance(distinct, exp.Distinct):
            check_args(distinct, set())
            if any(out.aggregate or out.expression != out.reference.sql for out in outputs):
                raise Error("distinct_expression_unsupported", 422)
            for out in outputs:
                self.authorize(out.reference, Operation.DISTINCT)
            prefix = "SELECT DISTINCT"
        expressions = ", ".join(f"{out.expression} AS {quote(out.label)}" for out in outputs)
        clauses.extend([f"{prefix} {expressions} FROM {relation}", *joins])
        where = statement.args.get("where")
        if isinstance(where, exp.Where):
            clauses.append(f"WHERE {self.predicate(where.this)}")
        clauses.extend(self.grouping(statement, outputs))
        order = statement.args.get("order")
        if isinstance(order, exp.Order):
            if not bounded:
                raise Error("nested_order_unsupported", 422)
            clauses.append(self.ordering(order))
        clauses.append(self.limit(statement.args.get("limit"), bounded))
        return Plan(
            " ".join(filter(None, clauses)),
            tuple(self.parameters),
            outputs,
            tuple(sorted(self.uses)),
        )

    def union(self, statement: exp.Union) -> Plan:
        check_args(statement, {"this", "expression", "distinct", "limit"})
        if statement.args.get("distinct") is not False:
            raise Error("only_union_all_supported", 422)
        left, right = self.child(statement.this), self.child(statement.expression)
        if len(left.outputs) != len(right.outputs):
            raise Error("union_shape_mismatch", 422)
        outputs = []
        for first, second in zip(left.outputs, right.outputs, strict=True):
            if (
                first.label,
                first.family,
                first.classification.tags,
                first.classification.kind,
                first.permission.action,
            ) != (
                second.label,
                second.family,
                second.classification.tags,
                second.classification.kind,
                second.permission.action,
            ):
                raise Error("union_policy_mismatch", 403)
            outputs.append(
                Output(
                    first.label,
                    first.reference,
                    first.classification,
                    first.permission,
                    first.expression,
                    first.family,
                    tuple(sorted(set(first.dependencies + second.dependencies))),
                )
            )
        sql = (
            f'SELECT * FROM ({left.sql}) AS "branch_a" UNION ALL '
            f'SELECT * FROM ({right.sql}) AS "branch_b"'
        )
        return Plan(
            f"{sql} {self.limit(statement.args.get('limit'), True)}",
            tuple(self.parameters),
            tuple(outputs),
            tuple(sorted(self.uses)),
        )

    def verify_lineage(self, plan: Plan) -> None:
        sql_schema = {
            self.schema.namespace: {
                table.name: {column.name: column.declared_type for column in table.columns}
                for table in self.schema.tables
            }
        }
        try:
            traces = lineage(None, plan.sql, schema=sql_schema, dialect=self.dialect)
            if not isinstance(traces, dict):
                raise Error("unresolved_lineage", 422)
            for output in plan.outputs:
                observed = set()
                for node in traces[output.label].walk():
                    if node.downstream:
                        continue
                    if (
                        not isinstance(node.expression, exp.Table)
                        or node.expression.db != self.schema.namespace
                    ):
                        raise Error("unresolved_lineage", 422)
                    column = node.name.rsplit(".", 1)[-1].strip('"')
                    observed.add((node.expression.name, column))
                if observed != set(output.dependencies):
                    raise Error("lineage_mismatch", 422)
        except (SqlglotError, KeyError, ValueError, RecursionError):
            raise Error("unresolved_lineage", 422) from None

    def compile(self, text: str) -> Plan:
        statement = parse(text, self.dialect)
        plan = (
            self.union(statement)
            if isinstance(statement, exp.Union)
            else self.select(statement, bounded=True)
        )
        self.verify_lineage(plan)
        return plan
