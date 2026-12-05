"""Exercise the running Streamlit application with Playwright and save synthetic screenshots."""

import argparse
import csv
import json
import os
import re
import shutil
import sqlite3
import subprocess
import sys
import tempfile
from contextlib import ExitStack
from pathlib import Path
from time import monotonic, sleep

import httpx
from playwright.sync_api import Error as PlaywrightError
from playwright.sync_api import Page, expect, sync_playwright

from veilix.client import request
from veilix.demo import initialize

ROOT = Path(__file__).resolve().parents[1]
API_PORT = 18761
UI_PORT = 18762


def wait_for(url: str) -> None:
    deadline = monotonic() + 25
    while monotonic() < deadline:
        try:
            if httpx.get(url, timeout=1).is_success:
                return
        except httpx.HTTPError:
            pass
        sleep(0.2)
    raise RuntimeError("local test service did not become ready")


def login(page: Page, role: str, credentials: dict[str, str]) -> None:
    page.get_by_label("Username", exact=True).fill(role)
    try:
        page.get_by_label("Password", exact=True).fill(credentials[role])
    except PlaywrightError:
        raise RuntimeError("browser could not fill the password field") from None
    page.get_by_role("button", name="Sign in", exact=True).click()
    expect(page.get_by_role("heading", name="Overview", exact=True)).to_be_visible()


def navigate(page: Page, title: str) -> None:
    page.get_by_role("button", name=title, exact=True).click()
    expect(page.get_by_role("heading", name=title, exact=True)).to_be_visible()


def select_option(page: Page, label: str, option: str) -> None:
    expect(page.get_by_test_id("stApp")).to_have_attribute("data-test-script-state", "notRunning")
    page.get_by_role("combobox", name=label, exact=True).click()
    page.get_by_role("option", name=option, exact=True).click()


def account_action(page: Page, action: str) -> None:
    page.get_by_role("button", name="Account", exact=True).click()
    page.get_by_role("menuitem", name=action, exact=True).click()


def change_account(page: Page, role: str, credentials: dict[str, str]) -> None:
    account_action(page, "Switch account")
    expect(page.get_by_role("textbox", name="Password", exact=True)).to_have_value("")
    login(page, role, credentials)


def query_download(page: Page) -> list[list[str]]:
    page.get_by_role("button", name="Run query", exact=True).click()
    expect(page.get_by_role("heading", name="Released rows")).to_be_visible()
    with page.expect_download() as downloaded:
        page.get_by_role("button", name="Download authorized CSV").click()
    with downloaded.value.path().open(newline="") as file:
        return list(csv.reader(file))


def screenshot(page: Page, path: Path) -> None:
    page.locator("[data-testid=stMain]").evaluate("(el) => { el.scrollTop = 0; }")
    page.screenshot(path=path, full_page=True, animations="disabled")


def assert_no_overflow(page: Page) -> None:
    assert page.evaluate("document.documentElement.scrollWidth <= window.innerWidth")
    page.wait_for_function(
        """() => {
        const main = document.querySelector('[data-testid=stMain]');
        return main && main.scrollWidth <= main.clientWidth + 1;
    }""",
        timeout=2500,
    )
    dimensions = page.evaluate("""() => {
        const main = document.querySelector('[data-testid=stMain]');
        const right = main.getBoundingClientRect().right;
        return {width: window.innerWidth, scroll: main.scrollWidth, client: main.clientWidth,
            overflow: [...main.querySelectorAll('*')]
                .filter(el => el.getBoundingClientRect().right > right + 1)
                .slice(0, 16).map(el => [el.tagName, el.dataset.testid, el.className.toString(),
                    Math.round(el.getBoundingClientRect().right)])};
    }""")
    assert dimensions["scroll"] <= dimensions["client"] + 1, dimensions


def check_responsive_pages(page: Page, artifacts: Path) -> None:
    pages = (
        "Overview",
        "SQL Workspace",
        "Sensitivity Catalogue",
        "Sensitivity Graph",
        "Policy Studio",
        "Audit Explorer",
        "BankBench and Validation",
        "System Settings",
    )
    sidebar = page.get_by_test_id("stSidebar")
    for title in pages:
        navigate(page, title)
        expect(page.get_by_test_id("stApp")).to_have_attribute(
            "data-test-script-state",
            "notRunning",
        )
        assert_no_overflow(page)
        for width in (1280, 768, 390):
            page.set_viewport_size({"width": width, "height": 844})
            if width == 390:
                expect(sidebar).to_have_attribute("data-collapsed", "true")
            assert_no_overflow(page)
        screenshot(page, artifacts / (title.lower().replace(" ", "-") + "-mobile.png"))
        page.set_viewport_size({"width": 1440, "height": 980})
        expect(sidebar).to_have_attribute("data-collapsed", "false")


def run(check_path: Path, browser_channel: str | None) -> None:
    check_path.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix="veilix-browser-") as directory, ExitStack() as tools:
        home = Path(directory)
        os.environ["VEILIX_API"] = f"http://127.0.0.1:{API_PORT}"
        initialize(home / "data", home / ".env")
        local_manifests = home / "data" / "bankbench"
        local_manifests.mkdir()
        shutil.copyfile(
            ROOT / "docs/bankbench/manifests/manifest-smoke.json",
            local_manifests / "manifest-smoke.json",
        )
        credentials = json.loads((home / "data" / "credentials.json").read_text())
        env = {
            **os.environ,
            "STREAMLIT_BROWSER_GATHER_USAGE_STATS": "false",
            "VEILIX_RESEARCH_PATH": str(ROOT / "docs"),
            "VEILIX_BANKBENCH_PATH": str(home / "data" / "bankbench"),
        }
        launch = (
            (
                [
                    sys.executable,
                    "-m",
                    "uvicorn",
                    "veilix.api.main:app",
                    "--port",
                    str(API_PORT),
                    "--no-access-log",
                ],
                home,
            ),
            (
                [
                    sys.executable,
                    "-m",
                    "streamlit",
                    "run",
                    str(ROOT / "src/veilix/dashboard.py"),
                    "--server.headless",
                    "true",
                    "--server.address",
                    "127.0.0.1",
                    "--server.port",
                    str(UI_PORT),
                ],
                ROOT,
            ),
        )
        for command, cwd in launch:
            server = subprocess.Popen(
                command,
                stdout=subprocess.DEVNULL,
                stderr=tools.enter_context((check_path / f"{cwd.name}-server.log").open("w")),
                cwd=cwd,
                env=env,
            )
            tools.callback(server.wait, 10)
            tools.callback(server.terminate)
        wait_for(f"http://127.0.0.1:{API_PORT}/v1/readiness")
        url = f"http://127.0.0.1:{UI_PORT}"
        wait_for(f"{url}/_stcore/health")
        dba = request(
            "POST", "/auth/login", payload={"username": "dba", "password": credentials["dba"]}
        )
        request("POST", "/sources/sqlite/discover", token=dba["access_token"], payload={})
        request("POST", "/auth/logout", token=dba["access_token"], payload={})
        with sync_playwright() as playwright:
            browser = playwright.chromium.launch(channel=browser_channel, headless=True)
            page = browser.new_page(viewport={"width": 1440, "height": 980}, accept_downloads=True)
            page.set_default_timeout(10000)
            errors = []
            page.on("pageerror", lambda error: errors.append(str(error)))
            page.on(
                "console",
                lambda message: errors.append(message.text) if message.type == "error" else None,
            )
            page.goto(url)
            expect(page.get_by_role("heading", name="Sign in", exact=True)).to_be_visible()
            screenshot(page, check_path / "sign-in.png")
            login(page, "support", credentials)
            expect(
                page.get_by_role("heading", name="7,003,133 published BankBench records")
            ).to_be_visible()
            expect(page.get_by_role("textbox", name="Password", exact=True)).to_have_count(0)
            screenshot(page, check_path / "overview.png")
            navigate(page, "SQL Workspace")
            page.get_by_role("button", name="Explain", exact=True).click()
            expect(page.get_by_text("Query Guard · Authorized", exact=False)).to_be_visible()
            expect(page.get_by_role("button", name="Download authorized CSV")).to_have_count(0)
            rows = query_download(page)
            assert rows == [["client", "balance"], ["A***", "REDACTED"]]
            screenshot(page, check_path / "query-support.png")
            page.get_by_role("button", name="Edit SQL", exact=True).click()
            expect(page.get_by_role("button", name="Download authorized CSV")).to_have_count(0)
            editor = page.get_by_role("textbox", name="Read-only SQL")
            editor.fill("SELECT id FROM accounts WHERE balance > 42500")
            page.get_by_role("button", name="Run query").click()
            expect(
                page.get_by_text("The active policy prohibits filtering on this column.")
            ).to_be_visible()
            expect(page.get_by_role("button", name="Download authorized CSV")).to_have_count(0)
            navigate(page, "System Settings")
            expect(page.get_by_role("button", name="Run discovery")).to_have_count(0)
            expect(page.get_by_role("button", name="Check detector")).to_have_count(0)
            expect(page.get_by_text("Mode: rules · State: disabled")).to_be_visible()

            change_account(page, "analyst", credentials)
            navigate(page, "SQL Workspace")
            rows = query_download(page)
            assert len(rows) == 9 and rows[0] == ["client", "balance"]
            assert all(re.fullmatch(r"v1_[0-9a-f]+", row[0]) for row in rows[1:])
            assert any(row[1] == "42500" for row in rows[1:])
            change_account(page, "auditor", credentials)
            navigate(page, "SQL Workspace")
            rows = query_download(page)
            assert len(rows) == 9 and ["Anaya", "42500"] in rows[1:]
            navigate(page, "Audit Explorer")
            page.get_by_role("button", name="Verify chain").click()
            expect(page.get_by_text("Verified through event", exact=False)).to_be_visible()
            screenshot(page, check_path / "audit-explorer.png")
            navigate(page, "Sensitivity Graph")
            expect(page.get_by_text("Focus column", exact=True)).to_be_visible()
            expect(page.locator(".js-plotly-plot").first).to_be_visible()
            expect(page.get_by_text("Verified through event", exact=False)).to_have_count(0)
            expect(page.get_by_role("heading", name="Propagation path", exact=True)).to_be_visible()
            screenshot(page, check_path / "relationship-graph.png")
            navigate(page, "Sensitivity Catalogue")
            expect(page.get_by_text("Inspect evidence", exact=True)).to_be_visible()
            page.get_by_role("button", name="Next", exact=True).click()
            expect(page.get_by_text("Page 2", exact=False)).to_be_visible()
            search = page.get_by_role("textbox", name="Find a table or column")
            search.fill("payer_name")
            search.press("Enter")
            expect(page.get_by_text("Page 1 · 1 matching columns", exact=True)).to_be_visible()
            screenshot(page, check_path / "catalogue.png")
            for width in (1280, 768, 390):
                page.set_viewport_size({"width": width, "height": 844})
                expect(page.get_by_role("heading", name="Sensitivity Catalogue")).to_be_visible()
                if width == 390:
                    expect(page.get_by_test_id("stSidebar")).to_have_attribute(
                        "data-collapsed", "true"
                    )
                    page.wait_for_function(
                        "() => document.querySelector('[data-testid=stSidebar]')"
                        ".getBoundingClientRect().right <= 1"
                    )
                assert_no_overflow(page)
                screenshot(page, check_path / f"catalogue-{width}.png")
            page.set_viewport_size({"width": 1440, "height": 980})
            expect(page.get_by_test_id("stSidebar")).to_have_attribute("data-collapsed", "false")

            change_account(page, "dba", credentials)
            navigate(page, "SQL Workspace")
            rows = query_download(page)
            assert rows == [["client", "balance"], *[["REDACTED", "REDACTED"]] * 8]
            expect(page.get_by_text("Your role cannot receive", exact=False)).to_be_visible()
            page.get_by_role("button", name="Public columns", exact=True).click()
            expect(page.get_by_role("button", name="Download authorized CSV")).to_have_count(0)
            rows = query_download(page)
            assert rows == [["id", "channel"], *[[str(i), "UPI"] for i in range(1, 9)]]
            navigate(page, "Policy Studio")
            page.get_by_role("button", name="Preview permissions").click()
            expect(page.get_by_text("Simulated role matrix", exact=False)).to_be_visible()
            screenshot(page, check_path / "policy-studio.png")
            page.get_by_role("tab", name="Draft editor").click()
            expect(page.get_by_text("Draft restriction", exact=True)).to_be_visible()
            page.get_by_role("tab", name="Effective policy").click()
            expect(page.get_by_text("Simulated role matrix", exact=False)).to_be_visible()

            page.get_by_role("tab", name="Draft editor").click()
            select_option(page, "Column", "balance")
            select_option(page, "Role", "ANALYST")
            select_option(page, "Masking action", "REDACT")
            page.get_by_role("button", name="Add draft rule").click()
            page.get_by_role("button", name="Review and publish").click()
            page.get_by_role("button", name="Publish version", exact=True).click()
            expect(page.get_by_text("Policy v2 published and audited.")).to_be_visible()
            page.get_by_role("tab", name="Version history").click()
            expect(
                page.get_by_role("region", name="Recent audited policy publications", exact=True)
            ).to_be_visible()

            page.get_by_role("tab", name="Draft editor").click()
            select_option(page, "Masking action", "DENY")
            page.get_by_role("button", name="Add draft rule").click()
            page.get_by_role("button", name="Review and publish").click()
            external = request(
                "POST",
                "/auth/login",
                payload={"username": "dba", "password": credentials["dba"]},
            )["access_token"]
            current = request("GET", "/policies", token=external)
            request(
                "PUT",
                "/policies",
                token=external,
                payload={
                    "expected_version": current["version"],
                    "overrides": current["overrides"],
                },
            )
            request("POST", "/auth/logout", token=external, payload={})
            page.get_by_role("button", name="Publish version", exact=True).click()
            expect(page.get_by_text("The active policy changed.", exact=False)).to_be_visible()
            page.get_by_role("button", name="Cancel", exact=True).click()
            expect(
                page.get_by_role("button", name="Reload draft from active policy")
            ).to_be_visible()

            change_account(page, "analyst", credentials)
            navigate(page, "SQL Workspace")
            restricted = query_download(page)
            assert len(restricted) == 9 and all(row[1] == "REDACTED" for row in restricted[1:])
            change_account(page, "dba", credentials)

            navigate(page, "BankBench and Validation")
            expect(page.get_by_role("heading", name="7,003,133 published records")).to_be_visible()
            expect(page.get_by_text("6,200,000 indexed rows", exact=False)).to_be_visible()
            expect(
                page.get_by_role("region", name="Manifests present", exact=False)
            ).to_be_visible()
            screenshot(page, check_path / "bankbench.png")
            page.get_by_role("tab", name="Recorded evaluation").click()
            expect(page.get_by_text("0.95 target · missed", exact=True)).to_be_visible()
            screenshot(page, check_path / "bankbench-evaluation.png")
            page.get_by_role("tab", name="Live discovery runs").click()
            page.get_by_role("button", name="Measure discovery").click()
            expect(
                page.get_by_role(
                    "region", name="Live benchmark run history, latest first", exact=True
                )
            ).to_be_visible()

            navigate(page, "System Settings")
            page.get_by_role("button", name="Refresh health").click()
            page.get_by_role("button", name="Check detector").click()
            expect(page.get_by_text("Mode: rules · State: disabled")).to_be_visible()
            page.get_by_role("button", name="Run discovery").click()
            expect(page.get_by_text("Catalogue revision 2 recorded", exact=False)).to_be_visible()
            page.get_by_role("button", name="Verify chain").click()
            expect(page.get_by_text("Verified through event", exact=False)).to_be_visible()
            screenshot(page, check_path / "system-settings.png")
            check_responsive_pages(page, check_path)
            account_action(page, "Sign out")
            expect(page.get_by_text("You signed out.", exact=True)).to_be_visible()

            login(page, "support", credentials)
            navigate(page, "SQL Workspace")
            query_download(page)
            with sqlite3.connect(home / "data" / "control.sqlite") as conn:
                conn.execute("UPDATE sessions SET expiry=0 WHERE principal='support'")
            page.get_by_role("button", name="Edit SQL").click()
            expect(
                page.get_by_text("Your session expired or was revoked", exact=False)
            ).to_be_visible()
            expect(page.get_by_role("button", name="Download authorized CSV")).to_have_count(0)
            expect(page.get_by_role("textbox", name="Password")).to_have_value("")
            expect(page.get_by_test_id("stException")).to_have_count(0)
            assert not errors, errors
            browser.close()
    print(
        "Playwright verified all eight pages, four role outputs, CSV, expiry, policy publication "
        "and conflict, graph, audit, BankBench, operations and responsive layouts."
    )


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--artifacts", type=Path, default=ROOT / "artifacts" / "browser")
    parser.add_argument("--channel", default=None)
    options = parser.parse_args()
    run(options.artifacts, options.channel)
