"""Scripted Chromium walkthrough for a seeded, disposable TerraSync demo."""

import argparse
import io
import threading
from pathlib import Path

from PIL import Image, ImageDraw
from playwright.sync_api import expect, sync_playwright
from werkzeug.serving import make_server

from app import DEMO_MODE, app


def synthetic_photo(repaired):
    image = Image.new("RGB", (240, 160), "#213b49")
    draw = ImageDraw.Draw(image)
    draw.rectangle((0, 115, 240, 160), fill="#34443d")
    if repaired:
        draw.polygon([(140, 38), (168, 122), (106, 122)], fill="#cfb37e")
    draw.line((96, 119, 96, 41, 141, 41), fill="#acb8b7", width=5)
    draw.ellipse((132, 37, 147, 44), fill="#ffe4a2" if repaired else "#5b6668")
    data = io.BytesIO()
    image.save(data, format="PNG")
    return {"name": "synthetic-streetlight.png", "mimeType": "image/png", "buffer": data.getvalue()}


def open_role(page, base, role):
    page.goto(base + "/demo")
    page.get_by_role("button", name=role, exact=True).click()
    page.wait_for_url("**/*-app.html")


def workflow(page, base, title, mode, screenshots, issues_with_pin):
    open_role(page, base, "Citizen")
    page.get_by_role("button", name="Report", exact=True).click()
    page.locator("#demo-provider").select_option(mode)
    page.locator("#in-title").fill(title)
    page.locator("#in-desc").fill("Synthetic report. The light at the pedestrian crossing is out.")
    page.locator('#cat-grid [data-cat="light"]').click()
    page.locator("#report-ward").select_option(label="Alpha 1, Greater Noida")
    if issues_with_pin:
        page.locator("#loc-refresh-btn").click()
        expect(page.locator("#loc-status")).to_contain_text("GPS location captured")
    page.locator("#upload-input").set_input_files(synthetic_photo(False))
    page.route("**/api/issues", lambda route: route.abort() if route.request.method == "POST" else route.continue_())
    page.get_by_role("button", name="Review report").click()
    page.get_by_role("button", name="Confirm and submit").click()
    expect(page.locator("#report-message")).to_contain_text("Connection lost")
    page.unroute("**/api/issues")
    page.get_by_role("button", name="Confirm and submit").click()
    expect(page.locator("#report-message")).to_contain_text("Report received")
    reason = "Provider unavailable" if mode == "outage" else "Accepted validated recommendation"
    expect(page.locator("#report-message")).to_contain_text(reason)

    open_role(page, base, "Supervisor")
    expect(page.get_by_role("heading", name="City operations")).to_be_visible()
    page.get_by_role("button", name="Light theme").click()
    expect(page.get_by_role("button", name="Dark theme")).to_have_attribute("aria-pressed", "true")
    page.get_by_role("button", name="Dark theme").click()
    page.locator("#filter-query").fill(title)
    row=page.get_by_role("button", name=title, exact=False)
    expect(page.locator("#map-count")).to_have_text("1 mapped" if issues_with_pin else "0 mapped")
    with page.expect_download() as download:
        page.get_by_role("button", name="Export CSV").click()
    export = download.value.path().read_text()
    assert len(export.splitlines()) == 2 and "Alpha 1, Greater Noida" in export, export
    row.focus()
    page.keyboard.press("Enter")
    expect(page.locator("#detail")).to_contain_text(reason)
    expect(page.locator("#detail")).to_contain_text("Electrical")
    page.get_by_label("Field worker", exact=True).select_option(label="Dev Mehta")
    page.get_by_role("button", name="Save assignment").click()
    expect(page.locator("#detail")).to_contain_text("Dev Mehta")
    expect(page.locator("#page-message")).to_contain_text("updated")
    page.get_by_role("button", name="Reports & audit").click()
    expect(page.get_by_role("heading", name="Civic performance", exact=False)).to_be_visible()
    page.get_by_label("Compare previous period").check()
    page.get_by_role("button",name="Run report").click()
    expect(page.get_by_role("heading",name="Previous period",exact=False)).to_be_visible()
    if screenshots and issues_with_pin:
        page.locator("#management-dialog").screenshot(path=screenshots/"terrasync-civic-report.png", animations="disabled")
    page.get_by_role("button", name="Audit trail").click()
    expect(page.locator("#management-output")).to_contain_text("Worker assigned")
    page.get_by_role("button", name="Close", exact=True).click()
    if screenshots and issues_with_pin:
        page.locator("#filter-query").fill("")
        page.screenshot(path=screenshots/"terrasync-operations.png", full_page=True, animations="disabled")
        page.locator(".workspace").screenshot(path=screenshots/"operations-preview.png", animations="disabled")

    if screenshots and issues_with_pin:
        page.set_viewport_size({"width":390,"height":844})
    open_role(page, base, "Field worker")
    expect(page.get_by_role("heading", name="Field assignments")).to_be_visible()
    page.get_by_role("button", name=title, exact=False).click()
    page.get_by_role("button", name="Acknowledge").click()
    page.get_by_role("button", name="Start or resume work").click()
    expect(page.get_by_role("button", name="Mark resolved")).to_be_visible()
    page.get_by_label("Work note").fill("Replaced the failed lamp.")
    page.get_by_role("button", name="Save note").click()
    expect(page.locator(".timeline")).to_contain_text("Replaced the failed lamp.")
    page.get_by_label("Repair photo (up to 4 MB)").set_input_files(synthetic_photo(True))
    page.get_by_role("button", name="Upload repair photo").click()
    expect(page.get_by_role("img", name="Field repair photo")).to_be_visible()
    if screenshots and issues_with_pin:
        page.screenshot(path=screenshots/"terrasync-field-mobile.png", full_page=True, animations="disabled")
    page.get_by_role("button", name="Mark resolved").click()
    expect(page.locator("#detail")).to_contain_text("Resolved")

    open_role(page, base, "Citizen")
    page.get_by_role("button", name="My reports", exact=True).click()
    card=page.locator(".myreport-card").filter(has_text=title)
    expect(card.get_by_role("img", name="Field worker repair evidence")).to_be_visible()
    card.get_by_role("button", name="Yes, fixed").click()
    expect(card.get_by_text("Verified", exact=True).first).to_be_visible()
    page.get_by_role("button",name="Updates",exact=True).click()
    expect(page.locator("#alerts-list")).to_contain_text("Repair verified")
    page.get_by_role("button",name="My reports",exact=True).click()
    if screenshots and issues_with_pin:
        page.screenshot(path=screenshots/"terrasync-citizen-mobile.png", full_page=True, animations="disabled")
        page.set_viewport_size({"width":1440,"height":1000})


def main():
    parser=argparse.ArgumentParser()
    parser.add_argument("--chromium")
    parser.add_argument("--screenshots",type=Path)
    args=parser.parse_args()
    if not DEMO_MODE:
        parser.error("run this against a seeded, isolated demo database")
    if args.screenshots:
        args.screenshots.mkdir(parents=True,exist_ok=True)
    server=make_server("127.0.0.1",0,app,threaded=True)
    threading.Thread(target=server.serve_forever,daemon=True).start()
    base=f"http://127.0.0.1:{server.server_port}"
    with sync_playwright() as playwright:
        browser=playwright.chromium.launch(
            executable_path=args.chromium, args=["--no-sandbox","--disable-dev-shm-usage","--disable-breakpad",
                                                 "--disable-crash-reporter","--no-zygote","--single-process"],
        )
        context=browser.new_context(
            viewport={"width":1440,"height":1000},geolocation={"latitude":28.4729,"longitude":77.5017},
            permissions=["geolocation"],
        )
        context.route("**/nominatim.openstreetmap.org/**",lambda route:route.fulfill(json={"display_name":"Demonstration crossing"}))
        context.route("https://tile.openstreetmap.org/**",lambda route:route.abort())
        page=context.new_page()
        page.set_default_timeout(9000)
        errors=[]
        page.on("pageerror",lambda error:errors.append(str(error)))
        page.goto(base + "/")
        expect(page.get_by_role("link", name="Try Demo")).to_be_visible()
        preview = page.get_by_role("img", name="TerraSync operations demo showing the incident map, queue, and case")
        expect(preview).to_be_visible()
        assert preview.evaluate("(image) => image.complete && image.naturalWidth > 0")
        if args.screenshots:
            page.screenshot(path=args.screenshots / "terrasync-landing.png", full_page=True, animations="disabled")
        workflow(page,base,"Crossing light offline","simulated",args.screenshots,True)
        workflow(page,base,"Bus stop lamp offline","outage",None,False)
        assert not errors, errors
        browser.close()
    server.shutdown()
    print("Browser smoke passed: ward selection, upload, network retry, keyboard selection, filtered CSV, assignment, evidence, verification, and outage.")


if __name__=="__main__":
    main()
