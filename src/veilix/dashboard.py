import json
from collections.abc import Callable

import networkx as nx
import pandas as pd
import plotly.express as px
import plotly.graph_objects as go
import streamlit as st

from veilix.client import csv_export, request
from veilix.domain import Error

DEMO_SQL = """SELECT t.payer_name AS client, a.balance
FROM transactions t
JOIN accounts a ON t.account_id = a.id;"""

PAGES = (
    "Overview",
    "SQL Workspace",
    "Sensitivity Catalogue",
    "Sensitivity Graph",
    "Policy Studio",
    "Audit Explorer",
    "BankBench and Validation",
    "System Settings",
)

CSS = """
<style>
[data-testid="stAppViewContainer"] {background:#101722;}
[data-testid="stSidebar"] {background:#141e2b;border-right:1px solid #2a3a4b;}
[data-testid="stSidebar"] [data-testid="stMarkdownContainer"] h2 {letter-spacing:.15em;}
[data-testid="stMainBlockContainer"] {padding-top:2.7rem; max-width:85rem;}
h1 {letter-spacing:-.045em;}
[data-testid="stMetric"] {border-bottom:1px solid #334759;padding-bottom:.6rem;}
[data-testid="stMetricValue"] {font-variant-numeric:tabular-nums;}
[data-testid="stTextArea"] textarea {font-family:ui-monospace,monospace;line-height:1.55;}
[data-testid="stCaptionContainer"] {color:#b6c6d7;}
@media(max-width:650px){
    [data-testid="stMainBlockContainer"] {padding-top:3.1rem;padding-left:1rem;padding-right:1rem;}
}
</style>
"""


def api(path: str, method: str = "GET", *, body: dict | None = None, params: dict | None = None):
    return request(method, path, token=st.session_state.get("token"), payload=body, params=params)


def heading(title: str, description: str) -> None:
    st.title(title)
    st.caption(description)


def notice(error: Error) -> None:
    copy = {
        "invalid_credentials": "Sign-in failed. Check your account and password.",
        "permission_denied": "Your identity does not have permission for this operation.",
        "catalogue_required": "Run discovery from System Settings with an authorized account.",
        "schema_drift": "The source schema changed. Run discovery before querying again.",
        "filter_denied": "The active policy prohibits filtering on this column.",
        "project_denied": "The active policy prohibits projecting this column.",
        "audit_unavailable": "The audit ledger could not record this operation.",
    }
    st.error(copy.get(error.code, error.code.replace("_", " ").capitalize()))


def chart(counts: dict, label: str) -> None:
    if not counts:
        st.info("No recorded activity in this view.")
        return
    figure = px.bar(x=list(counts), y=list(counts.values()), labels={"x": label, "y": "Count"})
    figure.update_traces(marker_color="#66d7c4")
    figure.update_layout(height=250, margin=dict(t=10, r=12, b=20, l=10))
    st.plotly_chart(figure, width="stretch")


def overview(_source: str, identity: dict) -> None:
    heading("Overview", "Source coverage, discovery and policy activity for your session.")
    data = api("/stats")
    for column, label, value in zip(
        st.columns(3),
        ("Accessible sources", "Catalogued tables", "Recent decisions"),
        (data["sources"], data["catalogued_tables"], sum(data["recent_decisions"].values())),
        strict=True,
    ):
        column.metric(label, value)
    left, right = st.columns(2)
    with left:
        st.subheader("Sensitivity")
        chart(data["classifications"], "Classification")
    with right:
        st.subheader("Applied masking")
        chart(data["recent_masking"], "Action")
    st.subheader("Recent events")
    events = data["recent_events"]
    if events:
        st.dataframe(
            pd.DataFrame(events)[["timestamp", "operation", "decision", "reason"]], hide_index=True
        )
    else:
        st.info("Run or validate a query to record activity.")
    if "audit:read" in identity["permissions"] and st.button("Verify audit integrity"):
        result = api("/audit/verify")
        st.success(f"Verified through event {result['sequence']}.")


def workspace(source: str, _identity: dict) -> None:
    heading(
        "SQL Workspace",
        "Inspect policy decisions before running a query against the selected source.",
    )
    with st.expander("Schema browser"):
        schema = api(f"/sources/{source}/schema")
        for table in schema["tables"]:
            st.markdown(f"**{table['name']}**")
            st.code(
                ", ".join(f"{c['name']} {c['declared_type']}" for c in table["columns"]),
                language=None,
            )
    sql = st.text_area("Read-only SQL", value=DEMO_SQL, height=164, max_chars=8192)
    choice = None
    for column, (label, action) in zip(
        st.columns(3),
        (("Validate", "validate"), ("Explain", "explain"), ("Run query", "run")),
        strict=True,
    ):
        if column.button(
            label, type="primary" if action == "run" else "secondary", width="stretch"
        ):
            choice = action
    if choice:
        st.session_state.pop("query_output", None)
        with st.spinner("Checking policy and auditing request…"):
            result = api(f"/query/{choice}", "POST", body={"source": source, "sql": sql})
        st.session_state.query_output = (source, sql, result)
    saved = st.session_state.get("query_output")
    if not saved or saved[:2] != (source, sql):
        return
    result = saved[2]
    st.success(f"Authorized · Policy {result['policy_version']} · {result['latency_ms']:.1f} ms")
    st.dataframe(pd.DataFrame(result["columns"]), hide_index=True)
    if result["uses"]:
        with st.expander("Column lineage and authorized operations"):
            st.dataframe(
                pd.DataFrame(result["uses"], columns=["Table", "Column", "Operation"]),
                hide_index=True,
            )
    rows = result["rows"]
    if rows is not None:
        labels = [column["name"] for column in result["columns"]]
        st.subheader("Released rows")
        if rows:
            st.dataframe(pd.DataFrame(rows, columns=labels), hide_index=True)
            st.download_button(
                "Download authorized CSV", csv_export(labels, rows), "veilix-result.csv", "text/csv"
            )
        else:
            st.info("The query returned no rows within your scope.")


def catalogue(source: str, identity: dict) -> None:
    heading("Sensitivity Catalogue", "Classification evidence by source column.")
    search = st.text_input("Find a table or column")
    selected_tag = st.selectbox(
        "Classification", ("All", "PII_HIGH", "FINANCIAL_CONFIDENTIAL", "PUBLIC", "UNKNOWN")
    )
    page = st.number_input("Page", min_value=1, step=1)
    result = api(
        f"/sources/{source}/catalogue", params={"search": search, "offset": (page - 1) * 100}
    )
    records = [
        item for item in result["columns"] if selected_tag == "All" or selected_tag in item["tags"]
    ]
    st.caption(
        f"Catalogue revision {result['revision']} · {result['total']} matching columns across pages"
    )
    if not records:
        st.info("No columns match these filters on this page.")
        return
    table = pd.DataFrame(records).drop(columns="evidence")
    table["tags"] = table["tags"].map(", ".join)
    st.dataframe(table, hide_index=True)
    coordinate = st.selectbox(
        "Inspect evidence", [f"{item['table']}.{item['column']}" for item in records]
    )
    item = records[[f"{item['table']}.{item['column']}" for item in records].index(coordinate)]
    if item["evidence"]:
        st.dataframe(pd.DataFrame(item["evidence"]), hide_index=True)
    else:
        st.info(
            "Discovery found insufficient evidence. Query policy treats this column as restricted."
        )

    if "catalogue:manage" in identity["permissions"]:
        with st.expander("Restrict a classification"):
            tag = st.selectbox("Add restriction", ("UNKNOWN", "PII_HIGH", "FINANCIAL_CONFIDENTIAL"))
            if st.button("Record review"):
                reviewed = api(
                    f"/sources/{source}/catalogue/review",
                    "POST",
                    body={
                        "expected_revision": result["revision"],
                        "table": item["table"],
                        "column": item["column"],
                        "tag": tag,
                    },
                )
                st.success(f"Recorded restricted review in revision {reviewed['revision']}.")


def graph(source: str, _identity: dict) -> None:
    heading("Sensitivity Graph", "Verified relationships from schema and discovery evidence.")
    data = api(f"/sources/{source}/graph")
    graph_data = nx.DiGraph()
    graph_data.add_nodes_from(data["nodes"])
    graph_data.add_edges_from((edge["from"], edge["to"]) for edge in data["edges"])
    if not graph_data:
        st.info("This source has no visible relationships.")
        return
    focus = st.selectbox("Focus column", ["All columns", *sorted(graph_data)])
    selected = [
        edge
        for edge in data["edges"]
        if focus == "All columns" or focus in {edge["from"], edge["to"]}
    ]
    if focus != "All columns":
        nodes = {focus, *(edge[side] for edge in selected for side in ("from", "to"))}
        graph_data = graph_data.subgraph(nodes)
    positions = nx.circular_layout(graph_data)
    sensitive_nodes = {
        edge[side] for edge in selected if edge["kind"] != "foreign_key" for side in ("from", "to")
    }
    figure = go.Figure()
    for is_copy, label, color in (
        (False, "Foreign keys", "#50728a"),
        (True, "Sensitivity evidence", "#66d7c4"),
    ):
        xs, ys = [], []
        for edge in selected:
            if (edge["kind"] != "foreign_key") != is_copy:
                continue
            start, end = edge["from"], edge["to"]
            xs.extend([positions[start][0], positions[end][0], None])
            ys.extend([positions[start][1], positions[end][1], None])
        if xs:
            figure.add_trace(
                go.Scatter(
                    x=xs,
                    y=ys,
                    mode="lines",
                    line={"color": color, "width": 2},
                    name=label,
                    hoverinfo="skip",
                )
            )
    figure.add_trace(
        go.Scatter(
            x=[position[0] for position in positions.values()],
            y=[position[1] for position in positions.values()],
            text=[
                node if node in sensitive_nodes or focus != "All columns" else ""
                for node in positions
            ],
            hovertext=list(positions),
            mode="markers+text",
            textposition="top center",
            marker={
                "size": 12,
                "color": ["#66d7c4" if n in sensitive_nodes else "#6e94ad" for n in positions],
            },
            hoverinfo="text",
            cliponaxis=False,
            showlegend=False,
        )
    )
    figure.update_layout(
        height=430,
        showlegend=True,
        margin=dict(t=20, b=15, l=15, r=15),
        xaxis={"visible": False, "range": [-1.35, 1.35]},
        yaxis={"visible": False, "range": [-1.2, 1.2]},
    )
    st.plotly_chart(figure, width="stretch")
    st.dataframe(pd.DataFrame(selected), hide_index=True)


def policy(source: str, identity: dict) -> None:
    heading("Policy Studio", "Preview disclosure and computation permissions independently.")
    active = api("/policies")
    st.metric("Active version", active["version"])
    coordinate = st.text_input("Column to preview", "accounts.balance")
    if "." in coordinate:
        table, column = coordinate.split(".", 1)
        if st.button("Preview permissions"):
            simulated = "policy:manage" in identity["permissions"]
            preview = api(
                "/policies/explain",
                params={"source": source, "table": table, "column": column, "matrix": simulated},
            )
            if simulated:
                st.caption("Role matrix for an authorized audit-case scenario.")
                st.dataframe(pd.DataFrame(preview["roles"]), hide_index=True)
            else:
                st.json(preview)
    if "policy:manage" in identity["permissions"]:
        st.write("Recent versions", api("/policies/history"))
        with st.expander("Edit policy overrides"):
            rules = st.text_area("Rules (JSON)", json.dumps(active["overrides"], indent=2))
            if st.button("Save new policy version"):
                try:
                    update = json.loads(rules)
                except json.JSONDecodeError:
                    st.error("Enter a valid JSON array of policy rules.")
                else:
                    saved = api(
                        "/policies",
                        "PUT",
                        body={"expected_version": active["version"], "overrides": update},
                    )
                    st.success(f"Saved policy version {saved['version']}.")


def audit(_source: str, identity: dict) -> None:
    heading("Audit Explorer", "Review sanitized decisions and verify the tamper-evident chain.")
    if "audit:read" not in identity["permissions"]:
        st.info("This account does not have audit access.")
        return
    decision = st.selectbox("Decision", ("All", "ALLOW", "DENY", "FAIL"))
    events = api("/audit", params=None if decision == "All" else {"decision": decision})["events"]
    if st.button("Verify chain", type="primary"):
        checkpoint = api("/audit/verify")
        st.success(f"Verified through event {checkpoint['sequence']}.")
        st.json(checkpoint)
    if events:
        st.dataframe(
            pd.DataFrame(events)[
                ["sequence", "timestamp", "principal", "operation", "decision", "reason"]
            ],
            hide_index=True,
        )
        selection = st.selectbox(
            "Inspect event", range(len(events)), format_func=lambda i: str(events[i]["sequence"])
        )
        st.json(events[selection])
    else:
        st.info("No events match the selected decision.")


def benchmark(source: str, identity: dict) -> None:
    heading("BankBench and Validation", "Recorded discovery timings for configured sources.")
    data = api("/bankbench")
    if data["available"]:
        st.subheader("Installed editions")
        st.dataframe(
            pd.DataFrame(
                {
                    "Edition": edition["edition"],
                    "Tables": edition["tables"],
                    "Transactions": edition["counts"]["transactions"],
                    "Total rows": edition["rows"],
                }
                for edition in data["editions"]
            ),
            hide_index=True,
        )
    else:
        st.info("BankBench is not installed on this gateway.")
    st.subheader("Discovery timings")
    if "benchmark:run" in identity["permissions"] and st.button(
        "Measure discovery", type="primary"
    ):
        with st.spinner("Profiling the source three times…"):
            api("/benchmarks", "POST", body={"source": source, "repetitions": 3})
    results = api("/benchmarks")
    if results:
        st.dataframe(pd.DataFrame(results), hide_index=True)
    else:
        st.info("No benchmark runs are available for your sources.")


def settings(source: str, identity: dict) -> None:
    heading("System Settings", "Source connectivity, schema drift and catalogue refresh.")
    st.json(api(f"/sources/{source}/health"))
    if "catalogue:manage" in identity["permissions"] and st.button("Run discovery", type="primary"):
        with st.spinner("Inspecting schema and bounded samples…"):
            result = api(f"/sources/{source}/discover", "POST", body={})
        st.success(f"Catalogue revision {result['revision']} recorded.")


def sign_in() -> None:
    heading("VEILIX", "Sign in to the banking privacy gateway.")
    with st.form("sign_in", clear_on_submit=True):
        username = st.text_input("Username", max_chars=64)
        password = st.text_input("Password", type="password", max_chars=256)
        if st.form_submit_button("Sign in", type="primary"):
            token = request(
                "POST", "/auth/login", payload={"username": username, "password": password}
            )
            st.session_state.clear()
            st.session_state.token = token["access_token"]
            st.rerun()


def main() -> None:
    st.set_page_config(page_title="VEILIX", layout="wide")
    st.html(CSS)
    try:
        if "token" not in st.session_state:
            sign_in()
            return
        identity = api("/auth/me")
        with st.sidebar:
            st.subheader("VEILIX")
            st.caption(f"{identity['username']} · {identity['role']}")
            if st.button("Switch account"):
                try:
                    api("/auth/logout", "POST", body={})
                finally:
                    st.session_state.clear()
                st.rerun()
            available = api("/sources")
            if not available:
                st.info("Your identity has no configured sources.")
                return
            source = st.selectbox("Source", [item["id"] for item in available])
            page = st.radio("Navigation", PAGES)
        handlers: tuple[Callable[[str, dict], None], ...] = (
            overview,
            workspace,
            catalogue,
            graph,
            policy,
            audit,
            benchmark,
            settings,
        )
        handlers[PAGES.index(page)](source, identity)
    except Error as error:
        if error.status == 401:
            st.session_state.clear()
        notice(error)


if __name__ == "__main__":
    main()
