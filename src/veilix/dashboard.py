"""Streamlit entry point for the authenticated VEILIX privacy console."""

import streamlit as st
import streamlit_shadcn_ui as ui

from veilix.client import request
from veilix.console import intelligence, operations, overview, studio, workspace
from veilix.console.session import (
    api,
    clear_result,
    clear_session,
    end_session,
    invalidate,
    metadata,
    navigate,
    notify,
)
from veilix.console.theme import CSS
from veilix.domain import Error

PAGES = {
    "Workspace": (
        ("Overview", "space_dashboard", overview.render),
        ("SQL Workspace", "terminal", workspace.render),
    ),
    "Governance": (
        ("Sensitivity Catalogue", "inventory_2", intelligence.catalogue),
        ("Policy Studio", "policy", studio.render),
        ("Audit Explorer", "fact_check", operations.audit),
    ),
    "Intelligence": (
        ("Sensitivity Graph", "account_tree", intelligence.graph),
        ("BankBench and Validation", "science", operations.benchmark),
    ),
    "System": (("System Settings", "tune", operations.settings),),
}


def sign_in() -> None:
    with (
        st.container(horizontal=True, horizontal_alignment="center"),
        st.container(key="signin", width=480, border=True, gap="medium"),
    ):
        st.markdown(":primary[:material/shield_lock:] **VEILIX**")
        ui.separator(key="login-separator")
        st.title("Sign in")
        st.caption("Access the VEILIX banking privacy gateway with your assigned account.")
        if message := st.session_state.pop("login_notice", None):
            st.info(message)
        with st.form("sign_in", clear_on_submit=True, border=False):
            username = st.text_input("Username", max_chars=64, autocomplete="username")
            password = st.text_input(
                "Password",
                type="password",
                max_chars=256,
                autocomplete="current-password",
            )
            submitted = st.form_submit_button("Sign in", type="primary", width="stretch")
        if submitted:
            try:
                with st.spinner("Authenticating with the gateway…"):
                    token = request(
                        "POST",
                        "/auth/login",
                        payload={
                            "username": (username or "").strip(),
                            "password": password or "",
                        },
                    )
            except Error as error:
                notify(error)
            else:
                clear_session()
                st.session_state.token = token["access_token"]
                st.rerun()


def sidebar(available: list[dict], identity: dict) -> tuple[str, str]:
    st.session_state.setdefault("page", "Overview")
    ids = [entry["id"] for entry in available]
    if st.session_state.get("source") not in ids:
        invalidate()
        st.session_state.source = ids[0]
    with st.sidebar:
        with st.container(key="brand"):
            st.subheader("VEILIX", anchor=False)
            st.caption("Privacy gateway")
        with st.container(key="nav-rail", gap=None):
            for group, pages in PAGES.items():
                st.caption(group)
                for title, icon, _ in pages:
                    st.button(
                        title,
                        icon=f":material/{icon}:",
                        key=f"nav_{icon}",
                        width="stretch",
                        type="primary" if st.session_state.page == title else "tertiary",
                        on_click=navigate,
                        args=(title,),
                    )
        source = st.selectbox(
            "Source",
            ids,
            key="source",
            on_change=invalidate,
            format_func=lambda item: (
                f"{item}  /  {next(x['engine'] for x in available if x['id'] == item)}"
            ),
        )
        try:
            source_health = metadata(f"/sources/{source}/health", ttl=8)
            st.badge("Source connected", color="green", icon=":material/link:")
            if source_health["catalogue_state"] != "current":
                st.badge("Discovery required", color="orange")
        except Error as error:
            if error.status == 401:
                raise
            st.badge("Source unavailable", color="red", icon=":material/link_off:")
        with st.container(horizontal=True, vertical_alignment="center"):
            ui.avatar(fallback=identity["username"][:2].upper(), size="sm", key="avatar")
            action = st.menu_button(
                "Account",
                ["System Settings", "Switch account", "Sign out"],
                icon=":material/person:",
            )
        st.text(f"{identity['username']} · {identity['role']}")
        st.caption(f"Purpose · {identity['purpose']}")
        if action == "System Settings":
            navigate(action)
        elif action:
            end_session(action == "Switch account")
    return source, st.session_state.page


def main() -> None:
    st.set_page_config(
        page_title="VEILIX Privacy Console",
        layout="wide",
        page_icon=":material/shield_lock:",
        initial_sidebar_state="auto",
    )
    st.html(CSS)
    if "token" not in st.session_state:
        sign_in()
        return
    if pending := st.session_state.get("revocation_pending"):
        st.title("Session revocation pending")
        notify(Error(pending[1]))
        if st.button("Retry session revocation", type="primary"):
            end_session(pending[0])
        return
    try:
        identity = api("/auth/me")
        signature = (
            identity["username"],
            identity["role"],
            identity["purpose"],
            tuple(identity["permissions"]),
        )
        if st.session_state.get("identity", signature) != signature:
            token = st.session_state.token
            clear_session()
            st.session_state.token = token
        st.session_state.identity = signature
        available = api("/sources")
        if not available:
            st.info("Your identity has no configured sources.")
            if st.button("Sign out"):
                end_session(False)
            return
        source, active = sidebar(available, identity)
        renderer = next(fn for pages in PAGES.values() for title, _, fn in pages if title == active)
        with st.container(key="dashboard"):
            renderer(source, identity)
    except Error as error:
        clear_result()
        if error.status == 401:
            clear_session("Your session expired or was revoked. Sign in to continue.")
            st.rerun()
        notify(error)


if __name__ == "__main__":
    main()
