"""CI only. Capture a seeded, disposable mock installation after login."""

import os
import subprocess
from pathlib import Path

from playwright.sync_api import sync_playwright

if os.environ.get("GITHUB_ACTIONS") != "true":
    raise SystemExit("Run in disposable CI only")
out = Path("screenshots")
out.mkdir(exist_ok=True)
token = subprocess.check_output(
    ["docker", "compose", "exec", "-T", "proxy-api", "cat", "/tmp/admin-token"],
    text=True,
).strip()
with sync_playwright() as p:
    browser = p.chromium.launch()
    page = browser.new_page(
        viewport={"width": 1440, "height": 950}, reduced_motion="reduce"
    )
    page.goto("http://127.0.0.1:8080")
    page.get_by_placeholder("Enter your admin token").fill(token)
    page.get_by_role("button", name="Sign in").click()
    page.get_by_text("Mock upstream", exact=True).wait_for()
    page.locator(".recharts-surface").first.wait_for()
    for page_name in ["Overview", "Virtual keys", "Requests", "API", "Audit"]:
        page.get_by_role("button", name=page_name, exact=True).click()
        page.get_by_role("heading", level=1).first.wait_for()
        page.screenshot(
            path=out / (page_name.lower().replace(" ", "-") + ".png"),
            animations="disabled",
        )
    browser.close()
