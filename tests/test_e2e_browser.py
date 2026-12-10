"""CivicSync — Playwright Browser E2E, Accessibility, and Screenshot Verification."""

import os
import sys
from playwright.sync_api import sync_playwright

BASE_URL = os.environ.get("CIVICSYNC_E2E_URL", "http://127.0.0.1:5055")
SHOT_DIR = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "docs", "screenshots")
os.makedirs(SHOT_DIR, exist_ok=True)


def run_e2e():
    errors = []
    server_500s = []

    with sync_playwright() as p:
        try:
            browser = p.chromium.launch(headless=True, channel="chrome")
        except Exception:
            try:
                browser = p.chromium.launch(headless=True, channel="msedge")
            except Exception:
                browser = p.chromium.launch(headless=True)
        context = browser.new_context(viewport={"width": 1440, "height": 900})
        page = context.new_page()

        page.on("pageerror", lambda err: errors.append(f"{page.url}: {err}"))
        page.on("response", lambda resp: server_500s.append(f"{resp.status} {resp.url}") if resp.status >= 500 else None)

        # 1. Landing Page + Live Metrics + Interactive Walkthrough
        page.goto(f"{BASE_URL}/", wait_until="networkidle")
        page.wait_for_timeout(800)
        assert "The operating system for better cities." in page.content()
        assert page.locator("main").count() == 1, "Missing <main> landmark on /"
        assert page.locator("h1").count() == 1, "Missing <h1> on /"
        total_txt = page.locator("#st-total").inner_text().strip()
        assert total_txt != "—" and int(total_txt) >= 1, f"Landing stats did not load: {total_txt}"
        page.screenshot(path=os.path.join(SHOT_DIR, "01-landing.png"), full_page=False)

        # 2. Public Transparency Portal
        page.goto(f"{BASE_URL}/transparency", wait_until="networkidle")
        page.wait_for_timeout(800)
        assert page.locator("#pub-issues tr").count() >= 1
        page.screenshot(path=os.path.join(SHOT_DIR, "02-transparency.png"), full_page=False)

        # 3. Citizen Login -> Demo Citizen Sign In -> Citizen Portal
        page.goto(f"{BASE_URL}/citizen/login", wait_until="networkidle")
        page.click("#quick-demo-citizen")
        page.wait_for_url("**/citizen**", timeout=10000)
        page.wait_for_load_state("networkidle")
        page.wait_for_timeout(800)
        assert page.locator("#cat-grid .cat-tile").count() >= 8

        # Fill report, place map pin at Sector 62, run AI & duplicate preview, then submit
        page.fill("#in-title", "Streetlight outage at Sector 62 gate")
        page.fill("#in-desc", "Pole is dark near IT Park road causing pedestrian hazard.")
        page.locator("#picker-map").click()
        page.click("#btn-preview-ai")
        page.wait_for_selector("#btn-apply-ai", timeout=10000)
        assert "Sector 62, Noida" in page.locator("#preview-box").inner_text()
        page.screenshot(path=os.path.join(SHOT_DIR, "03-citizen-portal.png"), full_page=False)

        page.click("#btn-submit-report")
        page.wait_for_selector("#submitted-receipt:visible", timeout=8000)
        page.click('.cit-tab[data-tab="myreports"]')
        page.wait_for_timeout(500)
        assert "Streetlight outage at Sector 62 gate" in page.locator("#my-reports-list").inner_text()

        # 4. Staff Login -> Demo Admin -> Municipal Command Center
        page.goto(f"{BASE_URL}/staff/login", wait_until="networkidle")
        page.click('.demo-role-btn[data-code="DEMO-ADMIN"]')
        page.wait_for_url("**/command**", timeout=10000)
        page.wait_for_load_state("networkidle")
        page.wait_for_timeout(900)
        assert page.locator("#ov-kpis .kpi-box").count() == 6
        page.screenshot(path=os.path.join(SHOT_DIR, "04-command-overview.png"), full_page=False)

        # Operations Workspace
        page.click('.nav-item[data-view="workspace"]')
        page.wait_for_timeout(900)
        assert page.locator("#wo-table-body tr").count() >= 1
        page.screenshot(path=os.path.join(SHOT_DIR, "05-operations-workspace.png"), full_page=False)

        # Geospatial Intelligence
        page.click('.nav-item[data-view="geospatial"]')
        page.wait_for_timeout(1200)
        page.screenshot(path=os.path.join(SHOT_DIR, "06-geospatial-intelligence.png"), full_page=False)

        # AI Trust Center
        page.click('.nav-item[data-view="ai-trust"]')
        page.wait_for_timeout(700)
        assert page.locator("#ai-decisions-body tr").count() >= 1
        page.screenshot(path=os.path.join(SHOT_DIR, "07-ai-trust-center.png"), full_page=False)

        # City Pulse & Risk
        page.click('.nav-item[data-view="pulse"]')
        page.wait_for_timeout(700)
        page.screenshot(path=os.path.join(SHOT_DIR, "08-city-pulse.png"), full_page=False)

        # CivicSync Copilot
        page.click('.nav-item[data-view="copilot"]')
        page.click('#copilot-prompts button[data-cq*="overdue"]')
        page.wait_for_timeout(800)
        assert "Ward SLA status" in page.locator("#copilot-log").inner_text() or "Citations:" in page.locator("#copilot-log").inner_text()

        # Command Palette (Ctrl+K)
        page.keyboard.press("Control+k")
        page.wait_for_selector("#cs-palette-modal.open", timeout=3000)
        page.fill("#cs-palette-input", "TS-")
        page.wait_for_timeout(500)
        page.screenshot(path=os.path.join(SHOT_DIR, "09-command-palette.png"), full_page=False)
        page.keyboard.press("Escape")

        # 5. Mobile Field Worker Workspace
        mob_ctx = browser.new_context(viewport={"width": 390, "height": 844})
        mob_page = mob_ctx.new_page()
        mob_page.on("pageerror", lambda err: errors.append(f"{mob_page.url}: {err}"))
        mob_page.goto(f"{BASE_URL}/staff/login", wait_until="networkidle")
        mob_page.click('.demo-role-btn[data-code="DEMO-WORK"]')
        mob_page.wait_for_url("**/field**", timeout=10000)
        mob_page.wait_for_load_state("networkidle")
        mob_page.wait_for_timeout(700)
        mob_page.screenshot(path=os.path.join(SHOT_DIR, "10-field-worker-mobile.png"), full_page=False)

        browser.close()

    if errors:
        print("BROWSER JS ERRORS:", errors)
        sys.exit(1)
    if server_500s:
        print("SERVER 500s:", server_500s)
        sys.exit(1)
    print("Playwright E2E + Accessibility + Screenshot capture PASSED (10 screenshots saved).")


if __name__ == "__main__":
    run_e2e()
