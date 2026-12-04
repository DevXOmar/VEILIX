import contextlib
import json
import os
import re
import sys
from pathlib import Path
from typing import Annotated

import keyring
import typer
from keyring.errors import KeyringError
from rich.console import Console
from rich.table import Table
from rich.text import Text

from veilix.client import base_url, csv_export, request
from veilix.domain import Error

app = typer.Typer(no_args_is_help=True, pretty_exceptions_enable=False)
console = Console()
errors = Console(stderr=True)
SERVICE = "VEILIX CLI"
GROUPS = {}
for group_name in (
    "sources",
    "schema",
    "catalogue",
    "graph",
    "policy",
    "query",
    "audit",
    "benchmark",
    "dataset",
):
    GROUPS[group_name] = typer.Typer(no_args_is_help=True)
    app.add_typer(GROUPS[group_name], name=group_name)


@app.callback()
def configure(
    ctx: typer.Context,
    json_output: Annotated[bool, typer.Option("--json", help="Print JSON")] = False,
    timeout: Annotated[float, typer.Option(min=0.1, max=120)] = 15,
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
            if os.fstat(handle.fileno()).st_mode & 0o077:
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
            os.fchmod(handle.fileno(), 0o600)
            handle.write(token)


def display(ctx: typer.Context, result: object) -> None:
    if ctx.obj["json"]:
        typer.echo(json.dumps(result, ensure_ascii=False))
    elif isinstance(result, dict) and "columns" in result and result.get("rows") is not None:
        grid = Table()
        for column in result["columns"]:
            grid.add_column(Text(column["name"]), footer=column["action"])
        grid.show_footer = True
        for row in result["rows"]:
            grid.add_row(*[Text("" if value is None else str(value)) for value in row])
        console.print(grid)
    elif isinstance(result, list) and result and all(isinstance(item, dict) for item in result):
        grid = Table()
        for key in result[0]:
            grid.add_column(Text(key))
        for item in result:
            grid.add_row(*[Text(str(item.get(key, ""))) for key in result[0]])
        console.print(grid)
    else:
        console.print_json(data=result)


def report(error: Error | OSError) -> None:
    if isinstance(error, Error):
        errors.print(Text(error.code))
        raise typer.Exit(3 if error.status in (401, 403) else 2 if error.status < 500 else 1)
    errors.print(Text("local_io_failed"))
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


@app.command()
def login(ctx: typer.Context, username: str) -> None:
    password = (
        typer.prompt("Password", hide_input=True)
        if sys.stdin.isatty()
        else sys.stdin.readline(258).rstrip("\r\n")
    )
    try:
        result = request(
            "POST", "/auth/login", payload={"username": username, "password": password}
        )
        identity = request("GET", "/auth/me", token=result["access_token"])
        save_token(result["access_token"])
        display(ctx, identity)
    except (Error, OSError) as error:
        report(error)


@app.command()
def logout(ctx: typer.Context) -> None:
    call(ctx, "POST", "/auth/logout", payload={})
    if os.getenv("VEILIX_TOKEN_STORE") != "file":
        with contextlib.suppress(KeyringError):
            keyring.delete_password(SERVICE, base_url())
    token_path().unlink(missing_ok=True)
    display(ctx, {"status": "signed_out"})


@app.command()
def whoami(ctx: typer.Context) -> None:
    display(ctx, call(ctx, "GET", "/auth/me"))


@GROUPS["sources"].command("list")
def sources_list(ctx: typer.Context) -> None:
    display(ctx, call(ctx, "GET", "/sources"))


@GROUPS["sources"].command("health")
def sources_health(ctx: typer.Context, source: str) -> None:
    display(ctx, call(ctx, "GET", source_path(source, "health")))


@GROUPS["schema"].command("inspect")
def schema_inspect(ctx: typer.Context, source: str) -> None:
    display(ctx, call(ctx, "GET", source_path(source, "schema")))


@app.command()
def discover(ctx: typer.Context, source: str) -> None:
    display(ctx, call(ctx, "POST", source_path(source, "discover"), payload={}))


@GROUPS["catalogue"].command("list")
def catalogue_list(ctx: typer.Context, source: str, search: str = "", offset: int = 0) -> None:
    display(
        ctx,
        call(
            ctx,
            "GET",
            source_path(source, "catalogue"),
            params={"search": search, "offset": offset},
        ),
    )


@GROUPS["catalogue"].command("explain")
def catalogue_explain(ctx: typer.Context, source: str, table: str, column: str) -> None:
    result = call(
        ctx, "GET", source_path(source, "catalogue"), params={"search": f"{table}.{column}"}
    )
    match = next(
        (x for x in result["columns"] if (x["table"], x["column"]) == (table, column)), None
    )
    if match is None:
        report(Error("classification_not_found", 404))
    display(ctx, match)


@GROUPS["graph"].command("inspect")
def graph_inspect(ctx: typer.Context, source: str) -> None:
    display(ctx, call(ctx, "GET", source_path(source, "graph")))


@GROUPS["policy"].command("list")
def policy_list(ctx: typer.Context) -> None:
    display(ctx, call(ctx, "GET", "/policies"))


@GROUPS["policy"].command("explain")
def policy_explain(ctx: typer.Context, source: str, table: str, column: str) -> None:
    display(
        ctx,
        call(
            ctx,
            "GET",
            "/policies/explain",
            params={"source": source, "table": table, "column": column},
        ),
    )


def query(
    ctx: typer.Context, operation: str, source: str, file: Path | None, export: Path | None = None
) -> None:
    try:
        if file is None:
            sql = sys.stdin.read(8193)
        else:
            with file.open(encoding="utf-8") as handle:
                sql = handle.read(8193)
        if not sql.strip() or len(sql) > 8192:
            raise Error("statement_size_invalid")
        result = call(ctx, "POST", f"/query/{operation}", payload={"source": source, "sql": sql})
        if export is not None:
            with os.fdopen(
                os.open(export, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), "w"
            ) as handle:
                handle.write(csv_export([c["name"] for c in result["columns"]], result["rows"]))
        display(ctx, result)
    except (Error, OSError) as error:
        report(error)


@GROUPS["query"].command("validate")
def query_validate(ctx: typer.Context, source: str, file: Path | None = None) -> None:
    query(ctx, "validate", source, file)


@GROUPS["query"].command("explain")
def query_explain(ctx: typer.Context, source: str, file: Path | None = None) -> None:
    query(ctx, "explain", source, file)


@GROUPS["query"].command("run")
def query_run(
    ctx: typer.Context, source: str, file: Path | None = None, export: Path | None = None
) -> None:
    query(ctx, "run", source, file, export)


@GROUPS["audit"].command("list")
def audit_list(ctx: typer.Context, limit: int = 30, decision: str | None = None) -> None:
    params = {"limit": limit}
    if decision:
        params["decision"] = decision
    display(ctx, call(ctx, "GET", "/audit", params=params))


@GROUPS["audit"].command("verify")
def audit_verify(ctx: typer.Context) -> None:
    display(ctx, call(ctx, "GET", "/audit/verify"))


@GROUPS["benchmark"].command("run")
def benchmark_run(ctx: typer.Context, source: str, repetitions: int = 3) -> None:
    display(
        ctx,
        call(ctx, "POST", "/benchmarks", payload={"source": source, "repetitions": repetitions}),
    )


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
        display(ctx, verify(folder, edition, reproducible=reproducible))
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
