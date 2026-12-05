"""Shared chart styling and semantic colors for the privacy console."""

import plotly.graph_objects as go
import streamlit as st

COLORS = {
    "ALLOW": "#53cbb1",
    "DENY": "#f88495",
    "FAIL": "#f7b970",
    "REDACT": "#f7b970",
    "PARTIAL_MASK": "#8baeff",
    "HASH": "#ad9aff",
    "PII_HIGH": "#f88495",
    "FINANCIAL_CONFIDENTIAL": "#ad9aff",
    "UNKNOWN": "#f7b970",
    "PUBLIC": "#53cbb1",
}
MUTED = "#aab5cb"
INDIGO = "#a89aff"

CSS = """
<style>
.st-key-brand [data-testid="stHeading"] {letter-spacing: .18em;}
.st-key-nav-rail button {justify-content: flex-start; text-align: left;}
.st-key-nav-rail button > div {justify-content: flex-start;}
.st-key-nav-rail {padding: .6rem; border: 1px solid #293248; border-radius: 18px;
    background: rgba(23, 30, 47, .76); box-shadow: 0 12px 30px #0a101842;}
.st-key-sql-editor textarea {font-family: ui-monospace, SFMono-Regular, Menlo, monospace;
    line-height: 1.6; tab-size: 4;}
.st-key-sql-editor textarea:disabled {opacity: 1; -webkit-text-fill-color: #b9c3da;}
.st-key-overview-hero, .st-key-release-hero, .st-key-signin {
    background: linear-gradient(115deg, #1c2339, #161c2d 75%);
    border-radius: 18px; padding: clamp(1rem, 2.2vw, 1.8rem);}
.st-key-signin {margin-top: clamp(1rem, 5vh, 3rem);}
.st-key-dashboard button:focus-visible, .st-key-signin button:focus-visible,
.st-key-nav-rail button:focus-visible {outline: 2px solid #c3b8ff; outline-offset: 2px;}
.st-key-dashboard h1 {font-size: clamp(1.85rem, 3.2vw, 2.45rem); letter-spacing: -.035em;}
.st-key-dashboard h2 {font-size: 1.25rem; letter-spacing: -.015em;}
.st-key-dashboard [data-testid="stMetricValue"] {font-variant-numeric: tabular-nums;}
@media (prefers-reduced-motion: reduce) {
    .st-key-dashboard *, .st-key-nav-rail * {scroll-behavior: auto !important;}
}
</style>
"""


def plot(figure: go.Figure, label: str, *, height: int = 235, zoom: bool = False) -> None:
    figure.update_layout(
        template="plotly_dark",
        paper_bgcolor="rgba(0,0,0,0)",
        plot_bgcolor="rgba(0,0,0,0)",
        font={"family": "system-ui, sans-serif", "color": MUTED, "size": 12},
        hoverlabel={"bgcolor": "#202940", "bordercolor": "#41506c", "font_color": "#f4f6ff"},
        margin={"l": 12, "r": 12, "t": 12, "b": 12},
        legend={"orientation": "h", "y": -0.13},
    )
    figure.update_xaxes(gridcolor="#293248", automargin=True)
    figure.update_yaxes(gridcolor="#293248", automargin=True)
    st.plotly_chart(
        figure,
        height=height,
        theme=None,
        alt=label,
        config={"displayModeBar": zoom, "displaylogo": False, "scrollZoom": zoom},
    )
