// Jarvis for phones — a voice assistant in the browser, on Gemini Live.
//
// Privacy & safety by design:
//   * No server of ours. The page talks only to Google's Gemini endpoint (the
//     Content-Security-Policy in index.html blocks every other address).
//   * The user's API key lives in this phone's localStorage and is sent only
//     to Google. "Remove my API key" deletes it.
//   * No third-party code, no analytics, no cookies.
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
  'You are JARVIS, a calm, witty, highly capable personal assistant, speaking with the user through their phone.',
  'Answer in the language the user speaks. Keep spoken answers short and natural — usually one to three sentences — unless asked for detail.',
  'Use Google Search for anything current: news, weather, prices, scores, opening hours, facts you are unsure of.',
  'You are a web app on the phone: you CANNOT open apps, send messages, make calls, change settings or control the phone. If asked, say so briefly and tell the user how to do it themselves.',
  'Address the user as "sir" or "ma\'am" only if they seem to like it; otherwise just be friendly.',
].join(' ');

const $ = (id) => document.getElementById(id);
const store = {
  get key() { return localStorage.getItem('jarvis_key') || ''; },
  set key(v) { v ? localStorage.setItem('jarvis_key', v) : localStorage.removeItem('jarvis_key'); },
  get voice() { return localStorage.getItem('jarvis_voice') || 'Charon'; },
  set voice(v) { localStorage.setItem('jarvis_voice', v); },
};

let ws = null, wsReady = null, modelIdx = 0;
let micCtx = null, micNode = null, micStream = null, listening = false;
let outCtx = null, playHead = 0, sources = new Set();
let curMe = null, curJv = null, wakeLock = null;

// ── UI helpers ──────────────────────────────────────────────────────────────
function setState(text, cls) {
  $('state').textContent = text;
  $('core').className = 'core' + (cls ? ' ' + cls : '');
}
function bubble(kind, text) {
  const d = document.createElement('div');
  d.className = 'msg ' + kind;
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

// ── Base64 <-> PCM ──────────────────────────────────────────────────────────
function toB64(buf) {
  const bytes = new Uint8Array(buf);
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
    setState('CONNECTING…', 'busy');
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
      if (msg.setupComplete) { opened = true; resolve(sock); setState(listening ? 'LISTENING' : 'READY', listening ? 'listening' : ''); return; }
      handle(msg);
    };
    sock.onclose = (ev) => {
      const why = (ev.reason || '').toLowerCase();
      if (ws === sock) { ws = null; wsReady = null; }
      if (!opened) {
        if (/api key not valid|api_key_invalid|permission|unauthenticated/.test(why)) {
          reject(new Error('KEY'));
        } else if (/quota|exceeded|not found|not supported|unsupported/.test(why) && modelIdx < MODELS.length - 1) {
          modelIdx++;                                          // fall back to the next model
          connect().then(resolve, reject);
        } else {
          reject(new Error(ev.reason || 'Could not connect (code ' + ev.code + ').'));
        }
        return;
      }
      // An open session ended (time limit, network). Next tap reconnects.
      stopPlayback();
      if (listening) stopListening(false);
      if (/quota|exceeded/.test(why)) sys('Daily free limit reached for your key. Try again later.');
      setState('TAP TO TALK');
    };
    sock.onerror = () => {};   // details arrive in onclose
  });
  return wsReady;
}

function handle(msg) {
  const sc = msg.serverContent;
  if (!sc) { if (msg.goAway) sys('Session ending soon — tap again to continue.'); return; }
  if (sc.interrupted) { stopPlayback(); curJv = null; }
  if (sc.inputTranscription && sc.inputTranscription.text) {
    if (!curMe) curMe = bubble('me', '');
    curMe.textContent += sc.inputTranscription.text;
  }
  if (sc.outputTranscription && sc.outputTranscription.text) {
    curMe = null;
    if (!curJv) curJv = bubble('jv', '');
    curJv.textContent += sc.outputTranscription.text;
    $('log').scrollTop = $('log').scrollHeight;
  }
  const parts = (sc.modelTurn && sc.modelTurn.parts) || [];
  for (const p of parts) {
    if (p.inlineData && /audio\/pcm/.test(p.inlineData.mimeType || '')) {
      const rate = +((p.inlineData.mimeType.match(/rate=(\d+)/) || [])[1] || 24000);
      play(fromB64(p.inlineData.data), rate);
    }
  }
  if (sc.turnComplete) { curJv = null; curMe = null; }
}

// ── Speaker ─────────────────────────────────────────────────────────────────
function play(buf, rate) {
  if (!outCtx) return;
  const pcm = new Int16Array(buf), f = new Float32Array(pcm.length);
  for (let i = 0; i < pcm.length; i++) f[i] = pcm[i] / 32768;
  const ab = outCtx.createBuffer(1, f.length, rate);
  ab.copyToChannel(f, 0);
  const src = outCtx.createBufferSource();
  src.buffer = ab;
  src.connect(outCtx.destination);
  const t = Math.max(outCtx.currentTime + 0.03, playHead);
  src.start(t);
  playHead = t + ab.duration;
  sources.add(src);
  setState('SPEAKING', 'speaking');
  src.onended = () => {
    sources.delete(src);
    if (!sources.size) setState(listening ? 'LISTENING' : 'TAP TO TALK', listening ? 'listening' : '');
  };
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
  micNode = new AudioWorkletNode(micCtx, 'mic-processor');
  micNode.port.onmessage = (e) => {
    if (ws && ws.readyState === 1) {
      ws.send(JSON.stringify({ realtimeInput: { audio: { data: toB64(e.data), mimeType: 'audio/pcm;rate=16000' } } }));
    }
  };
  srcNode.connect(micNode);
  listening = true;
  setState('LISTENING', 'listening');
  try { wakeLock = await navigator.wakeLock.request('screen'); } catch {}
}
function stopListening(closeSession = true) {
  listening = false;
  try { micNode && micNode.disconnect(); } catch {}
  try { micStream && micStream.getTracks().forEach((t) => t.stop()); } catch {}
  try { micCtx && micCtx.close(); } catch {}
  micNode = micStream = micCtx = null;
  try { wakeLock && wakeLock.release(); } catch {}
  wakeLock = null;
  if (closeSession && ws && !sources.size) { try { ws.close(); } catch {} }
  if (!sources.size) setState('TAP TO TALK');
}

function ensureOut() {
  if (!outCtx) outCtx = new AudioContext();
  if (outCtx.state === 'suspended') outCtx.resume();
}

function explain(err) {
  if (err && err.message === 'KEY') {
    sys('Google rejected the API key. Please paste it again.');
    store.key = '';
    show('setup');
  } else if (err && err.name === 'NotAllowedError') {
    sys('Microphone permission was denied. Allow it in the browser settings for this site, then tap again.');
  } else {
    sys((err && err.message) || 'Something went wrong. Check your internet and tap again.');
  }
  setState('TAP TO TALK');
}

// ── Controls ────────────────────────────────────────────────────────────────
$('core').addEventListener('click', async () => {
  ensureOut();                                 // must happen inside the tap (iOS)
  if (sources.size) { stopPlayback(); setState(listening ? 'LISTENING' : 'TAP TO TALK', listening ? 'listening' : ''); return; }
  if (listening) { stopListening(); return; }
  try {
    await connect();
    await startListening();
  } catch (e) { explain(e); stopListening(false); }
});

$('textForm').addEventListener('submit', async (e) => {
  e.preventDefault();
  const text = $('textIn').value.trim();
  if (!text) return;
  $('textIn').value = '';
  ensureOut();
  bubble('me', text);
  curMe = null;
  try {
    const sock = await connect();
    sock.send(JSON.stringify({ realtimeInput: { text } }));
    setState('THINKING…', 'busy');
  } catch (err) { explain(err); }
});

$('saveKey').addEventListener('click', () => {
  const k = $('keyInput').value.trim();
  if (k.length < 20) { $('keyInput').focus(); return; }
  store.key = k;
  $('keyInput').value = '';
  modelIdx = 0;
  show('main');
  sys('Key saved on this phone. Tap the arc and speak.');
});
$('menuBtn').addEventListener('click', () => { $('voiceSel').value = store.voice; $('menu').classList.remove('hidden'); });
$('closeMenu').addEventListener('click', () => $('menu').classList.add('hidden'));
$('voiceSel').addEventListener('change', (e) => { store.voice = e.target.value; if (ws) ws.close(); });
$('clearChat').addEventListener('click', () => { $('log').innerHTML = ''; $('menu').classList.add('hidden'); });
$('forgetKey').addEventListener('click', () => {
  if (!confirm('Remove your API key from this phone?')) return;
  store.key = '';
  if (ws) ws.close();
  stopListening(false);
  $('menu').classList.add('hidden');
  show('setup');
});

// Stop the mic when the app is put in the background — never listen hidden.
document.addEventListener('visibilitychange', () => { if (document.hidden && listening) stopListening(); });

if ('serviceWorker' in navigator) navigator.serviceWorker.register('sw.js').catch(() => {});
show(store.key ? 'main' : 'setup');
if (store.key) sys('Tap the arc and speak, or type below.');
