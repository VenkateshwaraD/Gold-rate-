from __future__ import annotations

import argparse
import json
import math
import os
import re
import sqlite3
import time
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime, timedelta, timezone
from pathlib import Path

# Playwright is imported inside fetch_page()/fetch_rates() so that --mark-failed
# still works when installing Playwright is what failed.

URL = "https://saravanaelite.com/#/gold-rates"
HERE = Path(__file__).parent
DB_PATH = HERE / "gold_rates.db"
JSON_PATH = HERE / "rates.json"
THRESHOLDS_PATH = HERE / "thresholds.json"
FAIL_SCREENSHOT = HERE / "fail.png"

IST = timezone(timedelta(hours=5, minutes=30))
SITE_FMT = "%d %b %Y, %I:%M %p"  # "07 Dec 2026, 09:57 AM"
HISTORY_DAYS = 365  # history kept in rates.json; the DB keeps everything
PAGE_TIMEOUT_MS = 60_000
RATES_TIMEOUT_MS = 30_000
FETCH_ATTEMPTS = 3
RETRY_WAIT_S = 60
# Headless Chromium announces itself as "HeadlessChrome"; present as normal desktop Chrome.
USER_AGENT = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
              "(KHTML, like Gecko) Chrome/{version} Safari/537.36")

# The site lists metals by purity, not karat.
ROWS = {
    "Gold 18K (75%)": r"GOLD\s*75(?:\.0)?\s*%\s*Purity",
    "Gold 22K (91.6%)": r"GOLD\s*91\.6\s*%\s*Purity",
    "Gold 24K (100%)": r"GOLD\s*100\s*%\s*Purity",
    "Silver 91.6%": r"SILVER\s*91\.6\s*%\s*Purity",
    "Silver 100%": r"SILVER\s*100\s*%\s*Purity",
}
# Higher purity must never be cheaper than lower purity.
PURITY_ORDER = [
    ["Gold 18K (75%)", "Gold 22K (91.6%)", "Gold 24K (100%)"],
    ["Silver 91.6%", "Silver 100%"],
]

# WhatsApp alert layer (CallMeBot, free for personal use). Independent of tracking:
# it only reads rates.json, and any failure here is logged and ignored.
ALERT_METAL = "Gold 22K (91.6%)"
NOTIFY_STATE_PATH = HERE / "notified.json"
WHATSAPP_URL = "https://api.callmebot.com/whatsapp.php"
WHATSAPP_TIMEOUT_S = 20


def load_thresholds() -> dict[str, float]:
    config = json.loads(THRESHOLDS_PATH.read_text(encoding="utf-8"))
    limits = config.get("low_price")
    if not isinstance(limits, dict):
        raise ValueError("thresholds.json must contain a low_price object")
    gst_percent = config.get("gst_rate_percent")
    if isinstance(gst_percent, bool) or not isinstance(gst_percent, (int, float)) or not math.isfinite(gst_percent) or not 0 <= gst_percent <= 100:
        raise ValueError("thresholds.json has an invalid gst_rate_percent")
    thresholds = {}
    for metal, price in limits.items():
        if metal not in ROWS or isinstance(price, bool) or not isinstance(price, (int, float)) or not math.isfinite(price) or price < 0:
            raise ValueError("thresholds.json has an invalid low_price entry")
        thresholds[metal] = float(price)
    return thresholds


def fetch_page() -> tuple[str, list[tuple[str, object]]]:
    """Render the page; return (visible text, list of JSON API responses)."""
    from playwright.sync_api import Error as PlaywrightError
    from playwright.sync_api import TimeoutError as PlaywrightTimeout
    from playwright.sync_api import sync_playwright

    api_hits: list[tuple[str, object]] = []
    with sync_playwright() as pw:
        browser = pw.chromium.launch()
        try:
            page = browser.new_page(user_agent=USER_AGENT.format(version=browser.version))

            def on_response(resp) -> None:
                if "json" in (resp.headers.get("content-type") or ""):
                    try:
                        api_hits.append((resp.url, resp.json()))
                    except (PlaywrightError, ValueError):
                        pass

            page.on("response", on_response)
            page.goto(URL, wait_until="domcontentloaded", timeout=PAGE_TIMEOUT_MS)
            try:
                page.wait_for_selector("text=Purity", timeout=RATES_TIMEOUT_MS)
                page.wait_for_timeout(1500)
            except PlaywrightTimeout:
                print(f"WARNING: rates did not appear within {RATES_TIMEOUT_MS // 1000}s; "
                      f"screenshot saved to {FAIL_SCREENSHOT.name}")
                page.screenshot(path=str(FAIL_SCREENSHOT), full_page=True)
            text = page.inner_text("body")
        finally:
            browser.close()
    return text, api_hits


def parse_rates(text: str) -> dict[str, float]:
    rates = {}
    for name, label in ROWS.items():
        match = re.search(label + r"\s*₹?\s*([\d,]+(?:\.\d+)?)", text, re.I)
        if match:
            rates[name] = float(match.group(1).replace(",", ""))
    return rates


def validate_rates(rates: dict[str, float]) -> list[str]:
    """Return a list of problems; empty means the rates look sane."""
    problems = []
    missing = [name for name in ROWS if name not in rates]
    if missing:
        problems.append("missing: " + ", ".join(missing))
    problems += [f"{name} is {price}" for name, price in rates.items() if price <= 0]
    for chain in PURITY_ORDER:
        prices = [(name, rates[name]) for name in chain if name in rates]
        for (low, low_p), (high, high_p) in zip(prices, prices[1:]):
            if high_p < low_p:
                problems.append(f"{high} ({high_p}) is cheaper than {low} ({low_p})")
    return problems


def parse_updated(text: str) -> str:
    match = re.search(r"Last updated\s*([^\n]+)", text, re.I)
    return match.group(1).strip() if match else ""


def site_time(site_updated: str) -> datetime | None:
    """Parse the shop's "Last updated" text (IST) into a naive datetime."""
    try:
        return datetime.strptime(site_updated, SITE_FMT)
    except ValueError:
        return None


def init_db() -> sqlite3.Connection:
    con = sqlite3.connect(DB_PATH)
    con.execute(
        """CREATE TABLE IF NOT EXISTS rates (
               ts TEXT, metal TEXT, price REAL, site_updated TEXT)"""
    )
    return con


def save(rates: dict[str, float], site_updated: str) -> int:
    """Insert readings that differ from the last saved one; return rows added."""
    con = init_db()
    ts = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S")
    added = 0
    for metal, price in rates.items():
        prev = con.execute(
            "SELECT price, site_updated FROM rates WHERE metal=? ORDER BY ts DESC, rowid DESC LIMIT 1",
            (metal,),
        ).fetchone()
        if prev and prev[0] == price and prev[1] == site_updated:
            print(f"{metal}: Rs {price:,.2f} unchanged")
            continue
        con.execute("INSERT INTO rates VALUES (?,?,?,?)", (ts, metal, price, site_updated))
        added += 1
        change = f" ({price - prev[0]:+,.2f})" if prev else ""
        print(f"{metal}: Rs {price:,.2f}{change}")
    con.commit()
    con.close()
    print("Site last updated:", site_updated or "(not shown)")
    return added


def history(limit: int = 30) -> None:
    con = init_db()
    rows = con.execute(
        "SELECT ts, metal, price, site_updated FROM rates ORDER BY ts DESC, rowid DESC LIMIT ?",
        (limit,),
    ).fetchall()
    con.close()
    for ts, metal, price, upd in rows:
        print(f"{ts}  {metal:18} Rs {price:,.2f}  [{upd}]")


def history_entry(ts: str, metal: str, price: float, upd: str) -> dict:
    when = site_time(upd)
    return {
        "ts": ts,
        "metal": metal,
        "price": price,
        "site_updated": upd,
        "site_ts": when.strftime("%Y-%m-%dT%H:%M") if when else None,
    }


def export_json() -> None:
    """Write rates.json for the GitHub Pages site."""
    con = init_db()
    rows = con.execute(
        "SELECT ts, metal, price, site_updated FROM rates ORDER BY ts, rowid"
    ).fetchall()
    con.close()
    rows = [row for row in rows if row[1] in ROWS]
    latest: dict[str, dict] = {}
    for ts, metal, price, upd in rows:
        prev = latest[metal]["price"] if metal in latest else None
        when = site_time(upd)
        latest[metal] = {
            "price": price,
            "prev": prev,
            "site_updated": upd,
            "site_date": when.date().isoformat() if when else None,
        }
    cutoff = (datetime.now(timezone.utc) - timedelta(days=HISTORY_DAYS)).strftime("%Y-%m-%dT%H:%M:%S")
    out = {
        "checked": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "latest": latest,
        "history": [history_entry(*row) for row in rows if row[0] >= cutoff],
    }
    JSON_PATH.write_text(json.dumps(out, ensure_ascii=False, indent=1), encoding="utf-8")


def check_freshness(site_updated: str) -> None:
    """Warn (without failing) when the shop has not posted today's rate yet."""
    when = site_time(site_updated)
    if when is None:
        print(f"WARNING: could not read the site's 'Last updated' text: {site_updated!r}")
        return
    today = datetime.now(IST).date()
    if when.date() != today:
        print(f"WARNING: today's rate not updated yet (site shows {site_updated})")


def discover() -> None:
    text, api_hits = fetch_page()
    print("=== Visible page text (first 1500 chars) ===")
    print(text[:1500] or "(empty)")
    print("\n=== JSON responses the page loaded ===")
    for url, data in api_hits:
        print(url)
        print("   ", str(data)[:300])
    rates = parse_rates(text)
    print("\nParsed rates:", rates)
    print("Problems:", validate_rates(rates) or "none")
    print("Last updated:", parse_updated(text))


def fetch_rates() -> tuple[dict[str, float], str]:
    """Fetch and validate the rates, retrying on load failures or bad data."""
    from playwright.sync_api import Error as PlaywrightError

    problems: list[str] = []
    for attempt in range(1, FETCH_ATTEMPTS + 1):
        try:
            text, _ = fetch_page()
        except PlaywrightError as exc:
            problems = [f"page load failed: {exc}"]
        else:
            rates = parse_rates(text)
            problems = validate_rates(rates)
            if not problems:
                return rates, parse_updated(text)
        print(f"Attempt {attempt}/{FETCH_ATTEMPTS} failed: {'; '.join(problems)}")
        if attempt < FETCH_ATTEMPTS:
            time.sleep(RETRY_WAIT_S)
    raise SystemExit("Rates look wrong (" + "; ".join(problems) + "). Run with --discover.")


def run() -> None:
    rates, updated = fetch_rates()
    check_freshness(updated)
    save(rates, updated)
    export_json()


def mark_failed() -> None:
    """Record a failed run in rates.json so the page shows "values not updated".

    Uses only the standard library. The next successful run rewrites rates.json
    via export_json(), which clears the marker.
    """
    data = json.loads(JSON_PATH.read_text(encoding="utf-8")) if JSON_PATH.exists() else {"latest": {}, "history": []}
    data["failed_at"] = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    JSON_PATH.write_text(json.dumps(data, ensure_ascii=False, indent=1), encoding="utf-8")
    print("Recorded failed update at", data["failed_at"])


def money(price: float) -> str:
    return f"₹{price:,.0f}" if price == int(price) else f"₹{price:,.2f}"


def price_alert(cur: dict, last_price: float | None, low_price: float | None) -> str:
    lines = [f"*Chennai 22K gold*: {money(cur['price'])} / g"]
    if last_price is not None:
        diff = cur["price"] - last_price
        lines.append(f"{'▲ +' if diff > 0 else '▼ −'}{money(abs(diff))} from {money(last_price)}")
    if low_price is not None and cur["price"] < low_price:
        lines.append(f"⚠️ Below {money(low_price)}")
    if cur.get("site_updated"):
        lines.append(f"Shop updated: {cur['site_updated']}")
    return "\n".join(lines)


def build_alert(data: dict, state: dict) -> tuple[str | None, dict]:
    """Decide what to send. Returns (message or None, new state).

    Sends when the 22K price differs from the last price sent, and once per
    streak of failed runs. Unchanged prices and repeated failures send nothing.
    """
    if data.get("failed_at"):
        if state.get("failed"):
            return None, state
        at = datetime.strptime(data["failed_at"], "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=timezone.utc).astimezone(IST)
        msg = f"⚠️ Gold rate update failed ({at:%d %b, %I:%M %p} IST). The page is showing the last saved rates."
        return msg, {**state, "failed": True}
    cur = data.get("latest", {}).get(ALERT_METAL)
    if not cur:
        return None, state
    new_state = {"price": cur["price"], "failed": False}
    if state.get("price") == cur["price"]:
        return None, new_state
    low_price = load_thresholds().get(ALERT_METAL)
    return price_alert(cur, state.get("price"), low_price), new_state


def send_whatsapp(text: str) -> bool:
    """Send via CallMeBot. Skips quietly when not configured; never raises."""
    phone, apikey = os.environ.get("CALLMEBOT_PHONE", ""), os.environ.get("CALLMEBOT_APIKEY", "")
    if not phone or not apikey:
        print("WhatsApp: CALLMEBOT_PHONE / CALLMEBOT_APIKEY not set; skipping")
        return False
    url = WHATSAPP_URL + "?" + urllib.parse.urlencode({"phone": phone, "text": text, "apikey": apikey})
    try:
        with urllib.request.urlopen(url, timeout=WHATSAPP_TIMEOUT_S) as resp:
            body = resp.read().decode("utf-8", "replace")
    except (urllib.error.URLError, TimeoutError) as exc:
        print("WhatsApp not sent:", type(exc).__name__, getattr(exc, "reason", ""))
        return False
    if "queued" in body.lower():
        print("WhatsApp sent")
        return True
    reply = re.sub(r"<[^>]+>", " ", body).replace(phone, "***").replace(apikey, "***")
    print("WhatsApp not sent, CallMeBot replied:", " ".join(reply.split())[:200])
    return False


def notify() -> None:
    """WhatsApp alert layer: compare rates.json with the last alert sent."""
    data = json.loads(JSON_PATH.read_text(encoding="utf-8")) if JSON_PATH.exists() else {}
    state = json.loads(NOTIFY_STATE_PATH.read_text(encoding="utf-8")) if NOTIFY_STATE_PATH.exists() else {}
    message, new_state = build_alert(data, state)
    if message is None:
        print("WhatsApp: nothing new to report")
    elif not send_whatsapp(message):
        return  # keep the old state so the next run tries again
    if new_state != state:
        NOTIFY_STATE_PATH.write_text(json.dumps(new_state, indent=1), encoding="utf-8")


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--discover", action="store_true")
    ap.add_argument("--history", action="store_true")
    ap.add_argument("--mark-failed", action="store_true")
    ap.add_argument("--notify", action="store_true")
    args = ap.parse_args()

    if args.discover:
        discover()
    elif args.history:
        history()
    elif args.mark_failed:
        mark_failed()
    elif args.notify:
        notify()
    else:
        run()


if __name__ == "__main__":
    main()
