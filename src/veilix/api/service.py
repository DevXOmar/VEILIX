import hashlib
import hmac
from collections import Counter
from contextlib import suppress
from dataclasses import dataclass
from time import monotonic

from veilix.audit import Event, Ledger
from veilix.auth import Auth
from veilix.config import Settings
from veilix.control import Control
from veilix.db.source import ReadSource, Scalar
from veilix.discovery import Catalogue, Classification, ContextProfile, Evidence, profile
from veilix.domain import Action, Error, Kind, Model, Tag, canonical
from veilix.er.context import retain_restriction
from veilix.er.runtime import LocalRecognizer
from veilix.masking import mask
from veilix.policy import Policy, Principal
from veilix.sql_guard import Plan, QueryGuard


class OutputColumn(Model):
    name: str
    table: str
    column: str
    tags: tuple[str, ...]
    action: Action
    lineage: tuple[tuple[str, str], ...]


class QueryResult(Model):
    decision: str = "ALLOW"
    policy_version: int
    schema_version: str
    catalogue_revision: int
    columns: tuple[OutputColumn, ...]
    uses: tuple[tuple[str, str, str], ...]
    latency_ms: float
    rows: list[tuple[Scalar, ...]] | None = None


@dataclass
class Service:
    settings: Settings

    def __post_init__(self) -> None:
        jwt_key, self.overlap_key, self.masking_keys, audit_keys = self.settings.require_keys()
        self.control = Control(self.settings.control_path)
        self.control.initialize()
        self.ledger = Ledger(self.control, audit_keys, self.settings.audit_key_version)
        self.ledger.initialize()
        self.auth = Auth(self.control, jwt_key, self.settings.token_seconds)
        self.sources = {
            config.id: ReadSource(config, self.settings.query_ms)
            for config in self.settings.sources
        }

        self.recognizer: LocalRecognizer | None = None
        self.context = ContextProfile()
        if self.settings.er_mode == "hybrid":
            path, revision = self.settings.er_model_path, self.settings.er_revision
            if path is None or revision is None:
                raise ValueError("invalid contextual detector configuration")
            self.recognizer = LocalRecognizer(path, revision, self.settings.er_threshold)
            self.context = ContextProfile(
                mode="hybrid", revision=revision, threshold=self.settings.er_threshold
            )

    def detector_status(self) -> dict:
        return {
            **self.context.model_dump(),
            "state": self.recognizer.state if self.recognizer else "disabled",
        }

    def check_detector(self, principal: Principal, request_id: str) -> dict:
        self.require(principal, "catalogue:manage")
        if self.recognizer:
            with suppress(RuntimeError):
                self.recognizer.predict(["Synthetic detector health check."])
        status = self.detector_status()
        self.ledger.append(
            Event(
                request_id=request_id,
                operation="detector_check",
                decision="FAIL" if status["state"] == "unavailable" else "ALLOW",
                reason="detector_" + status["state"],
                principal=principal.id,
                role=principal.role,
            )
        )
        return status

    def source(self, source: str, principal: Principal) -> ReadSource:
        if source not in principal.sources or source not in self.sources:
            raise Error("source_denied", 403)
        return self.sources[source]

    @staticmethod
    def preserve_restrictions(
        observed: Classification, previous: Classification | None
    ) -> Classification:
        if previous is None:
            return observed
        observed = retain_restriction(observed, previous)
        decisions = tuple(item for item in previous.evidence if item.rule.startswith("review:"))
        if not decisions:
            return observed
        reviewed = previous
        tags = tuple(sorted((set(observed.tags) | set(reviewed.tags)) - {Tag.PUBLIC}))
        return observed.model_copy(
            update={
                "tags": tags,
                "kind": Kind.FREE_TEXT,
                "review": True,
                "evidence": (*observed.evidence, *decisions),
            }
        )

    def discover(self, source_id: str, principal: Principal, request_id: str) -> Catalogue:
        self.require(principal, "catalogue:manage")
        source = self.source(source_id, principal)
        with source.snapshot() as snapshot:
            catalogue = profile(
                snapshot,
                relationship_key=self.overlap_key,
                context=self.context,
                recognizer=self.recognizer,
            )
        with self.control.connection() as conn:
            conn.execute("BEGIN IMMEDIATE")
            previous = conn.execute(
                "SELECT document FROM catalogues WHERE source=? ORDER BY version DESC LIMIT 1",
                (source_id,),
            ).fetchone()
            if previous:
                prior = Catalogue.model_validate_json(previous[0])
                old = {(entry.table, entry.column): entry for entry in prior.columns}
                catalogue = catalogue.model_copy(
                    update={
                        "columns": tuple(
                            self.preserve_restrictions(entry, old.get((entry.table, entry.column)))
                            for entry in catalogue.columns
                        ),
                    }
                )
            saved = self.control.save_catalogue(catalogue, conn)
            self.ledger.append(
                Event(
                    request_id=request_id,
                    operation="discover",
                    decision="ALLOW",
                    reason="catalogue_created",
                    principal=principal.id,
                    role=principal.role,
                    source=source_id,
                    schema_version=saved.schema_version,
                    catalogue_revision=saved.revision,
                ),
                conn,
            )
        return saved

    def review(
        self,
        source_id: str,
        revision: int,
        table: str,
        column: str,
        tag: Tag,
        principal: Principal,
        request_id: str,
    ) -> Catalogue:
        self.require(principal, "catalogue:manage")
        source = self.source(source_id, principal)
        with source.snapshot() as snapshot:
            schema_version = snapshot.schema().version
        with self.control.connection() as conn:
            conn.execute("BEGIN IMMEDIATE")
            row = conn.execute(
                "SELECT document FROM catalogues WHERE source=? ORDER BY version DESC LIMIT 1",
                (source_id,),
            ).fetchone()
            if row is None:
                raise Error("catalogue_required", 409)
            current = Catalogue.model_validate_json(row[0])
            if current.revision != revision or current.schema_version != schema_version:
                raise Error("catalogue_version_conflict", 409)
            original = next(
                (item for item in current.columns if (item.table, item.column) == (table, column)),
                None,
            )
            if original is None:
                raise Error("classification_required", 404)
            # Review can add a restriction. Existing sensitivity cannot be removed.
            tags = set(original.tags) - {Tag.PUBLIC}
            if tag != Tag.UNKNOWN:
                tags.discard(Tag.UNKNOWN)
            tags.add(tag)
            revised = original.model_copy(
                update={
                    "tags": tuple(sorted(tags)),
                    "kind": Kind.FREE_TEXT,
                    "review": True,
                    "evidence": (
                        *original.evidence,
                        Evidence(rule=f"review:{tag}", count=1, total=1),
                    ),
                }
            )
            updated = current.model_copy(
                update={
                    "columns": tuple(
                        revised if item == original else item for item in current.columns
                    ),
                }
            )
            saved = self.control.save_catalogue(updated, conn)
            self.ledger.append(
                Event(
                    request_id=request_id,
                    operation="catalogue_review",
                    decision="ALLOW",
                    reason="classification_restricted",
                    principal=principal.id,
                    role=principal.role,
                    source=source_id,
                    schema_version=schema_version,
                    catalogue_revision=saved.revision,
                    columns=((table, column, "review"),),
                ),
                conn,
            )
        return saved

    @staticmethod
    def require(principal: Principal, permission: str) -> None:
        if permission not in principal.permissions:
            raise Error("permission_denied", 403)

    def apply_policy(
        self,
        update: Policy,
        expected: int,
        principal: Principal,
        request_id: str,
        *,
        studio: bool = False,
    ) -> Policy:
        self.require(principal, "policy:manage")
        with self.control.connection() as conn:
            conn.execute("BEGIN IMMEDIATE")
            row = conn.execute("SELECT document FROM policies ORDER BY version DESC LIMIT 1")
            current = Policy.model_validate_json(row.fetchone()[0])
            if current.version != expected:
                raise Error("policy_version_conflict", 409)
            if studio:

                def protected(rule):
                    return not rule.restrictive or rule.source not in principal.sources

                if tuple(filter(protected, current.overrides)) != tuple(
                    filter(protected, update.overrides)
                ):
                    raise Error("policy_rule_protected", 403)
                for rule in set(update.overrides) - set(current.overrides):
                    self.source(rule.source, principal)
                    found = conn.execute(
                        "SELECT document FROM catalogues WHERE source=? "
                        "ORDER BY version DESC LIMIT 1",
                        (rule.source,),
                    ).fetchone()
                    if found is None or not any(
                        (entry.table, entry.column) == (rule.table, rule.column)
                        for entry in Catalogue.model_validate_json(found[0]).columns
                    ):
                        raise Error("classification_required", 404)
            policy = update.model_copy(update={"version": current.version + 1})
            conn.execute(
                "INSERT INTO policies VALUES (?,?)", (policy.version, policy.model_dump_json())
            )
            self.ledger.append(
                Event(
                    request_id=request_id,
                    operation="policy_update",
                    decision="ALLOW",
                    reason="policy_updated",
                    principal=principal.id,
                    role=principal.role,
                    policy_version=policy.version,
                ),
                conn,
            )
        return policy

    def release(
        self,
        plan: Plan,
        names: tuple[str, ...],
        rows: list[tuple[Scalar, ...]],
        principal: Principal,
    ) -> list[tuple[Scalar, ...]]:
        expected = tuple(column.label for column in plan.outputs)
        if names != expected or any(len(row) != len(expected) for row in rows):
            raise Error("result_shape_mismatch", 503)
        key_version = self.settings.masking_key_version
        scope = (principal.purpose, principal.role, principal.id)
        result = [
            tuple(
                mask(
                    value,
                    column.permission.action,
                    column.classification.kind,
                    key=self.masking_keys[key_version],
                    version=key_version,
                    scope=(*scope, column.classification.kind),
                )
                for value, column in zip(row, plan.outputs, strict=True)
            )
            for row in rows
        ]
        if len(canonical(result).encode()) > self.settings.max_bytes:
            raise Error("result_limit_exceeded", 422)
        return result

    def query(
        self,
        operation: str,
        source_id: str,
        sql: str,
        principal: Principal,
        request_id: str,
    ) -> QueryResult:
        start = monotonic()
        audit_key = self.ledger.keys[self.ledger.active]
        # A keyed digest correlates attempts without storing caller SQL.
        digest = hmac.new(
            audit_key,
            b"veilix:query\x00" + sql.encode("utf-8", errors="surrogatepass"),
            hashlib.sha256,
        ).hexdigest()
        base = {
            "request_id": request_id,
            "operation": operation,
            "principal": principal.id,
            "role": principal.role,
            "fingerprint": digest,
        }
        plan = None
        rows = None
        event_source = None
        schema_version = None
        catalogue_revision = None
        policy_version = None
        failure = None
        try:
            source = self.source(source_id, principal)
            event_source = source_id
            policy = self.control.policy()
            policy_version = policy.version
            catalogue = self.control.catalogue(source_id)
            if catalogue is None:
                raise Error("catalogue_required", 409)
            catalogue_revision = catalogue.revision
            if catalogue.context != self.context:
                raise Error("catalogue_detector_mismatch", 409)
            with source.snapshot() as snapshot:
                schema = snapshot.schema()
                schema_version = schema.version
                if schema_version != catalogue.schema_version:
                    raise Error("schema_drift", 409)
                plan = QueryGuard(
                    schema,
                    catalogue,
                    policy,
                    principal,
                    source.config.dialect,
                    self.settings.max_rows,
                ).compile(sql)
                if operation == "run":
                    allowed = {table.name for table in schema.tables}
                    with snapshot.restricted_statements(allowed):
                        names, raw_rows = snapshot.execute(
                            plan.sql,
                            plan.parameters,
                            self.settings.max_rows,
                            self.settings.max_bytes,
                        )
                    rows = self.release(plan, names, raw_rows, principal)
        except Error as error:
            failure = error
        except (ValueError, TypeError, RecursionError, UnicodeError):
            failure = Error("query_rejected", 422)
        latency = round((monotonic() - start) * 1000, 3)
        try:
            self.ledger.append(
                Event(
                    request_id=base["request_id"],
                    operation=base["operation"],
                    principal=base["principal"],
                    role=base["role"],
                    fingerprint=base["fingerprint"],
                    source=event_source,
                    schema_version=schema_version,
                    policy_version=policy_version,
                    catalogue_revision=catalogue_revision,
                    decision="ALLOW"
                    if failure is None
                    else "FAIL"
                    if failure.status >= 500
                    else "DENY",
                    reason=failure.code if failure else "query_authorized",
                    latency_ms=latency,
                    rows=len(rows) if rows is not None and failure is None else None,
                    columns=plan.uses if plan else (),
                    actions=tuple(out.permission.action for out in plan.outputs) if plan else (),
                )
            )
        except Error:
            raise Error("audit_unavailable", 503) from None
        if failure:
            raise failure
        if (
            plan is None
            or policy_version is None
            or schema_version is None
            or catalogue_revision is None
        ):
            raise Error("query_failed", 503)
        return QueryResult(
            policy_version=policy_version,
            schema_version=schema_version,
            catalogue_revision=catalogue_revision,
            columns=tuple(
                OutputColumn(
                    name=out.label,
                    table=out.reference.table,
                    column=out.reference.column,
                    tags=out.classification.tags,
                    action=out.permission.action,
                    lineage=out.dependencies,
                )
                for out in plan.outputs
            ),
            uses=plan.uses,
            rows=rows,
            latency_ms=latency,
        )

    def stats(self, principal: Principal) -> dict:
        catalogues = [
            self.control.catalogue(source) for source in principal.sources if source in self.sources
        ]
        current = [catalogue for catalogue in catalogues if catalogue is not None]
        events = self.ledger.search(
            limit=100,
            before=2**63 - 1,
            principal=None if "audit:read" in principal.permissions else principal.id,
        )
        return {
            "sources": len(set(principal.sources) & self.sources.keys()),
            "catalogued_tables": sum(
                len({c.table for c in catalogue.columns}) for catalogue in current
            ),
            "classifications": dict(
                Counter(tag for cat in current for col in cat.columns for tag in col.tags)
            ),
            "recent_decisions": dict(Counter(event["decision"] for event in events)),
            "recent_masking": dict(
                Counter(
                    action
                    for event in events
                    if event["operation"] == "run" and event["decision"] == "ALLOW"
                    for action in event["actions"]
                )
            ),
            "recent_events": events[:10],
            "catalogued_columns": sum(len(cat.columns) for cat in current),
            "catalogued_sources": len(current),
            "activity": [
                {key: event[key] for key in ("timestamp", "decision", "operation")}
                for event in events
            ],
        }
