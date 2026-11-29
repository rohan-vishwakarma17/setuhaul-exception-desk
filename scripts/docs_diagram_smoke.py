"""Browser regression checks for the documentation viewer; API responses are fixtures.

Start the built frontend, then run this script with DOCS_TEST_URL set to its URL.
No database, credentials or live model calls are used.
"""
from __future__ import annotations

import os
from pathlib import Path

from playwright.sync_api import expect, sync_playwright

ROOT = Path(__file__).resolve().parents[1]
BASE = os.environ.get("DOCS_TEST_URL", "http://127.0.0.1:5173")


def main() -> None:
    docs = {p.stem: p.read_text() for p in (ROOT / "docs").glob("*.md") if "```mermaid" in p.read_text()}
    docs.update({
        "invalid": "```mermaid\nthis is invalid\n```\n\n```python\nprint(42)\n```",
        "slow": "# Older document",
        "fast": "# Latest document",
        "unavailable": "",
    })
    with sync_playwright() as playwright:
        browser = playwright.chromium.launch()
        page = browser.new_page(viewport={"width": 1440, "height": 1000})
        errors, pending = [], []
        page.on("pageerror", lambda error: errors.append(str(error)))
        page.add_init_script("""sessionStorage.setItem('setuhaul.session', JSON.stringify({
            mode: 'dev', token: 'test', me: {role: 'REVIEWER', principal_id: 'reviewer'}
        }))""")

        def route(request):
            path = request.request.url.split("/api/")[1]
            if path == "coordinator/docs":
                payload = {"docs": [{"key": k, "file": k + ".md", "title": k} for k in docs]}
            elif path == "coordinator/docs/slow":
                pending.append(request)
                return
            elif path == "coordinator/docs/unavailable":
                request.fulfill(status=503, json={"message": "Document temporarily unavailable"})
                return
            elif path.startswith("coordinator/docs/"):
                payload = {"markdown": docs[path.split("/")[-1]]}
            else:
                payload = {"cases": []}
            request.fulfill(json=payload)

        page.route("**/api/**", route)
        for key, source in docs.items():
            if key in {"slow", "fast", "unavailable"}:
                continue
            page.goto(f"{BASE}/?doc={key}#/phases/{key}")
            if key == "invalid":
                expect(page.get_by_text("Unable to display this diagram.")).to_be_visible(timeout=30000)
                expect(page.locator("code.language-python")).to_have_text("print(42)\n")
            else:
                expect(page.locator(".doc-diagram svg")).to_have_count(source.count("```mermaid"), timeout=60000)
                expect(page.get_by_text("Unable to display this diagram.")).to_have_count(0)
                page.set_viewport_size({"width": 390, "height": 844})
                assert page.evaluate("document.documentElement.scrollWidth <= window.innerWidth")
                page.set_viewport_size({"width": 1440, "height": 1000})
            print(f"PASS: {key}", flush=True)

        nav = page.get_by_role("navigation", name="Documents")
        with page.expect_request("**/api/coordinator/docs/slow"):
            nav.get_by_role("button", name="slow", exact=True).click()
        nav.get_by_role("button", name="fast", exact=True).click()
        expect(page.get_by_role("heading", name="Latest document")).to_be_visible()
        assert pending
        for request in pending:
            request.fulfill(json={"markdown": docs["slow"]})
        page.wait_for_timeout(300)
        expect(page.get_by_role("heading", name="Latest document")).to_be_visible()
        expect(page.get_by_role("heading", name="Older document")).to_have_count(0)
        print("PASS: late responses cannot replace the selected document", flush=True)

        page.evaluate("location.hash = '#/phases/unavailable'")
        expect(page.get_by_text("Document temporarily unavailable", exact=True)).to_be_visible()
        expect(page.get_by_text("Loading…", exact=True)).to_have_count(0)
        page.evaluate("location.hash = '#/phases/fast'")
        expect(page.get_by_role("heading", name="Latest document")).to_be_visible()
        expect(page.get_by_text("Document temporarily unavailable", exact=True)).to_have_count(0)
        assert not errors, errors
        print("PASS: hash navigation and recovery after a failed document request", flush=True)
        browser.close()


if __name__ == "__main__":
    main()
