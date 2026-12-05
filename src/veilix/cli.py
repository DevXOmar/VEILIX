import contextlib
import json
import os
import re
import sys
from collections import Counter
from importlib.metadata import version
from pathlib import Path
from typing import Annotated, Any, Never

import keyring
import typer
from keyring.errors import KeyringError
from rich.console import Console
from rich.table import Table
from rich.text import Text

from veilix.client import base_url, csv_export, request
from veilix.domain import Error, Role, Tag

app = typer.Typer(
    help="Inspect sources and run audited SQL through the VEILIX privacy gateway.",
    no_args_is_help=True,
    pretty_exceptions_enable=False,
)
console = Console()
errors = Console(stderr=True)
SERVICE = "VEILIX CLI"
GROUPS = {}
for group_name, description in {
    "sources": "List authorized sources and check connectivity.",
    "schema": "Inspect source tables and column types.",
    "catalogue": "Browse classifications and detection evidence.",
    "graph": "Inspect relationships between classified fields.",
    "policy": "Inspect permissions and manage versioned restrictions.",
    "query": "Validate, explain or run read-only SQL from stdin or a UTF-8 file.",
    "audit": "Search the audit ledger and verify its integrity.",
    "benchmark": "Measure discovery performance on a configured source.",
    "dataset": "Generate, verify, provision and publish synthetic BankBench releases.",
    "detector": "Inspect contextual discovery mode and check local model health.",
    "demo": "Compare independently authenticated synthetic demo accounts.",
}.items():
    GROUPS[group_name] = typer.Typer(no_args_is_help=True, help=description)
    app.add_typer(GROUPS[group_name], name=group_name)


def print_version(value: bool) -> None:
    if value:
        typer.echo(f"veilix {version('veilix')}")
        raise typer.Exit()


@app.callback()
def configure(
    ctx: typer.Context,
    json_output: Annotated[bool, typer.Option("--json", help="Print JSON")] = False,
    timeout: Annotated[float, typer.Option(min=0.1, max=120)] = 15,
    show_version: Annotated[
        bool,
        typer.Option(
            "--version",
            is_eager=True,
            help="Print the installed VEILIX version and exit.",
            callback=print_version,
        ),
    ] = False,
) -> None:
    ctx.obj = {"json": json_output, "timeout": timeout}


def token_path() -> Path:
    state = Path(os.getenv("XDG_STATE_HOME", Path.home() / ".local" / "state")) / "veilix"
    import hashlib

    return state / (hashlib.sha256(base_url().encode()).hexdigest()[:24] + ".session")


def read_token() -> str:
    try:
        saved = (
            None
            if os.getenv("VEILIX_TOKEN_STORE") == "file"
            else keyring.get_password(SERVICE, base_url())
        )
    except KeyringError:
        saved = None
    if saved:
        return saved
    path = token_path()
    try:
        with os.fdopen(os.open(path, os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0))) as handle:
            if os.name != "nt" and os.fstat(handle.fileno()).st_mode & 0o077:
                raise Error("token_file_permissions_invalid")
            return handle.read(4096)
    except FileNotFoundError:
        raise Error("login_required", 401) from None


def save_token(token: str) -> None:
    try:
        if os.getenv("VEILIX_TOKEN_STORE") == "file":
            raise KeyringError("file store selected")
        keyring.set_password(SERVICE, base_url(), token)
    except KeyringError:
        path = token_path()
        path.parent.mkdir(parents=True, mode=0o700, exist_ok=True)
        flags = os.O_WRONLY | os.O_CREAT | os.O_TRUNC | getattr(os, "O_NOFOLLOW", 0)
        with os.fdopen(os.open(path, flags, 0o600), "w") as handle:
            if hasattr(os, "fchmod"):
                os.fchmod(handle.fileno(), 0o600)
            handle.write(token)


def display(ctx: typer.Context, result: Any) -> None:
    if ctx.obj["json"]:
        typer.echo(json.dumps(result, ensure_ascii=False))
    elif (
        isinstance(result, dict)
        and "columns" in result
        and "rows" in result
        and result["rows"] is not None
    ):
        grid = Table(title=f"{result['decision']} | {len(result['rows'])} rows")
        for column in result["columns"]:
            grid.add_column(Text(column["name"]), footer=column["action"])
        grid.show_footer = True
        for row in result["rows"]:
            grid.add_row(*[Text("" if value is None else str(value)) for value in row])
        console.print(grid)
        console.print(
            Text(
                f"Policy v{result['policy_version']} | Catalogue r"
                f"{result['catalogue_revision']} | {result['latency_ms']} ms"
            )
        )
    elif isinstance(result, dict) and "schema_version" in result and "revision" in result:
        columns = result["columns"]
        counts = result.get("tag_assignments", Counter(tag for c in columns for tag in c["tags"]))
        tables = result.get("tables", {c["table"] for c in columns})
        console.print(Text(f"Catalogue r{result['revision']} | Schema {result['schema_version']}"))
        console.print(
            Text(
                f"{len(tables)} tables | {result.get('source_total', len(columns))} columns"
                f" | {', '.join(f'{tag}: {counts.get(tag, 0)}' for tag in Tag)}"
            )
        )
        grid = Table("Table", "Column", "Tags", "Confidence", "Review")
        for col in columns:
            grid.add_row(
                *(
                    Text(str(v))
                    for v in (
                        col["table"],
                        col["column"],
                        ", ".join(col["tags"]),
                        col["confidence"],
                        col["review"],
                    )
                )
            )
        console.print(grid)
    elif isinstance(result, dict) and "namespace" in result and "tables" in result:
        grid = Table(
            "Table", "Column", "Declared type", "Nullable", title=Text(result["namespace"])
        )
        for table in result["tables"]:
            for col in table["columns"]:
                grid.add_row(
                    *(
                        Text(str(v))
                        for v in (table["name"], col["name"], col["declared_type"], col["nullable"])
                    )
                )
        console.print(grid)
    elif isinstance(result, dict) and result.get("catalogue_state") in {"missing", "stale"}:
        console.print("WARNING Discovery is required before querying this source")
        console.print_json(data=result)
    elif isinstance(result, dict) and "events" in result:
        for event in result["events"]:
            console.print(
                Text(
                    f"#{event['sequence']} {event['timestamp']} | {event['principal']} "
                    f"({event['role']}) | {event['operation']} {event['source'] or ''} | "
                    f"{event['decision']} {event['reason']}",
                    style="bold",
                )
            )
            if event.get("fingerprint"):
                console.print(Text(f"  Fingerprint {event['fingerprint']}"))
            if event.get("actions"):
                console.print(Text("  Masking: " + ", ".join(event["actions"])))
        console.print(
            Text(f"{len(result['events'])} events | Next cursor: {result['next_before']}")
        )
    elif isinstance(result, list) and result and all(isinstance(item, dict) for item in result):
        grid = Table()
        for key in result[0]:
            grid.add_column(Text(key))
        for item in result:
            grid.add_row(*[Text(str(item.get(key, ""))) for key in result[0]])
        console.print(grid)
    else:
        console.print_json(data=result)


def report(error: Error | OSError) -> Never:
    if isinstance(error, Error):
        label = "DENIED" if error.status in (401, 403) else "ERROR"
        hint = " (sign in with veilix login USERNAME)" if error.status == 401 else ""
        errors.print(Text(f"{label} {error.code}{hint}"))
        raise typer.Exit(3 if error.status in (401, 403) else 2 if error.status < 500 else 1)
    errors.print(Text("ERROR local_io_failed"))
    raise typer.Exit(1)


def call(ctx: typer.Context, method: str, path: str, **kwargs):
    try:
        return request(method, path, token=read_token(), timeout=ctx.obj["timeout"], **kwargs)
    except (Error, OSError) as error:
        report(error)


def source_path(source: str, suffix: str) -> str:
    if not re.fullmatch(r"[a-z][a-z0-9_-]{0,31}", source):
        report(Error("invalid_source"))
    return f"/sources/{source}/{suffix}"


def authenticate(username: str, timeout: float) -> str:
    password = (
        typer.prompt(f"Password for {username}", hide_input=True, err=True)
        if sys.stdin.isatty()
        else sys.stdin.readline(258).rstrip("\r\n")
    )
    return request(
        "POST", "/auth/login", payload={"username": username, "password": password}, timeout=timeout
    )["access_token"]


@app.command()
def login(ctx: typer.Context, username: str) -> None:
    """Sign in with a hidden password and save the verified session."""
    try:
        token = authenticate(username, ctx.obj["timeout"])
        identity = request("GET", "/auth/me", token=token, timeout=ctx.obj["timeout"])
        save_token(token)
        display(ctx, identity)
    except (Error, OSError) as error:
        report(error)


@app.command()
def logout(ctx: typer.Context) -> None:
    """Revoke the current session and remove its saved token."""
    call(ctx, "POST", "/auth/logout", payload={})
    if os.getenv("VEILIX_TOKEN_STORE") != "file":
        with contextlib.suppress(KeyringError):
            keyring.delete_password(SERVICE, base_url())
    try:
        token_path().unlink(missing_ok=True)
    except OSError as error:
        report(error)
    display(ctx, {"status": "signed_out"})


@app.command()
def whoami(ctx: typer.Context) -> None:
    """Show the gateway-verified identity, purpose and permissions."""
    display(ctx, call(ctx, "GET", "/auth/me"))


@GROUPS["sources"].command("list")
def sources_list(ctx: typer.Context) -> None:
    """List the sources available to this account."""
    display(ctx, call(ctx, "GET", "/sources"))


@GROUPS["sources"].command("health")
def sources_health(ctx: typer.Context, source: str) -> None:
    """Check source connectivity, schema version and catalogue freshness."""
    display(ctx, call(ctx, "GET", source_path(source, "health")))


@GROUPS["schema"].command("inspect")
def schema_inspect(ctx: typer.Context, source: str) -> None:
    """Show the tables, columns and declared types in the live schema."""
    display(ctx, call(ctx, "GET", source_path(source, "schema")))


@app.command()
def discover(ctx: typer.Context, source: str) -> None:
    """Profile a live source and persist a new catalogue revision."""
    with progress(ctx, "Discovering sensitive columns"):
        result = call(ctx, "POST", source_path(source, "discover"), payload={})
    display(ctx, result)


def progress(ctx: typer.Context, message: str):
    if ctx.obj["json"] or not errors.is_terminal:
        return contextlib.nullcontext()
    return errors.status(f"IN PROGRESS {message}")


@GROUPS["catalogue"].command("list")
def catalogue_list(
    ctx: typer.Context,
    source: str,
    search: str = "",
    offset: int = 0,
    limit: int = 100,
    table: str | None = None,
    tag: Tag | None = None,
    review: bool | None = None,
) -> None:
    """Filter classifications on the server before paging through results."""
    display(
        ctx,
        call(
            ctx,
            "GET",
            source_path(source, "catalogue"),
            params={
                k: v
                for k, v in {
                    "search": search,
                    "offset": offset,
                    "limit": limit,
                    "table": table,
                    "tag": tag,
                    "review": review,
                }.items()
                if v is not None
            },
        ),
    )


@GROUPS["catalogue"].command("explain")
def catalogue_explain(ctx: typer.Context, source: str, table: str, column: str) -> None:
    """Show one classification with its confidence, evidence and review flag."""
    result = call(
        ctx,
        "GET",
        source_path(source, "catalogue"),
        params={"search": f"{table}.{column}", "table": table, "limit": 128},
    )
    match = next(
        (x for x in result["columns"] if (x["table"], x["column"]) == (table, column)), None
    )
    if match is None:
        report(Error("classification_not_found", 404))
    display(ctx, match)


@GROUPS["graph"].command("inspect")
def graph_inspect(ctx: typer.Context, source: str) -> None:
    """Show source relationships and available classification provenance."""
    display(ctx, call(ctx, "GET", source_path(source, "graph")))


@GROUPS["policy"].command("list")
def policy_list(ctx: typer.Context) -> None:
    """List visible overrides and their current policy version."""
    display(ctx, call(ctx, "GET", "/policies"))


@GROUPS["policy"].command("explain")
def policy_explain(ctx: typer.Context, source: str, table: str, column: str) -> None:
    """Explain this account's effective access to a column."""
    display(
        ctx,
        call(
            ctx,
            "GET",
            "/policies/explain",
            params={"source": source, "table": table, "column": column},
        ),
    )


@GROUPS["policy"].command("restrict")
def policy_restrict(
    ctx: typer.Context,
    source: str,
    table: str,
    column: str,
    target: Role,
    expected_version: Annotated[int, typer.Option(min=1)],
) -> None:
    """Redact a field for a policy target using the version from policy list."""
    policy = call(ctx, "GET", "/policies")
    if policy["version"] != expected_version:
        report(Error("policy_version_conflict", 409))
    rule = {
        "role": target,
        "source": source,
        "table": table,
        "column": column,
        "action": "REDACT",
        "restrictive": True,
    }
    display(
        ctx,
        call(
            ctx,
            "PUT",
            "/policies",
            payload={
                "expected_version": expected_version,
                "studio": True,
                "overrides": [*policy["overrides"], rule],
            },
        ),
    )


@GROUPS["demo"].command("role-comparison")
def role_comparison(ctx: typer.Context, source: str = "sqlite") -> None:
    """Run one fixture query as Support, Analyst, Auditor and DBA, in that order."""
    sql = (
        "SELECT c.full_name AS client, a.balance FROM customers c "
        "JOIN accounts a ON a.customer_id = c.id WHERE a.id = 1"
    )
    results = []
    timeout = ctx.obj["timeout"]
    try:
        for role in (Role.SUPPORT, Role.ANALYST, Role.AUDITOR, Role.DBA):
            username = role.value.lower()
            token = authenticate(username, timeout)
            try:
                identity = request("GET", "/auth/me", token=token, timeout=timeout)
                if identity["username"] != username or identity["role"] != role:
                    raise Error("demo_identity_mismatch", 403)
                if not request("GET", "/runtime", token=token, timeout=timeout).get("demo_mode"):
                    raise Error("demo_mode_required", 403)
                result = request(
                    "POST",
                    "/query/run",
                    token=token,
                    timeout=timeout,
                    payload={"source": source, "sql": sql},
                )
                results.append({"identity": identity, "result": result})
            finally:
                request("POST", "/auth/logout", token=token, payload={}, timeout=timeout)
        if ctx.obj["json"]:
            display(ctx, {"source": source, "sql": sql, "sessions": results})
        else:
            for session in results:
                console.print(Text(session["identity"]["role"], style="bold"))
                display(ctx, session["result"])
    except (Error, OSError) as error:
        report(error)


def query(
    ctx: typer.Context, operation: str, source: str, file: Path | None, export: Path | None = None
) -> None:
    try:
        if file is None:
            if sys.stdin.isatty():
                errors.print(
                    "Enter SQL, then finish with EOF (Ctrl-D, or Ctrl-Z then Enter on Windows)."
                )
            sql = sys.stdin.read(8193)
        else:
            with file.open(encoding="utf-8-sig") as handle:
                sql = handle.read(8193)
        if not sql.strip() or len(sql) > 8192:
            raise Error("statement_size_invalid")
        result = call(ctx, "POST", f"/query/{operation}", payload={"source": source, "sql": sql})
        if export is not None:
            csv = csv_export([c["name"] for c in result["columns"]], result["rows"])
            with os.fdopen(
                os.open(export, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600),
                "w",
                encoding="utf-8",
                newline="",
            ) as handle:
                handle.write(csv)
        display(ctx, result)
    except FileExistsError:
        report(Error("export_path_exists", 409))
    except UnicodeError:
        report(Error("invalid_text_encoding"))
    except (Error, OSError) as error:
        report(error)


@GROUPS["query"].command("validate")
def query_validate(ctx: typer.Context, source: str, file: Path | None = None) -> None:
    """Validate SQL from stdin or --file through the gateway."""
    query(ctx, "validate", source, file)


@GROUPS["query"].command("explain")
def query_explain(ctx: typer.Context, source: str, file: Path | None = None) -> None:
    """Show authorized output columns, masking actions and lineage."""
    query(ctx, "explain", source, file)


@GROUPS["query"].command("run")
def query_run(
    ctx: typer.Context, source: str, file: Path | None = None, export: Path | None = None
) -> None:
    """Run SQL from stdin or --file. Use --export to create a new masked CSV."""
    query(ctx, "run", source, file, export)


@GROUPS["audit"].command("list")
def audit_list(
    ctx: typer.Context,
    limit: int = 30,
    decision: str | None = None,
    operation: str | None = None,
    before: int | None = None,
) -> None:
    """Filter ledger events and page backwards with the returned next_before cursor."""
    params = {
        k: v
        for k, v in {
            "limit": limit,
            "decision": decision,
            "operation": operation,
            "before": before,
        }.items()
        if v is not None
    }
    display(ctx, call(ctx, "GET", "/audit", params=params))


@GROUPS["audit"].command("verify")
def audit_verify(ctx: typer.Context) -> None:
    """Verify the ledger on the gateway and show its checkpoint."""
    checkpoint = call(ctx, "GET", "/audit/verify")
    if not ctx.obj["json"]:
        console.print("SUCCESS Audit ledger verified")
    display(ctx, checkpoint)


@GROUPS["detector"].command("status")
def detector_status(ctx: typer.Context) -> None:
    display(ctx, call(ctx, "GET", "/detector"))


@GROUPS["detector"].command("check")
def detector_check(ctx: typer.Context) -> None:
    display(ctx, call(ctx, "POST", "/detector/check"))


@GROUPS["detector"].command("evaluation")
def detector_evaluation(ctx: typer.Context) -> None:
    result = call(ctx, "GET", "/bankbench")["contextual_evaluation"]
    display(ctx, result if result else {"status": "unavailable"})


@GROUPS["benchmark"].command("run")
def benchmark_run(ctx: typer.Context, source: str, repetitions: int = 3) -> None:
    """Profile discovery and show the gateway's recorded timings."""
    with progress(ctx, "Benchmarking discovery"):
        result = call(
            ctx, "POST", "/benchmarks", payload={"source": source, "repetitions": repetitions}
        )
    display(ctx, result)


@GROUPS["dataset"].command("prepare")
def dataset_prepare(ctx: typer.Context, output: Path = Path("docs/bankbench/sources.json")) -> None:
    from veilix.dataset.provenance import prepare

    sources = prepare(output)
    display(
        ctx,
        {
            "sources": len(sources),
            "verified": sum(s.get("availability") == "verified" for s in sources),
        },
    )


@GROUPS["dataset"].command("generate")
def dataset_generate(
    ctx: typer.Context,
    edition: str,
    output: Path = Path("data/bankbench"),
    seed: int = 790,
    transactions: int | None = None,
    provenance: Path | None = None,
) -> None:
    from veilix.dataset.generator import EDITIONS
    from veilix.dataset.release import generate

    if edition not in EDITIONS:
        report(Error("unknown_edition"))
    try:
        with progress(ctx, "Generating synthetic dataset"):
            manifest = generate(output, edition, seed, transactions, provenance)
        display(ctx, {key: value for key, value in manifest.items() if key != "shards"})
    except (OSError, ValueError):
        report(Error("dataset_generation_failed"))


@GROUPS["dataset"].command("verify")
def dataset_verify(
    ctx: typer.Context,
    edition: str,
    folder: Path = Path("data/bankbench"),
    reproducible: bool = False,
) -> None:
    from veilix.dataset.release import verify

    try:
        with progress(ctx, "Verifying synthetic dataset"):
            result = verify(folder, edition, reproducible=reproducible)
        display(ctx, result)
    except (OSError, ValueError):
        report(Error("dataset_validation_failed"))


@GROUPS["dataset"].command("provision")
def dataset_provision(
    ctx: typer.Context,
    edition: str,
    split: str,
    folder: Path = Path("data/bankbench"),
    sqlite_path: Path | None = None,
    schema: str = "public",
) -> None:
    from veilix.dataset.release import load_bank

    location = sqlite_path or os.getenv("VEILIX_PROVISION_URL")
    if not location:
        report(Error("set_sqlite_path_or_provision_url"))
        return
    try:
        display(ctx, load_bank(folder, edition, split, location, schema))
    except Exception:
        report(Error("dataset_provision_failed"))


@GROUPS["dataset"].command("publish")
def dataset_publish(
    ctx: typer.Context, folder: Path = Path("data/bankbench"), public: bool = False
) -> None:
    from veilix.dataset.publish import publish

    try:
        display(ctx, publish(folder, make_public=public))
    except Error as error:
        report(error)
    except Exception as error:
        report(Error(f"publication_failed_{type(error).__name__}"))


if __name__ == "__main__":
    app()
