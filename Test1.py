import os
import re
import json
import time
import asyncio
import threading
import aiohttp
import aiofiles
import logging
import pandas as pd
from bs4 import BeautifulSoup
from playwright.async_api import async_playwright, TimeoutError as PlaywrightTimeout
from tkinter import (
    Tk, filedialog, StringVar, IntVar, Label, Button, OptionMenu
)
from tkinter.ttk import Progressbar

# =========================
# CONFIG
# =========================
CONCURRENCY = 8
BASE_DELAY = 0.5
MAX_DELAY = 10
MAX_RETRIES = 3
CACHE_ROOT = "html_cache"
CHECKPOINT_FILE = "checkpoint.json"
LOG_FILE = "async_tx_scraper.log"

os.makedirs(CACHE_ROOT, exist_ok=True)

# =========================
# CHAIN MAP
# =========================
CHAIN_MAP = {
    "Ethereum (ETH)": "https://etherscan.io/tx/",
    "Base": "https://basescan.org/tx/",
    "Arbitrum": "https://arbiscan.io/tx/",
    "Optimism": "https://optimistic.etherscan.io/tx/",
    "Avalanche (AVAX)": "https://snowscan.xyz/tx/",
    "Polygon (MATIC)": "https://polygonscan.com/tx/",
    "BSC": "https://bscscan.com/tx/",
    "Blast": "https://blastscan.io/tx/",
}

# =========================
# LOGGING
# =========================
logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s | %(levelname)s | %(message)s",
    handlers=[
        logging.FileHandler(LOG_FILE, encoding="utf-8"),
        logging.StreamHandler()
    ]
)

# =========================
# RATE GOVERNOR
# =========================
class RateGovernor:
    def __init__(self):
        self.delay = BASE_DELAY

    async def wait(self):
        await asyncio.sleep(self.delay)

    def slow(self):
        self.delay = min(self.delay * 1.5, MAX_DELAY)

    def fast(self):
        self.delay = max(BASE_DELAY, self.delay * 0.9)

rate_governor = RateGovernor()

# =========================
# CHECKPOINT
# =========================
def load_checkpoint():
    if os.path.exists(CHECKPOINT_FILE):
        with open(CHECKPOINT_FILE, "r") as f:
            return set(json.load(f))
    return set()

def save_checkpoint(done):
    with open(CHECKPOINT_FILE, "w") as f:
        json.dump(list(done), f)

# =========================
# CLOUDFLARE DETECTION
# =========================
def is_cloudflare(html):
    return any(x in html for x in [
        "Checking your browser",
        "cf-challenge",
        "Just a moment",
        "Attention Required"
    ])

# =========================
# FETCH (ASYNC + CACHE)
# =========================
async def fetch_html(session, tx, base_url, cache_dir):
    cache_path = os.path.join(cache_dir, f"{tx}.html")

    if os.path.exists(cache_path):
        async with aiofiles.open(cache_path, "r", encoding="utf-8") as f:
            return await f.read()

    url = f"{base_url}{tx}"

    for _ in range(MAX_RETRIES):
        await rate_governor.wait()
        try:
            async with session.get(url, timeout=20) as r:
                html = await r.text()

                if r.status != 200 or is_cloudflare(html):
                    rate_governor.slow()
                    raise Exception("Blocked")

                rate_governor.fast()

                async with aiofiles.open(cache_path, "w", encoding="utf-8") as f:
                    await f.write(html)

                return html

        except Exception:
            await asyncio.sleep(rate_governor.delay)

    return None

# =========================
# PLAYWRIGHT FALLBACK (SAFE)
# =========================
async def fetch_html_playwright(tx, base_url):
    url = f"{base_url}{tx}"
    try:
        async with async_playwright() as p:
            browser = await p.chromium.launch(headless=True)
            page = await browser.new_page()
            await page.goto(url, timeout=60000)
            await page.wait_for_load_state("domcontentloaded")
            await asyncio.sleep(3)  # allow JS render
            html = await page.content()
            await browser.close()
            return html
    except PlaywrightTimeout:
        logging.warning(f"Playwright timeout: {tx}")
    except Exception as e:
        logging.error(f"Playwright error {tx}: {e}")
    return None

# =========================
# TX PARSERS
# =========================
def tx1(soup):
    elements = soup.find_all("div", class_="d-flex gap-4 flex-grow-1")
    results = []
    for idx, el in enumerate(elements):
        text = el.get_text(" ", strip=True)
        if "Transaction Action" in text:
            results.append(f"Text {idx}: {text}")
    return " | ".join(results) if results else "Wallet to Wallet"

def tx2(soup):
    rows = soup.find_all("div", class_="row mb-4")
    out = []
    for i in [3, 4]:
        if len(rows) > i:
            out.extend(re.findall(r'\((.*?)\)', rows[i].get_text()))
    return " || ".join(out)

FUNCTION_PATTERN = re.compile(r'^\s*Function', re.IGNORECASE)

def tx3(soup):
    els = soup.find_all("div", class_="col-md-9")
    texts = [e.get_text(" ", strip=True) for e in els]
    for i in [15, 16, 17, 18]:
        if len(texts) > i and FUNCTION_PATTERN.match(texts[i]):
            return texts[i]
    return "No Match"

def tx4(soup):
    verify_legit = soup.find(
        "div",
        class_="alert alert-dark text-break alert-dismissible fade show",
        role="alert"
    )
    poor = soup.find(
        "div",
        class_="alert alert-warning text-break alert-dismissible fade show"
    )
    if verify_legit:
        return "VERIFY LEGITIMACY"
    elif poor:
        return "POOR"
    else:
        return "GOOD"

# =========================
# ASYNC WORKER
# =========================
async def worker(tx, session, completed, progress_cb, base_url, cache_dir):
    if tx in completed:
        progress_cb()
        return None

    html = await fetch_html(session, tx, base_url, cache_dir)
    if html is None:
        html = await fetch_html_playwright(tx, base_url)

    if html is None:
        completed.add(tx)
        save_checkpoint(completed)
        progress_cb()
        return None

    soup = BeautifulSoup(html, "html.parser")

    result = {
        "Chain": base_url,
        "Link": tx,
        "TX1_Action": tx1(soup),
        "TX2_Extra": tx2(soup),
        "TX3_Function": tx3(soup),
        "TX4_Legitimacy": tx4(soup)
    }

    completed.add(tx)
    save_checkpoint(completed)
    progress_cb()
    return result

# =========================
# ASYNC RUNNER
# =========================
async def run_async(txs, progress_cb, base_url, cache_dir):
    completed = load_checkpoint()
    results = []

    async with aiohttp.ClientSession(
        headers={"User-Agent": "Mozilla/5.0"}
    ) as session:

        sem = asyncio.Semaphore(CONCURRENCY)

        async def sem_worker(tx):
            async with sem:
                return await worker(
                    tx, session, completed, progress_cb, base_url, cache_dir
                )

        tasks = [sem_worker(tx) for tx in txs]

        for coro in asyncio.as_completed(tasks):
            res = await coro
            if res:
                results.append(res)

    return results

# =========================
# GUI
# =========================
def start_gui():
    root = Tk()
    root.title("Multi-Chain TX Analyzer")

    chain_var = StringVar(value=list(CHAIN_MAP.keys())[0])

    Label(root, text="Select Chain").pack()
    OptionMenu(root, chain_var, *CHAIN_MAP.keys()).pack(pady=5)

    progress_var = IntVar()
    status_var = StringVar(value="Idle")
    eta_var = StringVar(value="ETA: --")
    elapsed_var = StringVar(value="Elapsed: 0s")

    Label(root, text="Transaction Processing", font=("Segoe UI", 12, "bold")).pack(pady=5)
    Progressbar(root, length=400, variable=progress_var).pack(pady=10)
    Label(root, textvariable=status_var).pack()
    Label(root, textvariable=eta_var).pack()
    Label(root, textvariable=elapsed_var).pack()

    start_time = time.time()
    processed = {"count": 0}
    total = {"count": 0}

    def update_progress():
        processed["count"] += 1
        progress_var.set(processed["count"])
        elapsed = int(time.time() - start_time)
        elapsed_var.set(f"Elapsed: {elapsed}s")
        if processed["count"]:
            rate = elapsed / processed["count"]
            remaining = int(rate * (total["count"] - processed["count"]))
            eta_var.set(f"ETA: {remaining}s")
        status_var.set(f"Processed {processed['count']} / {total['count']}")

    def run():
        file_path = filedialog.askopenfilename(
            filetypes=[("Excel files", "*.xlsx;*.xls")]
        )
        if not file_path:
            return

        chain_name = chain_var.get()
        base_url = CHAIN_MAP[chain_name]

        cache_dir = os.path.join(CACHE_ROOT, chain_name.replace(" ", "_"))
        os.makedirs(cache_dir, exist_ok=True)

        df = pd.read_excel(file_path, header=None)
        txs = df[0].dropna().astype(str).tolist()
        total["count"] = len(txs)

        progress_var.set(0)
        status_var.set("Starting...")

        results = asyncio.run(
            run_async(txs, update_progress, base_url, cache_dir)
        )

        out_path = os.path.join(
            os.path.dirname(file_path),
            f"TX_RESULTS_{chain_name.replace(' ', '_')}.xlsx"
        )

        pd.DataFrame(results).to_excel(out_path, index=False)
        status_var.set("Completed")
        logging.info(f"Saved -> {out_path}")

    Button(
        root,
        text="Start Processing",
        command=lambda: threading.Thread(target=run, daemon=True).start()
    ).pack(pady=15)

    root.mainloop()

# =========================
# ENTRY
# =========================
if __name__ == "__main__": 
    start_gui()
