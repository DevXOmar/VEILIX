from collections import defaultdict
from html import escape
from typing import Any

import networkx as nx
import plotly.graph_objects as go
import streamlit as st
import streamlit_shadcn_ui as ui

from veilix.console.components import heading, metrics, table
from veilix.console.session import api, invalidate
from veilix.console.theme import COLORS, plot
from veilix.domain import Tag

PAGE_SIZE = 12
EDGE_STYLES = {
    "foreign_key": ("Foreign key", "#8193b4", "dot"),
    "correspondence": ("Row correspondence", "#58cbbb", "solid"),
    "compatible_overlap": ("Value overlap", "#f6bb7b", "dash"),
}


def catalogue(source: str, identity: dict) -> None:
    heading(
        "Sensitivity Catalogue", "Inspect classifications, evidence and review status by column."
    )
    endpoint = f"/sources/{source}/catalogue"
    summary = api(endpoint, limit=1)
    metrics(
        [
            ("Source columns", summary["source_total"], source),
            (
                "Unknown columns",
                summary["tag_assignments"].get("UNKNOWN", 0),
                "Restricted by policy",
            ),
            ("Review flagged", summary["review_flagged"], "Detector or restrictive review flag"),
            ("Catalogue revision", f"r{summary['revision']}", "Active classification snapshot"),
        ]
    )
    with st.container(border=True):
        with st.container(horizontal=True, vertical_alignment="bottom"):
            search = st.text_input("Find a table or column", icon=":material/search:", width=245)
            tag = st.selectbox("Classification", ("All", *Tag), width=205)
            by_table = st.selectbox("Table", ["All tables", *summary["tables"]], width=170)
            review = st.selectbox("Review status", ["Any", "Flagged", "Unflagged"], width=150)
        filters = (source, search, tag, by_table, review, summary["revision"])
        if st.session_state.get("catalogue_filters") != filters:
            st.session_state.catalogue_page = 0
            st.session_state.catalogue_filters = filters
        cursor = st.session_state.catalogue_page
        params: dict[str, Any] = {
            "search": search or "",
            "limit": PAGE_SIZE,
            "offset": cursor * PAGE_SIZE,
        }
        if tag != "All":
            params["tag"] = tag
        if by_table != "All tables":
            params["table"] = by_table
        if review != "Any":
            params["review"] = review == "Flagged"
        result = api(endpoint, **params)
        total = result["total"]
        records = result["columns"]
        if not records:
            st.info("No columns match these filters.")
            return
        with st.container(horizontal=True, vertical_alignment="center"):
            for increment, label, disabled in (
                (-1, "Previous", cursor == 0),
                (1, "Next", (cursor + 1) * PAGE_SIZE >= total),
            ):
                if st.button(label, disabled=disabled, key=f"catalogue_{label}"):
                    st.session_state.catalogue_page += increment
                    st.rerun()
            st.caption(f"Page {cursor + 1:,} · {total:,} matching columns")
        table(
            [
                {
                    "Table": row["table"],
                    "Column": row["column"],
                    "Tags": ", ".join(row["tags"]),
                    "Confidence": f"{row['confidence']:.0%}",
                    "Review": "Flagged" if row["review"] else "Unflagged",
                }
                for row in records
            ],
            height=340,
            label="Classified columns grouped by table",
        )

    with st.container(border=True):
        st.subheader("Classification evidence", anchor=False)
        item = records[
            st.selectbox(
                "Inspect evidence",
                range(len(records)),
                format_func=lambda i: f"{records[i]['table']}.{records[i]['column']}",
                key=f"catalogue_selection_{source}_{cursor}",
            )
        ]
        ui.badges([{"text": tag, "variant": "outline"} for tag in item["tags"]])
        st.caption(
            f"{item['kind']} · Confidence {item['confidence']:.0%} · "
            f"{item['sample_size']:,} sampled rows"
        )
        detector = result.get("context")
        if detector and detector["mode"] == "hybrid":
            st.caption(f"Contextual threshold {detector['threshold']:.0%}")
        if item.get("rule_tags") is not None:
            st.caption("Deterministic tags: " + ", ".join(item["rule_tags"]))
        if item["evidence"]:
            table(
                [
                    {"Detector": e["rule"], "Matches": e["count"], "Observations": e["total"]}
                    for e in item["evidence"]
                ],
                label="Classifier rules and aggregate evidence",
            )
        else:
            st.caption("The detector recorded no positive evidence for this column.")
        if item["provenance"]:
            st.markdown("**Sensitivity origin**")
            for origin in item["provenance"]:
                st.text(origin)
        if "catalogue:manage" in identity["permissions"]:
            with st.form("restrict_classification", border=False):
                restriction = st.selectbox("Add restriction", (Tag.UNKNOWN, Tag.PII, Tag.FINANCIAL))
                if st.form_submit_button("Record review"):
                    saved = api(
                        f"{endpoint}/review",
                        "POST",
                        body={
                            "expected_revision": result["revision"],
                            "table": item["table"],
                            "column": item["column"],
                            "tag": restriction,
                        },
                    )
                    invalidate()
                    st.session_state.catalogue_message = (
                        f"Review recorded in revision {saved['revision']}."
                    )
                    st.rerun()
        if message := st.session_state.pop("catalogue_message", None):
            st.success(message)


def graph(source: str, _identity: dict) -> None:
    heading(
        "Sensitivity Graph", "Trace the evidence that connects source columns and propagates tags."
    )
    data = api(f"/sources/{source}/graph")
    nodes = data["nodes"]
    if not nodes:
        st.info("No relationships are available for this source.")
        return
    info = data.get("classifications", {})
    with st.container(horizontal=True, vertical_alignment="bottom"):
        search = st.text_input("Find a graph column", icon=":material/search:")
        candidates = [node for node in nodes if (search or "").casefold() in node.casefold()]
        if not candidates:
            st.info("No columns match this search.")
            return
        suggested = "transactions.payer_name"
        default = suggested if suggested in candidates else candidates[0]
        focus = st.selectbox(
            "Focus column", ["All columns", *candidates], index=candidates.index(default) + 1
        )
        kinds = st.multiselect(
            "Relationship types",
            tuple(EDGE_STYLES),
            default=list(EDGE_STYLES),
            format_func=lambda k: EDGE_STYLES[k][0],
        )
    network = nx.DiGraph()
    network.add_nodes_from(nodes)
    edges = [edge for edge in data["edges"] if edge["kind"] in kinds]
    network.add_edges_from((edge["from"], edge["to"]) for edge in edges)
    if focus != "All columns":
        # Include two steps of incoming and outgoing evidence around the focus.
        selected = {focus}
        for graph_view in (network, network.reverse(copy=False)):
            selected.update(nx.single_source_shortest_path_length(graph_view, focus, cutoff=2))
    else:
        selected = set(candidates)
    bounded = sorted(selected, key=lambda node: (node != focus, node))[:54]
    edges = [edge for edge in edges if edge["from"] in bounded and edge["to"] in bounded][:100]
    groups = defaultdict(list)
    for node in sorted(bounded):
        groups[node.rsplit(".", 1)[0]].append(node)
    positions = {
        node: (group, -row)
        for group, members in enumerate(groups.values())
        for row, node in enumerate(members)
    }
    figure = go.Figure()
    for kind, (label, color, dash) in EDGE_STYLES.items():
        xs, ys = [], []
        for edge in edges:
            if edge["kind"] == kind:
                start, end = positions[edge["from"]], positions[edge["to"]]
                xs.extend([start[0], end[0], None])
                ys.extend([start[1], end[1], None])
        if xs:
            figure.add_trace(
                go.Scatter(
                    x=xs,
                    y=ys,
                    mode="lines",
                    name=label,
                    line={"color": color, "dash": dash, "width": 2},
                    hoverinfo="skip",
                )
            )
    for edge in edges[:12]:
        if focus == "All columns" or edge["kind"] == "foreign_key":
            continue
        origin, target = positions[edge["from"]], positions[edge["to"]]
        # Mark the direction on the line, clear of both nodes and their labels.
        figure.add_annotation(
            x=origin[0] + (target[0] - origin[0]) * 0.63,
            y=origin[1] + (target[1] - origin[1]) * 0.63,
            ax=origin[0] + (target[0] - origin[0]) * 0.47,
            ay=origin[1] + (target[1] - origin[1]) * 0.47,
            xref="x",
            yref="y",
            axref="x",
            ayref="y",
            text="",
            arrowhead=2,
            arrowcolor=EDGE_STYLES[edge["kind"]][1],
        )
    figure.add_trace(
        go.Scatter(
            x=[point[0] for point in positions.values()],
            y=[point[1] for point in positions.values()],
            mode="markers+text" if len(bounded) <= 18 else "markers",
            text=[escape(node.rsplit(".", 1)[-1]) for node in positions],
            textposition="top center",
            hovertext=[
                f"{escape(node)} · {', '.join(info.get(node, {}).get('tags', ['Unclassified']))}"
                for node in positions
            ],
            hoverinfo="text",
            showlegend=False,
            marker={
                "size": [16 if node == focus else 10 for node in positions],
                "color": [
                    next(
                        (
                            COLORS[tag]
                            for tag in info.get(node, {}).get("tags", [])
                            if tag in COLORS
                        ),
                        "#8193b4",
                    )
                    for node in positions
                ],
            },
        )
    )
    figure.update_xaxes(
        tickvals=list(range(len(groups))),
        ticktext=[escape(group) for group in groups],
        showgrid=False,
        range=[-0.45, max(0.45, len(groups) - 0.55)],
    )
    figure.update_yaxes(visible=False, range=[-max(map(len, groups.values())) + 0.5, 0.85])
    with st.container(border=True):
        st.caption(f"{len(bounded)} columns · {len(edges)} visible edges · grouped by table")
        plot(
            figure,
            f"Relationships grouped by table around {focus}. Details are listed below.",
            height=330,
            zoom=True,
        )
        with st.container(horizontal=True):
            for tag, color in (
                (Tag.PII, "red"),
                (Tag.FINANCIAL, "violet"),
                (Tag.PUBLIC, "green"),
                (Tag.UNKNOWN, "orange"),
            ):
                st.badge(tag, color=color)
    focused = info.get(focus, {})
    if focused.get("provenance"):
        with st.container(border=True):
            st.subheader("Propagation path", anchor=False)
            st.text(
                " → ".join([*(origin.split(".", 2)[-1] for origin in focused["provenance"]), focus])
            )
            st.caption(
                f"Inherited {', '.join(focused['tags'])} · Confidence {focused['confidence']:.0%}"
            )
    with st.expander("Relationship evidence", expanded=True):
        if edges:
            table(
                [
                    {
                        "Origin": edge["from"],
                        "Target": edge["to"],
                        "Evidence": EDGE_STYLES[edge["kind"]][0],
                        "Distinct overlaps": edge.get("support")
                        if edge["kind"] != "foreign_key"
                        else None,
                        "Correlated rows": edge.get("matched_rows")
                        if edge["kind"] != "foreign_key"
                        else None,
                        "Containment": f"{edge['containment']:.0%}"
                        if edge.get("containment") is not None
                        else None,
                    }
                    for edge in edges
                ],
                label="Relationship origins and aggregate evidence",
            )
        else:
            st.caption("No relationship edges match the current focus and filters.")
