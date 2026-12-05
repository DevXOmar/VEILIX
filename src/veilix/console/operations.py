from typing import Any

import plotly.graph_objects as go
import streamlit as st
import streamlit_shadcn_ui as ui

from veilix.console.components import (
    audit_check,
    event_rows,
    heading,
    metrics,
    readable_time,
    table,
)
from veilix.console.session import api, invalidate, metadata, notify
from veilix.console.theme import INDIGO, plot
from veilix.domain import Error

DOCUMENTATION = "https://github.com/DevXOmar/VEILIX/blob/main/docs"


def audit(_source: str, identity: dict) -> None:
    heading("Audit Explorer", "Inspect sanitized gateway decisions and verify the audit chain.")
    if "audit:read" not in identity["permissions"]:
        st.info("Audit Explorer requires the audit:read permission.")
        return
    counts = api("/stats")["recent_decisions"]
    metrics(
        [
            ("Allowed", counts.get("ALLOW", 0), "Latest 100 events"),
            ("Denied", counts.get("DENY", 0), "Latest 100 events"),
            ("Failed", counts.get("FAIL", 0), "Latest 100 events"),
        ]
    )
    with st.container(border=True):
        st.subheader("Chain integrity", anchor=False)
        try:
            audit_check("audit_checkpoint")
        except Error as error:
            if error.status == 401:
                raise
            notify(error)

    with st.container(border=True):
        st.subheader("Event log", anchor=False)
        with st.container(horizontal=True, vertical_alignment="bottom"):
            decision = st.selectbox("Decision", ("All", "ALLOW", "DENY", "FAIL"), width=145)
            operation = st.selectbox(
                "Operation",
                (
                    "All",
                    "run",
                    "validate",
                    "explain",
                    "authentication",
                    "discover",
                    "catalogue_review",
                    "detector_check",
                    "policy_update",
                ),
                width=180,
            )
        scope = (decision, operation)
        if scope != st.session_state.get("audit_filter"):
            st.session_state.audit_filter = scope
            st.session_state.audit_cursors = [2**63 - 1]
        cursors = st.session_state.audit_cursors
        params: dict[str, Any] = {"limit": 15, "before": cursors[-1]}
        if decision != "All":
            params["decision"] = decision
        if operation != "All":
            params["operation"] = operation
        data = api("/audit", **params)
        events = data["events"]
        with st.container(horizontal=True, vertical_alignment="center"):
            if st.button("Previous events", disabled=len(cursors) == 1):
                cursors.pop()
                st.rerun()
            if st.button("Older events", disabled=not data["next_before"]):
                cursors.append(data["next_before"])
                st.rerun()
            st.caption(f"Page {len(cursors)} · newest first")
        if not events:
            st.caption("No events match the current filters.")
            return
        table(
            [
                {**row, "Principal": event["principal"], "Source": event["source"]}
                for row, event in zip(event_rows(events), events, strict=True)
            ],
            height=340,
            label="Sanitized audit events",
        )
        index = st.selectbox(
            "Inspect event",
            range(len(events)),
            key=f"audit_detail_{cursors[-1]}",
            format_func=lambda i: f"#{events[i]['sequence']} · {events[i]['operation']}",
        )
        selected = events[index]
        st.caption(
            f"{readable_time(selected['timestamp'])} · {selected['reason']} · "
            f"Policy {selected['policy_version'] or '—'} · "
            f"Catalogue {selected['catalogue_revision'] or '—'}"
        )
        if selected["actions"]:
            st.text("Projection actions · " + ", ".join(selected["actions"]))
        if selected["columns"]:
            table(
                selected["columns"],
                columns=["Table", "Column", "Operation"],
                label="Audited column operations",
            )
        with st.expander("Technical event details"):
            st.json(selected)


def release_inventory(data: dict) -> None:
    release = data["published"]
    if release:
        with st.container(key="release-hero", border=True):
            st.header(f"{release['records']:,} published records", anchor=False)
            st.caption("BankBench synthetic relational privacy benchmark")
            st.link_button(
                "Open Hugging Face dataset",
                f"https://huggingface.co/datasets/{release['repository']}",
                icon=":material/open_in_new:",
            )
            st.caption("Pinned revision")
            st.code(release["revision"], language=None)
        metrics(
            [
                (
                    "Relational rows",
                    release["relational_rows"],
                    "Across all four published editions",
                ),
                ("Transactions", release["transactions"], "Published transaction tables"),
                (
                    "Privacy challenges",
                    release["challenge_records"],
                    "Published challenge configuration",
                ),
                (
                    "Parquet files",
                    release["parquet_files"],
                    f"{release['configs']} configurations · "
                    f"{release['config_splits']} configuration/split pairs",
                ),
            ]
        )
        viewer = release["viewer"]
        with st.container(border=True):
            st.subheader("Viewer indexing", anchor=False)
            st.caption(
                f"Pinned audit · {viewer['indexed_rows']:,} indexed rows · "
                f"{viewer['recognized_splits']:,} recognized splits · "
                f"{viewer['indexed_parquet_splits']:,} indexed Parquet splits"
            )
            if not viewer["ready"]:
                st.badge("Indexing incomplete at audit time", color="orange")
            table(
                [
                    {"Indexed configuration": config, "Rows": rows}
                    for config, rows in release["indexed_config_counts"].items()
                ],
                label="Configurations with rows indexed in the pinned Viewer audit",
            )
    else:
        st.info("The gateway has no pinned public release audit available.")
    editions = data["release_editions"]
    if editions:
        st.subheader("Published editions", anchor=False)
        metrics(
            [
                (edition["edition"].title(), edition["rows"], "Rows across all splits")
                for edition in editions
            ]
        )
        left, right = st.columns([1, 1.25])
        with left, st.container(border=True):
            st.markdown("**Edition sizes**")
            figure = go.Figure(
                go.Scatter(
                    x=[e["rows"] for e in editions],
                    y=[e["edition"].title() for e in editions],
                    mode="markers",
                    marker={"size": 13, "color": INDIGO},
                    hovertemplate="%{y}: %{x:,} rows<extra></extra>",
                )
            )
            figure.update_xaxes(type="log", title="Published rows (log scale)")
            plot(figure, "Published row counts for all four editions on a logarithmic axis.")
        with right, st.container(border=True):
            st.markdown("**Per-table and split inventory**")
            name = st.selectbox("Edition", [e["edition"] for e in editions], format_func=str.title)
            edition = next(e for e in editions if e["edition"] == name)
            st.caption(
                " · ".join(
                    f"{split.title()} {count:,}" for split, count in edition["splits"].items()
                )
            )
            table(
                [
                    {"Table": name, "Published rows": count}
                    for name, count in edition["counts"].items()
                ],
                height=240,
            )
    with st.container(border=True):
        st.subheader("Local gateway inventory", anchor=False)
        local_inventory(data)
        ui.card(
            title="Privacy challenge",
            description="Obfuscated columns and distinct multilingual templates across splits",
            content=(
                "The release provides separate relational, text span, column, relationship and "
                "query-policy labels. It uses fictional identities and reserved identifiers."
            ),
            footer="The generator does not model real banking or payment distributions.",
            key="challenge-methodology",
        )
        st.link_button(
            "Generation and verification methodology", f"{DOCUMENTATION}/bankbench/README.md"
        )


def local_inventory(data: dict) -> None:
    if data["editions"]:
        table(
            [
                {
                    "Local manifest": e["edition"].title(),
                    "Manifest rows": e["rows"],
                    "Tables": e["tables"],
                }
                for e in data["editions"]
            ],
            label="Manifests present in the gateway's configured BankBench directory",
        )
    else:
        st.caption("No edition manifests found in the gateway's configured directory.")
    st.caption("The gateway has no verified edition mapping or installed row counts.")


def recorded_results(data: dict) -> None:
    recorded = data["structured_evaluation"]
    if not recorded:
        st.info("The gateway has no recorded structured evaluation available.")
        return
    st.caption("Offline recorded evaluation · " + recorded["environment"]["platform"])
    full = recorded["structured_discovery"]["full"]["combined"]
    st.subheader("Structured discovery", anchor=False)
    metrics(
        [
            ("Sensitive-tag macro-F1", f"{full['macro_sensitive_f1']:.3f}", "0.95 target · met"),
            ("Four-class macro-F1", f"{full['macro_f1']:.3f}", "0.95 target · missed"),
            (
                "Exact column tag sets",
                f"{full['exact_match']}/{full['total']}",
                "Standard and challenge test columns",
            ),
        ]
    )
    table(
        [
            {
                "Ablation": name.replace("_", " ").title(),
                "Sensitive macro-F1": f"{entry['combined']['macro_sensitive_f1']:.3f}",
                "Four-class macro-F1": f"{entry['combined']['macro_f1']:.3f}",
                "Exact": f"{entry['combined']['exact_match']}/{entry['combined']['total']}",
            }
            for name, entry in recorded["structured_discovery"].items()
        ],
        label="Structured column discovery ablations across held-out test columns",
    )
    table(
        [
            {
                "Column tag": label,
                **{m.capitalize(): result[m] for m in ("precision", "recall", "f1")},
            }
            for label, result in full["labels"].items()
        ],
        label="Full system structured-column metrics by tag",
    )
    st.subheader("Independent text entity evaluation", anchor=False)
    if entities := data["entity_evaluation"]:
        st.caption(
            "Exact-span micro metrics across all observed labels from pinned upstream splits."
        )
        table(
            [
                {
                    "Dataset": entry["source"],
                    "Split": entry["split"],
                    "Documents": entry["documents"],
                    "Precision": entry["all_classes_exact_span_micro"]["precision"],
                    "Recall": entry["all_classes_exact_span_micro"]["recall"],
                    "F1": entry["all_classes_exact_span_micro"]["f1"],
                    "Supported-label F1": entry["supported_classes_exact_span_micro"]["f1"],
                }
                for entry in entities
            ],
            label="Recorded exact span metrics on independent text datasets",
        )
    st.subheader("Policy correctness and source integrity", anchor=False)
    parity = recorded["canonical_parity"]
    st.caption(f"Canonical engine parity · {parity['matched']}/{parity['total']} matched")
    table(
        [
            {
                "Engine": engine,
                "Correct cases": f"{entry['correct']}/{entry['cases']}",
                "Audited attempts": entry["audited_attempts"],
                "Source digest unchanged": entry["source_unchanged"],
                "Output-only baseline false allows": entry["output_only"]["false_allows"],
                "Gateway p50 (ms)": entry["gateway_authorized"]["p50_ms"],
                "Gateway p95 (ms)": entry["gateway_authorized"]["p95_ms"],
                "Audit append p95 (ms)": entry["audit_append"]["p95_ms"],
                "Queries/s": entry["throughput"]["queries_per_second"],
            }
            for engine, entry in recorded["policy"].items()
        ],
        label="Policy and performance by database engine",
    )
    st.subheader("Recorded discovery performance", anchor=False)
    st.caption("SQLite test partitions · three samples per edition · bounded discovery sampling")
    table(
        [
            {
                "Edition": edition.title(),
                "Partition rows": run["rows"],
                "Transactions": run["transactions"],
                "p50 (ms)": run["p50_ms"],
                "p95 (ms)": run["p95_ms"],
            }
            for edition, run in recorded["sqlite_scaling"].items()
        ],
        label="Recorded discovery timings",
    )
    st.link_button("Evaluation protocols", f"{DOCUMENTATION}/evaluation.md")


def benchmark(source: str, identity: dict) -> None:
    heading(
        "BankBench and Validation",
        "Explore release inventory, recorded evidence and live gateway runs.",
    )
    data = metadata("/bankbench", ttl=120)
    sections = ("Release inventory", "Recorded evaluation", "Live discovery runs")
    inventory, recorded, live = st.tabs(sections, key="bankbench_section", on_change="rerun")
    if inventory.open:
        with inventory:
            release_inventory(data)
    if recorded.open:
        with recorded:
            recorded_results(data)
            st.subheader("Contextual recognition pilot", anchor=False)
            paired = data.get("contextual_evaluation")
            if paired:
                st.caption(
                    "Held-out exact-span F1. Pilot statistics describe a research checkpoint."
                )
                table(
                    [
                        {
                            "Suite": suite.rsplit("/", 1)[-1],
                            "Documents": result["documents"],
                            **{
                                mode.title(): f"{result['all_labels'][mode]['micro']['f1']:.3f}"
                                for mode in ("rules", "model", "hybrid")
                            },
                        }
                        for suite, result in paired["suites"].items()
                    ],
                    label="Exact-span F1 for rules, model and hybrid on the same examples",
                )
            else:
                st.caption("No contextual evaluation is installed.")
    if live.open:
        with live:
            st.subheader("Live discovery runs", anchor=False)
            st.caption(f"Source · {source} · base classification timings recorded by this gateway")
            if "benchmark:run" in identity["permissions"]:
                repetitions = st.number_input(
                    "Repetitions", min_value=1, max_value=10, value=3, width=180
                )
                if st.button("Measure discovery", type="primary", icon=":material/timer:"):
                    with st.spinner("Measuring bounded discovery on the selected source…"):
                        api(
                            "/benchmarks",
                            "POST",
                            body={"source": source, "repetitions": repetitions},
                        )
            results = [run for run in api("/benchmarks") if run["source"] == source]
            if results:
                table(
                    [
                        {
                            "Source": r["source"],
                            "Repetitions": r["repetitions"],
                            "p50 (ms)": r["p50_ms"],
                            "p95 (ms)": r["p95_ms"],
                            "Tables": r["tables"],
                            "Columns": r["columns"],
                        }
                        for r in results
                    ],
                    height=270,
                    label="Live benchmark run history, latest first",
                )
            else:
                st.caption("No recorded gateway runs for this source.")


def settings(source: str, identity: dict) -> None:
    heading(
        "System Settings", "Monitor gateway and source readiness and run authorized maintenance."
    )
    if st.button("Refresh health", icon=":material/refresh:"):
        invalidate()
    runtime = api("/runtime")
    metrics(
        [
            ("Gateway", runtime["status"].capitalize(), "Authenticated readiness"),
            ("Signed in", identity["username"], f"{identity['role']} · {identity['purpose']}"),
            ("Active policy", f"v{runtime['policy_version']}", "Gateway-wide version"),
        ]
    )
    with st.container(border=True):
        st.subheader("Accessible sources", anchor=False)
        table(
            api("/sources"), columns=["id", "engine"], label="Sources accessible to this identity"
        )
        try:
            health = api(f"/sources/{source}/health", include_discovery=True)
        except Error as error:
            if error.status == 401:
                raise
            health = None
            notify(error)
        if health:
            with st.container(horizontal=True):
                st.badge(f"{source} · Connected", color="green")
                st.badge("Read-only snapshot", color="green")
                st.badge(
                    f"Catalogue {health['catalogue_state']}",
                    color="green" if health["catalogue_state"] == "current" else "orange",
                )
            st.caption(
                f"{health['tables']} source tables · "
                f"{health['classified_columns']} classified columns "
                f"· revision {health['catalogue_revision'] or '—'}"
            )
            st.caption(f"Last successful discovery · {readable_time(health['last_discovery'])}")
            with st.expander("Schema version"):
                st.code(health["schema_version"], language=None)
        if "catalogue:manage" in identity["permissions"] and st.button(
            "Run discovery",
            type="primary",
            icon=":material/search:",
        ):
            with st.spinner("Inspecting schema and bounded samples…"):
                result = api(f"/sources/{source}/discover", "POST", body={})
            invalidate()
            st.session_state.discovery_result = (
                source,
                result["revision"],
                len(result["columns"]),
                len(result["relationships"]),
            )
            st.rerun()
        if (record := st.session_state.get("discovery_result")) and record[0] == source:
            st.success(
                f"Catalogue revision {record[1]} recorded · {record[2]} columns · "
                f"{record[3]} relationships."
            )

    with st.container(border=True):
        st.subheader("Entity detector", anchor=False)
        detector = api("/detector")
        if "catalogue:manage" in identity["permissions"] and st.button(
            "Check detector", key="check_local_detector", icon=":material/health_and_safety:"
        ):
            with st.spinner("Checking the local detector…"):
                detector = api("/detector/check", "POST")
        st.text(f"Mode: {detector['mode']} · State: {detector['state']}")
        if detector["mode"] == "hybrid":
            st.caption(f"Confidence threshold {detector['threshold']:.0%}")
            st.code(detector["revision"], language=None)
        st.caption("Gateway operators configure detector mode and local weights at deployment.")

    left, right = st.columns(2)
    with left, st.container(border=True):
        st.subheader("Runtime limits", anchor=False)
        table(
            [
                {"Setting": "Query timeout", "Value": f"{runtime['query_timeout_ms']:,} ms"},
                {"Setting": "Result row limit", "Value": f"{runtime['max_rows']:,}"},
                {"Setting": "Result byte limit", "Value": f"{runtime['max_result_bytes']:,} bytes"},
                {
                    "Setting": "Session lifetime at sign-in",
                    "Value": f"{runtime['session_ttl_seconds']:,} s",
                },
            ],
            label="Read-only gateway runtime settings",
        )
        st.caption("A gateway operator configures these limits in the deployment environment.")
    with right, st.container(border=True):
        st.subheader("Audit health", anchor=False)
        if "audit:read" in identity["permissions"]:
            audit_check("settings_checkpoint")
        else:
            st.caption("Chain verification requires audit:read.")
        st.subheader("Appearance", anchor=False)
        st.caption("This console uses the VEILIX dark appearance.")
    with st.container(border=True):
        st.subheader("BankBench installation", anchor=False)
        local_inventory(metadata("/bankbench", ttl=120))
        with st.expander("Sanitized diagnostics"):
            st.code(
                "\n".join(
                    [
                        f"Gateway: {runtime['status']}",
                        f"Source: {source}",
                        f"Policy: {runtime['policy_version']}",
                        f"Catalogue: {health['catalogue_state'] if health else 'unavailable'}",
                    ]
                ),
                language=None,
            )
        st.link_button("Gateway architecture", f"{DOCUMENTATION}/architecture.md")
