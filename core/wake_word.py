"""
Local wake-word detection for JARVIS ("Hey Jarvis").

Design goals:
  • ZERO cost when the feature is off — openwakeword is imported ONLY inside
    start()/install helpers, never at module load. If the user never enables
    wake word, none of this touches the app.
  • ZERO latency on the audio path — the microphone callback only ever does a
    cheap, non-blocking queue push (feed()); the actual model inference runs in
    this module's own background thread, so the real-time audio thread and the
    Gemini stream are never slowed.
  • Fully local & offline — audio fed here never leaves the machine; there is no
    network call except the one-time model download the user triggers from the UI.

openwakeword ships small ONNX models (a few MB each) and runs comfortably on a
CPU. The pretrained wake phrase used here is "Hey Jarvis".
"""
from __future__ import annotations

import queue
import subprocess
import sys
import threading
from pathlib import Path
from typing import Callable

# Pretrained openwakeword model that listens for "Hey Jarvis".
WAKE_MODEL = "hey_jarvis"
# Score in [0,1]; above this counts as a detection. 0.5 missed real users on a
# laptop mic array (and plain "Jarvis" scores lower than "Hey Jarvis"), so the
# default is 0.3; "wake_threshold" in config/api_keys.json overrides it.
def _threshold_from_config() -> float:
    try:
        import json
        p = Path(__file__).resolve().parent.parent / "config" / "api_keys.json"
        v = float(json.loads(p.read_text(encoding="utf-8")).get("wake_threshold", 0.3))
        return min(0.9, max(0.1, v))
    except Exception:
        return 0.3


DEFAULT_THRESHOLD = _threshold_from_config()
# Two frames in a row at or above this also count as the wake word.
SUSTAINED_MIN = 0.18
_IMPORT_LOCK = threading.RLock()   # every openwakeword import goes through this

# Mic frames arrive at 16 kHz int16; this is just the detector's input rate.
SAMPLE_RATE = 16000


def is_installed() -> bool:
    """True if the openwakeword package is importable (no model check)."""
    try:
        import importlib.util
        return importlib.util.find_spec("openwakeword") is not None
    except Exception:
        return False


def is_ready() -> bool:
    """True if openwakeword is installed AND its model files are present on disk.

    This is a cheap, DETERMINISTIC file-existence check. It deliberately does NOT
    construct a Model to probe readiness — doing that is slow and, worse, can clash
    with the detector's own Model when it's already running, which intermittently
    returned False and made the UI flicker to 'not downloaded'. Never raises.
    """
    if not is_installed():
        return False
    try:
        with _IMPORT_LOCK:
            import openwakeword
        models_dir = Path(openwakeword.__file__).resolve().parent / "resources" / "models"
        if not models_dir.is_dir():
            return False
        has_wake = (any(models_dir.glob(f"{WAKE_MODEL}*.onnx"))
                    or any(models_dir.glob(f"{WAKE_MODEL}*.tflite")))
        has_mel = (any(models_dir.glob("melspectrogram*.onnx"))
                   or any(models_dir.glob("melspectrogram*.tflite")))
        has_emb = (any(models_dir.glob("embedding_model*.onnx"))
                   or any(models_dir.glob("embedding_model*.tflite")))
        return bool(has_wake and has_mel and has_emb)
    except Exception:
        return False


def install_and_download(logger: Callable[[str], None] = print,
                         notify: Callable[[str], None] | None = None) -> tuple[bool, str]:
    """
    One-click setup for the UI button: pip-install openwakeword if missing, then
    download the wake model. Returns (ok, message). Never raises — every failure
    is reported through the returned message and the logger.
    """
    _tell = notify or (lambda _msg: None)
    try:
        if not is_installed():
            logger("Wake word: installing openwakeword (one-time)…")
            _tell("Wake word: installing openwakeword (one-time)…")
            r = subprocess.run(
                [sys.executable, "-m", "pip", "install", "openwakeword"],
                capture_output=True, text=True, encoding="utf-8", errors="replace",
            )
            if r.returncode != 0:
                tail = (r.stderr or r.stdout or "").strip().splitlines()[-1:] or [""]
                return False, f"pip install failed: {tail[0][:160]}"
        # Download the pretrained melspectrogram/embedding + wake models.
        logger("Wake word: downloading models…")
        _tell("Wake word: downloading models…")
        try:
            import openwakeword.utils as _u
            try:
                _u.download_models([WAKE_MODEL])
            except TypeError:
                _u.download_models()   # older signature downloads the default set
        except Exception as e:
            return False, f"model download failed: {e}"

        if not is_ready():
            return False, "installed, but the wake model could not be loaded."
        logger("Wake word: ready.")
        return True, "Wake word installed and ready."
    except Exception as e:
        return False, f"setup error: {e}"


class WakeWordDetector:
    """
    Runs the wake model in a dedicated thread. The mic thread calls feed() with
    raw int16 frames; detections invoke on_detect() (called from this thread —
    the callback must marshal to whatever loop/UI it needs).
    """

    def __init__(self, on_detect: Callable[[], None],
                 threshold: float = DEFAULT_THRESHOLD,
                 logger: Callable[[str], None] = print,
                 notify: Callable[[str], None] | None = None):
        self._on_detect = on_detect
        self._threshold = threshold
        self._logger    = logger
        # See PluginRegistry: `logger` is the console and gets everything,
        # `notify` is the activity log and gets only what the user must act on.
        self._notify    = notify or (lambda _msg: None)
        self._queue: queue.Queue = queue.Queue(maxsize=50)
        self._thread: threading.Thread | None = None
        self._running = False
        self._model = None
        self._ready = False
        self._reset_pending = False

    def start(self) -> bool:
        """Load the model and spawn the inference thread. Returns True on success.
        Safe to call again — a no-op if already running. Never raises."""
        if self._running:
            return True
        # At boot another thread may be importing openwakeword at the same
        # moment (the settings drawer warms it up), and a second importer then
        # sees a half-initialised module: "partially initialized module
        # 'openwakeword' ... circular import". Serialise the import and retry,
        # so a startup race can never leave the assistant without its wake word.
        import time as _time
        last_err = None
        for attempt in range(6):
            try:
                with _IMPORT_LOCK:
                    from openwakeword.model import Model
                    self._model = Model(wakeword_models=[WAKE_MODEL], inference_framework="onnx")
                last_err = None
                break
            except Exception as e:
                last_err = e
                self._model = None
                self._logger(f"Wake word: load attempt {attempt + 1} failed — {e}; retrying")
                _time.sleep(1.5)
        if last_err is not None:
            self._logger(f"Wake word: could not load model — {last_err}")
            self._notify("Wake word unavailable — use the WAKE NOW button.")
            self._model = None
            return False
        self._running = True
        self._ready = True
        self._thread = threading.Thread(target=self._loop, daemon=True, name="WakeWordThread")
        self._thread.start()
        self._logger("Wake word: listening for 'Hey Jarvis'.")
        return True

    def stop(self) -> None:
        self._running = False
        # unblock the thread if it's waiting on the queue
        try:
            self._queue.put_nowait(None)
        except Exception:
            pass
        self._model = None
        self._ready = False

    @property
    def ready(self) -> bool:
        return self._ready

    def reset(self) -> None:
        """Forget what was heard so far — call it when the assistant goes to sleep.
        Done on the detector's own thread, which is the only one that touches
        the model."""
        self._reset_pending = True

    def _reset_model(self) -> None:
        # The model keeps its recent audio features and scores. Left alone, one
        # "Hey Jarvis" fired a dozen times in a row (measured: 12), and audio
        # from before the assistant woke was still in there when it went back
        # to sleep — so it could wake again on words said minutes earlier.
        try:
            self._model.reset()
        except Exception:
            pass

    def feed(self, frame_int16) -> None:
        """Called from the mic callback (real-time thread). Must stay cheap and
        never block — the frame is copied and dropped if the queue is backed up."""
        if not self._running:
            return
        try:
            # frame_int16 is a numpy int16 array (possibly 2-D mono) — flatten to 1-D
            data = frame_int16[:, 0].copy() if getattr(frame_int16, "ndim", 1) > 1 else frame_int16.copy()
            self._queue.put_nowait(data)
        except queue.Full:
            pass
        except Exception:
            pass

    def _loop(self) -> None:
        import numpy as np
        import time as _time
        peak, loud, frames, last = 0.0, 0, 0, _time.monotonic()
        prev_score = 0.0     # the previous frame's score, for the "sustained" rule
        while self._running:
            try:
                frame = self._queue.get()
                if frame is None or not self._running:
                    break
                if self._reset_pending:
                    self._reset_pending = False
                    self._reset_model()
                arr = np.asarray(frame, dtype=np.int16)
                frames += 1
                loud = max(loud, int(np.abs(arr).max()) if arr.size else 0)
                scores = self._model.predict(arr)
                score = 0.0
                if isinstance(scores, dict):
                    # match the jarvis model regardless of exact key suffix
                    for k, v in scores.items():
                        if "jarvis" in k.lower():
                            score = max(score, float(v))
                    if score == 0.0 and scores:
                        score = max(float(v) for v in scores.values())
                # Diagnostics: every 20 s, how close the best attempt came and
                # how loud the mic was - so "it doesn't hear me" can be told
                # apart from "the mic is silent" and "the score is just short".
                peak = max(peak, score)
                now = _time.monotonic()
                if now - last >= 20:
                    # Always - a silent log cannot tell "no sound arrives" from
                    # "sound arrives but does not sound like the wake word".
                    self._logger(f"heard: best score {peak:.2f} (needs "
                                 f"{self._threshold:.2f}), mic peak {loud}, "
                                 f"frames {frames}")
                    peak, loud, frames, last = 0.0, 0, 0, now
                # A real "Hey Jarvis" stays high over consecutive frames; a noise
                # spikes once. So a weaker score counts when it is sustained.
                # Measured: a loud, clipping call (mic peak 31958) scored 0.25
                # against the 0.30 bar and was missed, while calls that
                # worked scored 0.35-0.93.
                sustained = score >= SUSTAINED_MIN and prev_score >= SUSTAINED_MIN
                prev_score = score
                if score >= self._threshold or sustained:
                    prev_score = 0.0
                    self._logger(f"detected (score {score:.2f}{', sustained' if score < self._threshold else ''})")
                    # drain any backlog and clear the model, so one utterance is one wake
                    self._drain()
                    self._reset_model()
                    try:
                        self._on_detect()
                    except Exception as e:
                        self._logger(f"Wake word: on_detect error — {e}")
            except Exception as e:
                self._logger(f"Wake word: inference error — {e}")

    def _drain(self) -> None:
        try:
            while True:
                self._queue.get_nowait()
        except Exception:
            pass
