import json
import secrets
from collections import Counter
from collections.abc import AsyncGenerator, Awaitable, Callable
from contextlib import asynccontextmanager
from typing import Annotated, Literal

from fastapi import Depends, FastAPI, Query, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse, Response
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from pydantic import Field, SecretStr
from starlette.concurrency import run_in_threadpool

from veilix.api.service import QueryResult, Service
from veilix.audit import Checkpoint, Event
from veilix.benchmark import ProfileRun, run_profile
from veilix.config import Settings
from veilix.dataset.research import research_record
from veilix.db.models import Schema
from veilix.discovery import Catalogue
from veilix.domain import Error, Model, Role, Tag
from veilix.policy import Policy, Principal, Rule, decide


class Health(Model):
    status: Literal["ok"] = "ok"


class Credentials(Model):
    username: str = Field(min_length=1, max_length=64)
    password: SecretStr


class Token(Model):
    access_token: str
    token_type: Literal["bearer"] = "bearer"


class SQLRequest(Model):
    source: str = Field(min_length=1, max_length=32)
    sql: str = Field(min_length=1, max_length=8192)


class Review(Model):
    expected_revision: int = Field(ge=1)
    table: str = Field(min_length=1, max_length=128)
    column: str = Field(min_length=1, max_length=128)
    tag: Literal[Tag.PII, Tag.FINANCIAL, Tag.UNKNOWN]


class PolicyUpdate(Model):
    expected_version: int = Field(ge=1)
    overrides: tuple[Rule, ...] = Field(max_length=250)
    studio: bool = False


class BenchmarkRequest(Model):
    source: str = Field(min_length=1, max_length=32)
    repetitions: int = Field(default=3, ge=1, le=10)


bearer = HTTPBearer(auto_error=False)
type Callback = Callable[[Request], Awaitable[Response]]


def format_error(request: Request, code: str, status: int) -> JSONResponse:
    return JSONResponse(
        {"error": {"code": code, "request_id": request.state.id}},
        status_code=status,
        headers={"Cache-Control": "no-store", "X-Request-ID": request.state.id},
    )


def service(request: Request) -> Service:
    runtime = request.app.state.service
    if runtime is None:
        raise Error("gateway_unconfigured", 503)
    return runtime


Runtime = Annotated[Service, Depends(service)]


def session(
    request: Request,
    runtime: Runtime,
    credentials: Annotated[HTTPAuthorizationCredentials | None, Depends(bearer)],
) -> tuple[Principal, str]:
    if credentials is None:
        raise Error("authentication_required", 401)
    try:
        return runtime.auth.resolve(credentials.credentials)
    except Error as error:
        if error.status == 401:
            runtime.ledger.append(
                Event(
                    request_id=request.state.id,
                    operation="authentication",
                    decision="DENY",
                    reason=error.code,
                )
            )
        raise


Session = Annotated[tuple[Principal, str], Depends(session)]


def identity(session_data: Session) -> Principal:
    return session_data[0]


Identity = Annotated[Principal, Depends(identity)]


def create_app(settings: Settings | None = None) -> FastAPI:
    @asynccontextmanager
    async def lifespan(application: FastAPI) -> AsyncGenerator[None]:
        try:
            configured = settings if settings is not None else Settings()
            application.state.service = Service(configured) if configured.jwt_key else None
        except (Error, ValueError, OSError):
            application.state.service = None
        yield
        if application.state.service is not None:
            for source in application.state.service.sources.values():
                source.engine.dispose()

    app = FastAPI(
        title="VEILIX",
        version="0.1.0",
        lifespan=lifespan,
        telemetry={"tracing": False, "metrics": False, "logs": False, "auto_configure": False},
    )

    async def record_rejected_query(request: Request, reason: str) -> None:
        runtime = request.app.state.service
        path = request.url.path
        if runtime is not None and path in {
            "/v1/query/run",
            "/v1/query/validate",
            "/v1/query/explain",
        }:
            credentials = await bearer(request)
            if credentials is not None:
                try:
                    principal, _ = await run_in_threadpool(
                        runtime.auth.resolve, credentials.credentials
                    )
                    await run_in_threadpool(
                        runtime.ledger.append,
                        Event(
                            request_id=request.state.id,
                            operation=path.rsplit("/", 1)[1],
                            decision="DENY",
                            reason=reason,
                            principal=principal.id,
                            role=principal.role,
                        ),
                    )
                except Error as error:
                    if error.status != 401:
                        raise

    @app.middleware("http")
    async def sanitize(request: Request, call_next: Callback) -> Response:
        request.state.id = secrets.token_hex(12)
        length = request.headers.get("content-length")
        try:
            if request.method in {"POST", "PUT", "PATCH"} and (
                length is None or not length.isdecimal() or len(length) > 6 or int(length) > 65536
            ):
                await record_rejected_query(request, "request_size_limit")
                return format_error(request, "request_size_limit", 413)
            response = await call_next(request)
        except Error as error:
            return format_error(request, error.code, error.status)
        except Exception:
            return format_error(request, "internal_error", 503)
        response.headers["Cache-Control"] = "no-store"
        response.headers["X-Request-ID"] = request.state.id
        return response

    @app.exception_handler(RequestValidationError)
    async def invalid_request(request: Request, _exception: RequestValidationError) -> Response:
        await record_rejected_query(request, "invalid_request")
        return format_error(request, "invalid_request", 422)

    @app.get("/v1/health")
    def health() -> Health:
        return Health()

    @app.get("/v1/readiness")
    def readiness(runtime: Runtime) -> Health:
        runtime.control.policy()
        return Health()

    @app.post("/v1/auth/login")
    def login(payload: Credentials, request: Request, runtime: Runtime) -> Token:
        try:
            token = runtime.auth.login(payload.username, payload.password.get_secret_value())
        except Error as error:
            runtime.ledger.append(
                Event(
                    request_id=request.state.id,
                    operation="authentication",
                    decision="DENY",
                    reason=error.code,
                )
            )
            raise
        return Token(access_token=token)

    @app.post("/v1/auth/logout", status_code=204)
    def logout(runtime: Runtime, session_data: Session) -> Response:
        runtime.auth.logout(session_data[1])
        return Response(status_code=204)

    @app.get("/v1/auth/me")
    def me(principal: Identity) -> dict:
        return {
            "username": principal.id,
            "role": principal.role,
            "purpose": principal.purpose,
            "permissions": principal.permissions,
        }

    @app.get("/v1/sources")
    def sources(runtime: Runtime, principal: Identity) -> list[dict]:
        return [
            {"id": source_id, "engine": source.config.dialect}
            for source_id, source in runtime.sources.items()
            if source_id in principal.sources
        ]

    @app.get("/v1/sources/{source_id}/health")
    def source_health(
        source_id: str, runtime: Runtime, principal: Identity, include_discovery: bool = False
    ) -> dict:
        source = runtime.source(source_id, principal)
        with source.snapshot() as snapshot:
            schema = snapshot.schema()
        catalogue = runtime.control.catalogue(source_id)
        discovery = (
            runtime.ledger.search(
                limit=1, before=2**63 - 1, operation="discover", source=source_id, decision="ALLOW"
            )
            if include_discovery
            else []
        )
        return {
            "status": "ok",
            "tables": len(schema.tables),
            "schema_version": schema.version,
            "catalogue_revision": catalogue.revision if catalogue else None,
            "policy_version": runtime.control.policy().version,
            "classified_columns": len(catalogue.columns) if catalogue else 0,
            "unknown_columns": sum(Tag.UNKNOWN in item.tags for item in catalogue.columns)
            if catalogue
            else 0,
            "read_only_snapshot": True,
            "last_discovery": discovery[0]["timestamp"] if discovery else None,
            "catalogue_state": "missing"
            if catalogue is None
            else "current"
            if catalogue.schema_version == schema.version and catalogue.context == runtime.context
            else "stale",
        }

    @app.get("/v1/runtime")
    def runtime_info(runtime: Runtime, _principal: Identity) -> dict:
        return {
            "status": "ready",
            "demo_mode": runtime.settings.demo,
            "policy_version": runtime.control.policy().version,
            "query_timeout_ms": runtime.settings.query_ms,
            "max_rows": runtime.settings.max_rows,
            "max_result_bytes": runtime.settings.max_bytes,
            "session_ttl_seconds": runtime.settings.token_seconds,
        }

    @app.get("/v1/detector")
    def detector(runtime: Runtime, _principal: Identity) -> dict:
        return runtime.detector_status()

    @app.post("/v1/detector/check")
    def check_detector(runtime: Runtime, principal: Identity, request: Request) -> dict:
        return runtime.check_detector(principal, request.state.id)

    @app.get("/v1/sources/{source_id}/schema")
    def schema(source_id: str, runtime: Runtime, principal: Identity) -> Schema:
        with runtime.source(source_id, principal).snapshot() as snapshot:
            return snapshot.schema()

    @app.post("/v1/sources/{source_id}/discover")
    def discover(
        source_id: str, request: Request, runtime: Runtime, principal: Identity
    ) -> Catalogue:
        return runtime.discover(source_id, principal, request.state.id)

    @app.get("/v1/sources/{source_id}/catalogue")
    def catalogue(
        source_id: str,
        runtime: Runtime,
        principal: Identity,
        search: str = "",
        tag: Tag | None = None,
        table: str | None = None,
        review: bool | None = None,
        offset: Annotated[int, Query(ge=0)] = 0,
        limit: Annotated[int, Query(ge=1, le=256)] = 100,
    ) -> dict:
        runtime.source(source_id, principal)
        current = runtime.control.catalogue(source_id)
        if current is None:
            raise Error("catalogue_required", 409)
        matches = [
            entry
            for entry in current.columns
            if (table is None or entry.table == table)
            and (tag is None or tag in entry.tags)
            and (review is None or entry.review == review)
            and search.casefold() in f"{entry.table}.{entry.column}".casefold()
        ]
        return {
            "revision": current.revision,
            "context": current.context.model_dump(),
            "schema_version": current.schema_version,
            "total": len(matches),
            "source_total": len(current.columns),
            "tag_assignments": dict(Counter(tag for item in current.columns for tag in item.tags)),
            "review_flagged": sum(item.review for item in current.columns),
            "tables": sorted({item.table for item in current.columns}),
            "columns": [entry.model_dump() for entry in matches[offset : offset + limit]],
        }

    @app.post("/v1/sources/{source_id}/catalogue/review")
    def review(
        source_id: str,
        payload: Review,
        request: Request,
        runtime: Runtime,
        principal: Identity,
    ) -> Catalogue:
        return runtime.review(
            source_id,
            payload.expected_revision,
            payload.table,
            payload.column,
            payload.tag,
            principal,
            request.state.id,
        )

    @app.get("/v1/sources/{source_id}/graph")
    def graph(source_id: str, runtime: Runtime, principal: Identity) -> dict:
        with runtime.source(source_id, principal).snapshot() as snapshot:
            observed = snapshot.schema()
        active = runtime.control.catalogue(source_id)
        if (
            active is not None
            and active.schema_version == observed.version
            and active.relationships
        ):
            nodes = {
                node[-2:] for edge in active.relationships for node in (edge.origin, edge.target)
            }
            return {
                "nodes": sorted(".".join(node) for node in nodes),
                "classifications": {
                    f"{entry.table}.{entry.column}": {
                        "tags": entry.tags,
                        "provenance": entry.provenance,
                        "confidence": entry.confidence,
                    }
                    for entry in active.columns
                    if (entry.table, entry.column) in nodes
                },
                "edges": [
                    {
                        "from": ".".join(edge.origin[-2:]),
                        "to": ".".join(edge.target[-2:]),
                        "kind": edge.kind,
                        "support": edge.support,
                        "containment": edge.containment,
                        "matched_rows": edge.matched_rows,
                    }
                    for edge in active.relationships
                ],
            }
        return {
            "nodes": [table.name for table in observed.tables],
            "edges": [
                {"from": table.name, "to": fk.table, "columns": fk.columns, "kind": "foreign_key"}
                for table in observed.tables
                for fk in table.foreign_keys
            ],
        }

    @app.get("/v1/policies")
    def policies(runtime: Runtime, principal: Identity) -> Policy:
        active = runtime.control.policy()
        if "policy:manage" in principal.permissions:
            return active
        return active.model_copy(
            update={
                "overrides": tuple(
                    rule
                    for rule in active.overrides
                    if rule.role == principal.role and rule.source in {"*", *principal.sources}
                )
            }
        )

    @app.get("/v1/policies/history")
    def history(runtime: Runtime, principal: Identity) -> list[int]:
        runtime.require(principal, "policy:manage")
        with runtime.control.connection() as conn:
            return [
                row[0]
                for row in conn.execute(
                    "SELECT version FROM policies ORDER BY version DESC LIMIT 100"
                )
            ]

    @app.get("/v1/policies/explain")
    def policy_explain(
        source: str,
        table: str,
        column: str,
        runtime: Runtime,
        principal: Identity,
        matrix: bool = False,
    ) -> dict:
        runtime.source(source, principal)
        current = runtime.control.catalogue(source)
        entry = (
            next(
                (item for item in current.columns if (item.table, item.column) == (table, column)),
                None,
            )
            if current
            else None
        )
        if current is None or entry is None:
            raise Error("classification_required", 404)
        policy = runtime.control.policy()
        if matrix:
            runtime.require(principal, "policy:manage")
            return {
                "policy_version": policy.version,
                "catalogue_revision": current.revision,
                "overrides": [
                    rule
                    for rule in policy.overrides
                    if rule.matches(rule.role, source, table, column)
                ],
                "roles": [
                    {
                        "role": role,
                        **decide(
                            policy,
                            principal.model_copy(update={"role": role, "purpose": "audit-case"}),
                            source,
                            entry,
                        ).model_dump(),
                        "default": decide(
                            Policy(),
                            principal.model_copy(update={"role": role, "purpose": "audit-case"}),
                            source,
                            entry,
                        ),
                    }
                    for role in Role
                ],
            }
        return {
            "policy_version": policy.version,
            "catalogue_revision": current.revision,
            "tags": entry.tags,
            "overrides": [
                rule
                for rule in policy.overrides
                if rule.matches(principal.role, source, table, column)
            ],
            **decide(policy, principal, source, entry).model_dump(),
        }

    @app.put("/v1/policies")
    def update_policy(
        payload: PolicyUpdate,
        request: Request,
        runtime: Runtime,
        principal: Identity,
    ) -> Policy:
        return runtime.apply_policy(
            Policy(overrides=payload.overrides),
            payload.expected_version,
            principal,
            request.state.id,
            studio=payload.studio,
        )

    @app.post("/v1/query/{operation}")
    def query(
        operation: Literal["validate", "explain", "run"],
        payload: SQLRequest,
        request: Request,
        runtime: Runtime,
        principal: Identity,
    ) -> QueryResult:
        return runtime.query(operation, payload.source, payload.sql, principal, request.state.id)

    @app.get("/v1/audit")
    def audit(
        runtime: Runtime,
        principal: Identity,
        limit: Annotated[int, Query(ge=1, le=100)] = 30,
        before: Annotated[int, Query(ge=1, le=2**63 - 1)] = 2**63 - 1,
        decision: Literal["ALLOW", "DENY", "FAIL"] | None = None,
        operation: Annotated[str | None, Query(max_length=64)] = None,
    ) -> dict:
        runtime.require(principal, "audit:read")
        events = runtime.ledger.search(
            limit=limit, before=before, decision=decision, operation=operation
        )
        return {
            "events": events,
            "next_before": events[-1]["sequence"] if len(events) == limit else None,
        }

    @app.get("/v1/audit/verify")
    def verify(runtime: Runtime, principal: Identity) -> Checkpoint:
        runtime.require(principal, "audit:read")
        return runtime.ledger.verify()

    @app.post("/v1/audit/verify")
    def verify_checkpoint(
        checkpoint: Checkpoint, runtime: Runtime, principal: Identity
    ) -> Checkpoint:
        runtime.require(principal, "audit:read")
        return runtime.ledger.verify(checkpoint)

    @app.get("/v1/stats")
    def statistics(runtime: Runtime, principal: Identity) -> dict:
        return runtime.stats(principal)

    @app.get("/v1/benchmarks")
    def benchmarks(runtime: Runtime, principal: Identity) -> list[ProfileRun]:
        with runtime.control.connection() as conn:
            rows = conn.execute(
                "SELECT document FROM benchmark_runs ORDER BY id DESC LIMIT 100"
            ).fetchall()
        results = [ProfileRun.model_validate_json(row[0]) for row in rows]
        return [result for result in results if result.source in principal.sources]

    @app.get("/v1/bankbench")
    def bankbench(runtime: Runtime, _principal: Identity) -> dict:
        editions = []
        for edition in ("smoke", "standard", "large", "stress"):
            manifest = runtime.settings.bankbench_path / f"manifest-{edition}.json"
            if not manifest.is_file() or manifest.stat().st_size > 1_048_576:
                continue
            data = json.loads(manifest.read_text())
            editions.append(
                {
                    "edition": edition,
                    "counts": data["counts"],
                    "tables": len(data["counts"]),
                    "rows": data["generated_rows"],
                    "generator": data["generation"],
                    "upstream_rows_ingested": data["upstream_rows_ingested"],
                }
            )
        return {
            "available": bool(editions),
            "editions": editions,
            **research_record(runtime.settings.research_path),
        }

    @app.post("/v1/benchmarks")
    def benchmark(payload: BenchmarkRequest, runtime: Runtime, principal: Identity) -> ProfileRun:
        runtime.require(principal, "benchmark:run")
        result = run_profile(runtime.source(payload.source, principal), payload.repetitions)
        with runtime.control.connection() as conn:
            conn.execute(
                "INSERT INTO benchmark_runs(document) VALUES (?)", (result.model_dump_json(),)
            )
        return result

    return app


app = create_app()
