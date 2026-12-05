from collections import Counter
from datetime import datetime

import plotly.graph_objects as go
import streamlit as st

from veilix.console.components import event_rows, heading, metrics, table
from veilix.console.session import metadata, navigate
from veilix.console.theme import COLORS, INDIGO, plot
from veilix.domain import Error


def distribution(counts: dict, title: str, *, donut: bool = False) -> None:
    if not counts:
        st.caption("No recorded data in this scope.")
        return
    colors = [COLORS.get(label, INDIGO) for label in counts]
    if donut:
        trace = go.Pie(
            labels=list(counts),
            values=list(counts.values()),
            hole=0.73,
            marker={"colors": colors},
            sort=False,
            textinfo="none",
            hovertemplate="%{label}: %{value}<extra></extra>",
        )
    else:
        trace = go.Bar(
            x=list(counts.values()),
            y=list(counts),
            orientation="h",
            marker_color=colors,
            text=list(counts.values()),
            textposition="auto",
            hovertemplate="%{y}: %{x}<extra></extra>",
        )
    figure = go.Figure(trace)
    if donut:
        figure.add_annotation(text=f"{sum(counts.values()):,}<br>tags", showarrow=False)
    else:
        figure.update_xaxes(dtick=1 if max(counts.values()) < 10 else None)
    plot(
        figure,
        f"{title}. " + ", ".join(f"{key} {value}" for key, value in counts.items()),
        height=220,
    )


def render(source: str, identity: dict) -> None:
    with st.container(key="overview-hero", border=True):
        intro, release_panel = st.columns([1.6, 1], vertical_alignment="center")
        with intro:
            heading("Overview", "Monitor classification coverage and recent gateway decisions.")
            with st.container(horizontal=True):
                st.button(
                    "Open SQL Workspace",
                    type="primary",
                    icon=":material/terminal:",
                    on_click=navigate,
                    args=("SQL Workspace",),
                )
                st.button(
                    "Inspect catalogue",
                    icon=":material/inventory_2:",
                    on_click=navigate,
                    args=("Sensitivity Catalogue",),
                )
        with release_panel:
            release = metadata("/bankbench", ttl=120).get("published")
            if release is not None:
                st.subheader(f"{release['records']:,} published BankBench records", anchor=False)
                st.caption(
                    f"{release['configs']} configurations · "
                    f"{release['parquet_files']} Parquet files · "
                    "pinned release inventory"
                )
                st.button(
                    "Explore BankBench",
                    icon=":material/science:",
                    on_click=navigate,
                    args=("BankBench and Validation",),
                )
    stats = metadata("/stats", ttl=8)
    runtime = metadata("/runtime", ttl=8)
    health = None
    try:
        health = metadata(f"/sources/{source}/health", ttl=8)
    except Error as error:
        if error.status == 401:
            raise
        st.warning("The selected source is currently unavailable.")
    activity = stats["activity"]
    metrics(
        [
            ("Source health", "Online" if health else "Offline", source),
            (
                "Catalogue coverage",
                stats["catalogued_columns"],
                f"{stats['catalogued_tables']} tables across {stats['catalogued_sources']} sources",
            ),
            ("Active policy", f"v{runtime['policy_version']}", "Gateway policy"),
            ("Visible events", len(activity), "Latest 100 permitted audit events"),
        ]
    )
    if health and health["catalogue_state"] != "current":
        st.warning(f"Discovery is {health['catalogue_state']} for the selected source.")
    elif health:
        st.caption(
            f"Selected source · Catalogue r{health['catalogue_revision']} · "
            f"{health['unknown_columns']:,} columns tagged UNKNOWN"
        )

    left, right = st.columns(2)
    with left, st.container(border=True):
        st.subheader("Sensitivity distribution", anchor=False)
        st.caption(
            "Tag assignments across accessible catalogues. A column can carry multiple tags."
        )
        distribution(stats["classifications"], "Classification assignments", donut=True)
    with right, st.container(border=True):
        st.subheader("Release actions", anchor=False)
        st.caption("Actions per projected column on authorized runs in the visible event window.")
        distribution(stats["recent_masking"], "Masking actions per projection")

    with st.container(border=True):
        st.subheader("Recent gateway activity", anchor=False)
        scope = "Ledger-wide view" if "audit:read" in identity["permissions"] else "Your identity"
        st.caption(f"{scope} · newest 100 permitted events · UTC")
        if activity:
            with st.container(horizontal=True):
                for decision, count in sorted(stats["recent_decisions"].items()):
                    st.badge(
                        f"{decision}  {count:,}",
                        color={
                            "ALLOW": "green",
                            "FAIL": "orange",
                            "DENY": "red",
                        }[decision],
                    )
            daily = Counter(
                (datetime.fromisoformat(event["timestamp"]).date(), event["decision"])
                for event in activity
                if event["operation"] in {"run", "explain", "validate"}
            )
            days = sorted({day for day, _ in daily})
            if len(days) > 1:
                figure = go.Figure(
                    [
                        go.Scatter(
                            x=days,
                            y=[daily[day, decision] for day in days],
                            name=decision,
                            line_color=COLORS[decision],
                            mode="lines+markers",
                        )
                        for decision in ("ALLOW", "DENY", "FAIL")
                        if any(key[1] == decision for key in daily)
                    ]
                )
                plot(figure, "Query attempts per UTC day within the visible audit window.")
            table(event_rows(stats["recent_events"]), height=290, label="Most recent audit events")
        else:
            st.caption("Validate or run a query to record activity.")
