from collections.abc import Iterable
from datetime import datetime
from typing import Any

import pandas as pd
import streamlit as st

from veilix.console.session import api


def heading(title: str, description: str) -> None:
    st.title(title)
    st.caption(description)


def metrics(items: Iterable[tuple[str, Any, str]]) -> None:
    items = tuple(items)
    grid = st.grid(len(items), min_column_width=158, gap="small")
    for label, value, note in items:
        with grid.cell(), st.container(border=True, height="stretch", gap=None):
            st.metric(label, f"{value:,}" if isinstance(value, int) else value)
            st.caption(note)


def table(records, *, columns=None, height="auto", label="Records") -> None:
    frame = pd.DataFrame(records, columns=columns)
    st.dataframe(frame, hide_index=True, height=height, alt=label)


def readable_time(value: str | None) -> str:
    if value:
        try:
            return datetime.fromisoformat(value).strftime("%d %b %Y, %H:%M:%S UTC")
        except ValueError:
            pass
    return "Unavailable"


def event_rows(events: list[dict]) -> list[dict]:
    return [
        {
            "Sequence": event["sequence"],
            "Time (UTC)": readable_time(event["timestamp"]).removesuffix(" UTC"),
            "Operation": event["operation"].replace("_", " ").capitalize(),
            "Decision": event["decision"],
            "Reason": event["reason"],
        }
        for event in events
    ]


def audit_check(key: str) -> None:
    if st.button("Verify chain", key=f"{key}_verify", icon=":material/verified_user:"):
        st.session_state.pop(key, None)
        with st.spinner("Verifying the signed audit chain…"):
            st.session_state[key] = api("/audit/verify")
    if checkpoint := st.session_state.get(key):
        st.success(f"Verified through event {checkpoint['sequence']:,}.")
        with st.expander("Checkpoint digest"):
            st.code(checkpoint["digest"], language=None)
    else:
        st.caption("Start verification to validate the ledger through its current head.")
