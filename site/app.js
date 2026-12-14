/*
 * FIFO (600): the web page.
 *
 * Two ways to open it:
 *   GitHub Pages            the memory, sound and log of the GitHub Actions bots, and in
 *                           WINDOW/ a replay of each bot's latest visit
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
const $ = (s) => document.querySelector(s);

/* ---------------------------------------------------------------- 1 setup */

// where the memory, sound and log come from: tried in order (GitHub Pages first, then the
// test data on this Mac while GitHub has nothing yet)
const CFG = { live: false, sources: ["data/"], ws: "" };

async function configure() {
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
  loadSound(st);
  loadLog(st);
  showCaptures(st);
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

// --- the sound: master_loop.wav, looped without a gap; the red playhead follows it ---

const A = { ctx: null, out: null, src: null, srcGain: null, buf: null, raw: null, rawVersion: null, t0: 0, dur: 4, on: false };

async function loadSound(st) {
  if (!st.layers) return;
  try {
    const r = await fetch(dataUrl("master_loop.wav", st.version));
    if (!r.ok) return;
    A.raw = await r.arrayBuffer();
    A.rawVersion = st.version;
  } catch { return; }
  if (A.ctx) await decodeAndPlay();
}

async function decodeAndPlay() {
  if (!A.raw) return;
  const raw = A.raw;
  A.raw = null;
  try { A.buf = await A.ctx.decodeAudioData(raw); } catch { return; }
  A.dur = A.buf.duration;
  if (A.on) play(A.buf);
}

function play(buf) {
  const ctx = A.ctx, now = ctx.currentTime;
  const g = ctx.createGain();
  g.connect(A.out);
  const s = ctx.createBufferSource();
  s.buffer = buf;
  s.loop = true;
  s.connect(g);
  if (!A.src) {
    A.t0 = now + 0.05;
    s.start(A.t0);
  } else {
    // a new memory arrived: switch over exactly at the end of the current loop
    const at = A.t0 + Math.ceil((now + 0.15 - A.t0) / A.dur) * A.dur;
    const old = A.src, oldGain = A.srcGain;
    g.gain.setValueAtTime(0, at - 0.03);
    g.gain.linearRampToValueAtTime(1, at + 0.03);
    oldGain.gain.setValueAtTime(1, at - 0.03);
    oldGain.gain.linearRampToValueAtTime(0, at + 0.03);
    s.start(at - 0.03, A.dur - 0.03);                       // sample 0 lands exactly on `at`
    old.stop(at + 0.06);
  }
  A.src = s;
  A.srcGain = g;
}

async function toggleAudio() {
  const vol = +$("#vol").value;
  if (!A.ctx) {
    A.ctx = new AudioContext();
    A.out = A.ctx.createGain();
    A.out.gain.value = 0;
    A.out.connect(A.ctx.destination);
  }
  A.on = !A.on;
  $("#audio").textContent = A.on ? "AUDIO OFF" : "AUDIO ON";
  $("#audio").classList.toggle("active", A.on);
  if (A.on) {
    await A.ctx.resume();
    if (A.raw) await decodeAndPlay();
    else if (A.buf && !A.src) play(A.buf);
    A.out.gain.setTargetAtTime(vol * vol, A.ctx.currentTime, 0.08);
  } else {
    A.out.gain.setTargetAtTime(0, A.ctx.currentTime, 0.05);
    setTimeout(() => { if (!A.on) A.ctx.suspend(); }, 400);
  }
}

function phase() {
  if (A.on && A.src && A.ctx.state === "running") {
    const t = A.ctx.currentTime - (A.ctx.outputLatency || A.ctx.baseLatency || 0) - A.t0;
    return (((t % A.dur) + A.dur) % A.dur) / A.dur;
  }
  return ((performance.now() / 1000) % 4) / 4;              // silent: keep the same 4 s pace
}

function drawPlayhead() {
  if (S.route === "main" || (S.route === "windows" && W.n === 12)) {
    const plot = $("#plot");
    $("#playhead").style.transform = `translateX(${phase() * (plot.clientWidth - 1)}px)`;
  }
  requestAnimationFrame(drawPlayhead);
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

function showCaptures(st) {
  const box = $("#captures");
  box.replaceChildren();
  const latest = [...(st.latest || [])].sort((a, b) => b.layer - a.layer);
  for (const s of latest) {
    const a = el("a", `cap ${s.status}`);
    a.href = `#monitoring-4window/${Math.ceil(botNo(s.bot) / 4)}`;
    a.title = `${s.bot}\n${s.final_url}\nlayer #${s.layer} · ${fmtTime(s.t, true)}`;
    const img = new Image();
    img.alt = "";
    img.loading = "lazy";
    img.onerror = () => { if (!img.dataset.retry) { img.dataset.retry = 1; img.src = dataUrl(s.final, 1); } };
    img.src = dataUrl(s.final);
    a.append(img, el("span", "host", hostOf(s.final_url)),
      el("span", "state", `BOT${botNo(s.bot)} · ${s.status === "ingested" ? "#" + s.layer : s.code}`));
    box.append(a);
  }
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

const W = { n: 4, arg: 1, tiles: [], tick: 0, images: new Map(), pending: new Map(), decoding: false, live: new Map() };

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
  const note = el("span", null, liveWindows() ? "LIVE FROM THIS MAC"
    : S.state ? `REPLAY OF EACH BOT'S LATEST VISIT · ${fmtTime(S.state.updated)}` : "NO DATA YET");
  note.style.marginLeft = choices.length ? "auto" : "0";
  picker.append(note);
}

const liveWindows = () => CFG.live && S.wsOk;

function buildWall() {
  buildPicker();
  const wall = $("#wall");
  wall.className = `wall n${W.n}`;
  wall.replaceChildren();
  W.tiles = visibleBots().map((i) => {
    const fig = el("figure", "win");
    const canvas = el("canvas");
    canvas.width = 400;
    canvas.height = 600;
    const name = el("b", null, BOTS[i]);
    const act = el("span", "act", "");
    const url = el("span", "url", "");
    const cap = el("figcaption");
    cap.append(name, act, url);
    fig.append(canvas, cap);
    wall.append(fig);
    const tile = { bot: i, fig, ctx: canvas.getContext("2d"), act, url, painted: false };
    blank(tile, liveWindows() ? "STARTING" : "NO VISIT YET");
    const last = W.live.get(i);
    if (liveWindows() && last) { setCaption(tile, last.action, last.url); if (last.bitmap) paint(tile, last.bitmap); }
    return tile;
  });
  replayStep(true);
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

function setCaption(tile, action, url) {
  tile.act.textContent = action || "";
  tile.url.textContent = url ? url.replace(/^https?:\/\//, "") : "";
  tile.fig.classList.toggle("blocked", /BLOCKED|FAILED/.test(action || ""));
  tile.fig.classList.toggle("capturing", action === "CAPTURING");
}

// replay: each bot's 6 working frames, then its final capture (held a little longer)
function replayStep(force) {
  if (S.route !== "windows" || liveWindows()) return;
  if (!force && S.replayPaused) return;
  if (!force) W.tick++;
  const scans = {};
  for (const s of (S.state && S.state.latest) || []) scans[s.bot] = s;
  for (const tile of W.tiles) {
    const s = scans[BOTS[tile.bot]];
    if (!s) { setCaption(tile, "", ""); continue; }
    const seq = [...s.frames, s.final, s.final, s.final];
    const k = (W.tick + tile.bot * 2) % seq.length;
    const n = s.frames.length;
    const action = s.status !== "ingested" ? (s.status === "failed" ? "FAILED" : "BLOCKED")
      : k === 0 ? "NAVIGATING" : k >= n ? "CAPTURING" : k >= n - 2 ? "SCROLLING" : "INSPECTING";
    setCaption(tile, action, s.final_url);
    const src = dataUrl(seq[k]);
    let img = W.images.get(src);
    if (!img) {
      img = new Image();
      img.src = src;
      W.images.set(src, img);
      if (W.images.size > 160) W.images.delete(W.images.keys().next().value);
    }
    if (img.complete && img.naturalWidth) paint(tile, img);
    else img.onload = () => { if (W.tiles.includes(tile) && !liveWindows()) paint(tile, img); };
  }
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
      const bytes = Uint8Array.from(atob(data), (c) => c.charCodeAt(0));
      const bitmap = await createImageBitmap(new Blob([bytes], { type: "image/jpeg" }));
      const entry = W.live.get(i);
      if (entry.bitmap) entry.bitmap.close();
      entry.bitmap = bitmap;
      for (const t of W.tiles) if (t.bot === i) paint(t, bitmap);
    } catch { /* a broken frame: skip it */ }
  }
  W.decoding = false;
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

// the bots on the Mac only run while a WINDOW page is open
const sendWatch = () => send({ cmd: "watch", on: S.route === "windows" });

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
    W.tiles = [];
    $("#wall").replaceChildren();
  }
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
  await configure();
  $("#window-folder").onclick = () => setFolder($("#window-list").hidden);
  $("#audio").onclick = toggleAudio;
  $("#vol").oninput = () => { if (A.on) A.out.gain.setTargetAtTime((+$("#vol").value) ** 2, A.ctx.currentTime, 0.05); };
  $("#pause").onclick = () => {
    if (liveWindows()) send({ cmd: S.livePaused ? "resume" : "pause" });
    else { S.replayPaused = !S.replayPaused; setPauseLabel(); }
  };
  addEventListener("hashchange", route);
  route();
  setLive();
  requestAnimationFrame(drawPlayhead);
  setInterval(() => replayStep(false), REPLAY_STEP_MS);
  setInterval(setLive, 30_000);
  await poll();
  setInterval(poll, POLL_MS);
  document.addEventListener("visibilitychange", () => { if (!document.hidden) poll(); });
  connect();
}

start();
