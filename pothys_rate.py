"""Read the Pothys Swarna Mahal 22KT Tamil Nadu rate and save it to pothys.json.

Reference only and independent of gold_tracker.py: the page shows this price next to
the Saravana 22K price only when the two differ. Any failure writes price null and
exits 0, so it never affects the Saravana tracking or the workflow result.
"""
from __future__ import annotations

import json
import re
from datetime import datetime, timezone
from pathlib import Path

URL = "https://www.pothysswarnamahal.com/"
HERE = Path(__file__).parent
JSON_PATH = HERE / "pothys.json"
PAGE_TIMEOUT_MS = 60_000
RATES_TIMEOUT_MS = 45_000
READY_JS = r"""() => document.body && /GOLD\s*[-–]\s*22KT/i.test(document.body.innerText)"""
# Example page text: "GOLD - 22KT - 1G Rs. TN: 12010 - KL: 12010"
PATTERNS = [
    r"GOLD\s*[-–]\s*22KT\s*[-–]\s*1G\s*(?:Rs\.?|₹)\s*TN\s*:\s*([\d,]+(?:\.\d{1,2})?)",
    r"GOLD\s*[-–]\s*22KT\s*[-–]\s*1G\s*Rs\.?\s*TN\s*:\s*([\d,]+)",
    r"22KT\s*[-–]\s*1G\s*Rs\.?\s*TN\s*:\s*([\d,]+)",
]


def fetch_text() -> str:
    """Render the Pothys home page and return its visible text."""
    from playwright.sync_api import sync_playwright

    with sync_playwright() as pw:
        browser = pw.chromium.launch()
        try:
            page = browser.new_page()
            print(f"Opening website: {URL}", flush=True)
            response = page.goto(URL, wait_until="domcontentloaded", timeout=PAGE_TIMEOUT_MS)
            if response:
                print(f"HTTP status: {response.status}", flush=True)
            page.wait_for_function(READY_JS, timeout=RATES_TIMEOUT_MS)
            return page.locator("body").inner_text()
        finally:
            browser.close()


def parse_rate(text: str) -> float | None:
    """Return the 22KT 1 g Tamil Nadu rate, or None when it is missing or not positive."""
    normalized = re.sub(r"\s+", " ", text)
    for pattern in PATTERNS:
        match = re.search(pattern, normalized, re.IGNORECASE)
        if match:
            rate = float(match.group(1).replace(",", ""))
            return rate if rate > 0 else None
    return None


def print_debug_lines(text: str) -> None:
    print("DEBUG: Gold-related website text:", flush=True)
    for line in text.splitlines():
        if "GOLD" in line.upper() or "22KT" in line.upper():
            print(line.strip(), flush=True)


def write_result(result: dict) -> dict:
    JSON_PATH.write_text(json.dumps(result, ensure_ascii=False, indent=1), encoding="utf-8")
    return result


def run() -> dict:
    """Fetch, parse and save the Pothys rate. Never raises for page or parse problems."""
    checked = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    try:
        from playwright.sync_api import Error as PlaywrightError
    except ImportError:
        return write_result({"price": None, "checked": checked, "error": "playwright not installed"})
    try:
        text = fetch_text()
    except PlaywrightError as exc:
        reason = (str(exc).splitlines() or [type(exc).__name__])[0][:200]
        print(f"Pothys page load failed: {reason}", flush=True)
        return write_result({"price": None, "checked": checked, "error": "page load failed"})
    price = parse_rate(text)
    if price is None:
        print_debug_lines(text)
        return write_result({"price": None, "checked": checked, "error": "22KT TN rate not found"})
    print(f"22KT Tamil Nadu Gold Rate (Pothys): ₹{price:,.2f}/gram", flush=True)
    return write_result({"price": price, "checked": checked})


if __name__ == "__main__":
    run()
