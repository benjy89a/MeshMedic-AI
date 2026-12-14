"""Capture README screenshots of the running app with the installed Edge browser (Playwright).

Usage: python scripts/capture_screens.py https://meshmedic-ai.onrender.com docs/images
Dev-only helper (Playwright is not in requirements.txt).
"""

from __future__ import annotations

import sys
from pathlib import Path

from playwright.sync_api import sync_playwright

BASE = sys.argv[1].rstrip("/")
OUT = Path(sys.argv[2])
OUT.mkdir(parents=True, exist_ok=True)


def status_is(page, value: str, timeout_ms: int = 120_000) -> None:
    page.wait_for_function(
        "v => document.body.innerText.includes(v)", arg=value, timeout=timeout_ms
    )


with sync_playwright() as p:
    browser = p.chromium.launch(channel="msedge", headless=True)
    page = browser.new_page(viewport={"width": 1440, "height": 900}, device_scale_factor=1)
    page.goto(BASE, wait_until="networkidle", timeout=120_000)
    # Sticky header/aside would repeat mid-image in full-page captures; unstick them for screenshots only.
    page.add_style_tag(content="header { position: static !important; }")
    page.screenshot(path=str(OUT / "01_home.png"))

    # Sample 1: diagnosis -> HITL approval pause
    page.get_by_role("button", name="① 노멀 반전 + 중복 버텍스").click()
    status_is(page, "awaiting_approval")
    page.wait_for_timeout(1500)
    page.screenshot(path=str(OUT / "02_awaiting_approval.png"), full_page=True)

    for op in ("merge_vertices", "fix_normals"):
        page.locator(f"input[type=checkbox][value={op}]").check()
    page.get_by_role("button", name="승인 및 메시 복구 실행").click()
    status_is(page, "verdict: PASS")
    page.wait_for_timeout(2000)
    page.screenshot(path=str(OUT / "03_repaired.png"), full_page=True)

    page.get_by_role("button", name="원본 보기").click()
    page.wait_for_timeout(1500)
    page.locator("canvas").first.screenshot(path=str(OUT / "04_original_view.png"))
    page.get_by_role("button", name="복구본 보기").click()
    page.wait_for_timeout(1500)
    page.locator("canvas").first.screenshot(path=str(OUT / "05_repaired_view.png"))

    browser.close()
print("saved to", OUT)
