from collections import Counter

import streamlit as st
import streamlit_shadcn_ui as ui

from veilix.console.components import heading, metrics, readable_time, table
from veilix.console.session import api, invalidate, metadata, notify
from veilix.console.workspace import ACTION_HELP
from veilix.domain import Action, Error, Role
from veilix.policy import Operation, Rule


def rule_rows(rules: list[dict]) -> list[dict]:
    return [
        {
            "Role": rule["role"],
            "Source": rule["source"],
            "Table": rule["table"],
            "Column": rule["column"],
            "Disclosure": rule["action"] or "Unchanged",
            "Computation": (", ".join(rule["computation"]) or "None")
            if rule["computation"] is not None
            else "Unchanged",
            "Mode": "Restriction" if rule.get("restrictive") else "Existing override",
        }
        for rule in rules
    ]


def choose_column(source: str, *, prefix: str) -> tuple[str, str] | None:
    schema = metadata(f"/sources/{source}/schema")
    by_name = {table["name"]: table for table in schema["tables"]}
    with st.container(horizontal=True, vertical_alignment="bottom"):
        table_name = st.selectbox("Table", list(by_name), key=f"{prefix}_table_{source}")
        if table_name is None:
            return None
        columns = api(f"/sources/{source}/catalogue", table=table_name, limit=256)["columns"]
        choices = [entry["column"] for entry in columns]
        column = st.selectbox("Column", choices, key=f"{prefix}_column_{source}_{table_name}")
    return (table_name, column) if column else None


def preview(source: str, identity: dict, active: dict, managed: bool) -> None:
    coordinate = choose_column(source, prefix="preview")
    if coordinate is None:
        st.caption("No classified columns are available to preview.")
        return
    table_name, column = coordinate
    health = api(f"/sources/{source}/health")
    if health["catalogue_state"] != "current":
        st.session_state.pop("policy_preview", None)
        st.warning("Refresh discovery before previewing the selected source.")
        return
    target = (source, coordinate, active["version"], health["catalogue_revision"], managed)
    if st.button("Preview permissions", type="primary", icon=":material/visibility:"):
        st.session_state.pop("policy_preview", None)
        result = api(
            "/policies/explain", source=source, table=table_name, column=column, matrix=managed
        )
        if (result["policy_version"], result["catalogue_revision"]) != target[2:4]:
            st.warning("Policy or classifications changed during the preview. Preview again.")
        else:
            st.session_state.policy_preview = (target, result)
    saved = st.session_state.get("policy_preview")
    if not saved or saved[0] != target:
        st.session_state.pop("policy_preview", None)
        return
    result = saved[1]
    if managed:
        st.caption(
            "Simulated role matrix. The Auditor uses audit-case purpose. "
            "These decisions describe column permissions and do not evaluate row scope."
        )
        table(
            [
                {
                    "Role": item["role"],
                    "Default disclosure": item["default"]["action"],
                    "Effective disclosure": item["action"],
                    "Permitted operations": ", ".join(item["computation"]) or "None",
                    "Treatment": ACTION_HELP[Action(item["action"])],
                }
                for item in result["roles"]
            ],
            label="Simulated role defaults and effective permissions",
        )
    else:
        st.caption(f"Effective column policy for {identity['role']} · {identity['purpose']}")
        ui.badge(result["action"], variant="outline")
        st.text(ACTION_HELP[Action(result["action"])])
        st.text("Permitted operations · " + (", ".join(result["computation"]) or "None"))
    if result["overrides"]:
        st.markdown("**Applicable overrides**")
        table(rule_rows(result["overrides"]))
    else:
        st.caption("No overrides match this selection.")


def diff_rows(before: list[dict], after: list[dict]) -> list[dict]:
    old = Counter(Rule.model_validate(rule) for rule in before)
    new = Counter(Rule.model_validate(rule) for rule in after)
    changes = []
    for label, diff in (("Remove", old - new), ("Add", new - old)):
        changes.extend(
            {"Change": label, **row}
            for row in rule_rows([rule.model_dump(mode="json") for rule in diff.elements()])
        )
    return changes


@st.dialog("Publish policy version", dismissible=False, icon=":material/policy:")
def publish(version: int, draft: list[dict], changes: list[dict]) -> None:
    st.caption(f"Review changes to version {version}. Publishing records an audit event.")
    table(changes, label="Policy overrides to add or remove")
    left, right = st.columns(2)
    if left.button("Cancel"):
        st.rerun()
    if right.button("Publish version", type="primary"):
        try:
            saved = api(
                "/policies",
                "PUT",
                body={
                    "expected_version": version,
                    "overrides": draft,
                    "studio": True,
                },
            )
        except Error as error:
            if error.status == 401:
                st.rerun()
            notify(error)
        else:
            invalidate()
            st.session_state.pop("policy_draft", None)
            st.session_state.policy_message = f"Policy v{saved['version']} published and audited."
            st.rerun()


def draft_editor(source: str, active: dict) -> None:
    if "policy_draft" not in st.session_state:
        st.session_state.policy_draft = {
            "version": active["version"],
            "base": active["overrides"],
            "rules": active["overrides"].copy(),
        }
    draft = st.session_state.policy_draft
    if draft["version"] != active["version"]:
        st.warning(
            f"The draft is based on v{draft['version']}. Active policy is v{active['version']}."
        )
        if st.button("Reload draft from active policy"):
            st.session_state.pop("policy_draft")
            st.rerun()
        return
    st.caption("Restrictions can redact, deny or narrow computation on a specific column and role.")
    editable = [
        i
        for i, rule in enumerate(draft["rules"])
        if rule.get("restrictive") and rule["source"] == source
    ]
    selection = st.selectbox(
        "Draft restriction",
        [None, *editable],
        format_func=lambda i: (
            "New restriction"
            if i is None
            else (
                f"{i + 1}. {draft['rules'][i]['role']} / "
                f"{draft['rules'][i]['table']}.{draft['rules'][i]['column']}"
            )
        ),
    )
    rule = None if selection is None else draft["rules"][selection]
    if rule is None:
        coordinate = choose_column(source, prefix="rule")
        if coordinate is None:
            return
        role = st.selectbox("Role", tuple(Role))
    else:
        coordinate = rule["table"], rule["column"]
        role = rule["role"]
        st.text(f"{role} · {source} · {coordinate[0]}.{coordinate[1]}")

    actions = ["Keep effective action", Action.REDACT, Action.DENY]
    with st.form(f"restriction_{source}_{selection}", border=False):
        action = st.selectbox(
            "Masking action",
            actions,
            index=actions.index(rule["action"]) if rule and rule["action"] else 0,
        )
        default_ops = rule["computation"] if rule else None
        narrow = st.checkbox("Restrict permitted operations", value=default_ops is not None)
        computation = st.multiselect(
            "Operations to retain",
            tuple(Operation),
            default=default_ops or [],
            help="Applied only when Restrict permitted operations is selected.",
        )
        saved = st.form_submit_button("Add draft rule" if rule is None else "Update draft rule")
    if saved:
        if action == actions[0] and not narrow:
            st.warning("Choose a masking action or restrict permitted operations.")
        else:
            new_rule = Rule(
                role=Role(role),
                source=source,
                table=coordinate[0],
                column=coordinate[1],
                action=Action(action) if action != actions[0] else None,
                computation=tuple(computation) if narrow else None,
                restrictive=True,
            ).model_dump(mode="json")
            if selection is None:
                draft["rules"].append(new_rule)
            else:
                draft["rules"][selection] = new_rule
            st.rerun()
    if selection is not None and st.button("Remove draft rule"):
        draft["rules"].pop(selection)
        st.rerun()
    changes = diff_rows(draft["base"], draft["rules"])
    if changes:
        st.subheader("Draft changes", anchor=False)
        table(changes)
        if st.button("Review and publish", type="primary"):
            publish(draft["version"], draft["rules"], changes)


def render(source: str, identity: dict) -> None:
    heading("Policy Studio", "Preview effective permissions and govern column-level restrictions.")
    active = api("/policies")
    managed = "policy:manage" in identity["permissions"]
    metrics(
        [
            ("Active policy", f"v{active['version']}", "Gateway-wide version"),
            (
                "Visible overrides",
                len(active["overrides"]),
                "All roles" if managed else identity["role"],
            ),
            ("Preview scope", source, "Selected source"),
        ]
    )
    if message := st.session_state.pop("policy_message", None):
        st.success(message)
    sections = (
        ("Effective policy", "Draft editor", "Version history")
        if managed
        else ("Effective policy",)
    )
    tabs = st.tabs(sections, key="policy_section", on_change="rerun")
    if tabs[0].open:
        with tabs[0], st.container(border=True):
            preview(source, identity, active, managed)
    if managed and tabs[1].open:
        with tabs[1], st.container(border=True):
            draft_editor(source, active)
    if managed and tabs[2].open:
        with tabs[2], st.container(border=True):
            history = api("/policies/history")
            st.subheader("Policy versions", anchor=False)
            table(
                [
                    {"Version": v, "Status": "Active" if v == active["version"] else "Superseded"}
                    for v in history
                ],
                label="Most recent policy versions",
            )
            if "audit:read" in identity["permissions"]:
                events = api("/audit", operation="policy_update")["events"]
                if events:
                    table(
                        [
                            {
                                "Version": e["policy_version"],
                                "Published by": e["principal"],
                                "Published at": readable_time(e["timestamp"]),
                            }
                            for e in events
                        ],
                        label="Recent audited policy publications",
                    )
    if active["overrides"]:
        with st.expander("Active override details"):
            table(rule_rows(active["overrides"]))
            with st.expander("Advanced policy JSON"):
                st.json(active)
