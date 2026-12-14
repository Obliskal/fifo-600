"""
fifo/bots.py: what a startup_finder_bot does on one website. Used by batch_scan.py
(GitHub Actions) and by server.py (the live view on your Mac), so both move the same way.

One visit:
  1. NAVIGATING   open the site in a 400x600 page with a red crosshair cursor
  2. INSPECTING   glide the cursor over 3 links or headings
  3. SCROLLING    scroll 300-500 px down in small steps
  4. CAPTURING    hide the cursor and take the 400x600 frame that becomes a layer
  If the site can't be reached (DNS, refused, TLS, timeout), the page shows a stark
  diagnostic screen instead, and that screen is what gets captured.

`snap(label)` is called 6 times along the way: batch_scan.py takes a small JPEG each
time, so the website can replay the bot at work. The live view streams instead.
"""

import asyncio
import html
import random
import re
import time
from dataclasses import dataclass
from pathlib import Path
from datetime import datetime, timezone

from playwright.async_api import Error as PlaywrightError
from playwright.async_api import TimeoutError as PlaywrightTimeout

BOTS = [f"startup_finder_bot{i}" for i in range(1, 13)]     # 12 bots


def load_sites(path):
    """targets/sites.txt → urls, leaving out anything in targets/blocklist.txt."""
    path = Path(path)
    block = path.with_name("blocklist.txt")
    blocked = set()
    if block.exists():
        blocked = {l.strip().lower().removeprefix("www.") for l in block.read_text().splitlines()
                   if l.strip() and not l.startswith("#")}
    sites = [l.strip() for l in path.read_text().splitlines() if l.strip() and not l.startswith("#")]
    sites = [s for s in sites if s.lower().removeprefix("www.") not in blocked]
    return [s if "://" in s else f"https://{s}" for s in sites]
VIEW = {"width": 400, "height": 600}
NAV_TIMEOUT_MS = 12_000
SNAPS = 6


# --- the red crosshair cursor ---------------------------------------------------
# Runs in every page before the page's own scripts: two 1 px red lines, a small red
# square and an "x, y" readout wherever the mouse is. Styles are set from JavaScript,
# so a page's Content-Security-Policy can't block them. window.__nm lets the bot hide
# the cursor for the capture and flash a red "shutter" afterwards.

CURSOR_JS = r"""
(() => {
  if (window.top !== window || window.__nm) return;
  const RED = '#ff1a1a';
  let x = 200, y = 300, hidden = false;
  let host, h, v, dot, label;

  function el(root, css) {
    const d = document.createElement('div');
    d.style.cssText = css;
    root.appendChild(d);
    return d;
  }

  function build() {
    if (host || !document.documentElement) return;
    host = document.createElement('div');
    host.style.cssText = 'position:fixed;left:0;top:0;width:0;height:0;overflow:visible;' +
                         'pointer-events:none;z-index:2147483647;';
    const root = host.attachShadow ? host.attachShadow({ mode: 'closed' }) : host;
    h = el(root, `position:fixed;left:0;width:100vw;height:1px;background:${RED};`);
    v = el(root, `position:fixed;top:0;width:1px;height:100vh;background:${RED};`);
    dot = el(root, `position:fixed;width:5px;height:5px;background:${RED};`);
    label = el(root, `position:fixed;padding:2px 4px;background:${RED};color:#fff;` +
                     'font:10px/1.1 Menlo,Monaco,monospace;white-space:nowrap;');
    draw();
  }

  function draw() {
    if (!host) return build();
    if (!host.isConnected) document.documentElement.appendChild(host);   // a page may wipe it
    host.style.display = hidden ? 'none' : 'block';
    h.style.top = y + 'px';
    v.style.left = x + 'px';
    dot.style.left = (x - 2) + 'px';
    dot.style.top = (y - 2) + 'px';
    label.textContent = `${Math.round(x)}, ${Math.round(y)}`;
    const flipX = x > innerWidth - 70, flipY = y > innerHeight - 24;
    label.style.left = (flipX ? x - 66 : x + 6) + 'px';
    label.style.top = (flipY ? y - 20 : y + 6) + 'px';
  }

  function attach() { build(); if (host && !host.isConnected) document.documentElement.appendChild(host); draw(); }

  addEventListener('mousemove', (e) => { x = e.clientX; y = e.clientY; draw(); }, { capture: true, passive: true });
  document.addEventListener('DOMContentLoaded', attach);
  addEventListener('load', attach);
  attach();

  Object.defineProperty(window, '__nm', {
    value: {
      hide() { hidden = true; draw(); },
      show() { hidden = false; draw(); },
      flash() {
        hidden = false; draw();
        const f = document.createElement('div');
        f.style.cssText = `position:fixed;inset:0;border:6px solid ${RED};background:rgba(255,26,26,.18);` +
                          'pointer-events:none;z-index:2147483647;';
        document.documentElement.appendChild(f);
        setTimeout(() => f.remove(), 260);
      },
    },
  });
})();
"""

# Where should the bot "look"? Centres of visible links, headings and buttons.
FIND_TARGETS_JS = r"""
() => {
  const out = [];
  for (const el of document.querySelectorAll('a[href], h1, h2, h3, button')) {
    const r = el.getBoundingClientRect();
    if (r.width < 8 || r.height < 8) continue;
    const x = r.left + Math.min(r.width, 160) / 2, y = r.top + r.height / 2;
    if (x < 12 || x > innerWidth - 12 || y < 12 || y > innerHeight - 12) continue;
    const text = (el.innerText || el.getAttribute('aria-label') || '').trim().replace(/\s+/g, ' ');
    out.push({ x: Math.round(x), y: Math.round(y), tag: el.tagName.toLowerCase(), text: text.slice(0, 32) });
    if (out.length >= 40) break;
  }
  return out;
}
"""


# --- the failure screen -----------------------------------------------------------

STAGES = ["DNS LOOKUP", "TCP CONNECT", "TLS HANDSHAKE", "HTTP RESPONSE"]


def describe_failure(err):
    """A Playwright error → (error code, index of the connection step that failed)."""
    text = str(err)
    if isinstance(err, PlaywrightTimeout) or "Timeout" in text.split("\n")[0]:
        return f"TIMEOUT {NAV_TIMEOUT_MS} ms (no response)", -1
    m = re.search(r"net::(ERR_[A-Z0-9_]+)", text)
    code = m.group(1) if m else text.split("\n")[0][:80]
    if "NAME_NOT_RESOLVED" in code or "NAME_RESOLUTION" in code:
        stage = 0
    elif any(k in code for k in ("CONNECTION", "ADDRESS", "NETWORK", "INTERNET_DISCONNECTED")):
        stage = 1
    elif "CERT" in code or "SSL" in code:
        stage = 2
    else:
        stage = 3
    return ("net::" + code) if m else code, stage


def failure_html(bot, url, code, stage, started, elapsed_ms):
    rows = []
    for i, name in enumerate(STAGES):
        if stage == -1:                          # timeout: we only know nothing came back
            state, cls = ("TIMEOUT", "bad") if i == len(STAGES) - 1 else ("?", "dim")
        elif i < stage:
            state, cls = "OK", "ok"
        elif i == stage:
            state, cls = "FAILED", "bad"
        else:
            state, cls = "-", "dim"
        rows.append(f'<div class="{cls}">{name} {"." * (20 - len(name))} {state}</div>')
    return f"""<!doctype html><html><head><meta charset="utf-8"><title>{bot} BLOCKED</title></head>
<body style="margin:0;background:#050505;color:#ff1a1a;font:12px/1.55 Menlo,Monaco,monospace;
             width:400px;height:600px;overflow:hidden;box-sizing:border-box;padding:64px 20px 22px;
             border:2px solid #ff1a1a">
<div style="font-size:14px">{bot}</div>
<div style="font-size:14px">&#9612; CONNECTION ATTEMPT</div>
<div style="color:#888;margin:10px 0 18px">TARGET <span style="color:#eee;word-break:break-all">{html.escape(url)}</span><br>
STARTED {started}<br>ELAPSED <span id="el">{elapsed_ms:,}</span> ms</div>
<style>.ok{{color:#9a9a9a}}.bad{{color:#ff1a1a;font-weight:bold}}.dim{{color:#444}}
@keyframes b{{50%{{opacity:0}}}} .blink{{animation:b 1s steps(1) infinite}}</style>
{''.join(rows)}
<div style="margin-top:22px;padding:10px;border:1px solid #ff1a1a;color:#fff;background:#2a0000;
            word-break:break-all">{html.escape(code)}</div>
<div style="margin-top:16px;font-size:14px">STATE: BLOCKED <span class="blink">&#9608;</span></div>
<script>const t0=performance.now()-{elapsed_ms};setInterval(()=>{{
document.getElementById('el').textContent=Math.round(performance.now()-t0).toLocaleString()}},100)</script>
</body></html>"""


# --- browser ---------------------------------------------------------------------------

async def launch(p, headed=False, channel=None, log=print):
    """Playwright's Chromium if it is installed (GitHub Actions), else Google Chrome (your Mac)."""
    kw = {"headless": not headed, "handle_sigint": False}
    if headed:
        kw.update(slow_mo=200, args=["--window-size=500,690"])
    if channel:
        return await p.chromium.launch(channel=channel, **kw), channel
    try:
        return await p.chromium.launch(**kw), "chromium"
    except PlaywrightError as err:
        if "Executable doesn't exist" not in str(err):
            raise
        log("Playwright's Chromium isn't installed here: using Google Chrome")
        return await p.chromium.launch(channel="chrome", **kw), "chrome"


async def new_page(browser, record_video_dir=None):
    args = {"viewport": VIEW, "device_scale_factor": 1, "ignore_https_errors": True, "locale": "en-US"}
    if record_video_dir:
        args.update(record_video_dir=str(record_video_dir), record_video_size=VIEW)
    context = await browser.new_context(**args)
    page = await context.new_page()
    await page.add_init_script(CURSOR_JS)
    return context, page


# --- one visit -----------------------------------------------------------------------

@dataclass
class Visit:
    url: str
    final_url: str
    status: str          # "ingested" (page seen), "blocked" (HTTP 4xx/5xx), "failed" (no page)
    code: str            # "200", "HTTP 403", "net::ERR_NAME_NOT_RESOLVED", "TIMEOUT …"
    final_jpeg: bytes    # the 400x600 frame that becomes a layer
    started: str         # ISO time
    ms: int


def now_iso():
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


async def _noop(label):
    return None


async def glide(page, mouse, x1, y1, ms, steps):
    """Move the mouse smoothly (ease in and out) so the crosshair visibly travels."""
    x0, y0 = mouse
    for i in range(1, steps + 1):
        t = i / steps
        e = t * t * (3 - 2 * t)
        await page.mouse.move(x0 + (x1 - x0) * e, y0 + (y1 - y0) * e)
        await asyncio.sleep(ms / 1000 / steps)
    mouse[:] = [x1, y1]


async def visit(page, url, name, on_status, snap=None, slow=False):
    """Do one site. on_status(action, detail, url) is called at every step."""
    snap = snap or _noop
    started, t0 = now_iso(), time.monotonic()
    mouse = [200, 300]
    await page.mouse.move(*mouse)

    on_status("NAVIGATING", "", url)
    try:
        response = await page.goto(url, wait_until="domcontentloaded", timeout=NAV_TIMEOUT_MS)
    except PlaywrightError as err:
        return await _failed(page, url, name, on_status, snap, err, started, t0)

    code = response.status if response else 0
    final_url = page.url
    blocked = code >= 400
    if blocked:                                   # a bot wall or error page still loaded
        on_status("BLOCKED", f"HTTP {code}", final_url)
    await asyncio.sleep(0.6)                      # let the first paint happen
    await snap("loaded")                          # 1

    # glide over 3 things on the page
    steps = 3 if slow else 16                     # slow_mo already slows every mouse call
    try:
        found = await page.evaluate(FIND_TARGETS_JS)
    except PlaywrightError:
        found = []
    random.shuffle(found)
    points = found[:3]
    while len(points) < 3:                        # nothing to point at: wander instead
        points.append({"x": random.randint(40, 360), "y": random.randint(60, 540), "tag": "", "text": ""})
    for p in points:                              # 2, 3, 4
        if not blocked:
            on_status("INSPECTING", f"<{p['tag']}> {p['text']}".strip() if p["tag"] else "scanning", final_url)
        await glide(page, mouse, p["x"], p["y"], ms=random.randint(400, 600), steps=steps)
        await asyncio.sleep(0.15)
        await snap("inspect")

    # scroll 300-500 px in small steps
    distance = random.randint(300, 500)
    if not blocked:
        on_status("SCROLLING", f"{distance} px", final_url)
    moved, halfway = 0, False
    while moved < distance:
        step = min(random.randint(45, 75), distance - moved)
        await page.mouse.wheel(0, step)
        moved += step
        await asyncio.sleep(0.09)
        if not halfway and moved >= distance / 2:
            halfway = True
            await snap("scroll")                  # 5
    await asyncio.sleep(0.35)                     # let smooth scrolling settle
    await snap("scrolled")                        # 6

    # the capture: no cursor in it, then a red shutter flash
    on_status("CAPTURING", "400x600 -> spectrogram", final_url)
    try:
        await page.evaluate("() => window.__nm && window.__nm.hide()")
    except PlaywrightError:
        pass
    final = await page.screenshot(type="jpeg", quality=80, timeout=8000)
    try:
        await page.evaluate("() => window.__nm && window.__nm.flash()")
    except PlaywrightError:
        pass
    await asyncio.sleep(0.35)
    return Visit(url, final_url, "blocked" if blocked else "ingested", f"HTTP {code}" if blocked else str(code),
                 final, started, int((time.monotonic() - t0) * 1000))


async def _failed(page, url, name, on_status, snap, err, started, t0):
    code, stage = describe_failure(err)
    on_status("BLOCKED", code, url)
    local = datetime.now().strftime("%H:%M:%S.%f")[:-3]
    content = failure_html(name, url, code, stage, local, int((time.monotonic() - t0) * 1000))
    for attempt in range(3):
        try:
            # right after a failed goto, Chromium is still committing its own error page
            await page.set_content(content, timeout=4000)
            break
        except PlaywrightError:
            await asyncio.sleep(0.25)
            if attempt == 1:
                try:
                    await page.goto("about:blank", timeout=4000)
                except PlaywrightError:
                    pass
    for _ in range(SNAPS):                        # the elapsed counter keeps ticking
        await snap("diagnostic")
        await asyncio.sleep(0.3)
    final = await page.screenshot(type="jpeg", quality=80, timeout=8000)
    return Visit(url, url, "failed", code, final, started, int((time.monotonic() - t0) * 1000))


async def place_window(cdp, index):
    """Headed mode: fan the real windows out in two rows of 6 (they overlap; Chrome won't
    make a window narrower than 500 px)."""
    try:
        win = await cdp.send("Browser.getWindowForTarget")
        col, row = index % 6, index // 6
        await cdp.send("Browser.setWindowBounds", {"windowId": win["windowId"], "bounds": {
            "left": 20 + col * 210, "top": 40 + row * 120, "width": 500, "height": 690}})
    except PlaywrightError:
        pass
