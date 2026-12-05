"""SQL editor, gateway decisions and released results."""

import re
from typing import Any, Literal

import pandas as pd
import streamlit as st
import streamlit_shadcn_ui as ui

from veilix.client import csv_export, request
from veilix.console.components import heading, table
from veilix.console.session import api, clear_result, metadata, notify
from veilix.domain import Action, Error

WORKED_SQL = """SELECT t.payer_name AS client, a.balance
FROM transactions t
JOIN accounts a ON t.account_id = a.id;"""
PUBLIC_SQL = """SELECT t.id, t.channel
FROM transactions t
ORDER BY t.id
LIMIT 10;"""
CONTEXT = ("policy_version", "catalogue_revision", "schema_version")
ACTION_HELP = {
    Action.ALLOW: "Released as a permitted value",
    Action.REDACT: "Sensitive value replaced with REDACTED",
    Action.PARTIAL: "Only the permitted portion is visible",
    Action.HASH: "Scoped HMAC token",
    Action.DENY: "Projection prohibited",
}


ACTION_COLORS: dict[str, Literal["green", "orange", "blue", "violet"]] = {
    Action.ALLOW: "green",
    Action.REDACT: "orange",
    Action.PARTIAL: "blue",
    Action.HASH: "violet",
}


def compatible(context: dict, result: dict) -> bool:
    return context["catalogue_state"] == "current" and all(
        context.get(key) == result[key] for key in CONTEXT
    )


def checked_csv(saved: dict, token: str) -> str:
    # The export is deferred. Recheck the bearer session and live revision even if
    # the browser has not rerun since a policy, catalogue or session change.
    source = saved.get("source")
    result = saved.get("result")
    if source is None or result is None or result["rows"] is None:
        raise Error("export_no_longer_available", 409)
    health = request("GET", f"/sources/{source}/health", token=token)
    if saved.get("result") is not result or not compatible(health, result):
        raise Error("export_no_longer_available", 409)
    return csv_export([column["name"] for column in result["columns"]], result["rows"])


def load_preset(source: str, preset: str) -> None:
    clear_result()
    st.session_state[f"sql-{source}"] = preset


def schema_browser(source: str, schema: dict) -> None:
    browser = st.expander("Schema browser", icon=":material/schema:", on_change="rerun")
    if not browser.open:
        return
    with browser:
        selected = st.selectbox("Table", [item["name"] for item in schema["tables"]])
        if selected is None:
            return
        search = st.text_input("Find a column", icon=":material/search:")
        try:
            entries = metadata(f"/sources/{source}/catalogue", table=selected, limit=256)["columns"]
        except Error as error:
            if error.code != "catalogue_required":
                raise
            entries = []
        tags = {entry["column"]: ", ".join(entry["tags"]) for entry in entries}
        selected_table = next(item for item in schema["tables"] if item["name"] == selected)
        records = [
            {
                "Column": c["name"],
                "Type": c["declared_type"],
                "Sensitivity": tags.get(c["name"], "Classification unavailable"),
            }
            for c in selected_table["columns"]
            if (search or "").casefold() in c["name"].casefold()
        ]
        table(records, height=230, label="Schema columns with sensitivity labels")


def show_result(saved: dict) -> None:
    result = saved["result"]
    rows = result["rows"]
    request_kind = saved["operation"]
    with st.container(border=True):
        with st.container(horizontal=True, vertical_alignment="center"):
            st.badge("Query Guard · Authorized", color="green", icon=":material/check_circle:")
            st.badge(
                "Release Guard · Audited release"
                if rows is not None
                else "Release Guard · Pending execution",
                color="green" if rows is not None else "gray",
            )
        st.caption(
            f"{saved['source']} / Policy {result['policy_version']} / Catalogue "
            f"{result['catalogue_revision']} / {result['latency_ms']:.1f} ms"
        )
        # Keep the result tab scoped to the current execution.
        tabs = (
            ("Data", "Policy decisions", "Lineage")
            if rows is not None
            else (
                "Policy decisions",
                "Lineage",
            )
        )
        active = ui.tabs(tabs, value=tabs[0], key=f"query_tabs_{request_kind}", label="Results")
        if active == "Data":
            st.subheader("Released rows", anchor=False)
            if not rows:
                st.info("The query returned no rows within your authorized scope.")
                return
            st.caption(f"{len(rows):,} rows · {len(result['columns']):,} columns")
            actions = [column["action"] for column in result["columns"]]
            if actions and set(actions) == {Action.REDACT}:
                st.warning(
                    "The query succeeded. Your role cannot receive any of the selected "
                    "sensitive values. Try the public-column preset to see permitted values."
                )
            labels = [column["name"] for column in result["columns"]]
            with st.container(horizontal=True):
                for action in dict.fromkeys(actions):
                    st.badge(
                        action,
                        color=ACTION_COLORS.get(action, "red"),
                        help=ACTION_HELP[Action(action)],
                    )
            # Some SQL projections can contain repeated labels; keep those positional.
            display_labels = [
                label if labels.count(label) == 1 else f"{label} [{position}]"
                for position, label in enumerate(labels, 1)
            ]
            if len(set(display_labels)) != len(labels):
                display_labels = [
                    f"{position}. {label}" for position, label in enumerate(labels, 1)
                ]

            # Literal code spans keep data cells from being interpreted as Markdown.
            def literal(value):
                if not isinstance(value, str):
                    return value
                text = value.replace("\r", " ").replace("\n", " ")
                fence = "`" * (longest_backtick_run(text) + 1)
                return f"{fence} {text} {fence}"

            st.table(
                pd.DataFrame(
                    [[literal(value) for value in row] for row in rows],
                    columns=[literal(label) for label in display_labels],
                ),
                hide_index=True,
                height=330 if len(rows) > 8 else "content",
                alt="Only authorized result values",
            )
            token = st.session_state.token
            st.download_button(
                "Download authorized CSV",
                lambda: checked_csv(saved, token),
                "veilix-result.csv",
                "text/csv",
                icon=":material/download:",
                on_click="ignore",
            )
        elif active == "Policy decisions":
            table(
                [
                    {
                        "Output": item["name"],
                        "Sensitivity": ", ".join(item["tags"]),
                        "Action": item["action"],
                        "Treatment": ACTION_HELP[Action(item["action"])],
                    }
                    for item in result["columns"]
                ],
                label="Disclosure decision per projected column",
            )
            if rows is None:
                st.caption(
                    "This request evaluated policy and was audited without executing source SQL."
                )
        else:
            table(
                [
                    {
                        "Output": item["name"],
                        "Origin columns": ", ".join(
                            f"{origin}.{field}" for origin, field in item["lineage"]
                        ),
                    }
                    for item in result["columns"]
                ],
                label="Lineage from input columns to output aliases",
            )
            if result["uses"]:
                st.markdown("**Authorized column operations**")
                table(result["uses"], columns=["Table", "Column", "Operation"])


def longest_backtick_run(value: str) -> int:
    return max((len(run) for run in re.findall(r"`+", value)), default=0)


def render(source: str, _identity: dict) -> None:
    heading("SQL Workspace", "Validate and run read-only SQL through both enforcement stages.")
    schema = metadata(f"/sources/{source}/schema")
    by_table = {
        item["name"]: {column["name"] for column in item["columns"]} for item in schema["tables"]
    }
    worked = {"payer_name", "account_id"} <= by_table.get("transactions", set()) and {
        "id",
        "balance",
    } <= by_table.get("accounts", set())
    public = {"id", "channel"} <= by_table.get("transactions", set())
    state_key = f"sql-{source}"
    saved: dict[str, Any] | None = st.session_state.get("query_result")
    if saved and (
        saved["source"] != source
        or not compatible(api(f"/sources/{source}/health"), saved["result"])
    ):
        clear_result()
        saved = None
        st.warning("The source, policy or catalogue changed. Run the query again to release rows.")

    with st.container(border=True):
        schema_browser(source, schema)
        with st.container(horizontal=True):
            if worked:
                st.button(
                    "Worked example",
                    key="preset_worked",
                    on_click=load_preset,
                    args=(source, WORKED_SQL),
                    help="Role-specific payer name and balance",
                )
            if public:
                st.button(
                    "Public columns",
                    key="preset_public",
                    on_click=load_preset,
                    args=(source, PUBLIC_SQL),
                    help="Transaction references and channels",
                )
            if saved and saved["result"]["rows"] is not None:
                st.button("Edit SQL", on_click=clear_result, icon=":material/edit:")
        locked = saved is not None and saved["result"]["rows"] is not None
        with st.container(key="sql-editor"):
            sql = st.text_area(
                "Read-only SQL",
                value=WORKED_SQL if worked else "",
                key=state_key,
                height=166,
                max_chars=8192,
                disabled=locked,
                on_change=clear_result,
            )
        operation = None
        with st.container(horizontal=True):
            for label, action, icon in (
                ("Validate", "validate", "rule"),
                ("Explain", "explain", "account_tree"),
                ("Run query", "run", "play_arrow"),
            ):
                if st.button(
                    label,
                    type="primary" if action == "run" else "secondary",
                    icon=f":material/{icon}:",
                    disabled=not (sql or "").strip(),
                ):
                    operation = action
    if operation:
        clear_result()
        try:
            with st.spinner("Checking policy and recording the decision…"):
                result = api(f"/query/{operation}", "POST", body={"source": source, "sql": sql})
        except Error as error:
            if error.status == 401:
                raise
            st.badge("Release Guard · Withheld", color="red")
            notify(error)
            return
        st.session_state.query_result = {"source": source, "result": result, "operation": operation}
        st.rerun()
    if saved:
        show_result(saved)
    else:
        st.caption("Validate and Explain record a policy decision without running the query.")
