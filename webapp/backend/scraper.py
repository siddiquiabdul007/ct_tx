import os
import re
import json
import time
import asyncio
import aiohttp
import aiofiles
import logging
import pandas as pd
from bs4 import BeautifulSoup
from playwright.async_api import async_playwright, TimeoutError as PlaywrightTimeout

# =========================
# CONFIG
# =========================
CONCURRENCY = 8
BASE_DELAY = 0.5
MAX_DELAY = 10
MAX_RETRIES = 3

# =========================
# CHAIN MAP (Sheet Keys mapping to URLs)
# =========================
CHAIN_MAP = {
    "eth": "https://etherscan.io/tx/",
    "base": "https://basescan.org/tx/",
    "arb": "https://arbiscan.io/tx/",
    "op": "https://optimistic.etherscan.io/tx/",
    "avax": "https://snowscan.xyz/tx/",
    "matic": "https://polygonscan.com/tx/",
    "bsc": "https://bscscan.com/tx/",
    "blast": "https://blastscan.io/tx/",
    "sonic": "https://sonicscan.org/tx/",
}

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

# We use per-sheet governors or a global one; global is safer for generic limits.
rate_governor = RateGovernor()

# =========================
# CLOUDFLARE DETECTION
# =========================
def is_cloudflare(html):
    if not html: return False
    return any(x in html for x in [
        "Checking your browser",
        "cf-challenge",
        "Just a moment",
        "Attention Required"
    ])

# =========================
# FETCH MODULES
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

        except Exception as e:
            await asyncio.sleep(rate_governor.delay)

    return None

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
async def process_transaction(tx, session, base_url, cache_dir, progress_cb, sheet_name):
    """Processes a single transaction."""
    html = await fetch_html(session, tx, base_url, cache_dir)
    if html is None or is_cloudflare(html):
        html = await fetch_html_playwright(tx, base_url)

    if html is None:
        progress_cb(sheet_name)
        return None

    soup = BeautifulSoup(html, "html.parser")

    result = {
        "Sheet": sheet_name,
        "Link": tx,
        "TX1_Action": tx1(soup),
        "TX2_Extra": tx2(soup),
        "TX3_Function": tx3(soup),
        "TX4_Legitimacy": tx4(soup)
    }

    progress_cb(sheet_name)
    return result

# =========================
# SHEET PROCESSOR (Runs CONCURRENCY per sheet)
# =========================
async def process_sheet(sheet_name, tx_list, session, cache_root, update_progress_cb):
    """Processes an entire sheet of transactions."""
    
    # Normalize sheet name to match keys map loosely
    base_url = None
    clean_sheet_name = sheet_name.lower().strip()
    
    for key, url in CHAIN_MAP.items():
        if key in clean_sheet_name:
            base_url = url
            break
            
    if not base_url:
        logging.warning(f"Sheet {sheet_name} did not match any supported chains. Skipping.")
        for _ in tx_list: update_progress_cb(sheet_name) # flush progress
        return []

    cache_dir = os.path.join(cache_root, sheet_name.replace(" ", "_"))
    os.makedirs(cache_dir, exist_ok=True)
    
    results = []
    sem = asyncio.Semaphore(CONCURRENCY)

    async def sem_worker(tx):
        async with sem:
            return await process_transaction(
                tx, session, base_url, cache_dir, update_progress_cb, sheet_name
            )

    tasks = [sem_worker(tx) for tx in tx_list]

    for coro in asyncio.as_completed(tasks):
        res = await coro
        if res:
            results.append(res)

    return results

# =========================
# MAIN JOB RUNNER
# =========================
async def process_excel_job(task_id, file_path, tasks_dict, cache_root=None):
    """
    Reads the full Excel file.
    Creates a semaphore of 2 to limit sheet concurrency.
    Updates the task dictionary with progress.
    """
    _scraper_dir = os.path.dirname(os.path.abspath(__file__))
    if cache_root is None:
        cache_root = os.path.normpath(os.path.join(_scraper_dir, "..", "html_cache"))
    os.makedirs(cache_root, exist_ok=True)
    
    try:
        df_dict = pd.read_excel(file_path, sheet_name=None, header=None)
        
        # Initialize progress dict
        tasks_dict[task_id]["sheets"] = {}
        for sheet_name, df in df_dict.items():
            txs = df[0].dropna().astype(str).tolist()
            if len(txs) > 0:
                tasks_dict[task_id]["sheets"][sheet_name] = {
                    "total": len(txs),
                    "processed": 0,
                    "status": "pending",
                    "txs_list": txs
                }
        
        def update_progress(sheet_name):
            tasks_dict[task_id]["sheets"][sheet_name]["processed"] += 1
            
        # Concurrency limit for sheets (Max 2 simultaneous)
        sheet_sem = asyncio.Semaphore(2)
        all_results = {}
        
        async with aiohttp.ClientSession(headers={"User-Agent": "Mozilla/5.0"}) as session:
            
            async def run_sheet(sheet_name, tx_list):
                async with sheet_sem:
                    tasks_dict[task_id]["sheets"][sheet_name]["status"] = "processing"
                    res = await process_sheet(sheet_name, tx_list, session, cache_root, update_progress)
                    tasks_dict[task_id]["sheets"][sheet_name]["status"] = "completed"
                    return sheet_name, res

            coroutines = []
            for sheet_name, sheet_info in tasks_dict[task_id]["sheets"].items():
                tx_list = sheet_info["txs_list"]
                coroutines.append(run_sheet(sheet_name, tx_list))
                
            completed_sheets = await asyncio.gather(*coroutines)
            
            for s_name, s_results in completed_sheets:
                if s_results:
                    all_results[s_name] = pd.DataFrame(s_results)

        # Save to output file — use absolute path so it matches the RESULTS_DIR in main.py
        _scraper_dir = os.path.dirname(os.path.abspath(__file__))
        results_dir = os.path.normpath(os.path.join(_scraper_dir, "..", "results"))
        os.makedirs(results_dir, exist_ok=True)
        out_path = os.path.join(results_dir, f"{task_id}.xlsx")
        
        if all_results:
            with pd.ExcelWriter(out_path) as writer:
                for s_name, df in all_results.items():
                    df.to_excel(writer, sheet_name=s_name, index=False)
            tasks_dict[task_id]["status"] = "completed"
        else:
            tasks_dict[task_id]["status"] = "failed"
            tasks_dict[task_id]["error"] = "No supported chain sheets found or all scraping failed."

    except Exception as e:
        tasks_dict[task_id]["status"] = "failed"
        tasks_dict[task_id]["error"] = str(e)
        logging.error(f"Job failed: {e}")
