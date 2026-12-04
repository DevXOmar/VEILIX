"""Exercise the running Streamlit application with Playwright and save synthetic screenshots."""

import argparse
import json
import os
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
    page.get_by_text(title, exact=True).click()
    expect(page.get_by_role("heading", name=title, exact=True)).to_be_visible()


def run(check_path: Path, browser_channel: str | None) -> None:
    check_path.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix="veilix-browser-") as directory, ExitStack() as tools:
        home = Path(directory)
        os.environ["VEILIX_API"] = f"http://127.0.0.1:{API_PORT}"
        initialize(home / "data", home / ".env")
        credentials = json.loads((home / "data" / "credentials.json").read_text())
        env = {**os.environ, "STREAMLIT_BROWSER_GATHER_USAGE_STATS": "false"}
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
                stderr=subprocess.DEVNULL,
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
            page.goto(url)
            login(page, "support", credentials)
            navigate(page, "SQL Workspace")
            page.get_by_role("button", name="Explain").click()
            expect(page.get_by_text("Authorized", exact=False).first).to_be_visible()
            page.get_by_role("button", name="Run query").click()
            expect(page.get_by_role("heading", name="Released rows")).to_be_visible()
            page.screenshot(path=check_path / "query-support.png", full_page=True)
            with page.expect_download() as downloaded:
                page.get_by_role("button", name="Download authorized CSV").click()
            content = downloaded.value.path().read_text()
            assert "A***,REDACTED" in content and "Anaya" not in content and "42500" not in content
            editor = page.get_by_role("textbox", name="Read-only SQL")
            editor.fill("SELECT id FROM accounts WHERE balance > 42500")
            page.get_by_role("button", name="Run query").click()
            expect(
                page.get_by_text("The active policy prohibits filtering on this column.")
            ).to_be_visible()
            assert page.get_by_role("button", name="Download authorized CSV").count() == 0
            page.get_by_role("button", name="Switch account").click()
            login(page, "auditor", credentials)
            navigate(page, "Audit Explorer")
            page.get_by_role("button", name="Verify chain").click()
            expect(page.get_by_text("Verified through event", exact=False)).to_be_visible()
            page.screenshot(path=check_path / "audit-explorer.png", full_page=True)
            navigate(page, "Sensitivity Graph")
            expect(page.get_by_text("Focus column", exact=True)).to_be_visible()
            expect(page.locator(".js-plotly-plot").first).to_be_visible()
            expect(page.get_by_text("Verified through event", exact=False)).to_have_count(0)
            page.screenshot(path=check_path / "relationship-graph.png", full_page=True)
            navigate(page, "Sensitivity Catalogue")
            expect(page.get_by_text("Inspect evidence", exact=True)).to_be_visible()
            page.set_viewport_size({"width": 390, "height": 844})
            expect(page.get_by_test_id("stSidebar")).to_have_attribute("data-collapsed", "true")
            page.wait_for_function(
                "() => document.querySelector('[data-testid=stSidebar]')"
                ".getBoundingClientRect().right <= 1"
            )
            expect(
                page.get_by_role("heading", name="Sensitivity Catalogue", exact=True)
            ).to_be_visible()
            assert page.evaluate("document.documentElement.scrollWidth <= window.innerWidth")
            page.screenshot(path=check_path / "catalogue-mobile.png", full_page=True)
            browser.close()
    print(
        "Playwright verified sign-in, role change, query, denial, export, graph, audit and mobile."
    )


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--artifacts", type=Path, default=ROOT / "artifacts" / "browser")
    parser.add_argument("--channel", default=None)
    options = parser.parse_args()
    run(options.artifacts, options.channel)
