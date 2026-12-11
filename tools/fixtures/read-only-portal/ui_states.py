#!/usr/bin/env python3
"""Public ordinary UI behavior checks on an invented, local-only portal."""
import argparse
import json
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import time
from urllib.parse import parse_qs, urlsplit

from playwright.sync_api import sync_playwright


def ready(process, port_file):
    for _ in range(100):
        if process.poll() is not None:
            raise RuntimeError("fixture exited before readiness")
        value = port_file.read_text().strip()
        if value.isdigit():
            return int(value)
        time.sleep(0.05)
    raise RuntimeError("fixture not ready")


def submit(page, query):
    page.get_by_role("textbox", name="Search").fill(query)
    page.get_by_role("button", name="Search").click()


def check(browser, source, out, baseline=False):
    with tempfile.TemporaryDirectory() as work:
        root = Path(work)
        state = root / "state"
        state.mkdir()
        port_file = root / "port"
        with port_file.open("w") as stream:
            process = subprocess.Popen([sys.executable, str(source), "serve", "--state", str(state)],
                                       stdout=stream, stderr=subprocess.PIPE, text=True)
            page = None
            try:
                port = ready(process, port_file)
                url = f"http://127.0.0.1:{port}"
                page = browser.new_page(viewport={"width": 960, "height": 640})
                page.add_init_script("""
                    window.completedFixtureJson=0;
                    const originalJson=Response.prototype.json;
                    Response.prototype.json=async function(...args){
                        const value=await originalJson.apply(this,args);
                        window.completedFixtureJson++;
                        return value;
                    };
                """)
                page.goto(url, wait_until="domcontentloaded")
                atlas = page.request.get(url + "/api/search?q=Atlas").json()
                held = []

                def route_search(route):
                    query = parse_qs(urlsplit(route.request.url).query).get("q", [""])[0]
                    if query == "Atlas":
                        held.append(route)
                    else:
                        route.continue_()

                page.route("**/api/search?**", route_search)
                submit(page, "Atlas")
                for _ in range(60):
                    if held:
                        break
                    page.wait_for_timeout(50)
                assert len(held) == 1, "older request was not held"
                submit(page, "Orchard")
                page.locator('#results li[data-item-id="fixture-2"]').wait_for()
                assert page.locator("#results li").all_text_contents() == ["Sample Orchard"]
                with page.expect_response(lambda r: "q=Atlas" in r.url):
                    held.pop().fulfill(status=200, json=atlas)
                page.wait_for_function("window.completedFixtureJson === 2")
                page.evaluate("new Promise(resolve => requestAnimationFrame(() => requestAnimationFrame(resolve)))")
                observed = page.locator("#results li").all_text_contents()
                if baseline:
                    assert observed == ["Sample Orchard", "Sample Atlas"], observed
                    print("BASELINE_STALE_RESULT_REPRODUCED", flush=True)
                    return
                assert observed == ["Sample Orchard"], observed
                assert page.locator("#status").get_attribute("data-instance") == atlas["instance"]
                assert page.locator("#status").get_attribute("data-state") == "success"
                page.screenshot(path=str(out / "desktop-success.png"))
                page.unroute("**/api/search?**")
                submit(page, "not-present")
                page.locator('#status[data-state="empty"]').wait_for()
                assert page.get_by_role("status").inner_text() == "No matching results"
                assert page.locator("#results li").count() == 0
                page.screenshot(path=str(out / "desktop-empty.png"))
                submit(page, "")
                page.locator('#status[data-state="error"]').wait_for()
                assert page.get_by_role("status").inner_text() == "Search failed"
                assert page.locator("#status").get_attribute("data-instance") is None
                assert page.locator("#results li").count() == 0
                page.screenshot(path=str(out / "desktop-error.png"))
                page.set_viewport_size({"width": 375, "height": 667})
                page.get_by_role("textbox", name="Search").fill("Orchard")
                page.get_by_role("textbox", name="Search").press("Enter")
                page.locator('#results li[data-item-id="fixture-2"]').wait_for()
                assert page.evaluate("document.documentElement.scrollWidth <= window.innerWidth")
                page.screenshot(path=str(out / "mobile-success.png"))
                print("CURRENT_STALE_RESULT_IGNORED_EMPTY_ERROR_KEYBOARD_RESPONSIVE_PASS", flush=True)
            finally:
                if page is not None:
                    page.close()
                process.terminate()
                try:
                    process.communicate(timeout=5)
                except subprocess.TimeoutExpired:
                    process.kill()
                    process.communicate()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--baseline", type=Path, required=True)
    parser.add_argument("--current", type=Path, required=True)
    parser.add_argument("--screenshots", type=Path, required=True)
    args = parser.parse_args()
    args.screenshots.mkdir(parents=True, exist_ok=True)
    with sync_playwright() as pw:
        chrome = shutil.which("google-chrome") or shutil.which("chromium")
        assert chrome
        browser = pw.chromium.launch(executable_path=chrome, timeout=10000)
        try:
            check(browser, args.baseline.resolve(), args.screenshots, baseline=True)
            check(browser, args.current.resolve(), args.screenshots)
        finally:
            browser.close()


if __name__ == "__main__":
    main()
