#!/usr/bin/env python3
"""
batch_scan.py: one run of FIFO (600). GitHub Actions starts it every 30 minutes.

    python batch_scan.py              startup_finder_bot1-12 each visit 1 site (12 new layers)
    python batch_scan.py --scans 2    each bot visits 2 sites

It reads the memory from site/data/ (or starts empty the very first time), sends the
12 bots to the next sites of targets/sites.txt at the same time, folds every capture
into the 600-layer ring, and writes site/data/ back:

    state.json            totals, the current key, each bot's last visit, the latest scans
    ring_buffer.npz       the 600 layers, plus a tiny grey thumbnail of each
    master_loop.wav       the whole memory as a seamless 4 s loop (44.1 kHz mono)
    composite.jpg         the memory as a picture (time across, pitch up)
    logs/activity.jsonl   one line per scan, the latest 25,000 lines
    logs/archive/         older lines, never deleted: activity-YYYY-MM.jsonl.gz per month
    logs/recent.jsonl     the latest 400 lines, which the web page reads
    latest/<scan>/        6 working frames + the final frame of each bot's latest scan
"""

import argparse
import asyncio
import gzip
import json
import os
import random
import shutil
import time
from pathlib import Path
from urllib.parse import urlparse

from playwright.async_api import Error as PlaywrightError
from playwright.async_api import async_playwright

from fifo import core
from fifo.bots import BOTS, Visit, failure_html, launch, load_sites, new_page, now_iso, visit

HERE = Path(__file__).resolve().parent
LOG_CAP = 25_000          # activity.jsonl never grows past this many lines
RECENT = 400              # lines in logs/recent.jsonl
KEEP_SCANS = 12           # full frames are kept for 12 scans: each bot's latest
SCAN_BUDGET_S = 50        # one visit can never take longer than this


# --- state ---------------------------------------------------------------------------

def load_state(data):
    path = data / "state.json"
    state = json.loads(path.read_text()) if path.exists() else {}
    state.setdefault("project", "FIFO (600)")
    state.setdefault("run", 0)
    state.setdefault("seed", random.randrange(1 << 31))   # the order the sites are visited in
    state.setdefault("cursor", 0)
    state.setdefault("lap", 0)
    state.setdefault("latest", [])
    bots = state.setdefault("bots", {})
    for name in BOTS:
        bots.setdefault(name, {"last_visited": "", "total": 0, "last_active": "", "activity": "WAITING"})
    return state


class Order:
    """Every site once, in a shuffled order; then a new shuffle (a new "lap")."""

    def __init__(self, urls, state):
        self.urls, self.state = urls, state
        if state["cursor"] >= len(urls):
            self._new_lap()
        self._shuffle()

    def _shuffle(self):
        self.order = list(range(len(self.urls)))
        random.Random(self.state["seed"]).shuffle(self.order)

    def _new_lap(self):
        self.state.update(cursor=0, lap=self.state["lap"] + 1, seed=random.randrange(1 << 31))

    def next(self):
        if self.state["cursor"] >= len(self.urls):
            self._new_lap()
            self._shuffle()
        url = self.urls[self.order[self.state["cursor"]]]
        self.state["cursor"] += 1
        return url


def archive(folder, lines):
    """Append old log lines to logs/archive/activity-YYYY-MM.jsonl.gz (one file per month)."""
    folder.mkdir(parents=True, exist_ok=True)
    by_month = {}
    for line in lines:
        try:
            month = str(json.loads(line).get("t", ""))[:7] or "undated"
        except ValueError:
            month = "undated"
        by_month.setdefault(month, []).append(line)
    for month, chunk in by_month.items():
        with gzip.open(folder / f"activity-{month}.jsonl.gz", "at") as f:   # gzip members stack
            f.write("\n".join(chunk) + "\n")


def host_of(url):
    return (urlparse(url).hostname or url).removeprefix("www.")


# --- one bot's work ----------------------------------------------------------------------

async def scan(browser, name, url):
    """Visit one site; returns (Visit, [6 small JPEG frames])."""
    frames = []
    context, page = await new_page(browser)

    async def snap(label):
        try:
            frames.append(await page.screenshot(type="jpeg", quality=55, timeout=8000))
        except PlaywrightError:
            pass

    def on_status(action, detail, at):
        pass                                      # nobody is watching live on GitHub

    try:
        return await asyncio.wait_for(visit(page, url, name, on_status, snap), SCAN_BUDGET_S), frames
    except (asyncio.TimeoutError, PlaywrightError) as err:
        # the page hung or crashed: capture a diagnostic screen on a fresh page instead
        code = f"TIMEOUT {SCAN_BUDGET_S} s (page never settled)" if isinstance(err, asyncio.TimeoutError) \
            else str(err).splitlines()[0][:90]
        return await diagnostic(browser, name, url, code), frames
    finally:
        try:
            await context.close()
        except PlaywrightError:
            pass


async def diagnostic(browser, name, url, code):
    context, page = await new_page(browser)
    try:
        await page.set_content(failure_html(name, url, code, -1, time.strftime("%H:%M:%S"), SCAN_BUDGET_S * 1000))
        jpeg = await page.screenshot(type="jpeg", quality=80)
    finally:
        await context.close()
    return Visit(url, url, "failed", code, jpeg, now_iso(), SCAN_BUDGET_S * 1000)


# --- the run ---------------------------------------------------------------------------

async def main():
    ap = argparse.ArgumentParser(description="One FIFO (600) run.")
    ap.add_argument("--scans", type=int, default=1, help="sites per bot this run (default 1)")
    ap.add_argument("--bots", type=int, default=len(BOTS), help="how many bots (default 12)")
    ap.add_argument("--data", default=str(HERE / "site" / "data"))
    ap.add_argument("--targets", default=str(HERE / "targets" / "sites.txt"))
    ap.add_argument("--channel", default=os.environ.get("FIFO_CHANNEL"), help="e.g. chrome")
    args = ap.parse_args()

    t_start = time.monotonic()
    data = Path(args.data)
    (data / "logs").mkdir(parents=True, exist_ok=True)
    (data / "latest").mkdir(exist_ok=True)

    state = load_state(data)
    ring = core.Ring.load(data / "ring_buffer.npz")
    urls = load_sites(args.targets)
    order = Order(urls, state)
    run = int(os.environ.get("GITHUB_RUN_NUMBER") or state["run"] + 1)
    state["run"] = run
    bots = BOTS[: max(1, min(args.bots, len(BOTS)))]
    print(f"FIFO (600) run {run}: {len(bots)} bots × {args.scans} scans · memory {ring.count}/600 "
          f"(layer #{ring.total}) · {len(urls)} targets", flush=True)

    lock = asyncio.Lock()
    log_lines, scans = [], []
    audio = core.render(ring)

    async def ingest(name, v, frames):
        nonlocal audio
        async with lock:
            layer, thumb = core.frame_to_layer(v.final_jpeg)
            host = host_of(v.final_url)
            slot, evicted, evicted_host = ring.push(layer, thumb, name, host)
            audio = await asyncio.to_thread(core.render, ring)
            entropy = core.spectral_entropy(audio)
            key = core.key_at(ring.total)
            scan_id = f"{ring.total:07d}_{name}"
            folder = data / "latest" / scan_id
            folder.mkdir(parents=True, exist_ok=True)
            names = []
            for i, jpeg in enumerate(frames):
                (folder / f"f{i}.jpg").write_bytes(jpeg)
                names.append(f"latest/{scan_id}/f{i}.jpg")
            (folder / "final.jpg").write_bytes(v.final_jpeg)
            t = now_iso()
            activity = {"ingested": "INGESTED", "blocked": f"BLOCKED {v.code}",
                        "failed": f"FAILED {v.code}"}[v.status] + f" -> LAYER #{ring.total}"
            state["bots"][name].update(last_visited=v.final_url, last_active=t, activity=activity,
                                       total=state["bots"][name]["total"] + 1)
            scans.append({"id": scan_id, "bot": name, "url": v.url, "final_url": v.final_url,
                          "status": v.status, "code": v.code, "t": t, "layer": ring.total,
                          "frames": names, "final": f"latest/{scan_id}/final.jpg"})
            line = {"t": t, "run": run, "bot": name, "url": v.url, "host": host, "status": v.status,
                    "code": v.code, "layer": ring.total, "slot": slot, "evicted": evicted,
                    "evicted_host": evicted_host, "entropy": round(entropy, 4), "key": key["key"],
                    "key_mix": key["mix"], "ms": v.ms}
            log_lines.append(json.dumps(line, separators=(",", ":")))
            print(f"  {name:<20} {v.status:<8} {v.code:<28} #{ring.total:<6} slot {slot:<3} "
                  f"evicts {('#' + str(evicted)) if evicted else '-':<7} H={entropy:.3f} {host}", flush=True)

    async def bot(name):
        for _ in range(args.scans):
            url = order.next()
            v, frames = await scan(browser, name, url)
            await ingest(name, v, frames)

    async with async_playwright() as p:
        browser, kind = await launch(p, channel=args.channel)
        try:
            await asyncio.gather(*(bot(name) for name in bots))
        finally:
            await browser.close()

    # --- write everything back ---
    ring.save(data / "ring_buffer.npz")
    (data / "master_loop.wav").write_bytes(core.wav_bytes(audio))
    (data / "composite.jpg").write_bytes(core.composite_jpeg(ring))

    log_path = data / "logs" / "activity.jsonl"
    old = log_path.read_text().splitlines() if log_path.exists() else []
    lines = old + log_lines
    if len(lines) > LOG_CAP:                      # nothing is thrown away: the oldest lines
        archive(data / "logs" / "archive", lines[:-LOG_CAP])   # move to monthly .gz files
        lines = lines[-LOG_CAP:]
    log_path.write_text("\n".join(lines) + "\n")
    (data / "logs" / "recent.jsonl").write_text("\n".join(lines[-RECENT:]) + "\n")
    archives = sorted(f.name for f in (data / "logs" / "archive").glob("*.jsonl.gz")) \
        if (data / "logs" / "archive").exists() else []

    # full frames are kept for each bot's latest scan only (12 bots: 12 scans)
    latest, seen = [], set()
    for s in sorted(scans + state["latest"], key=lambda s: s["layer"], reverse=True):
        if s["bot"] not in seen and len(latest) < KEEP_SCANS:
            seen.add(s["bot"])
            latest.append(s)
    keep = {s["id"] for s in latest}
    for folder in (data / "latest").iterdir():
        if folder.name not in keep:
            shutil.rmtree(folder, ignore_errors=True)
    state["latest"] = latest

    key = core.key_at(ring.total)
    state.update(
        updated=now_iso(), total_layers=ring.total, layers=ring.count, capacity=core.CAPACITY,
        targets=len(urls), key=key, entropy=round(core.spectral_entropy(audio), 4),
        loop_seconds=core.LOOP_SECONDS, rate=core.RATE, f_low=core.F_LOW, f_high=core.F_HIGH,
        version=f"{run}-{ring.total}", run_seconds=round(time.monotonic() - t_start, 1),
        log_lines=len(lines), archives=archives)
    (data / "state.json").write_text(json.dumps(state, indent=1))

    size = sum(f.stat().st_size for f in data.rglob("*") if f.is_file())
    glide = "" if key["mix"] == 1 else f" (gliding in from {key['from']}, {key['mix']:.0%})"
    print(f"done in {state['run_seconds']} s · memory {ring.count}/600 (layer #{ring.total}) · "
          f"key {key['key']}{glide} · site/data {size / 1e6:.1f} MB", flush=True)


if __name__ == "__main__":
    asyncio.run(main())
