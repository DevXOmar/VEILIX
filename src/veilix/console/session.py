"""Authenticated API access and per-session dashboard state."""

from time import monotonic
from typing import Any

import streamlit as st

from veilix.client import request
from veilix.domain import Error

MESSAGES = {
    "invalid_credentials": "Sign-in failed. Check your username and password.",
    "invalid_request": "Check the request fields and try again.",
    "permission_denied": "Your identity does not have permission for this operation.",
    "catalogue_required": "An authorized account must run discovery in System Settings.",
    "catalogue_detector_mismatch": "The entity detector changed. Run discovery before querying.",
    "schema_drift": "The source schema changed. Run discovery before querying again.",
    "filter_denied": "The active policy prohibits filtering on this column.",
    "project_denied": "The active policy prohibits projecting this column.",
    "audit_unavailable": "The audit ledger could not record this operation.",
    "api_unavailable": "The gateway is unreachable. Try again when the connection returns.",
    "policy_version_conflict": "The active policy changed. Reload the draft before publishing.",
    "catalogue_version_conflict": "The catalogue changed. Reopen the column and review again.",
}


def notify(error: Error) -> None:
    st.error(MESSAGES.get(error.code, error.code.replace("_", " ").capitalize()))


def api(path: str, method: str = "GET", *, body: dict | None = None, **params: Any) -> Any:
    timeout = 110 if method == "POST" and path == "/benchmarks" else 20
    return request(
        method,
        path,
        token=st.session_state.get("token"),
        payload=body,
        params=params,
        timeout=timeout,
    )


def metadata(path: str, *, ttl: int = 20, **params: Any) -> Any:
    # Authentication is confirmed by the shell before consulting this session-local cache.
    cache = st.session_state.setdefault("metadata", {})
    key = (path, tuple(sorted(params.items())))
    now = monotonic()
    if key not in cache or now >= cache[key][0]:
        cache.pop(key, None)
        if len(cache) >= 24:
            cache.pop(next(iter(cache)))
        cache[key] = (now + ttl, api(path, **params))
    return cache[key][1]


def clear_result() -> None:
    saved = st.session_state.pop("query_result", None)
    if saved is not None:
        saved.clear()  # Invalidate outstanding deferred CSV callbacks as well.


def invalidate() -> None:
    clear_result()
    st.session_state.pop("metadata", None)
    st.session_state.pop("policy_preview", None)


def navigate(page: str) -> None:
    if st.session_state.get("page") != page:
        clear_result()
        st.session_state.page = page


def clear_session(message: str | None = None) -> None:
    invalidate()
    st.session_state.clear()
    if message:
        st.session_state.login_notice = message


def end_session(switch: bool) -> None:
    clear_result()
    try:
        api("/auth/logout", "POST", body={})
    except Error as error:
        if error.status != 401:
            # Keep the token server-side solely for revocation retries.
            token = st.session_state.token
            clear_session()
            st.session_state.token = token
            st.session_state.revocation_pending = (switch, error.code)
            st.rerun()
    clear_session("Sign in with the account you want to use." if switch else "You signed out.")
    st.rerun()
