"""
Saravana Elite gold rate tracker.

The rates page is a JavaScript app, so a plain requests.get() sees an empty
page. This script opens it in a headless browser (Playwright), reads the
rendered text, pulls out the 24K / 22K / 18K per-gram rates and stores them
in a local SQLite file.

Setup:
    pip install playwright
    playwright install chromium

Usage:
    python gold_tracker.py --discover   # look at what the page returns (run this first)
    python gold_tracker.py              # fetch and save today's rates
    python gold_tracker.py --history    # show saved rates

Schedule it (Linux/Mac cron, every 2 hours):
    0 */2 * * * cd /path/to/folder && python gold_tracker.py
"""
import argparse
import re
import sqlite3
from datetime import datetime
from pathlib import Path

from playwright.sync_api import sync_playwright

URL = "https://saravanaelite.com/#/gold-rates"
DB_PATH = Path(__file__).with_name("gold_rates.db")
KARATS = ("24", "22", "18")


def fetch_page():
    """Render the page; return (visible text, list of JSON API responses)."""
    api_hits = []
    with sync_playwright() as p:
        browser = p.chromium.launch()
        page = browser.new_page()

        def on_response(resp):
            if "json" in (resp.headers.get("content-type") or ""):
                try:
                    api_hits.append((resp.url, resp.json()))
                except Exception:
                    pass

        page.on("response", on_response)
        page.goto(URL, wait_until="networkidle")
        page.wait_for_timeout(2000)  # let the app finish drawing
        text = page.inner_text("body")
        browser.close()
    return text, api_hits


def parse_rates(text):
    """Find '22K ... 11,490' style numbers. Adjust the regex if the layout differs."""
    rates = {}
    for k in KARATS:
        pattern = rf"{k}\s*(?:K|KT|Karat|Carat)\b[^\d]*?([\d,]{{4,}}(?:\.\d+)?)"
        m = re.search(pattern, text, re.I)
        if m:
            rates[f"{k}K"] = float(m.group(1).replace(",", ""))
    return rates


def init_db():
    con = sqlite3.connect(DB_PATH)
    con.execute(
        """CREATE TABLE IF NOT EXISTS rates (
               ts TEXT, karat TEXT, price REAL)"""
    )
    return con


def save(rates):
    con = init_db()
    ts = datetime.now().isoformat(timespec="seconds")
    for karat, price in rates.items():
        prev = con.execute(
            "SELECT price FROM rates WHERE karat=? ORDER BY ts DESC LIMIT 1",
            (karat,),
        ).fetchone()
        con.execute("INSERT INTO rates VALUES (?,?,?)", (ts, karat, price))
        change = f" ({price - prev[0]:+,.0f})" if prev else ""
        print(f"{karat}: Rs {price:,.0f}{change}")
    con.commit()
    con.close()


def history(limit=30):
    con = init_db()
    rows = con.execute(
        "SELECT ts, karat, price FROM rates ORDER BY ts DESC LIMIT ?", (limit,)
    ).fetchall()
    con.close()
    for ts, karat, price in rows:
        print(f"{ts}  {karat}  Rs {price:,.0f}")


def discover():
    text, api_hits = fetch_page()
    print("=== Visible page text (first 1500 chars) ===")
    print(text[:1500] or "(empty - page may need a longer wait or blocks headless browsers)")
    print("\n=== JSON responses the page loaded ===")
    for url, data in api_hits:
        print(url)
        print("   ", str(data)[:300])
    print("\nParsed rates:", parse_rates(text))
    print(
        "\nTip: if you see the gold rate in one of the JSON URLs above, you can "
        "call that URL directly with requests and skip the browser."
    )


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--discover", action="store_true")
    ap.add_argument("--history", action="store_true")
    args = ap.parse_args()

    if args.discover:
        discover()
    elif args.history:
        history()
    else:
        text, _ = fetch_page()
        rates = parse_rates(text)
        if not rates:
            raise SystemExit("No rates found. Run with --discover and adjust parse_rates().")
        save(rates)


if __name__ == "__main__":
    main()
