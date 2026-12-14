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
    latest/<scan>/        visit.webm (the visit filmed at 25 fps) + final.jpg (the capture).
                          The WINDOW pages loop each bot from its first kept page to its newest:
                          page 1 at first, then 5 pages later for every 30 (at 60 pages: from
                          page 10), and never more than 60 pages per bot
"""

import argparse
import asyncio
import gzip
import json
import os
import random
import shutil
import tempfile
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
MAX_FILMS = 180           # pages kept per bot: 12 × 180 = 2,160 visits, about 480 MB (GitHub Pages holds 1 GB);
                          # enough that a Mac copying them (fifo/pages_sync.py) can be offline about an hour
SCAN_BUDGET_S = 50        # one visit can never take longer than this
# Playwright films 400×600 at about 1 Mbit/s; this second pass makes it 300×450, ~4× smaller
SHRINK = ["-vf", "scale=300:450:flags=lanczos", "-c:v", "libvpx-vp9", "-crf", "40", "-b:v", "0",
          "-deadline", "realtime",
          "-cpu-used", "8", "-row-mt", "1", "-an"]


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


def first_page(n, cap=MAX_FILMS):
    """The first of a bot's n pages that the replay still loops over."""
    return max(1, 5 * (n // 30), n - cap + 1)


def host_of(url):
    return (urlparse(url).hostname or url).removeprefix("www.")


# --- one bot's work ----------------------------------------------------------------------

async def scan(browser, name, url, film_dir):
    """Visit one site while filming it. Returns (Visit, the film or None, marks):
    marks say when each step (NAVIGATING, INSPECTING, ...) starts, for the replay captions."""
    context, page = await new_page(browser, film_dir)
    t0 = time.monotonic()
    marks = []

    def on_status(action, detail, at):
        if not marks or marks[-1][1] != action:
            marks.append([round(time.monotonic() - t0, 2), action])

    hung = None
    try:
        v = await asyncio.wait_for(visit(page, url, name, on_status), SCAN_BUDGET_S)
    except (asyncio.TimeoutError, PlaywrightError) as err:
        hung = f"TIMEOUT {SCAN_BUDGET_S} s (page never settled)" if isinstance(err, asyncio.TimeoutError) \
            else str(err).splitlines()[0][:90]
    finally:
        await quietly(context.close(), 10)          # closing the page finishes its film
    film = None
    if page.video:
        try:
            film = Path(await page.video.path())
        except PlaywrightError:
            pass
    if hung:
        # the page hung or crashed: no film of that; a diagnostic screen on a fresh page instead
        if film:
            film.unlink(missing_ok=True)
        return await diagnostic(browser, name, url, hung), None, []
    return v, film, marks


async def quietly(coro, seconds=5):
    try:
        await asyncio.wait_for(coro, seconds)
    except (PlaywrightError, asyncio.TimeoutError):
        pass


def find_ffmpeg():
    """The ffmpeg that Playwright installs next to Chromium (Linux on GitHub, or this Mac)."""
    roots = [os.environ.get("PLAYWRIGHT_BROWSERS_PATH"), Path.home() / ".cache" / "ms-playwright",
             Path.home() / "Library" / "Caches" / "ms-playwright"]
    for root in roots:
        if root and Path(root).is_dir():
            for f in sorted(Path(root).glob("ffmpeg-*/ffmpeg*"), reverse=True):
                if f.is_file() and os.access(f, os.X_OK):
                    return f
    return None


async def shrink(ffmpeg, film, dest):
    """Re-encode the film smaller. If that can't be done it is kept as filmed; no film, no clip."""
    if not film or not film.exists() or not film.stat().st_size:
        return None
    if ffmpeg:
        proc = await asyncio.create_subprocess_exec(
            str(ffmpeg), "-hide_banner", "-loglevel", "error", "-y", "-i", str(film), *SHRINK, str(dest),
            stdout=asyncio.subprocess.DEVNULL, stderr=asyncio.subprocess.DEVNULL)
        if await proc.wait() == 0 and dest.exists() and dest.stat().st_size > 0:
            film.unlink(missing_ok=True)
            return dest
    shutil.move(film, dest)
    return dest


async def diagnostic(browser, name, url, code):
    jpeg = None
    try:
        context, page = await asyncio.wait_for(new_page(browser), 15)
        try:
            await page.set_content(failure_html(name, url, code, -1, time.strftime("%H:%M:%S"), SCAN_BUDGET_S * 1000),
                                   timeout=10000)
            jpeg = await page.screenshot(type="jpeg", quality=80, timeout=10000)
        finally:
            await quietly(context.close(), 10)
    except (PlaywrightError, asyncio.TimeoutError):
        pass
    if jpeg is None:                                # the browser is too busy even for that: a plain card
        jpeg = plain_card(name, url, code)
    return Visit(url, url, "failed", code, jpeg, now_iso(), SCAN_BUDGET_S * 1000)


def plain_card(name, url, code):
    from io import BytesIO
    from PIL import Image, ImageDraw
    img = Image.new("RGB", (400, 600), (5, 5, 5))
    d = ImageDraw.Draw(img)
    for i, line in enumerate([name, "", url[:56], "", str(code)[:56]]):
        d.text((20, 40 + 18 * i), line, fill=(255, 40, 40) if i == 4 else (200, 200, 200))
    buf = BytesIO()
    img.save(buf, "JPEG", quality=80)
    return buf.getvalue()


# --- the run ---------------------------------------------------------------------------

async def main():
    ap = argparse.ArgumentParser(description="One FIFO (600) run.")
    ap.add_argument("--scans", type=int, default=1, help="sites per bot this run (default 1)")
    ap.add_argument("--bots", type=int, default=len(BOTS), help="how many bots (default 12)")
    ap.add_argument("--data", default=str(HERE / "site" / "data"))
    ap.add_argument("--parallel", type=int, default=len(BOTS),
                    help="bots visiting at the same moment (default all 12; fewer is gentler on a laptop)")
    ap.add_argument("--max-films", type=int, default=MAX_FILMS,
                    help=f"films kept per bot (default {MAX_FILMS}; GitHub Pages holds 1 GB, a Mac far more)")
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
    ffmpeg = find_ffmpeg()
    film_dir = Path(tempfile.mkdtemp(prefix="fifo-films-"))     # raw films never get published
    print(f"  filming every visit at 25 fps · {'re-encoded with ' + ffmpeg.parent.name if ffmpeg else 'kept as filmed (no ffmpeg found)'}",
          flush=True)

    async def ingest(name, v, clip, marks):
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
            (folder / "final.jpg").write_bytes(v.final_jpeg)
            video = None
            if clip:
                shutil.move(clip, folder / "visit.webm")
                video = f"latest/{scan_id}/visit.webm"
            t = now_iso()
            activity = {"ingested": "INGESTED", "blocked": f"BLOCKED {v.code}",
                        "failed": f"FAILED {v.code}"}[v.status] + f" -> LAYER #{ring.total}"
            state["bots"][name].update(last_visited=v.final_url, last_active=t, activity=activity,
                                       total=state["bots"][name]["total"] + 1)
            scans.append({"id": scan_id, "bot": name, "page": state["bots"][name]["total"],
                          "url": v.url, "final_url": v.final_url,
                          "status": v.status, "code": v.code, "t": t, "layer": ring.total,
                          "frames": [], "final": f"latest/{scan_id}/final.jpg",
                          "video": video, "marks": marks if video else []})
            line = {"t": t, "run": run, "bot": name, "url": v.url, "host": host, "status": v.status,
                    "code": v.code, "layer": ring.total, "slot": slot, "evicted": evicted,
                    "evicted_host": evicted_host, "entropy": round(entropy, 4), "key": key["key"],
                    "key_mix": key["mix"], "ms": v.ms}
            log_lines.append(json.dumps(line, separators=(",", ":")))
            print(f"  {name:<20} {v.status:<8} {v.code:<28} #{ring.total:<6} slot {slot:<3} "
                  f"evicts {('#' + str(evicted)) if evicted else '-':<7} H={entropy:.3f} {host}", flush=True)

    gate = asyncio.Semaphore(max(1, args.parallel))

    async def bot(name):
        for k in range(args.scans):
            url = order.next()
            try:
                async with gate:                    # at most --parallel bots visit at the same moment
                    v, film, marks = await scan(browser, name, url, film_dir)
                    clip = await shrink(ffmpeg, film, film_dir / f"{name}-{k}.webm")
            except Exception as e:                  # one bad page never stops the other bots
                print(f"  {name:<20} skipped  {type(e).__name__}: {str(e).splitlines()[0][:60]}  {host_of(url)}",
                      flush=True)
                continue
            await ingest(name, v, clip, marks)

    async with async_playwright() as p:
        browser, kind = await launch(p, channel=args.channel)
        try:
            await asyncio.gather(*(bot(name) for name in bots))
        finally:
            await browser.close()
            shutil.rmtree(film_dir, ignore_errors=True)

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

    # The WINDOW replay: each bot loops over its pages, from page S to its newest page N.
    # S is page 1 at first and moves up 5 pages for every 30 (30 pages: from page 5,
    # 60: from 10, 90: from 15 ...); at most MAX_FILMS pages per bot are kept.
    missing = [s for s in scans + state["latest"] if "page" not in s]
    if missing:                                   # visits from before pages were numbered
        count, page_at = {}, {}
        for line in lines:
            rec = json.loads(line)
            count[rec["bot"]] = count.get(rec["bot"], 0) + 1
            page_at[(rec["bot"], rec["layer"])] = count[rec["bot"]]
        for s in missing:
            s["page"] = page_at.get((s["bot"], s["layer"]), 0)
    latest = [s for s in sorted(scans + state["latest"], key=lambda s: s["layer"])
              if s["page"] >= first_page(state["bots"][s["bot"]]["total"], args.max_films)]
    keep = {s["id"] for s in latest}
    for item in (data / "latest").iterdir():
        if item.name not in keep:
            shutil.rmtree(item, ignore_errors=True) if item.is_dir() else item.unlink(missing_ok=True)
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
