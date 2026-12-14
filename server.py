#!/usr/bin/env python3
"""
server.py: FIFO (600) on your Mac, at http://localhost:8765

  WINDOW/    startup_finder_bot1-12 browsing live, streamed from Chrome (CDP screencast).
             They only run while a WINDOW page is open, and PAUSE BOTS stops them.
  main page  the memory, sound and log made by the GitHub Actions bots, fetched from
             your GitHub Pages site. This server saves nothing: no log, no memory.

    .venv/bin/python server.py                    headless (normal)
    .venv/bin/python server.py --headed           real Chrome windows, slowed down (slow_mo=200)
    .venv/bin/python server.py --record-video     also keep every visit as recordings/*.webm

Where the memory comes from (the first that is set):
  --data-url URL  ·  FIFO_DATA_URL  ·  "pages_url" in fifo.json  ·  else site/data/ on this Mac
"""

import argparse
import asyncio
import json
import os
import random
import re
import signal
from collections import deque
from datetime import datetime
from pathlib import Path
from urllib.parse import urlparse

from aiohttp import WSMsgType, web
from playwright.async_api import Error as PlaywrightError
from playwright.async_api import async_playwright

from fifo.bots import BOTS, launch, load_sites, new_page, place_window, visit

HERE = Path(__file__).resolve().parent
SITE = HERE / "site"
REC_DIR = HERE / "recordings"
SCREENCAST = {"format": "jpeg", "quality": 62, "maxWidth": 400, "maxHeight": 600, "everyNthFrame": 2}
VISIT_BUDGET_S = 50


def log(*args):
    print(*args, flush=True)


# --- talking to the open pages --------------------------------------------------------

class Client:
    """One open page. Events are queued; of the live frames only the newest per bot is
    kept, so a slow page drops old frames instead of falling behind."""

    def __init__(self, ws):
        self.ws = ws
        self.watching = False
        self.events = deque(maxlen=500)
        self.frames = {}
        self.wake = asyncio.Event()
        # Flow control: a page that asks for it gets a new batch of frames only after it says
        # it has drawn the last one. Without it a busy page falls further and further behind
        # (the browser queues every frame) until the windows look frozen.
        self.flow = False
        self.ready = True

    def event(self, text):
        self.events.append(text)
        self.wake.set()

    def frame(self, bot, text):
        if self.watching:
            self.frames[bot] = text                   # only the newest frame of each bot waits
            self.wake.set()

    def drawn(self):
        self.ready = True
        self.wake.set()

    async def pump(self):
        while not self.ws.closed:
            await self.wake.wait()
            self.wake.clear()
            while self.events:
                await self.ws.send_str(self.events.popleft())
            if not self.frames or (self.flow and not self.ready):
                continue
            frames, self.frames = self.frames, {}
            self.ready = False
            for text in frames.values():
                await self.ws.send_str(text)
            if self.flow:
                await self.ws.send_str('{"type": "sent"}')


class Hub:
    def __init__(self, opts, urls):
        self.opts = opts
        self.urls = urls
        self.order = []
        self.clients = set()
        self.running = asyncio.Event()                # cleared by PAUSE BOTS
        self.running.set()
        self.watched = asyncio.Event()                # set while a WINDOW page is open
        if opts.always:
            self.watched.set()
        self.last_status = {}
        self.last_frame = {}
        self.pending_videos = {}                      # raw .webm → readable name
        self.browser_name = ""

    def next_url(self):
        if not self.order:
            self.order = list(self.urls)
            random.shuffle(self.order)
        return self.order.pop()

    def _send(self, msg):
        text = json.dumps(msg)
        for c in list(self.clients):
            c.event(text)

    def status(self, bot, action, detail="", url=""):
        msg = {"type": "status", "bot": bot, "action": action, "detail": detail, "url": url}
        self.last_status[bot] = msg
        self._send(msg)

    def frame(self, bot, data, url, action):
        text = json.dumps({"type": "frame", "bot": bot, "data": data, "url": url, "action": action})
        self.last_frame[bot] = text
        for c in list(self.clients):
            c.frame(bot, text)

    def set_paused(self, paused):
        if paused:
            self.running.clear()
        else:
            self.running.set()
        self._send({"type": "paused", "value": paused})

    def update_watched(self):
        if self.opts.always or any(c.watching for c in self.clients):
            self.watched.set()
        else:
            self.watched.clear()


# --- one bot ------------------------------------------------------------------------

def video_name(bot, url):
    host = re.sub(r"[^a-z0-9.-]+", "-", (urlparse(url).hostname or "page").lower()).strip("-")
    return f"{datetime.now():%Y%m%d-%H%M%S}_{BOTS[bot]}_{host}.webm"


async def scan(hub, browser, bot, url):
    opts = hub.opts
    context, page = await new_page(browser, REC_DIR if opts.record_video else None)
    raw = None
    if opts.record_video and page.video:
        raw = Path(await page.video.path())
        hub.pending_videos[raw] = REC_DIR / video_name(bot, url)
    now = {"action": "NAVIGATING", "url": url}
    cdp = None
    try:
        cdp = await context.new_cdp_session(page)
        if opts.headed:
            await place_window(cdp, bot)

        async def ack(session_id):
            try:
                await cdp.send("Page.screencastFrameAck", {"sessionId": session_id})
            except PlaywrightError:
                pass

        def on_frame(params):
            asyncio.ensure_future(ack(params["sessionId"]))         # no ack, no next frame
            hub.frame(bot, params["data"], now["url"], now["action"])

        def on_status(action, detail, at):
            now.update(action=action, url=at)
            hub.status(bot, action, detail, at)

        cdp.on("Page.screencastFrame", on_frame)
        await cdp.send("Page.startScreencast", SCREENCAST)          # before navigating
        await visit(page, url, BOTS[bot], on_status, slow=opts.headed)
    finally:
        # clean-up must never hang a bot: Chrome may stop answering for a page it gave up on
        if cdp:
            await quietly(cdp.send("Page.stopScreencast"))
            await quietly(cdp.detach())
        await quietly(context.close(), 10)
        if raw:
            await save_video(hub, page, raw)


async def quietly(coro, seconds=5):
    try:
        await asyncio.wait_for(coro, seconds)
    except (PlaywrightError, asyncio.TimeoutError):
        pass


async def save_video(hub, page, raw):
    dest = hub.pending_videos.get(raw)
    try:
        await page.video.save_as(dest)
        await page.video.delete()
    except PlaywrightError:
        if raw.exists():
            raw.replace(dest)
    if dest.exists():
        hub.pending_videos.pop(raw, None)
        log(f"saved {dest.relative_to(HERE)}")


def rename_leftover_videos(hub):
    for raw, dest in list(hub.pending_videos.items()):
        if raw.exists():
            raw.replace(dest)
            log(f"saved {dest.relative_to(HERE)}")


async def bot_loop(hub, browser, bot):
    url = ""
    while True:
        if not hub.running.is_set():
            hub.status(bot, "PAUSED", "", url)
            await hub.running.wait()
        if not hub.watched.is_set():
            hub.status(bot, "IDLE", "nobody watching", url)
            await hub.watched.wait()
            continue
        url = hub.next_url()
        try:
            await asyncio.wait_for(scan(hub, browser, bot, url), VISIT_BUDGET_S)
        except asyncio.TimeoutError:
            hub.status(bot, "BLOCKED", f"TIMEOUT {VISIT_BUDGET_S} s", url)
        except Exception as err:                       # one bad page must never stop a bot for good
            hub.status(bot, "BLOCKED", (str(err).splitlines() or [type(err).__name__])[0][:90], url)
            await asyncio.sleep(2)
        await asyncio.sleep(1.2 + random.random())


# --- web server ---------------------------------------------------------------------

def local_origin(origin):
    """Only pages on this computer may watch or pause the bots, not any website you visit."""
    if not origin or origin == "null":                # no browser, or a page opened as a file
        return True
    parsed = urlparse(origin)
    return (parsed.scheme in ("file", "vscode-webview", "vscode-file")
            or parsed.hostname in ("localhost", "127.0.0.1", "::1"))


async def ws_handler(request):
    hub = request.app["hub"]
    if not local_origin(request.headers.get("Origin")):
        return web.Response(status=403, text="only pages on this computer can connect")
    ws = web.WebSocketResponse(heartbeat=20, max_msg_size=1 << 16)
    await ws.prepare(request)
    client = Client(ws)
    hub.clients.add(client)
    client.event(json.dumps({"type": "hello", "bots": BOTS, "paused": not hub.running.is_set(),
                             "browser": hub.browser_name}))
    for msg in hub.last_status.values():
        client.event(json.dumps(msg))
    pump = asyncio.ensure_future(client.pump())
    try:
        async for msg in ws:
            if msg.type != WSMsgType.TEXT:
                continue
            try:
                cmd = json.loads(msg.data)
            except ValueError:
                continue
            if cmd.get("cmd") == "pause":
                hub.set_paused(True)
            elif cmd.get("cmd") == "resume":
                hub.set_paused(False)
            elif cmd.get("cmd") == "drawn":
                client.drawn()
            elif cmd.get("cmd") == "watch":
                client.watching = bool(cmd.get("on"))
                client.flow = bool(cmd.get("flow"))
                client.ready = True
                hub.update_watched()
                if client.watching:                   # show the last frame of every bot at once
                    for bot, text in hub.last_frame.items():
                        client.frame(bot, text)
    finally:
        hub.clients.discard(client)
        hub.update_watched()
        pump.cancel()
    return ws


def make_app(hub, data_url, fallback):
    index = (SITE / "index.html").read_text()
    inject = (f"<script>window.FIFO_LIVE = true; window.FIFO_DATA = {json.dumps(data_url)}; "
              f"window.FIFO_FALLBACK = {json.dumps(fallback)};</script>\n"
              '<script src="app.js"></script>')
    page = index.replace('<script src="app.js"></script>', inject)

    async def index_handler(request):
        return web.Response(text=page, content_type="text/html", headers={"Cache-Control": "no-store"})

    async def config_handler(request):
        return web.json_response({"live": True, "data": data_url, "fallback": fallback},
                                 headers={"Access-Control-Allow-Origin": "*", "Cache-Control": "no-store"})

    async def static_handler(request):
        path = (SITE / request.match_info["path"]).resolve()
        if SITE not in path.parents or not path.is_file():
            raise web.HTTPNotFound()
        return web.FileResponse(path, headers={"Access-Control-Allow-Origin": "*", "Cache-Control": "no-store"})

    app = web.Application()
    app["hub"] = hub
    app.router.add_get("/", index_handler)
    app.router.add_get("/index.html", index_handler)
    app.router.add_get("/config.json", config_handler)
    app.router.add_get("/ws", ws_handler)
    app.router.add_get("/{path:.+}", static_handler)
    return app


def find_data_url(opts):
    if opts.data_url:
        return opts.data_url.rstrip("/") + "/"
    cfg = HERE / "fifo.json"
    if cfg.exists():
        pages = (json.loads(cfg.read_text()).get("pages_url") or "").strip()
        if pages:
            return pages.rstrip("/") + "/data/"
    return "data/"                                    # site/data on this Mac (from a test batch_scan.py)


def env_flag(name):
    return os.environ.get(name, "").strip().lower() in ("1", "true", "yes", "on")


def parse_args():
    ap = argparse.ArgumentParser(description="FIFO (600): watch the bots live on this Mac.")
    ap.add_argument("--headed", action="store_true", default=env_flag("FIFO_HEADED"),
                    help="open real Chrome windows (headless=False, slow_mo=200)")
    ap.add_argument("--record-video", action="store_true", default=env_flag("FIFO_RECORD_VIDEO"),
                    help="save every visit as recordings/*.webm")
    ap.add_argument("--bots", type=int, default=int(os.environ.get("FIFO_BOTS", len(BOTS))),
                    help=f"1-{len(BOTS)} (default {len(BOTS)})")
    ap.add_argument("--port", type=int, default=int(os.environ.get("FIFO_PORT", 8765)))
    ap.add_argument("--host", default=os.environ.get("FIFO_HOST", "127.0.0.1"))
    ap.add_argument("--data-url", default=os.environ.get("FIFO_DATA_URL"),
                    help="where the memory, sound and log are, e.g. https://you.github.io/fifo-600/data/")
    ap.add_argument("--targets", default=str(HERE / "targets" / "sites.txt"))
    ap.add_argument("--always", action="store_true", default=env_flag("FIFO_ALWAYS"),
                    help="browse even when no WINDOW page is open")
    ap.add_argument("--channel", default=os.environ.get("FIFO_CHANNEL"), help="e.g. chrome")
    return ap.parse_args()


async def main():
    # `kill` / launchd stop: shut down like Ctrl+C, so open videos still get saved
    asyncio.get_running_loop().add_signal_handler(signal.SIGTERM, asyncio.current_task().cancel)
    opts = parse_args()
    urls = load_sites(opts.targets)
    hub = Hub(opts, urls)
    data_url = find_data_url(opts)
    # until GitHub Pages has data, the page falls back to a test run's site/data on this Mac
    fallback = "data/" if data_url != "data/" and (SITE / "data" / "state.json").exists() else None
    if opts.record_video:
        REC_DIR.mkdir(exist_ok=True)

    runner = web.AppRunner(make_app(hub, data_url, fallback), shutdown_timeout=2)
    await runner.setup()
    await web.TCPSite(runner, opts.host, opts.port).start()

    async with async_playwright() as p:
        browser, kind = await launch(p, headed=opts.headed, channel=opts.channel, log=log)
        hub.browser_name = f"{kind} {browser.version}"
        n = max(1, min(opts.bots, len(BOTS)))
        log(f"FIFO (600)  http://{opts.host}:{opts.port}\n"
            f"  {n} bots · {len(urls):,} sites · {hub.browser_name} · {'headed' if opts.headed else 'headless'}"
            + (" · recording" if opts.record_video else "") + f"\n  memory, sound and log from {data_url}"
            + (f" (until it has data: {fallback} on this Mac)" if fallback else ""))
        gone = asyncio.Event()                         # Chrome crashed or quit
        browser.on("disconnected", lambda *_: gone.set())
        bots = asyncio.gather(*(bot_loop(hub, browser, i) for i in range(n)))
        watchdog = asyncio.ensure_future(gone.wait())
        try:
            await asyncio.wait({bots, watchdog}, return_when=asyncio.FIRST_COMPLETED)
            if gone.is_set():
                log("Chrome went away: stopping, so the service starts a fresh one")
                raise SystemExit(1)
            bots.result()
        finally:
            bots.cancel()
            watchdog.cancel()
            try:
                await asyncio.wait_for(browser.close(), timeout=5)   # Chrome may not answer after Ctrl+C
            except (PlaywrightError, asyncio.TimeoutError):
                pass
            rename_leftover_videos(hub)
            for c in list(hub.clients):
                await c.ws.close(code=1001, message=b"server stopped")
            await runner.cleanup()


if __name__ == "__main__":
    try:
        asyncio.run(main())
    except (KeyboardInterrupt, asyncio.CancelledError):
        log("stopped")
