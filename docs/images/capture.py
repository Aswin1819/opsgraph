"""Capture the README screenshots from a running local stack (web :3102, API :8102).

    backend\\.venv\\Scripts\\python docs\\images\\capture.py [--base http://localhost:3102]

Uses an installed Chrome/Edge through Playwright (nothing is downloaded). The Ask screenshot sends one
real question to whatever LLM provider the API is running with.
"""

from __future__ import annotations

import argparse
from pathlib import Path

from playwright.sync_api import Page, sync_playwright

OUT = Path(__file__).resolve().parent
QUESTION = "Which 10 suppliers received the most award money?"

SHOTS = [  # (file, path, theme, width, height)
    ("dashboard-light.png", "/", "light", 1440, 1000),
    ("dashboard-dark.png", "/", "dark", 1440, 1000),
    ("suppliers-light.png", "/suppliers", "light", 1440, 1000),
    ("pipelines-light.png", "/pipelines", "light", 1440, 1100),
    ("er-dark.png", "/er", "dark", 1440, 1100),
    ("dashboard-mobile.png", "/", "light", 390, 1200),
]


def launch(p):  # an installed browser; nothing is downloaded
    for channel in ("chrome", "msedge"):
        try:
            return p.chromium.launch(channel=channel)
        except Exception:  # noqa: S112 - that browser isn't installed; try the next one
            continue
    return p.chromium.launch()


def open_page(browser, base: str, path: str, theme: str, width: int, height: int) -> Page:
    ctx = browser.new_context(viewport={"width": width, "height": height}, device_scale_factor=1)
    ctx.add_init_script(f"localStorage.setItem('theme', '{theme}')")
    page = ctx.new_page()
    page.goto(base + path, wait_until="networkidle")
    page.wait_for_timeout(800)  # let skeletons resolve and charts settle
    return page


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--base", default="http://localhost:3102")
    a = ap.parse_args()
    with sync_playwright() as p:
        browser = launch(p)
        for name, path, theme, w, h in SHOTS:
            page = open_page(browser, a.base, path, theme, w, h)
            page.screenshot(path=OUT / name)
            page.context.close()
            print("wrote", name)
        page = open_page(browser, a.base, "/ask", "light", 1440, 1100)
        page.get_by_role("textbox").first.fill(QUESTION)
        page.keyboard.press("Enter")
        page.get_by_text("Executed SQL", exact=False).first.wait_for(timeout=180_000)
        page.wait_for_timeout(500)
        page.screenshot(path=OUT / "ask-light.png")
        print("wrote ask-light.png")
        browser.close()


if __name__ == "__main__":
    main()
