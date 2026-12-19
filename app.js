/*
 * FIFO (600): the web page.
 *
 * Two ways to open it:
 *   GitHub Pages            the GitHub Actions bots: the main page scans their pages one by
 *                           one (graph, sound and captures), WINDOW/ loops each bot's pages
 *                           as 25 fps film
 *   http://localhost:8765   the same memory, sound and log (fetched from GitHub Pages) and in
 *                           WINDOW/ the 12 bots running live on this Mac
 *
 * Parts: 1 setup · 2 data (state, memory, sound, captures, bots, log) · 3 windows (live
 * and replay) · 4 routes and buttons
 */
"use strict";

const BOTS = Array.from({ length: 12 }, (_, i) => `startup_finder_bot${i + 1}`);
const POLL_MS = 5 * 60 * 1000;            // look for a new GitHub run every 5 minutes
const REPLAY_STEP_MS = 650;
const FILM_S = 10;                        // a visit film lasts about 10 s (see replayNext)
const $ = (s) => document.querySelector(s);

/* ---------------------------------------------------------------- 1 setup */

// where the memory, sound and log come from: tried in order (GitHub Pages first, then the
// test data on this Mac while GitHub has nothing yet)
const CFG = { live: false, sources: ["data/"], ws: "" };

async function configure() {
  // ?replay: play the saved pages only, never the live bots (no internet needed)
  if (new URLSearchParams(location.search).has("replay")) return;
  if (window.FIFO_LIVE) {                                   // served by server.py
    CFG.live = true;
    CFG.sources = [window.FIFO_DATA || "data/", window.FIFO_FALLBACK].filter(Boolean);
    CFG.ws = (location.protocol === "https:" ? "wss://" : "ws://") + location.host + "/ws";
    return;
  }
  // opened as a file, or from another local server (VS Code Live Server…): ask server.py
  const param = new URLSearchParams(location.search).get("server");
  const local = location.protocol === "file:" || /^(localhost|127\.0\.0\.1|\[::1\])$/.test(location.hostname);
  if (!param && !local) return;                             // GitHub Pages: data/ is next to the page
  const base = "http://" + (param || "localhost:8765");
  try {
    const c = await (await fetch(base + "/config.json", { signal: AbortSignal.timeout(1500) })).json();
    CFG.live = true;
    CFG.sources = [c.data, c.fallback].filter(Boolean).map((d) => new URL(d, base + "/").href);
    CFG.ws = base.replace(/^http/, "ws") + "/ws";
  } catch { /* no server.py: show whatever data/ next to the page holds */ }
}

const dataUrl = (path, v, src) => (src || S.source || CFG.sources[0]).replace(/\/?$/, "/") + path
  + (v != null ? "?v=" + encodeURIComponent(v) : "");

const S = {
  state: null, version: null, total: null, dataOk: false, source: null,
  wsOk: false, ws: null, livePaused: false, replayPaused: false,
  route: "main",
};

/* ----------------------------------------------------------------- 2 data */

async function poll() {
  let st = null, src = null;
  for (const s of CFG.sources) {
    try {
      const r = await fetch(dataUrl("state.json", Date.now(), s), { cache: "no-store" });
      if (!r.ok) continue;
      st = await r.json();
      src = s;
      break;
    } catch { /* try the next source */ }
  }
  S.dataOk = !!st;
  if (!st) {
    setLive();
    if (!S.state) showEmpty();
    return;
  }
  const moved = src !== S.source;                           // e.g. GitHub Pages just came online
  const changed = moved || st.version !== S.version;
  const grew = !moved && S.total != null && st.total_layers > S.total ? st.total_layers - S.total : 0;
  S.source = src;
  S.state = st;
  setLive();
  if (!changed) return;
  S.version = st.version;
  S.total = st.total_layers;
  showMemory(st, grew);
  setPages(st);
  loadLog(st);
  showBots(st);
  if (S.route === "windows") buildWall();
}

function showEmpty() {
  $("#empty").hidden = false;
  $("#empty").textContent = CFG.sources[0].startsWith("http") || location.protocol !== "file:"
    ? "NO MEMORY YET" : "OPEN HTTP://LOCALHOST:8765 OR THE GITHUB PAGES ADDRESS";
}

// --- the accumulated memory ---

async function showMemory(st, grew) {
  const img = $("#composite");
  if (!st.layers) { showEmpty(); img.classList.remove("ready"); return; }
  $("#empty").hidden = true;
  const next = new Image();
  next.src = dataUrl("composite.jpg", st.version);
  try { await next.decode(); } catch { return; }
  img.src = next.src;
  img.classList.add("ready");
  if (grew) {
    const p = $("#pulse");
    p.textContent = `INGESTED -> SPECTROGRAM  +${grew}`;
    p.classList.remove("go");
    void p.offsetWidth;                                     // restart the animation
    p.classList.add("go");
  }
}

// --- the page scan: the scanner reads the memory one page at a time ---
//
// Every 4 s sweep of the red line is one page: the graph and the sound are made from the 12
// bots' captures of that page, here in the browser, by the recipe of fifo/core.py: page top → bottom is time, left → right is pitch
// (70 Hz to 17 kHz), and whatever stands out from the page's background is loud. Then the
// next page, up to the newest one, and round again from the first page GitHub keeps: page 1
// at first, then 5 pages later for every 30 (at 60 pages: from page 10).

const SWEEP = 4;                                            // seconds per page
const ROWS = 128, COLS = 400, RATE = 44100;
const CIRCLE = ["C", "G", "D", "A", "E", "B", "F#", "C#", "G#", "D#", "A#", "F"];
const SEMI = { C: 0, "C#": 1, D: 2, "D#": 3, E: 4, F: 5, "F#": 6, G: 7, "G#": 8, A: 9, "A#": 10, B: 11 };
const loopSafe = (f) => Math.max(Math.round(f * SWEEP) / SWEEP, 1 / SWEEP);   // whole cycles per page
const FREQS = Array.from({ length: ROWS }, (_, r) => 70 * (17000 / 70) ** (r / (ROWS - 1)));
const RAW_FREQS = FREQS.map(loopSafe);
const PHASES = (() => {                                     // fixed start phases: no click per page
  let a = 600;
  return FREQS.map(() => { a = (Math.imul(a, 1664525) + 1013904223) >>> 0; return a / 2 ** 32 * 2 * Math.PI; });
})();

function tunedFreqs(key) {                                  // each pitch on a harmonic of the key note
  const root = 65.40639 * 2 ** (SEMI[key] / 12);
  return FREQS.map((f) => loopSafe(Math.max(1, Math.round(f / root)) * root));
}

function keyAt(total) {                                     // C, then one fifth up per 600 layers
  if (total <= 0) return { key: "C", from: "C", mix: 1 };
  const position = (total - 1) / 600, turn = Math.floor(position), frac = position - turn;
  const key = CIRCLE[turn % 12], from = turn ? CIRCLE[(turn - 1) % 12] : key;
  let mix = 1;
  if (turn && frac < 0.25) { const x = frac / 0.25; mix = x * x * (3 - 2 * x); }
  return { key, from, mix };
}

// origin: the scan runs on the real clock (one page every SWEEP seconds since 1970), so every
// visitor sees the same page at the same moment, and opening the page never restarts the loop
const P = { pages: [], byPage: new Map(), data: new Map(), sound: new Map(), strip: [], stripSeen: true,
  shown: null, loading: null, origin: (performance.now() - Date.now()) / 1000 };

function setPages(st) {
  const by = new Map(), rank = {};
  for (const s of [...(st.latest || [])].sort((a, b) => a.layer - b.layer)) {
    rank[s.bot] = (rank[s.bot] || 0) + 1;
    const page = s.page || rank[s.bot];                     // data from before pages were numbered
    if (!by.has(page)) by.set(page, []);
    by.get(page).push(s);
  }
  P.byPage = by;
  P.pages = [...by.keys()].sort((a, b) => a - b);
  P.shown = null;                                           // redraw from the new data
  stripStart(false);
}

const pageAt = (m) => { const n = P.pages.length; return n ? P.pages[((m % n) + n) % n] : null; };
const idsOf = (page) => (P.byPage.get(page) || []).map((s) => s.id).join();

function pageData(page) {
  const key = idsOf(page);
  if (!P.data.has(key)) {
    P.data.set(key, loadPage(page));
    if (P.data.size > 6) P.data.delete(P.data.keys().next().value);
  }
  return P.data.get(key);
}

async function loadPage(page) {
  const entries = P.byPage.get(page) || [];
  const mean = new Float32Array(ROWS * COLS), imgs = new Map();
  let n = 0;
  await Promise.all(entries.map(async (s) => {
    const img = new Image();
    img.crossOrigin = "anonymous";                          // GitHub Pages lets the page read it
    img.alt = "";
    img.src = dataUrl(s.final);
    try { await img.decode(); } catch { return; }
    imgs.set(s.bot, img);
    try {
      const layer = layerOf(img);
      for (let i = 0; i < layer.length; i++) mean[i] += layer[i];
      n++;
    } catch { /* a picture the page may not read: shown, but silent */ }
  }));
  if (n) for (let i = 0; i < mean.length; i++) mean[i] /= n;
  return { page, entries, imgs, mean, n, total: Math.max(0, ...entries.map((s) => s.layer)) };
}

const LAYER = Object.assign(document.createElement("canvas"), { width: ROWS, height: COLS })
  .getContext("2d", { willReadFrequently: true });

function layerOf(img) {                                     // a capture → loudness, [pitch][time]
  LAYER.imageSmoothingQuality = "high";
  LAYER.drawImage(img, 0, 0, ROWS, COLS);
  const d = LAYER.getImageData(0, 0, ROWS, COLS).data;
  const grey = new Uint8Array(ROWS * COLS), hist = new Uint32Array(256);
  for (let i = 0; i < grey.length; i++) {
    const g = Math.round(d[4 * i] * 0.299 + d[4 * i + 1] * 0.587 + d[4 * i + 2] * 0.114);
    grey[i] = g;
    hist[g]++;
  }
  let bg = 0;                                               // the page's background: its commonest grey
  for (let g = 1; g < 256; g++) if (hist[g] > hist[bg]) bg = g;
  const layer = new Float32Array(ROWS * COLS);
  for (let y = 0; y < COLS; y++) {
    for (let x = 0; x < ROWS; x++) layer[x * COLS + y] = Math.min(1, Math.abs(grey[y * ROWS + x] - bg) / 255 * 1.8);
  }
  return layer;
}

const percentile99 = (a) => { const s = Float32Array.from(a).sort(); return s[Math.floor(0.99 * (s.length - 1))]; };

function drawGraph(mean) {                                  // time left → right, low pitch at the bottom
  const cv = $("#pagegraph"), g = cv.getContext("2d"), im = g.createImageData(COLS, ROWS);
  const peak = Math.max(percentile99(mean), 1e-3);
  for (let r = 0; r < ROWS; r++) {
    for (let c = 0; c < COLS; c++) {
      const v = Math.pow(Math.min(1, mean[r * COLS + c] / peak), 0.8) * 235;
      const o = ((ROWS - 1 - r) * COLS + c) * 4;
      im.data[o] = im.data[o + 1] = im.data[o + 2] = v;
      im.data[o + 3] = 255;
    }
  }
  g.putImageData(im, 0, 0);
  cv.classList.add("ready");
}

async function showPage(page) {
  if (P.loading === page) return;
  P.loading = page;
  const d = await pageData(page);
  if (P.loading !== page) return;                           // a newer page was asked for meanwhile
  P.loading = null;
  P.shown = page;
  if (d.n) drawGraph(d.mean);
  const first = P.pages[0], last = P.pages[P.pages.length - 1];
  $("#scanlabel").textContent = `SCANNING PAGE ${page} · LOOP ${first}–${last}`;
}

// the sound of a page: 128 sines (80 % as captured, 20 % tuned to the key), rendered off the
// main thread, then softly limited like master_loop.wav

function pageSound(d) {
  const key = d.entries.map((s) => s.id).join();
  if (!P.sound.has(key)) {
    P.sound.set(key, renderSound(d));
    if (P.sound.size > 3) P.sound.delete(P.sound.keys().next().value);
  }
  return P.sound.get(key);
}

async function renderSound(d) {
  const n = RATE * SWEEP;
  const oc = new OfflineAudioContext(1, n, RATE);
  if (!d.n) return oc.startRendering();                     // nothing readable: a silent page
  const peak = Math.max(percentile99(d.mean), 1e-3);
  const amp = new Float32Array(ROWS * COLS), busy = new Float32Array(COLS);
  for (let i = 0; i < amp.length; i++) { amp[i] = Math.min(1, d.mean[i] / peak); busy[i % COLS] += amp[i]; }
  for (let i = 0; i < amp.length; i++) amp[i] *= 0.22 / (1 + busy[i % COLS] * 0.06);
  const key = keyAt(d.total);
  const banks = [[RAW_FREQS, 0.8]];
  if (key.mix < 1) banks.push([tunedFreqs(key.from), 0.2 * (1 - key.mix)]);
  banks.push([tunedFreqs(key.key), 0.2 * key.mix]);
  for (let r = 0; r < ROWS; r++) {
    const row = amp.subarray(r * COLS, (r + 1) * COLS);
    if (Math.max(...row) < 1e-4) continue;                  // a silent pitch costs nothing
    const wave = oc.createPeriodicWave(new Float32Array([0, Math.sin(PHASES[r])]),
      new Float32Array([0, Math.cos(PHASES[r])]), { disableNormalization: true });
    for (const [freqs, w] of banks) {
      if (w <= 0) continue;
      const curve = new Float32Array(COLS + 1);
      for (let c = 0; c < COLS; c++) curve[c] = row[c] * w;
      curve[COLS] = row[0] * w;
      const o = oc.createOscillator(), g = oc.createGain();
      o.setPeriodicWave(wave);
      o.frequency.value = freqs[r];
      g.gain.setValueCurveAtTime(curve, 0, SWEEP);
      o.connect(g).connect(oc.destination);
      o.start(0);
    }
  }
  const buf = await oc.startRendering();
  const x = buf.getChannelData(0);
  let top = 0;
  for (let i = 0; i < n; i++) top = Math.max(top, Math.abs(x[i]));
  const k = 0.89 / Math.tanh(1.6), fade = Math.round(RATE * 0.008);
  for (let i = 0; i < n; i++) {
    let y = Math.tanh(x[i] / (top || 1) * 1.6) * k;
    if (i < fade) y *= i / fade;                            // 8 ms in and out: pages join softly
    else if (i >= n - fade) y *= (n - 1 - i) / fade;
    x[i] = y;
  }
  return buf;
}

const A = { ctx: null, out: null, on: false, t0: 0, T0: 0, next: 0, gen: 0, busy: false, timer: 0,
  playing: new Set() };

// the scan clock, in seconds: the sound's own clock while it plays, so the red line, the graph
// and the pictures stay with the sound; otherwise the page's clock, at the same pace
function scanTime() {
  if (A.on && A.ctx && A.ctx.state === "running") {
    const t = A.ctx.currentTime - (A.ctx.outputLatency || A.ctx.baseLatency || 0) - A.t0;
    return A.T0 + Math.max(0, t);
  }
  return performance.now() / 1000 - P.origin;
}

async function feed() {                                     // keep the next page's sound queued
  if (!A.on || A.busy || !P.pages.length) return;
  const gen = A.gen, m = A.next, at = A.t0 + m * SWEEP - A.T0;
  if (at - A.ctx.currentTime > 1.5) return;
  A.busy = true;
  let buf = null;
  try { buf = await pageSound(await pageData(pageAt(m))); } catch { /* skip this page */ }
  A.busy = false;
  if (gen !== A.gen) return;
  const now = A.ctx.currentTime + 0.02;
  if (buf && at + SWEEP > now) {
    const s = A.ctx.createBufferSource();
    s.buffer = buf;
    s.connect(A.out);
    s.start(Math.max(at, now), Math.max(0, now - at));     // late: join it where it already is
    s.onended = () => A.playing.delete(s);
    A.playing.add(s);
  }
  A.next = m + 1;
  feed();
}

async function toggleAudio() {
  const vol = +$("#vol").value;
  if (!A.ctx) {
    A.ctx = new AudioContext();
    A.out = A.ctx.createGain();
    A.out.gain.value = 0;
    A.out.connect(A.ctx.destination);
  }
  const T = scanTime();
  A.on = !A.on;
  A.gen++;
  clearInterval(A.timer);
  $("#audio").textContent = A.on ? "AUDIO OFF" : "AUDIO ON";
  $("#audio").classList.toggle("active", A.on);
  if (A.on) {
    await A.ctx.resume();
    A.T0 = Math.floor(T / SWEEP) * SWEEP;                   // the page on screen starts again from its top
    A.t0 = A.ctx.currentTime + 0.3;
    A.next = Math.round(A.T0 / SWEEP);
    A.timer = setInterval(feed, 250);
    feed();
    A.out.gain.setTargetAtTime(vol * vol, A.ctx.currentTime, 0.08);
  } else {
    P.origin = performance.now() / 1000 - T;                // the scan goes on silently from here
    A.out.gain.setTargetAtTime(0, A.ctx.currentTime, 0.05);
    setTimeout(() => {
      if (A.on) return;
      for (const s of A.playing) s.stop();
      A.playing.clear();
      A.ctx.suspend();
    }, 400);
  }
}

function drawScan() {
  const graph = S.route === "main" || (S.route === "windows" && W.n === 12);
  if (graph) {
    const T = scanTime(), m = Math.floor(T / SWEEP), ph = T / SWEEP - m;
    if (P.pages.length) {
      const page = pageAt(m);
      if (page !== P.shown) showPage(page);
      pageData(pageAt(m + 1));                              // the next page gets ready meanwhile
    }
    $("#playhead").style.transform = `translateX(${ph * ($("#plot").clientWidth - 1)}px)`;
  }
  requestAnimationFrame(drawScan);
}

// --- the last captures ---

function el(tag, cls, text) {
  const e = document.createElement(tag);
  if (cls) e.className = cls;
  if (text != null) e.textContent = text;
  return e;
}

const botNo = (name) => +String(name).replace(/\D+/g, "") || 1;
const hostOf = (u) => { try { return new URL(u).hostname.replace(/^www\./, ""); } catch { return String(u || ""); } };
const pad2 = (n) => String(n).padStart(2, "0");

function fmtTime(iso, seconds) {
  if (!iso) return "-";
  const d = new Date(iso);
  if (isNaN(d)) return "-";
  const s = `${d.getFullYear()}-${pad2(d.getMonth() + 1)}-${pad2(d.getDate())} ${pad2(d.getHours())}:${pad2(d.getMinutes())}`;
  return seconds ? `${s}:${pad2(d.getSeconds())}` : s;
}

// under the graph: the 12 bots reading their pages, a small replay each, like the windows
// (every bot loops its pages first to last); click one to open that visit in its window
function buildStrip() {
  const box = $("#captures");
  box.replaceChildren();
  P.strip = BOTS.map((bot, i) => {
    const a = el("a", "cap");
    a.href = `#monitoring-4window/${Math.ceil((i + 1) / 4)}`;
    const parts = screenParts();
    const url = el("span", "url", "-"), act = el("span", "act", ""), state = el("span", "state", `BOT${i + 1} · `);
    state.append(act);
    a.append(parts.screen, url, state);
    box.append(a);
    const tile = { bot: i, fig: a, ...parts, act, url, painted: false, scan: null, caption: ["", "", 0],
      active: () => S.route === "main" && P.strip.includes(tile), shown: () => P.stripSeen };
    a.onclick = () => { if (tile.scan) W.jump = { page: tile.scan.page, bot: i }; };
    blank(tile, "NO VISIT YET");
    return tile;
  });
}

function stripStart(all) {
  if (S.route !== "main") return;
  for (const tile of P.strip) if (all || !tile.scan) replayNext(tile);
}

// --- the bots ---

function showBots(st) {
  const body = $("#bots tbody");
  body.replaceChildren();
  for (const name of BOTS) {
    const b = (st.bots || {})[name] || {};
    const tr = el("tr");
    const nameCell = el("td", null, name);
    nameCell.style.textTransform = "none";
    const urlCell = el("td", "url");
    if (b.last_visited) {
      const a = el("a", null, b.last_visited.replace(/^https?:\/\//, ""));
      a.href = b.last_visited;
      a.target = "_blank";
      a.rel = "noopener noreferrer";
      urlCell.append(a);
    } else urlCell.textContent = "-";
    const act = b.activity || "-";
    tr.append(nameCell, urlCell, el("td", "num", (b.total || 0).toLocaleString("en-US")),
      el("td", null, fmtTime(b.last_active)), el("td", /^(BLOCKED|FAILED)/.test(act) ? "bad" : null, act));
    body.append(tr);
  }
}

// --- the log: newest first, every scan, every eviction ---

async function loadLog(st) {
  let text = "";
  try {
    const r = await fetch(dataUrl("logs/recent.jsonl", st.version));
    if (r.ok) text = await r.text();
  } catch { /* keep the old log */ }
  const rows = [];
  for (const line of text.split("\n").reverse()) {
    if (!line.trim()) continue;
    let e;
    try { e = JSON.parse(line); } catch { continue; }
    rows.push(logRow(e));
  }
  $("#log").replaceChildren(...rows);
}

function logRow(e) {
  const row = el("div");
  const status = { ingested: "INGESTED", blocked: "BLOCKED", failed: "FAILED" }[e.status] || String(e.status).toUpperCase();
  const add = (text, cls) => row.append(cls ? el("span", cls, text) : document.createTextNode(text));
  add(fmtTime(e.t, true) + "  ");
  const bot = el("span", "host", String(e.bot).padEnd(21));
  row.append(bot);
  add(status.padEnd(10), e.status === "ingested" ? null : "bad");
  add(String(e.host || "").slice(0, 30).padEnd(32), "host");
  add(`LAYER #${String(e.layer).padEnd(7)} SLOT ${String(e.slot).padStart(3, "0")}  `);
  const ev = el("span", "ev");
  if (e.evicted) {
    ev.append(`EVICTS #${String(e.evicted).padEnd(7)}`, el("span", "host", String(e.evicted_host || "").slice(0, 24).padEnd(26)));
  } else ev.append("EVICTS -".padEnd(41));
  row.append(ev);
  add(`H ${Number(e.entropy || 0).toFixed(3)}  KEY ${e.key}${e.key_mix < 1 ? " " + Math.round(e.key_mix * 100) + "%" : ""}`);
  if (e.status !== "ingested") add("   " + e.code, "bad");
  return row;
}

/* ------------------------------------------------- 3 windows: live and replay */

const W = { n: 4, arg: 1, tiles: [], zoomed: null, jump: null, images: new Map(), pending: new Map(), decoding: false,
  ackWanted: false, live: new Map() };

function visibleBots() {
  if (W.n === 4) {
    const g = Math.min(BOTS.length / 4, Math.max(1, W.arg)) - 1;
    return [0, 1, 2, 3].map((i) => g * 4 + i);
  }
  return BOTS.map((_, i) => i);
}

function buildPicker() {
  const picker = $("#picker");
  picker.replaceChildren();
  const choices = W.n === 4 ? [[1, "1-4"], [2, "5-8"], [3, "9-12"]] : [];
  for (const [value, label] of choices) {
    const b = el("button", value === W.arg ? "current" : null, label);
    b.type = "button";
    b.onclick = () => { location.hash = `monitoring-${W.n}window/${value}`; };
    picker.append(b);
  }
  const pages = (S.state && S.state.latest || []).map((s) => s.page).filter(Boolean);
  const range = pages.length ? ` ${Math.min(...pages)}–${Math.max(...pages)}` : "";
  const note = el("span", null, liveWindows() ? "LIVE FROM THIS MAC · CLICK A WINDOW TO ZOOM"
    : S.state ? `REPLAY · EACH BOT LOOPS ITS PAGES${range}, FIRST TO LAST · 25 FPS · `
      + fmtTime(S.state.updated) : "NO DATA YET");
  note.style.marginLeft = choices.length ? "auto" : "0";
  picker.append(note);
}

const liveWindows = () => CFG.live && S.wsOk;

function buildWall() {
  buildPicker();
  unzoom(true);
  for (const tile of W.tiles) replayStop(tile);
  const wall = $("#wall");
  wall.className = `wall n${W.n}`;
  wall.replaceChildren();
  W.tiles = visibleBots().map((i) => {
    const fig = el("figure", "win");
    const parts = screenParts();
    const name = el("b");                           // "startup_finder_" | "bot10" may wrap here
    const cut = BOTS[i].lastIndexOf("_") + 1;
    name.append(BOTS[i].slice(0, cut), el("wbr"), BOTS[i].slice(cut));
    const act = el("span", "act", "");
    const url = el("span", "url", "");
    const cap = el("figcaption");
    cap.append(name, act, url);
    fig.append(parts.screen, cap);
    wall.append(fig);
    const tile = { bot: i, fig, ...parts, act, url, painted: false, scan: null, caption: ["", "", 0],
      active: () => S.route === "windows" && !liveWindows() && W.tiles.includes(tile) };
    tile.screen.onclick = () => (W.zoomed === tile ? unzoom() : zoom(tile));
    blank(tile, liveWindows() ? "STARTING" : "NO VISIT YET");
    const last = W.live.get(i);
    if (liveWindows() && last) { setCaption(tile, last.action, last.url); if (last.bitmap) paint(tile, last.bitmap); }
    return tile;
  });
  replayStart();
  const jump = W.jump && W.tiles.find((t) => t.bot === W.jump.bot);
  W.jump = null;
  if (jump) setTimeout(() => { if (W.tiles.includes(jump)) zoom(jump); }, 150);
}

// a screen: a canvas (live frames, stills) and two film players, the next page loading behind
function screenParts() {
  const screen = el("div", "screen");
  const canvas = el("canvas");
  canvas.width = 400;
  canvas.height = 600;
  const videos = [filmPlayer(), filmPlayer()];
  screen.append(canvas, ...videos);
  return { screen, ctx: canvas.getContext("2d"), videos, front: 0 };
}

const held = (tile) => S.replayPaused || (tile.shown && !tile.shown());   // paused, or out of sight

function filmPlayer() {
  const v = el("video");
  v.muted = true;
  v.playsInline = true;
  v.preload = "auto";
  return v;
}

function blank(tile, text) {
  const c = tile.ctx;
  c.fillStyle = "#050505";
  c.fillRect(0, 0, 400, 600);
  c.fillStyle = "#4a4a4a";
  c.font = "13px Menlo, monospace";
  c.textAlign = "center";
  c.fillText(text, 200, 300);
  tile.painted = false;
}

function paint(tile, img) {
  tile.ctx.drawImage(img, 0, 0, 400, 600);
  tile.painted = true;
}

function setCaption(tile, action, url, page) {
  tile.caption = [action || "", url || "", page || 0];
  tile.act.textContent = action || "";
  tile.url.textContent = (page ? `P${page} · ` : "") + (url ? url.replace(/^https?:\/\//, "") : "");
  tile.fig.classList.toggle("blocked", /BLOCKED|FAILED/.test(action || ""));
  tile.fig.classList.toggle("capturing", action === "CAPTURING");
  if (W.zoomed === tile) zoomLabel();
}

/* replay (GitHub data): every window loops its bot's pages, filmed at 25 fps, from the first
   page GitHub keeps to the newest one, then starts again. A window opens where the loop is by
   the clock (about one page per FILM_S seconds), not at the first page every time. The next film loads in a second
   player behind the one you see, so one page follows the other without a gap. A visit
   without a film (older data, a page that hung) shows its frames or final capture instead. */

function replayList(bot) {
  return ((S.state && S.state.latest) || []).filter((s) => s.bot === BOTS[bot])
    .sort((a, b) => a.layer - b.layer);
}

function replayStart() {
  for (const tile of W.tiles) replayNext(tile);
}

function quiet(v) {
  v.onended = v.onerror = v.ontimeupdate = v.oncanplay = null;
  v.pause();
  v.classList.remove("on");
  if (v.hasAttribute("src")) { v.removeAttribute("src"); v.load(); }   // drop the old film
}

function replayStop(tile) {
  clearTimeout(tile.timer);
  for (const v of tile.videos) quiet(v);
  tile.fig.classList.remove("film");
}

function replayNext(tile) {
  clearTimeout(tile.timer);
  if (!tile.active()) return replayStop(tile);
  const list = replayList(tile.bot);
  if (!list.length) { replayStop(tile); blank(tile, "NO VISIT YET"); setCaption(tile, "", ""); return; }
  // the page after the one shown last (by layer), so a new run's list simply continues
  const after = tile.scan ? list.find((s) => s.layer > tile.scan.layer)
    : W.jump ? list.find((s) => s.page >= W.jump.page)         // from a click on the main page
    : list[Math.floor(Date.now() / 1000 / FILM_S) % list.length];   // where the loop is by now
  const s = after || list[0];
  tile.scan = s;
  if (s.video && !s.filmBroken) playFilm(tile, s);
  else playStills(tile, s, 0);
}

function stateWord(s) {
  return s.status === "failed" ? "FAILED" : s.status === "blocked" ? "BLOCKED" : null;
}

function playFilm(tile, s) {
  const front = tile.videos[tile.front];
  const back = tile.videos[1 - tile.front];
  const word = stateWord(s);
  quiet(back);
  back.oncanplay = () => {                             // the new page is ready: swap players
    back.oncanplay = null;
    if (tile.scan !== s || !tile.active()) return quiet(back);
    clearTimeout(tile.timer);
    tile.front = 1 - tile.front;
    back.classList.add("on");
    tile.fig.classList.add("film");
    quiet(front);
    setCaption(tile, word || (s.marks && s.marks.length ? s.marks[0][1] : "NAVIGATING"), s.final_url, s.page);
    if (!held(tile)) back.play().catch(() => {});      // muted films may always play by themselves
  };
  back.ontimeupdate = () => {                          // the caption follows the film: NAVIGATING …
    if (word || !s.marks || !s.marks.length || tile.videos[tile.front] !== back) return;
    let action = s.marks[0][1];
    for (const [t, a] of s.marks) if (t <= back.currentTime) action = a;
    if (tile.act.textContent !== action) setCaption(tile, action, s.final_url, s.page);
  };
  back.onended = () => replayNext(tile);
  back.onerror = () => {
    if (tile.scan !== s) return;
    s.filmBroken = true;
    quiet(back);
    playStills(tile, s, 0);
  };
  back.src = dataUrl(s.video);
}

function playStills(tile, s, k) {
  if (k === 0) { for (const v of tile.videos) quiet(v); tile.fig.classList.remove("film"); }
  const seq = [...(s.frames || []), s.final, s.final, s.final, s.final];
  const n = (s.frames || []).length;
  const word = stateWord(s);
  setCaption(tile, word || (k === 0 && n ? "NAVIGATING" : k >= n ? "CAPTURING"
    : k >= n - 2 ? "SCROLLING" : "INSPECTING"), s.final_url, s.page);
  const src = dataUrl(seq[k]);
  let img = W.images.get(src);
  if (!img) {
    img = new Image();
    img.src = src;
    W.images.set(src, img);
    if (W.images.size > 160) W.images.delete(W.images.keys().next().value);
  }
  if (img.complete && img.naturalWidth) paint(tile, img);
  else img.onload = () => { if (tile.active()) paint(tile, img); };
  tile.timer = setTimeout(function step() {
    if (held(tile)) { tile.timer = setTimeout(step, REPLAY_STEP_MS); return; }
    if (k + 1 < seq.length) playStills(tile, s, k + 1);
    else replayNext(tile);
  }, REPLAY_STEP_MS);
}

function replayPauseAll() {
  for (const tile of [...W.tiles, ...P.strip]) {
    const v = tile.videos[tile.front];
    if (!tile.fig.classList.contains("film")) continue;
    if (held(tile)) v.pause();
    else v.play().catch(() => {});
  }
}

/* click a window: it zooms in from where it is to the middle of the screen (and keeps
   playing, live or replay); click again, press Esc or scroll, and it goes back */

function zoom(tile) {
  unzoom(true);
  const box = tile.screen;
  const r = box.getBoundingClientRect();
  const k = Math.min((innerHeight - 110) / r.height, (innerWidth - 80) / r.width);
  const dx = innerWidth / 2 - (r.left + r.width / 2);
  const dy = (innerHeight - 30) / 2 - (r.top + r.height / 2);
  box.classList.add("zoomed");
  box.style.transform = `translate(${dx}px, ${dy}px) scale(${k})`;
  W.zoomed = tile;
  $("#zoom").classList.add("on");
  zoomLabel();
}

function unzoom(now) {
  const tile = W.zoomed;
  if (!tile) return;
  W.zoomed = null;
  $("#zoom").classList.remove("on");
  tile.screen.style.transform = "";
  if (now) tile.screen.classList.remove("zoomed");
  else setTimeout(() => { if (W.zoomed !== tile) tile.screen.classList.remove("zoomed"); }, 450);
}

function zoomLabel() {
  const t = W.zoomed;
  if (!t) return;
  const [action, url, page] = t.caption;
  $("#zoom-label").textContent = [BOTS[t.bot], action, page ? `PAGE ${page}` : "",
    url.replace(/^https?:\/\//, "")].filter(Boolean).join("  ·  ");
}

// live: frames arrive as JPEG; for each bot only the newest one is decoded
function liveFrame(m) {
  const i = m.bot;
  const prev = W.live.get(i) || {};
  W.live.set(i, { ...prev, action: m.action || prev.action, url: m.url || prev.url });
  if (S.route !== "windows" || !W.tiles.some((t) => t.bot === i)) return;
  W.pending.set(i, m.data);
  if (!W.decoding) decodeFrames();
}

async function decodeFrames() {
  W.decoding = true;
  while (W.pending.size) {
    const [i, data] = W.pending.entries().next().value;
    W.pending.delete(i);
    try {
      const bitmap = await createImageBitmap(new Blob([base64Bytes(data)], { type: "image/jpeg" }));
      const entry = W.live.get(i);
      if (entry.bitmap) entry.bitmap.close();
      entry.bitmap = bitmap;
      for (const t of W.tiles) if (t.bot === i) paint(t, bitmap);
    } catch { /* a broken frame: skip it */ }
  }
  W.decoding = false;
  if (W.ackWanted) ackFrames();
}

// tell the server this batch is drawn, so it sends the next one (never more than we can draw)
function ackFrames() {
  W.ackWanted = false;
  send({ cmd: "drawn" });
}

function base64Bytes(data) {
  if (Uint8Array.fromBase64) return Uint8Array.fromBase64(data);
  const bin = atob(data);
  const bytes = new Uint8Array(bin.length);
  for (let k = 0; k < bin.length; k++) bytes[k] = bin.charCodeAt(k);
  return bytes;
}

function liveStatus(m) {
  const prev = W.live.get(m.bot) || {};
  W.live.set(m.bot, { ...prev, action: m.action, url: m.url });
  for (const t of W.tiles) if (t.bot === m.bot) setCaption(t, m.action, m.url);
}

function connect() {
  if (!CFG.live) return;
  let ws;
  try { ws = new WebSocket(CFG.ws); } catch { return setTimeout(connect, 3000); }
  S.ws = ws;
  const timer = setTimeout(() => ws.close(), 4000);
  ws.onmessage = (e) => {
    if (typeof e.data !== "string") return;
    let m;
    try { m = JSON.parse(e.data); } catch { return; }
    if (m.type === "hello") {
      clearTimeout(timer);
      S.wsOk = true;
      S.livePaused = !!m.paused;
      setLive();
      setPauseLabel();
      sendWatch();
      if (S.route === "windows") buildWall();
    } else if (m.type === "frame") liveFrame(m);
    else if (m.type === "sent") { W.ackWanted = true; if (!W.decoding) ackFrames(); }
    else if (m.type === "status") liveStatus(m);
    else if (m.type === "paused") { S.livePaused = !!m.value; setPauseLabel(); }
  };
  ws.onclose = () => {
    clearTimeout(timer);
    const was = S.wsOk;
    S.wsOk = false;
    S.ws = null;
    setLive();
    setPauseLabel();
    if (was && S.route === "windows") buildWall();          // fall back to the replay
    setTimeout(connect, 2500);
  };
}

function send(msg) {
  if (S.ws && S.ws.readyState === 1) S.ws.send(JSON.stringify(msg));
}

// the bots on the Mac only run while a WINDOW page is open and can be seen
const sendWatch = () => {
  W.ackWanted = false;
  send({ cmd: "watch", on: S.route === "windows" && !document.hidden, flow: true });
};

/* ---------------------------------------------------- 4 routes and buttons */

function setLive() {
  const box = $("#live");
  let on, text, title;
  if (CFG.live) {
    on = S.wsOk;
    text = on ? "LIVE" : "OFFLINE";
    title = on ? "12 bots on this Mac (WINDOW/); memory, sound and log from GitHub"
      : "server.py is not answering";
  } else {
    const age = S.state ? (Date.now() - Date.parse(S.state.updated)) / 60000 : Infinity;
    on = age < 45;
    text = on ? "LIVE" : S.state ? "IDLE" : "OFFLINE";
    title = S.state ? `last GitHub run ${fmtTime(S.state.updated)}` : "no data yet";
  }
  box.classList.toggle("on", on);
  box.classList.toggle("off", !on);
  box.querySelector("b").textContent = text;
  box.title = title;
}

function setPauseLabel() {
  const paused = liveWindows() ? S.livePaused : S.replayPaused;
  $("#pause").textContent = paused ? "RESUME BOTS" : "PAUSE BOTS";
  $("#pause").classList.toggle("active", paused);
}

function route() {
  const [name, arg] = location.hash.replace(/^#/, "").split("/");
  const windows = { "monitoring-4window": 4, "monitoring-12window": 12 }[name];
  S.route = windows ? "windows" : name === "documentation" ? "documentation" : "main";
  $("#view-main").hidden = S.route !== "main";
  $("#view-windows").hidden = S.route !== "windows";
  $("#view-documentation").hidden = S.route !== "documentation";
  for (const a of document.querySelectorAll("#side a")) {
    a.classList.toggle("current", a.getAttribute("href") === "#" + name);
  }
  if (windows) {
    setFolder(true);
    W.n = windows;
    W.arg = +arg || 1;
    buildWall();
  } else {
    unzoom(true);
    for (const tile of W.tiles) replayStop(tile);
    W.tiles = [];
    $("#wall").replaceChildren();
  }
  if (S.route === "main") stripStart(true);
  else for (const tile of P.strip) replayStop(tile);
  placeShared(windows === 12);
  document.title = windows ? `FIFO (600) · ${windows} WINDOW` : S.route === "documentation" ? "FIFO (600) · DOCUMENTATION" : "FIFO (600)";
  sendWatch();
  window.scrollTo(0, 0);
}

// The bot table, the log and the page scanner (the memory) are one set of elements: on
// 12 WINDOW they move in below the windows (table, log, scanner), otherwise they sit on
// the main page (scanner, captures, table, log).
function placeShared(below) {
  const memory = $(".memory"), table = $(".table"), log = $("#log");
  if (below) $("#below").append(table, log, memory);
  else {
    $("#view-main").prepend(memory);
    $("#view-main").append(table, log);
  }
}

function setFolder(open) {
  $("#window-list").hidden = !open;
  $("#window-folder").setAttribute("aria-expanded", String(open));
}

async function start() {
  if (!$("#pagegraph")) {                               // an older index.html still in the browser's cache
    const cv = Object.assign(el("canvas"), { id: "pagegraph", width: COLS, height: ROWS });
    $("#composite").after(cv);
    $("#playhead").after(Object.assign(el("div"), { id: "scanlabel" }));
  }
  await configure();
  $("#window-folder").onclick = () => setFolder($("#window-list").hidden);
  $("#audio").onclick = toggleAudio;
  $("#vol").oninput = () => { if (A.on) A.out.gain.setTargetAtTime((+$("#vol").value) ** 2, A.ctx.currentTime, 0.05); };
  $("#pause").onclick = () => {
    if (liveWindows()) send({ cmd: S.livePaused ? "resume" : "pause" });
    else { S.replayPaused = !S.replayPaused; setPauseLabel(); replayPauseAll(); }
  };
  const zoomBg = el("div", "zoom");                     // the dark backdrop behind a zoomed window
  zoomBg.id = "zoom";
  const zoomText = el("div");
  zoomText.id = "zoom-label";
  zoomBg.append(zoomText);
  zoomBg.onclick = () => unzoom();
  document.body.append(zoomBg);
  addEventListener("keydown", (e) => { if (e.key === "Escape") unzoom(); });
  addEventListener("scroll", () => unzoom(), { passive: true });
  addEventListener("resize", () => unzoom(true));
  buildStrip();
  new IntersectionObserver(([e]) => { P.stripSeen = e.isIntersecting; replayPauseAll(); }).observe($("#captures"));
  addEventListener("hashchange", route);
  route();
  setLive();
  requestAnimationFrame(drawScan);
  setInterval(setLive, 30_000);
  await poll();
  setInterval(poll, POLL_MS);
  document.addEventListener("visibilitychange", () => { sendWatch(); if (!document.hidden) poll(); });
  connect();
}

start();
