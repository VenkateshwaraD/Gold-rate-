"""
Saravana Elite gold & silver rate tracker.

The rates page is a JavaScript app, so the script opens it in a headless
browser (Playwright), reads the rendered text, and saves the per-gram rates
to a local SQLite file.

Setup:
    pip install playwright
    playwright install chromium

Usage:
    python gold_tracker.py --discover   # show what the page returns
    python gold_tracker.py              # fetch and save rates
    python gold_tracker.py --history    # show saved rates
"""
import argparse
import json
import re
import sqlite3
from datetime import datetime
from pathlib import Path

from playwright.sync_api import sync_playwright

URL = "https://saravanaelite.com/#/gold-rates"
DB_PATH = Path(__file__).with_name("gold_rates.db")

# The site lists metals by purity, not karat.
ROWS = {
    "Gold 18K (75%)": r"GOLD\s*75(?:\.0)?\s*%\s*Purity",
    "Gold 22K (91.6%)": r"GOLD\s*91\.6\s*%\s*Purity",
    "Gold 24K (100%)": r"GOLD\s*100\s*%\s*Purity",
    "Silver 91.6%": r"SILVER\s*91\.6\s*%\s*Purity",
    "Silver 100%": r"SILVER\s*100\s*%\s*Purity",
}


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
        try:
            page.wait_for_selector("text=Purity", timeout=15000)
        except Exception:
            pass
        page.wait_for_timeout(1500)
        text = page.inner_text("body")
        browser.close()
    return text, api_hits


def parse_rates(text):
    rates = {}
    for name, label in ROWS.items():
        m = re.search(label + r"\s*₹?\s*([\d,]+(?:\.\d+)?)", text, re.I)
        if m:
            rates[name] = float(m.group(1).replace(",", ""))
    return rates


def parse_updated(text):
    m = re.search(r"Last updated\s*([^\n]+)", text, re.I)
    return m.group(1).strip() if m else ""


def init_db():
    con = sqlite3.connect(DB_PATH)
    con.execute(
        """CREATE TABLE IF NOT EXISTS rates (
               ts TEXT, metal TEXT, price REAL, site_updated TEXT)"""
    )
    return con


def save(rates, site_updated):
    con = init_db()
    ts = datetime.now().isoformat(timespec="seconds")
    for metal, price in rates.items():
        prev = con.execute(
            "SELECT price, site_updated FROM rates WHERE metal=? ORDER BY ts DESC LIMIT 1",
            (metal,),
        ).fetchone()
        if prev and prev[0] == price and prev[1] == site_updated:
            print(f"{metal}: Rs {price:,.0f} (no change)")
            continue
        con.execute("INSERT INTO rates VALUES (?,?,?,?)", (ts, metal, price, site_updated))
        change = f" ({price - prev[0]:+,.0f})" if prev else ""
        print(f"{metal}: Rs {price:,.0f}{change}")
    con.commit()
    con.close()
    print("Site last updated:", site_updated)


def history(limit=30):
    con = init_db()
    rows = con.execute(
        "SELECT ts, metal, price, site_updated FROM rates ORDER BY ts DESC LIMIT ?",
        (limit,),
    ).fetchall()
    con.close()
    for ts, metal, price, upd in rows:
        print(f"{ts}  {metal:18} Rs {price:,.0f}  [{upd}]")


def export_json():
    """Write rates.json for the GitHub Pages site."""
    con = init_db()
    rows = con.execute(
        "SELECT ts, metal, price, site_updated FROM rates ORDER BY ts"
    ).fetchall()
    con.close()
    latest, prev = {}, {}
    for ts, metal, price, upd in rows:
        if metal in latest:
            prev[metal] = latest[metal]["price"]
        latest[metal] = {"price": price, "site_updated": upd}
    for metal in latest:
        latest[metal]["prev"] = prev.get(metal)
    out = {
        "checked": datetime.now().isoformat(timespec="seconds") + " (server time, UTC)",
        "latest": latest,
        "history": [
            {"ts": ts, "metal": m, "price": pr, "site_updated": u}
            for ts, m, pr, u in rows
        ],
    }
    Path(__file__).with_name("rates.json").write_text(
        json.dumps(out, ensure_ascii=False, indent=1), encoding="utf-8"
    )


def discover():
    text, api_hits = fetch_page()
    print("=== Visible page text (first 1500 chars) ===")
    print(text[:1500] or "(empty)")
    print("\n=== JSON responses the page loaded ===")
    for url, data in api_hits:
        print(url)
        print("   ", str(data)[:300])
    print("\nParsed rates:", parse_rates(text))
    print("Last updated:", parse_updated(text))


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
            raise SystemExit("No rates found. Run with --discover and adjust ROWS.")
        save(rates, parse_updated(text))
        export_json()


if __name__ == "__main__":
    main()
