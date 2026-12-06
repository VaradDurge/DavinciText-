"use strict";
// DavinciText+ UI. All timing math lives on the server (/api/build); this file only edits and draws.

const $ = (id) => document.getElementById(id);
// Served by the local engine -> same origin. Served from the web (Vercel) -> talk to the engine on this machine.
const LOCAL_PAGE = ["localhost", "127.0.0.1"].includes(location.hostname);
const API = LOCAL_PAGE ? "" : "http://127.0.0.1:8765";
const FPS_EXACT = { "23.976": 24000 / 1001, "24": 24, "25": 25, "29.97": 30000 / 1001, "30": 30, "50": 50, "59.94": 60000 / 1001, "60": 60 };
const ALLOWED = [".wav", ".mp3", ".m4a", ".mp4", ".mov"];
const WAVE_H = 170, RULER_H = 18, LABEL_H = 22, EDGE_PX = 6;

const state = {
  file: null, result: null, caps: [], out: null, peaks: [], peakRate: 100,
  sel: -1, live: -1, edited: false, drag: null, builtFps: null,
};

const fpsKey = () => $("fps").value;
// frames on screen were built for builtFps; never mix them with a not-yet-applied dropdown value
const fps = () => FPS_EXACT[state.builtFps || fpsKey()];
const pps = () => Number($("zoom").value);
const capStart = (c) => c.start_frame / fps();
const capEnd = (c) => c.end_frame / fps();
const duration = () => (state.result ? state.result.duration : 0);

// ------------------------------------------------------------------ setup

async function init() {
  const opts = await (await fetch(`${API}/api/options`, { signal: AbortSignal.timeout(4000) })).json();
  fillSelect($("fps"), opts.fps.map((f) => [f, f]), "24");
  fillSelect($("lang"), opts.languages.map((l) => [l, l]), null, true);
  fillSelect($("model"), opts.models.map((m) => [m, m]), opts.models[0]);
}

function fillSelect(sel, pairs, selected, append = false) {
  if (!append) sel.textContent = "";
  for (const [value, label] of pairs) {
    const o = new Option(label, value, false, value === selected);
    sel.add(o);
  }
}

function pickFile(file) {
  if (!file) return;
  const ext = file.name.slice(file.name.lastIndexOf(".")).toLowerCase();
  if (!ALLOWED.includes(ext)) {
    $("fileName").textContent = `Unsupported file: ${file.name}`;
    $("fileName").className = "file error";
    $("start").disabled = true;
    return;
  }
  state.file = file;
  $("fileName").className = "file";
  $("fileName").textContent = `${file.name} · ${(file.size / 1e6).toFixed(1)} MB`;
  $("start").disabled = false;
}

const drop = $("drop");
drop.addEventListener("click", (e) => { if (e.target !== $("file")) $("file").click(); });
drop.addEventListener("keydown", (e) => { if (e.key === "Enter" || e.key === " ") { e.preventDefault(); $("file").click(); } });
$("file").addEventListener("change", (e) => pickFile(e.target.files[0]));
drop.addEventListener("dragover", (e) => { e.preventDefault(); drop.classList.add("over"); });
drop.addEventListener("dragleave", () => drop.classList.remove("over"));
drop.addEventListener("drop", (e) => { e.preventDefault(); drop.classList.remove("over"); pickFile(e.dataTransfer.files[0]); });

// ------------------------------------------------------------------ job

function setProgress(p, msg, isError = false) {
  $("bar").style.width = `${Math.round(p * 100)}%`;
  $("pct").textContent = isError ? "" : `${Math.round(p * 100)}%`;
  $("msg").textContent = msg;
  $("msg").className = isError ? "error" : "";
}

$("start").addEventListener("click", () => {
  if (!state.file) return;
  $("start").disabled = true;
  $("progressPanel").hidden = false;
  $("preview").hidden = true;
  $("exportPanel").hidden = true;
  const form = new FormData();
  form.append("file", state.file);
  form.append("language", $("lang").value);
  form.append("model", $("model").value);
  const xhr = new XMLHttpRequest(); // XHR because fetch has no upload progress
  xhr.open("POST", `${API}/api/jobs`);
  xhr.upload.onprogress = (e) => e.lengthComputable && setProgress(0, `Uploading… ${Math.round((e.loaded / e.total) * 100)}%`);
  xhr.onload = () => {
    const body = safeJson(xhr.responseText);
    if (xhr.status !== 200) return fail(body.detail || `Upload failed (${xhr.status})`);
    poll(body.id);
  };
  xhr.onerror = () => fail("Upload failed: is the server still running?");
  xhr.send(form);
});

function safeJson(text) { try { return JSON.parse(text); } catch { return {}; } }

function fail(msg) {
  setProgress(1, msg, true);
  $("start").disabled = false;
}

async function poll(id) {
  let job;
  try {
    job = await (await fetch(`${API}/api/jobs/${id}`)).json();
  } catch {
    return setTimeout(() => poll(id), 1500);
  }
  if (job.status === "error") return fail(`Error: ${job.message}`);
  setProgress(job.progress || 0, job.message || "");
  if (job.status !== "done") return setTimeout(() => poll(id), 700);
  state.result = job.result;
  const pk = await (await fetch(`${API}/api/jobs/${id}/peaks`)).json();
  state.peaks = pk.peaks;
  state.peakRate = pk.rate;
  $("audio").src = `${API}/api/jobs/${id}/audio.wav`;
  state.edited = false;
  state.sel = -1;
  await rebuild("words");
  $("preview").hidden = false;
  $("exportPanel").hidden = false;
  $("start").disabled = false;
  setProgress(1, `Done · ${state.result.words.length} words · language: ${state.result.language}`);
  layout();
}

// ------------------------------------------------------------------ build (server does the frame math)

async function rebuild(mode) {
  const body = {
    per_caption: Number($("per").value),
    fps: fpsKey(),
    start_tc: $("tc").value,
    language: state.result.language,
  };
  if (mode === "words") body.words = state.result.words.map(({ word, start, end }) => ({ word, start, end }));
  else body.captions = state.caps.map(({ text, start, end }) => ({ text, start, end }));
  const res = await fetch(`${API}/api/build`, { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(body) });
  const out = await res.json();
  if (!res.ok) {
    $("tc").setCustomValidity(String(out.detail || "invalid"));
    $("tc").reportValidity();
    return;
  }
  $("tc").setCustomValidity("");
  state.out = out;
  state.caps = out.captions;
  state.builtFps = body.fps;
  $("report").textContent = out.report;
  $("count").textContent = `${state.caps.length} captions`;
  $("howFps").textContent = body.fps;
  renderRows();
  renderEditor();
  draw();
}

let rebuildTimer = null;
function rebuildSoon() {
  clearTimeout(rebuildTimer);
  rebuildTimer = setTimeout(() => rebuild("captions"), 350);
}

$("per").addEventListener("change", () => {
  if (!state.result) return;
  if (state.edited && !confirm("Regrouping starts over from the transcript and discards your edits. Continue?")) return;
  state.edited = false;
  state.sel = -1;
  rebuild("words");
});
$("fps").addEventListener("change", () => state.result && rebuild("captions"));
$("tc").addEventListener("change", () => state.result && rebuild("captions"));

// ------------------------------------------------------------------ timecode (display only)

function framesToTc(frames) {
  const f = fps(), nom = Math.round(f);
  const drop = $("tc").value.includes(";") && Math.abs(f - nom) > 0.001;
  let n = frames, sep = ":";
  if (drop) {
    const d = nom / 15, per10 = nom * 600 - d * 9, per1 = nom * 60 - d;
    const tens = Math.floor(n / per10), rem = n % per10;
    n += d * 9 * tens + (rem > d ? d * Math.floor((rem - d) / per1) : 0);
    sep = ";";
  }
  const s = Math.floor(n / nom), p2 = (v) => String(v).padStart(2, "0");
  return `${p2(Math.floor(s / 3600))}:${p2(Math.floor(s / 60) % 60)}:${p2(s % 60)}${sep}${p2(n % nom)}`;
}

// ------------------------------------------------------------------ list + editor

function renderRows() {
  const active = document.activeElement;
  const focusIdx = active && active.dataset ? active.dataset.i : undefined;
  const caret = focusIdx !== undefined ? active.selectionStart : null;
  const tbody = $("rows");
  const frag = document.createDocumentFragment();
  state.caps.forEach((c, i) => {
    const tr = document.createElement("tr");
    tr.dataset.i = i;
    if (i === state.sel) tr.classList.add("sel");
    for (const v of [i + 1, framesToTc(c.record_start), framesToTc(c.record_end), c.end_frame - c.start_frame]) {
      const td = document.createElement("td");
      td.textContent = v;
      tr.append(td);
    }
    const td = document.createElement("td");
    const inp = document.createElement("input");
    inp.type = "text";
    inp.value = c.text;
    inp.dataset.i = i;
    inp.setAttribute("aria-label", `Caption ${i + 1} text`);
    td.append(inp);
    tr.append(td);
    frag.append(tr);
  });
  tbody.textContent = "";
  tbody.append(frag);
  if (focusIdx !== undefined) {
    const again = tbody.querySelector(`input[data-i="${focusIdx}"]`);
    if (again) { again.focus(); again.setSelectionRange(caret, caret); }
  }
}

$("rows").addEventListener("input", (e) => {
  const i = Number(e.target.dataset.i);
  if (Number.isNaN(i)) return;
  setCap(i, { text: e.target.value });
  if (i === state.sel) $("edText").value = e.target.value;
  draw();
  rebuildSoon();
});
$("rows").addEventListener("click", (e) => {
  const tr = e.target.closest("tr");
  if (!tr) return;
  select(Number(tr.dataset.i), e.target.tagName !== "INPUT");
});

function setCap(i, patch) {
  state.caps = state.caps.map((c, k) => (k === i ? { ...c, ...patch } : c));
  state.edited = true;
}

function select(i, seek = true) {
  state.sel = i;
  if (seek && i >= 0) $("audio").currentTime = capStart(state.caps[i]) + 0.0001;
  for (const tr of $("rows").children) tr.classList.toggle("sel", Number(tr.dataset.i) === i);
  renderEditor();
  scrollWaveTo(i);
  draw();
}

function renderEditor() {
  const c = state.caps[state.sel];
  $("editor").hidden = !c;
  if (!c) return;
  if (document.activeElement !== $("edText")) $("edText").value = c.text;
  $("edStart").textContent = framesToTc(c.record_start);
  $("edEnd").textContent = framesToTc(c.record_end);
}

$("edText").addEventListener("input", (e) => {
  if (state.sel < 0) return;
  setCap(state.sel, { text: e.target.value });
  const row = $("rows").querySelector(`input[data-i="${state.sel}"]`);
  if (row) row.value = e.target.value;
  draw();
  rebuildSoon();
});

$("editor").addEventListener("click", (e) => {
  const spec = e.target.dataset.nudge;
  if (!spec || state.sel < 0) return;
  const [edge, delta] = spec.split(":");
  const c = state.caps[state.sel];
  const b = bounds(state.sel);
  let s = c.start_frame, en = c.end_frame;
  if (edge === "start") s = clamp(s + Number(delta), b.lo, en - 1);
  else en = clamp(en + Number(delta), s + 1, b.hi);
  setFrames(state.sel, s, en);
  rebuildSoon();
});

// ------------------------------------------------------------------ timing edits (in whole frames)

const clamp = (v, lo, hi) => Math.min(Math.max(v, lo), hi);

function bounds(i) {
  const prev = state.caps[i - 1], next = state.caps[i + 1];
  return { lo: prev ? prev.end_frame : 0, hi: next ? next.start_frame : Math.round(duration() * fps()) + 1 };
}

function setFrames(i, s, e) {
  const base = state.caps[i].record_start - state.caps[i].start_frame;
  // start/end seconds are exact frame times, so the server's rounding lands on the same frames
  setCap(i, { start_frame: s, end_frame: e, record_start: base + s, record_end: base + e, start: s / fps(), end: e / fps() });
  renderEditor();
  draw();
}

// ------------------------------------------------------------------ waveform

const wrap = $("waveWrap"), canvas = $("wave"), ctx = canvas.getContext("2d");

function layout() {
  const dpr = window.devicePixelRatio || 1, w = wrap.clientWidth;
  canvas.width = w * dpr;
  canvas.height = WAVE_H * dpr;
  canvas.style.width = `${w}px`;
  canvas.style.height = `${WAVE_H}px`;
  ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
  $("spacer").style.width = `${Math.max(w, duration() * pps())}px`;
  draw();
}
window.addEventListener("resize", layout);
wrap.addEventListener("scroll", () => draw());
$("zoom").addEventListener("input", () => {
  const t = $("audio").currentTime;
  const offset = t * pps() - wrap.scrollLeft;
  layout();
  wrap.scrollLeft = t * pps() - offset;
});

function firstVisible(t0) {
  let lo = 0, hi = state.caps.length;
  while (lo < hi) { const mid = (lo + hi) >> 1; if (capEnd(state.caps[mid]) < t0) lo = mid + 1; else hi = mid; }
  return lo;
}

function draw() {
  if (!state.result) return;
  const live = state.caps[state.live];
  $("stage").textContent = live ? live.text : "";
  const W = wrap.clientWidth, x0 = wrap.scrollLeft, k = pps(), H = WAVE_H;
  const tAt = (x) => (x0 + x) / k, xAt = (t) => t * k - x0;
  ctx.clearRect(0, 0, W, H);

  // ruler
  const step = [0.1, 0.25, 0.5, 1, 2, 5, 10, 30, 60, 120, 300].find((s) => s * k >= 70) || 600;
  ctx.fillStyle = "#9096a3";
  ctx.font = "11px -apple-system, sans-serif";
  for (let t = Math.floor(tAt(0) / step) * step; t <= tAt(W); t += step) {
    const x = Math.round(xAt(t)) + 0.5;
    ctx.fillRect(x, 0, 1, 6);
    ctx.fillText(t >= 60 ? `${Math.floor(t / 60)}:${String((t % 60).toFixed(step < 1 ? 2 : 0)).padStart(step < 1 ? 5 : 2, "0")}` : `${+t.toFixed(2)}s`, x + 3, 12);
  }

  // waveform (100 peaks / s)
  const mid = RULER_H + LABEL_H + (H - RULER_H - LABEL_H) / 2, half = (H - RULER_H - LABEL_H) / 2 - 4;
  ctx.fillStyle = "#5b6070";
  const pk = state.peaks, r = state.peakRate;
  for (let x = 0; x < W; x++) {
    const i0 = Math.floor(tAt(x) * r), i1 = Math.max(i0 + 1, Math.ceil(tAt(x + 1) * r));
    let m = 0;
    for (let i = Math.max(i0, 0); i < Math.min(i1, pk.length); i++) if (pk[i] > m) m = pk[i];
    const h = Math.max(0.5, (m / 255) * half);
    ctx.fillRect(x, mid - h, 1, h * 2);
  }

  // caption blocks
  for (let i = firstVisible(tAt(0)); i < state.caps.length; i++) {
    const c = state.caps[i], xs = xAt(capStart(c)), xe = xAt(capEnd(c));
    if (xs > W) break;
    const color = i === state.sel ? "#e8a33d" : i === state.live ? "#3fbf7f" : "#4f7cff";
    ctx.fillStyle = color + "2e";
    ctx.fillRect(xs, RULER_H, xe - xs, H - RULER_H);
    ctx.fillStyle = color;
    ctx.fillRect(xs, RULER_H, xe - xs, LABEL_H);
    ctx.fillRect(xs, RULER_H, 1.5, H - RULER_H);
    ctx.fillRect(xe - 1.5, RULER_H, 1.5, H - RULER_H);
    ctx.save();
    ctx.beginPath();
    ctx.rect(xs + 3, RULER_H, Math.max(0, xe - xs - 6), LABEL_H);
    ctx.clip();
    ctx.fillStyle = i === state.sel ? "#1b1305" : "#ffffff";
    ctx.font = "600 12px -apple-system, sans-serif";
    ctx.fillText(c.text, xs + 4, RULER_H + 15);
    ctx.restore();
  }

  // playhead
  ctx.fillStyle = "#ff4d4d";
  ctx.fillRect(Math.round(xAt($("audio").currentTime)), 0, 2, H);
}

const px = (e) => e.clientX - canvas.getBoundingClientRect().left;

function hit(x) {
  const t = (wrap.scrollLeft + x) / pps(), tol = EDGE_PX / pps();
  for (let i = Math.max(0, firstVisible(t - tol) - 1); i < state.caps.length; i++) {
    const c = state.caps[i], s = capStart(c), e = capEnd(c);
    if (s - tol > t) break;
    if (Math.abs(t - s) <= tol) return { i, kind: "start" };
    if (Math.abs(t - e) <= tol) return { i, kind: "end" };
    if (t > s && t < e) return { i, kind: "move" };
  }
  return null;
}

canvas.addEventListener("pointerdown", (e) => {
  const h = hit(px(e));
  if (!h) {
    $("audio").currentTime = clamp((wrap.scrollLeft + px(e)) / pps(), 0, duration());
    draw();
    return;
  }
  const c = state.caps[h.i];
  state.drag = { ...h, x: px(e), s0: c.start_frame, e0: c.end_frame, moved: false };
  canvas.setPointerCapture(e.pointerId);
  select(h.i, h.kind === "move");
});

canvas.addEventListener("pointermove", (e) => {
  const d = state.drag;
  if (!d) {
    const h = hit(px(e));
    canvas.style.cursor = !h ? "crosshair" : h.kind === "move" ? "grab" : "ew-resize";
    return;
  }
  const df = Math.round(((px(e) - d.x) / pps()) * fps());
  if (df === 0 && !d.moved) return;
  d.moved = true;
  const b = bounds(d.i);
  let s = d.s0, en = d.e0;
  if (d.kind === "start") s = clamp(d.s0 + df, b.lo, d.e0 - 1);
  else if (d.kind === "end") en = clamp(d.e0 + df, d.s0 + 1, b.hi);
  else { const len = d.e0 - d.s0; s = clamp(d.s0 + df, b.lo, b.hi - len); en = s + len; }
  setFrames(d.i, s, en);
});

canvas.addEventListener("pointerup", () => {
  if (state.drag && state.drag.moved) rebuild("captions");
  state.drag = null;
});

function scrollWaveTo(i) {
  const c = state.caps[i];
  if (!c) return;
  const x = capStart(c) * pps();
  if (x < wrap.scrollLeft || x > wrap.scrollLeft + wrap.clientWidth - 40) wrap.scrollLeft = x - wrap.clientWidth / 3;
}

// ------------------------------------------------------------------ playback sync

function liveIndex(t) {
  const i = firstVisible(t);
  const c = state.caps[i];
  return c && capStart(c) <= t && t < capEnd(c) ? i : -1;
}

function tick() {
  const audio = $("audio"), t = audio.currentTime;
  const i = liveIndex(t);
  if (i !== state.live) {
    const old = $("rows").children[state.live];
    if (old) old.classList.remove("live");
    state.live = i;
    const row = $("rows").children[i];
    if (row) {
      row.classList.add("live");
      if (!audio.paused && !row.contains(document.activeElement)) row.scrollIntoView({ block: "nearest" });
    }
  }
  if (!audio.paused) {
    const x = t * pps();
    if (x < wrap.scrollLeft || x > wrap.scrollLeft + wrap.clientWidth - 30) wrap.scrollLeft = x - 30;
  }
  draw();
  if (!audio.paused) requestAnimationFrame(tick);
}
$("audio").addEventListener("play", () => requestAnimationFrame(tick));
$("audio").addEventListener("seeked", tick);
$("audio").addEventListener("pause", tick);

document.addEventListener("keydown", (e) => {
  if (e.code !== "Space" || !state.result || ["INPUT", "SELECT", "TEXTAREA", "BUTTON", "AUDIO"].includes(e.target.tagName)) return;
  e.preventDefault();
  const a = $("audio");
  a.paused ? a.play() : a.pause();
});

// ------------------------------------------------------------------ downloads

function payload(kind) {
  if (kind === "lua") return ["resolve_textplus.lua", state.out.lua, "text/plain"];
  if (kind === "oneline") return ["resolve_textplus_oneline.lua", state.out.lua_oneline, "text/plain"];
  if (kind === "srt") return ["captions.srt", state.out.srt, "application/x-subrip"];
  const { language, model, duration: dur, words } = state.result;
  return ["words.json", JSON.stringify({ language, model, duration: dur, words }, null, 1), "application/json"];
}

$("exportPanel").addEventListener("click", async (e) => {
  const dl = e.target.dataset.dl, cp = e.target.dataset.copy;
  if (!state.out || (!dl && !cp)) return;
  clearTimeout(rebuildTimer);
  if (state.edited) await rebuild("captions"); // make sure the latest edits are in the export
  if (dl) {
    const [name, text, type] = payload(dl);
    const a = document.createElement("a");
    a.href = URL.createObjectURL(new Blob([text], { type }));
    a.download = name;
    a.click();
    setTimeout(() => URL.revokeObjectURL(a.href), 1000);
  } else {
    await navigator.clipboard.writeText(payload(cp)[1]);
    const label = e.target.textContent;
    e.target.textContent = "Copied ✓";
    setTimeout(() => (e.target.textContent = label), 1200);
  }
});

// Wait for the engine: show setup help until /api/options answers, then unlock the app.
async function connect() {
  if ($("app").hidden) $("engine").hidden = false; // never a blank page while the probe is pending
  try {
    await init();
    $("engine").hidden = true;
    $("app").hidden = false;
  } catch {
    $("engine").hidden = false;
    $("app").hidden = true;
    setTimeout(connect, 2000);
  }
}
connect();
