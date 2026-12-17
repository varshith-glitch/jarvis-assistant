// FRIDAY — a voice assistant for phones, in the browser, on Gemini Live.
//
// Privacy & safety by design:
//   * No server of ours. The page talks only to Google's Gemini endpoint (the
//     Content-Security-Policy in index.html blocks every other address).
//   * The user's API key lives in this phone's localStorage and is sent only
//     to Google. "Remove my API key" deletes it.
//   * No third-party code, no analytics, no cookies. The mic stops whenever
//     the app leaves the screen.
'use strict';

const WS_URL = 'wss://generativelanguage.googleapis.com/ws/' +
  'google.ai.generativelanguage.v1beta.GenerativeService.BidiGenerateContent?key=';
// Tried in order. Measured on a free key: the 2.5 native-audio model allows
// Google Search; 3.1 refused Search with a quota error but works without it.
const MODELS = [
  { model: 'models/gemini-2.5-flash-native-audio-preview-12-2025', search: true },
  { model: 'models/gemini-3.1-flash-live-preview', search: true },
  { model: 'models/gemini-3.1-flash-live-preview', search: false },
];
const SYSTEM = [
  'You are FRIDAY, a warm, quick-witted and highly capable personal assistant with a friendly female persona, speaking with the user through their phone.',
  'Answer in the language the user speaks. Keep spoken answers short and natural - usually one to three sentences - unless asked for detail. Sound like a person, not a list.',
  'Use Google Search for anything current: news, weather, prices, scores, opening hours, or facts you are unsure of.',
  'You are a web app on the phone: you CANNOT open apps, send messages, make calls, set alarms, change settings or control the phone. If asked, say so in one sentence and tell the user how to do it themselves.',
].join(' ');
const FEMALE_VOICES = ['Kore', 'Aoede', 'Leda', 'Zephyr'];

const $ = (id) => document.getElementById(id);
const store = {
  get key() { return localStorage.getItem('friday_key') || localStorage.getItem('jarvis_key') || ''; },
  set key(v) {
    localStorage.removeItem('jarvis_key');
    v ? localStorage.setItem('friday_key', v) : localStorage.removeItem('friday_key');
  },
  get voice() { const v = localStorage.getItem('friday_voice'); return FEMALE_VOICES.includes(v) ? v : 'Kore'; },
  set voice(v) { localStorage.setItem('friday_voice', v); },
};

let ws = null, wsReady = null, modelIdx = 0;
let micCtx = null, micNode = null, micStream = null, micAnalyser = null, listening = false;
let outCtx = null, outGain = null, outAnalyser = null, playHead = 0, sources = new Set();
let curMe = null, curFr = null, wakeLock = null, mode = 'idle';

// ── UI ──────────────────────────────────────────────────────────────────────
const STATUS = { idle: 'Tap to talk', connecting: 'Connecting…', listening: 'Listening…',
                 thinking: 'Thinking…', speaking: 'Speaking — tap to stop' };
function setMode(m) {
  mode = m;
  $('status').textContent = STATUS[m] || '';
  $('orbBtn').classList.toggle('active', m !== 'idle');
}
function settle() { setMode(sources.size ? 'speaking' : listening ? 'listening' : 'idle'); }
function bubble(kind, text) {
  $('hello').classList.add('hidden');
  const d = document.createElement('div');
  d.className = 'msg ' + kind + (kind === 'sys' ? '' : kind === 'fr' ? ' glass' : '');
  d.textContent = text;
  $('log').appendChild(d);
  $('log').scrollTop = $('log').scrollHeight;
  return d;
}
function sys(text) { bubble('sys', text); }
function show(view) {
  $('setup').classList.toggle('hidden', view !== 'setup');
  $('mainView').classList.toggle('hidden', view !== 'main');
}

// ── The orb ─────────────────────────────────────────────────────────────────
// Four soft colour layers whose edges wobble with layered sine waves; their
// size and wobble follow the live audio level (your voice while listening,
// hers while speaking). Drawn with additive blending so overlaps glow.
const orb = $('orb'), g = orb.getContext('2d');
const LAYERS = [
  { c: [96, 165, 250], sp: 0.7, ph: 0.0, k: [3, 5] },     // blue
  { c: [167, 139, 250], sp: -0.9, ph: 1.7, k: [2, 4] },   // violet
  { c: [244, 114, 182], sp: 1.1, ph: 3.1, k: [3, 6] },    // pink
  { c: [34, 211, 238], sp: -0.6, ph: 4.4, k: [4, 5] },    // cyan
];
let level = 0, t0 = performance.now();
const buf = new Uint8Array(256);
function audioLevel() {
  const a = mode === 'speaking' ? outAnalyser : mode === 'listening' ? micAnalyser : null;
  if (!a) return 0;
  a.getByteTimeDomainData(buf);
  let s = 0;
  for (let i = 0; i < buf.length; i++) { const v = (buf[i] - 128) / 128; s += v * v; }
  return Math.min(1, Math.sqrt(s / buf.length) * 4);
}
function drawOrb(now) {
  const t = (now - t0) / 1000;
  const target = audioLevel();
  level += (target - level) * (target > level ? 0.35 : 0.08);           // fast attack, slow release
  const W = orb.width, C = W / 2;
  const breathe = 0.5 + 0.5 * Math.sin(t * (mode === 'idle' ? 1.2 : 2.2));
  const energy = mode === 'idle' ? 0.08 + 0.04 * breathe
    : mode === 'thinking' || mode === 'connecting' ? 0.22 + 0.08 * breathe : 0.16 + level * 0.9;
  const spin = mode === 'thinking' || mode === 'connecting' ? 2.4 : 1;
  g.clearRect(0, 0, W, W);
  const base = W * (0.27 + 0.05 * Math.min(1, energy));
  // dark glassy body so the colours read as colours, not as white
  const body = g.createRadialGradient(C, C, 0, C, C, base * 1.05);
  body.addColorStop(0, 'rgba(30,22,60,0.9)');
  body.addColorStop(1, 'rgba(30,22,60,0)');
  g.fillStyle = body;
  g.beginPath(); g.arc(C, C, base * 1.05, 0, Math.PI * 2); g.fill();
  g.globalCompositeOperation = 'screen';
  for (const L of LAYERS) {
    const rot = t * L.sp * 0.35 * spin + L.ph;
    // each colour drifts around its own side of the orb, so they stay apart
    const ox = C + Math.cos(L.ph + t * 0.5 * L.sp * spin) * base * 0.3;
    const oy = C + Math.sin(L.ph + t * 0.5 * L.sp * spin) * base * 0.3;
    g.beginPath();
    for (let i = 0; i <= 72; i++) {
      const th = (i / 72) * Math.PI * 2;
      const wob = Math.sin(L.k[0] * th + t * 1.6 * L.sp + L.ph) * 0.6 + Math.sin(L.k[1] * th - t * 1.1 + L.ph * 2) * 0.4;
      const r = base * 0.78 * (1 + energy * 0.35 * wob);
      const x = ox + Math.cos(th + rot) * r;
      const y = oy + Math.sin(th + rot) * r;
      i ? g.lineTo(x, y) : g.moveTo(x, y);
    }
    g.closePath();
    const gr = g.createRadialGradient(ox, oy, 0, ox, oy, base * 0.95);
    gr.addColorStop(0, `rgba(${L.c},0.75)`);
    gr.addColorStop(0.55, `rgba(${L.c},0.35)`);
    gr.addColorStop(1, `rgba(${L.c},0)`);
    g.fillStyle = gr;
    g.fill();
  }
  // small soft white heart + outer halo
  const core = g.createRadialGradient(C, C, 0, C, C, base * 0.5);
  core.addColorStop(0, `rgba(255,255,255,${0.25 + 0.35 * Math.min(1, energy)})`);
  core.addColorStop(1, 'rgba(255,255,255,0)');
  g.fillStyle = core;
  g.beginPath(); g.arc(C, C, base * 0.5, 0, Math.PI * 2); g.fill();
  const halo = g.createRadialGradient(C, C, base, C, C, W / 2);
  halo.addColorStop(0, `rgba(192,132,252,${0.18 + 0.25 * Math.min(1, energy)})`);
  halo.addColorStop(1, 'rgba(192,132,252,0)');
  g.fillStyle = halo;
  g.beginPath(); g.arc(C, C, W / 2, 0, Math.PI * 2); g.fill();
  g.globalCompositeOperation = 'source-over';
  requestAnimationFrame(drawOrb);
}
requestAnimationFrame(drawOrb);

// ── Base64 <-> PCM ──────────────────────────────────────────────────────────
function toB64(b) {
  const bytes = new Uint8Array(b);
  let s = '';
  for (let i = 0; i < bytes.length; i += 0x8000) s += String.fromCharCode.apply(null, bytes.subarray(i, i + 0x8000));
  return btoa(s);
}
function fromB64(b64) {
  const s = atob(b64), out = new Uint8Array(s.length);
  for (let i = 0; i < s.length; i++) out[i] = s.charCodeAt(i);
  return out.buffer;
}

// ── Gemini Live connection ──────────────────────────────────────────────────
function connect() {
  if (ws && ws.readyState <= 1 && wsReady) return wsReady;
  wsReady = new Promise((resolve, reject) => {
    const m = MODELS[modelIdx];
    setMode('connecting');
    const sock = new WebSocket(WS_URL + encodeURIComponent(store.key));
    ws = sock;
    let opened = false;
    sock.onopen = () => {
      const setup = {
        model: m.model,
        generationConfig: { responseModalities: ['AUDIO'],
          speechConfig: { voiceConfig: { prebuiltVoiceConfig: { voiceName: store.voice } } } },
        systemInstruction: { parts: [{ text: SYSTEM }] },
        inputAudioTranscription: {},
        outputAudioTranscription: {},
      };
      if (m.search) setup.tools = [{ googleSearch: {} }];
      sock.send(JSON.stringify({ setup }));
    };
    sock.onmessage = async (ev) => {
      const raw = typeof ev.data === 'string' ? ev.data : await ev.data.text();
      let msg; try { msg = JSON.parse(raw); } catch { return; }
      if (msg.setupComplete) { opened = true; resolve(sock); settle(); return; }
      handle(msg);
    };
    sock.onclose = (ev) => {
      const why = (ev.reason || '').toLowerCase();
      if (ws === sock) { ws = null; wsReady = null; }
      if (!opened) {
        if (/api key not valid|api_key_invalid|permission|unauthenticated/.test(why)) {
          reject(new Error('KEY'));
        } else if (/quota|exceeded|not found|not supported|unsupported/.test(why) && modelIdx < MODELS.length - 1) {
          modelIdx++;                                    // fall back to the next model
          connect().then(resolve, reject);
        } else {
          reject(new Error(ev.reason || 'Could not connect (code ' + ev.code + ').'));
        }
        return;
      }
      stopPlayback();                                    // session ended (time limit, network)
      if (listening) stopListening(false);
      if (/quota|exceeded/.test(why)) sys("I've reached today's free limit on your key. Try again later.");
      settle();
    };
    sock.onerror = () => {};                             // details arrive in onclose
  });
  return wsReady;
}

function handle(msg) {
  const sc = msg.serverContent;
  if (!sc) { if (msg.goAway) sys('Session ending soon — tap the orb again to continue.'); return; }
  if (sc.interrupted) { stopPlayback(); curFr = null; settle(); }
  if (sc.inputTranscription && sc.inputTranscription.text) {
    if (!curMe) curMe = bubble('me', '');
    curMe.textContent += sc.inputTranscription.text;
  }
  if (sc.outputTranscription && sc.outputTranscription.text) {
    curMe = null;
    if (!curFr) curFr = bubble('fr', '');
    curFr.textContent += sc.outputTranscription.text;
    $('log').scrollTop = $('log').scrollHeight;
  }
  for (const p of (sc.modelTurn && sc.modelTurn.parts) || []) {
    if (p.inlineData && /audio\/pcm/.test(p.inlineData.mimeType || '')) {
      const rate = +((p.inlineData.mimeType.match(/rate=(\d+)/) || [])[1] || 24000);
      play(fromB64(p.inlineData.data), rate);
    }
  }
  if (sc.turnComplete) { curFr = null; curMe = null; if (!sources.size) settle(); }
}

// ── Speaker ─────────────────────────────────────────────────────────────────
function ensureOut() {
  if (!outCtx) {
    outCtx = new AudioContext();
    outGain = outCtx.createGain();
    outAnalyser = outCtx.createAnalyser();
    outAnalyser.fftSize = 512;
    outGain.connect(outAnalyser);
    outAnalyser.connect(outCtx.destination);
  }
  if (outCtx.state === 'suspended') outCtx.resume();
}
function play(b, rate) {
  if (!outCtx) return;
  const pcm = new Int16Array(b), f = new Float32Array(pcm.length);
  for (let i = 0; i < pcm.length; i++) f[i] = pcm[i] / 32768;
  const ab = outCtx.createBuffer(1, f.length, rate);
  ab.copyToChannel(f, 0);
  const src = outCtx.createBufferSource();
  src.buffer = ab;
  src.connect(outGain);
  const t = Math.max(outCtx.currentTime + 0.03, playHead);
  src.start(t);
  playHead = t + ab.duration;
  sources.add(src);
  setMode('speaking');
  src.onended = () => { sources.delete(src); if (!sources.size) settle(); };
}
function stopPlayback() {
  for (const s of sources) { try { s.stop(); } catch {} }
  sources.clear();
  if (outCtx) playHead = outCtx.currentTime;
}

// ── Microphone ──────────────────────────────────────────────────────────────
async function startListening() {
  micStream = await navigator.mediaDevices.getUserMedia({
    audio: { channelCount: 1, echoCancellation: true, noiseSuppression: true, autoGainControl: true } });
  micCtx = new AudioContext();
  await micCtx.audioWorklet.addModule('mic-worklet.js');
  const srcNode = micCtx.createMediaStreamSource(micStream);
  micAnalyser = micCtx.createAnalyser();
  micAnalyser.fftSize = 512;
  micNode = new AudioWorkletNode(micCtx, 'mic-processor');
  micNode.port.onmessage = (e) => {
    if (ws && ws.readyState === 1) {
      ws.send(JSON.stringify({ realtimeInput: { audio: { data: toB64(e.data), mimeType: 'audio/pcm;rate=16000' } } }));
    }
  };
  srcNode.connect(micAnalyser);
  srcNode.connect(micNode);
  listening = true;
  settle();
  try { wakeLock = await navigator.wakeLock.request('screen'); } catch {}
}
function stopListening(closeSession = true) {
  listening = false;
  try { micNode && micNode.disconnect(); } catch {}
  try { micStream && micStream.getTracks().forEach((tr) => tr.stop()); } catch {}
  try { micCtx && micCtx.close(); } catch {}
  micNode = micStream = micCtx = micAnalyser = null;
  try { wakeLock && wakeLock.release(); } catch {}
  wakeLock = null;
  if (closeSession && ws && !sources.size) { try { ws.close(); } catch {} }
  settle();
}

function explain(err) {
  if (err && err.message === 'KEY') {
    store.key = '';
    $('setupErr').textContent = "Google didn't accept that API key. Please copy it again from aistudio.google.com/apikey and paste it here.";
    $('setupErr').classList.remove('hidden');
    show('setup');
  } else if (err && err.name === 'NotAllowedError') {
    sys('I need the microphone. Allow it for this site in your browser settings, then tap the orb again.');
  } else {
    sys((err && err.message) || 'Something went wrong. Check your internet and try again.');
  }
  settle();
}

async function sendText(text) {
  ensureOut();
  bubble('me', text);
  curMe = null;
  try {
    const sock = await connect();
    sock.send(JSON.stringify({ realtimeInput: { text } }));
    setMode('thinking');
  } catch (err) { explain(err); }
}

// ── Controls ────────────────────────────────────────────────────────────────
$('orbBtn').addEventListener('click', async () => {
  ensureOut();                                         // must happen inside the tap (iOS)
  if (sources.size) { stopPlayback(); settle(); return; }
  if (listening) { stopListening(); return; }
  try {
    await connect();
    await startListening();
  } catch (e) { explain(e); stopListening(false); }
});
$('textForm').addEventListener('submit', (e) => {
  e.preventDefault();
  const text = $('textIn').value.trim();
  if (!text) return;
  $('textIn').value = '';
  sendText(text);
});
document.querySelectorAll('.chip').forEach((c) => c.addEventListener('click', () => sendText(c.textContent)));

$('saveKey').addEventListener('click', () => {
  const k = $('keyInput').value.trim();
  if (k.length < 20) { $('keyInput').focus(); return; }
  store.key = k;
  $('keyInput').value = '';
  $('setupErr').classList.add('hidden');
  modelIdx = 0;
  show('main');
});
function openMenu(open) { $('menu').classList.toggle('hidden', !open); $('scrim').classList.toggle('hidden', !open); }
$('menuBtn').addEventListener('click', () => { $('voiceSel').value = store.voice; openMenu(true); });
$('closeMenu').addEventListener('click', () => openMenu(false));
$('scrim').addEventListener('click', () => openMenu(false));
$('voiceSel').addEventListener('change', (e) => { store.voice = e.target.value; if (ws) ws.close(); });
$('clearChat').addEventListener('click', () => { $('log').innerHTML = ''; $('hello').classList.remove('hidden'); openMenu(false); });
$('forgetKey').addEventListener('click', () => {
  if (!confirm('Remove your API key from this phone?')) return;
  store.key = '';
  if (ws) ws.close();
  stopListening(false);
  openMenu(false);
  show('setup');
});

// Never listen hidden: the mic stops the moment the app leaves the screen.
document.addEventListener('visibilitychange', () => { if (document.hidden && listening) stopListening(); });

if ('serviceWorker' in navigator) navigator.serviceWorker.register('sw.js').catch(() => {});
show(store.key ? 'main' : 'setup');
setMode('idle');
