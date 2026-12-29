"""
j4/skyvoice.py — the Sky voice bar (voice-only floating window, macOS)
======================================================================

A small always-on-top glass window that floats over every application, with
exactly **one** control: the mic.  Tap it and JMAK5 is listening in the same
frame; tap it again and the sentence is sent to the agent, whose answer is
written in the bar and spoken out loud.  No text box, no chat history, no
keyboard — voice only.

Why it is fast (all numbers measured on the dev machine, see _sky_bench.py)
--------------------------------------------------------------------------
The normal hold-to-talk path (``ptt.PttEngine.start_recording``) measures
**553 ms** cold and **171–186 ms** warm per press, because every press pays:

============================  ========  ==========================================
cost                          measured  in the Sky bar
============================  ========  ==========================================
first ``SFSpeechRecognizer``  ~202 ms   paid once at *show*, never on the click
``AVAudioEngine.inputNode()``  ~216 ms  paid once at *show*, never on the click
``engine.startAndReturnError`` ~110 ms  **not paid at all** — the engine stays
                                        running while the bar is on screen
request + recognition task      ~0.5 ms  paid on the click (this is all that is
                                        left)
paint before any audio work       —     the UI switches to "listening" *before*
                                        the audio call, so the reaction is one
                                        frame even if a cold start were needed
============================  ========  ==========================================

The mic engine is therefore *kept warm* (``keep_warm``): ``AVAudioEngine`` runs
while the bar is visible and simply receives no recognition request until the
user taps.  macOS shows the orange microphone dot for that whole time, so the
bar disarms the engine the moment it is hidden and ``keep_warm`` can be turned
off in the config (click cost then falls back to ~110–180 ms).

Same story on release: ``ptt._AppleSpeechSession`` spends a fixed 150 ms sleep
+ up to 1.6 s grace + 350 ms tail (~2.1 s measured).  ``_HotMic.end()`` waits
for the recogniser's final callback and returns as soon as it lands, with a
hard 2.0 s ceiling.

The bar is an AppKit ``NSPanel`` (borderless · non-activating · status level ·
joins all Spaces · visible over full-screen apps), drawn entirely in
``drawRect:`` — no NSButton, no web view, no WKWebView round trip.  A
non-activating panel plus ``acceptsFirstMouse:`` is what makes a **single**
click work while another app still has focus.

Everything AppKit is imported lazily and every native call is wrapped, so the
module still imports, still answers its HTTP routes and still publishes state
on a machine without pyobjc (a headless test, a browser-only run).
"""
from __future__ import annotations

import json
import math
import os
import re
import subprocess
import sys
import threading
import time

from . import store

STATE_FILE = "j4_sky.json"

#: Global shortcut that summons the bar (⌥Space is free on macOS by default).
DEFAULT_HOTKEY = "alt+space"

#: Panel geometry (points).  A rounded CARD, not a pill: the user's sentence
#: sits on the bare glass at the top, the answer sits in its own tinted card.
PANEL_W, PANEL_H = 520, 148
#: Corner radius of the card.  Drawn with CALayer's *continuous* corner curve
#: (the Apple squircle), which is what makes the edge read as curved rather
#: than as a circular arc bolted onto a rectangle.
PANEL_R = 30.0
#: Distance from the bottom of the screen.
MARGIN_BOTTOM = 84
#: Repaint rate while something is moving.  60 fps is one paint per display
#: refresh, which is what makes the mic meter look liquid.
_FPS = 60
#: Slower idle repaint (just the slow breath of the mic ring).
_FPS_IDLE = 24
#: Bumped when the geometry changes so a saved config from an older build can
#: never keep the bar at the old pill size.
LAYOUT_VERSION = 2

_CFG_DEFAULTS = {
    "enabled": True,
    "hotkey": DEFAULT_HOTKEY,
    "keep_warm": True,      # AVAudioEngine stays hot while the bar is visible
    "auto_send": True,      # send the sentence to the agent as soon as you stop
    "auto_speak": True,     # speak the answer
    "show_latency": True,   # tiny "mic hot in 1.2 ms" badge
    "stream": True,         # show the answer as it is written, not at the end
    "on_device": "auto",    # auto | always | never  (Apple on-device speech)
    # ---- voice-to-text (settings window ▸ Voice to text) ---------------
    "stt_engine": "hybrid",  # hybrid (Apple live + Whisper accurate) | apple | whisper
    "stt_accent": "auto",    # auto = follow the app's language (en-AU, en-GB, ...)
    "stt_model": "whisper-large-v3",   # whisper-large-v3 | whisper-large-v3-turbo | whisper-1
    "stt_refine": True,      # Whisper re-reads the same audio for the final sentence
    "stt_punctuation": True,
    "stt_prompt": "",        # extra words the recognisers should expect
    # ---- text-to-voice (settings window ▸ Text to voice) ----------------
    "tts_voice": "",         # "" = the macOS default voice
    "tts_rate": 1.0,         # 0.5 .. 2.0 x normal speaking rate
    # ---- hotkey (settings window ▸ Hotkey) ------------------------------
    "hotkey_mode": "toggle", # toggle = tap to start / tap to stop · hold = hold to talk
    "contextual": "JMAK5, TikTok, WhatsApp, Safari, Spotify, ChatGPT, YouTube, "
                  "Instagram, Telegram, FaceTime, JMAK4, Gmail, Finder, "
                  "Firefox, Terminal, System Settings",
    "width": PANEL_W,
    "height": PANEL_H,
    "radius": PANEL_R,
    "margin_bottom": MARGIN_BOTTOM,
    "layout": LAYOUT_VERSION,
}

# ---------------------------------------------------------------------------
# state (published over HTTP and read by the panel)
# ---------------------------------------------------------------------------
_LOCK = threading.RLock()
_ST = {
    "phase": "idle",        # idle | listening | stopping | thinking | speaking | error
    "transcript": "",       # live partial / final sentence
    "reply": "",            # what the agent answered
    "error": "",
    "seq": 0,
    "since": 0.0,
    "hot_ms": None,         # last measured click -> mic hot  (ms)
    "paint_ms": None,       # click -> "listening" painted (ms)
    "stop_ms": None,        # release -> text available  (ms)
    "run_ms": None,         # text -> reply              (ms)
    "engine": "",           # keepwarm | ptt | ""
    "visible": False,
    "native": None,         # None = not tried, True/False after
    "level": 0.0,           # live microphone RMS 0..1 (drives the meter)
    "progress": "",         # what the agent is doing right now ("round 2 · click")
    "stt_by": "",           # groq:whisper-large-v3 | openai:whisper-1 | apple
    "refine_ms": None,      # release -> Whisper's accurate sentence (ms)
    "refine_err": "",       # why the accurate pass did not happen
    "first_ms": None,       # send -> first streamed characters  (ms)
    "streaming": False,     # the reply is still being written
}

_UI = {"panel": None, "view": None, "timer": None, "tick": 0, "err": "",
       "fps": 0, "t0": time.perf_counter()}
_CONTEXT: dict = {}
_HOT = None                 # the keep-warm mic session
_HOT_LOCK = threading.RLock()
_PTT = None                 # lazily built fallback (Apple Speech unavailable)
_SPEAK = {"proc": None, "text": ""}
#: the sky run in flight — the bus watcher streams its answer
_RUN = {"active": False, "t0": 0.0, "id": 0}
_HOTKEY = {"obj": None, "spec": "", "ok": False, "error": ""}


# ---------------------------------------------------------------------------
# config
# ---------------------------------------------------------------------------
def _cfg() -> dict:
    d = store.read_json(STATE_FILE, None)
    if not isinstance(d, dict):
        d = {}
    out = dict(_CFG_DEFAULTS)
    for k, v in d.items():
        if k in out:
            out[k] = v
    if int(d.get("layout", 1) or 1) < LAYOUT_VERSION:
        # an older build saved the pill geometry — take the new card size
        out["width"], out["height"] = PANEL_W, PANEL_H
        out["radius"], out["layout"] = PANEL_R, LAYOUT_VERSION
    return out


def _save_cfg(d: dict) -> bool:
    return store.write_json(STATE_FILE, d)


def settings() -> dict:
    return _cfg()


def set_settings(fields: dict) -> dict:
    c = _cfg()
    for k, v in (fields or {}).items():
        if k not in _CFG_DEFAULTS:
            continue
        c[k] = bool(v) if isinstance(_CFG_DEFAULTS[k], bool) else v
    _save_cfg(c)
    if "keep_warm" in (fields or {}):
        if c["keep_warm"] and _ST["visible"]:
            threading.Thread(target=_arm_quiet, daemon=True, name="sky-warm").start()
        elif not c["keep_warm"]:
            _disarm_quiet()
    if "hotkey" in (fields or {}) or "hotkey_mode" in (fields or {}):
        install_hotkey(c["hotkey"])
    return {"ok": True, "settings": c}


# ---------------------------------------------------------------------------
# tiny helpers
# ---------------------------------------------------------------------------
def _clip(s, n: int = 150) -> str:
    s = " ".join(str(s or "").split())
    return s if len(s) <= n else s[: n - 1] + "…"


def _set_phase(phase: str, **fields) -> None:
    with _LOCK:
        _ST["phase"] = phase
        _ST["since"] = time.time()
        for k, v in fields.items():
            _ST[k] = v
        _ST["seq"] += 1


def _repaint() -> None:
    """Ask the view to redraw (no-op when there is no panel)."""
    v = _UI.get("view")
    if v is None:
        return

    def _do():
        try:
            v.setNeedsDisplay_(True)
        except Exception:
            pass
    _main(_do)


def _anim(on: bool) -> None:
    """Run the repaint timer at 60 fps (``on``) or at the idle breath rate.

    The timer is kept alive while the bar is on screen — at a slower rate when
    nothing is happening — and stopped the moment the bar is hidden, so the
    animation costs nothing in the background.
    """
    def _do():
        try:
            import Cocoa
        except Exception:
            return
        want = _FPS if on else (_FPS_IDLE if _ST.get("visible") else 0)
        t = _UI.get("timer")
        if not want:
            if t is not None:
                try:
                    t.invalidate()
                except Exception:
                    pass
            _UI["timer"] = None
            _UI["fps"] = 0
            return
        if t is not None and int(_UI.get("fps", 0) or 0) == want:
            return
        if t is not None:
            try:
                t.invalidate()
            except Exception:
                pass
            _UI["timer"] = None
        if _UI.get("view") is not None:
            _UI["timer"] = Cocoa.NSTimer.scheduledTimerWithTimeInterval_target_selector_userInfo_repeats_(
                1.0 / float(want), _UI["view"], "tick:", None, True)
            _UI["fps"] = want
    _main(_do)


def _wait_event(evt, timeout: float) -> bool:
    """Wait for ``evt`` WITHOUT starving the Cocoa main queue.

    SFSpeechRecognizer hands its results to the *main* queue, so a
    ``threading.Event.wait()`` on the main thread freezes the very callback
    that would set the event.  On the main thread we therefore spin the
    NSRunLoop in short slices; on a worker thread a plain wait is correct.

    Returns True when the event was set before the timeout.
    """
    try:
        if threading.current_thread() is not threading.main_thread():
            return bool(evt.wait(timeout))
    except Exception:
        return bool(evt.wait(timeout))
    deadline = time.time() + float(timeout)
    rl = None
    try:
        import Cocoa
        rl = Cocoa.NSRunLoop.currentRunLoop()
    except Exception:
        rl = None
    while not evt.is_set() and time.time() < deadline:
        if rl is None:
            try:
                evt.wait(0.01)
            except Exception:
                pass
        else:
            try:
                until = Cocoa.NSDate.dateWithTimeIntervalSinceNow_(0.01)
                rl.runMode_beforeDate_(Cocoa.NSDefaultRunLoopMode, until)
            except Exception:
                try:
                    evt.wait(0.01)
                except Exception:
                    pass
    return bool(evt.is_set())


def _main(fn):
    """Run ``fn`` on the Cocoa main thread (AppKit refuses anything else).

    Mirrors ``j4/overlay.py::_apphelper_call``: when the NSApplication run loop
    is alive the work is queued with ``AppHelper.callAfter``; on the main
    thread (plain script / tests) it runs inline; from a worker thread without
    a run loop it is refused and the reason is recorded.
    """
    running = False
    try:
        import Cocoa
        app = Cocoa.NSApplication.sharedApplication()
        running = bool(app and app.isRunning())
    except Exception:
        running = False
    if running:
        try:
            from PyObjCTools import AppHelper
            AppHelper.callAfter(fn)
            return True
        except Exception:
            pass
    if threading.current_thread() is threading.main_thread():
        try:
            fn()
            return True
        except Exception as e:
            _UI["err"] = f"{type(e).__name__}: {e}"
            return False
    _UI["err"] = ("AppKit needs the main thread: run the bar inside JMAK5's own "
                  "window (python3 app.py), or from a script on the main thread")
    return False


# ---------------------------------------------------------------------------
# the keep-warm microphone session
# ---------------------------------------------------------------------------
def _contextual() -> list:
    """Proper nouns the recogniser should expect (TikTok, JMAK5, app names).

    This is the fix for "tick-tock.com": Apple's model has no idea what
    TikTok is, so it writes what it hears.  A short hint list costs nothing
    and the language model leans on it hard.
    """
    raw = str(_cfg().get("contextual") or "")
    out = [w.strip() for w in raw.split(",") if w.strip()]
    return out[:40]


# ---------------------------------------------------------------------------
# the accurate pass — Whisper over the same audio (any English accent)
# ---------------------------------------------------------------------------
#: Models the OpenAI-compatible /audio/transcriptions endpoint serves.  large-v3
#: is the most accurate; turbo is ~3x faster for a small accuracy cost.
WHISPER_MODELS = ["whisper-large-v3", "whisper-large-v3-turbo", "whisper-1"]

#: Every English locale Apple ships a speech model for.  "auto" follows the
#: language the rest of JMAK5 is configured with (Settings ▸ Voice).
ACCENTS = ["auto", "en-AU", "en-GB", "en-US", "en-IN", "en-IE",
           "en-NZ", "en-ZA", "en-CA", "en-SG"]

#: English names so the settings window reads like a menu, not a locale table
ACCENT_LABELS = {
    "auto": "Auto (follow JMAK5)", "en-AU": "English (Australia)",
    "en-GB": "English (United Kingdom)", "en-US": "English (United States)",
    "en-IN": "English (India)", "en-IE": "English (Ireland)",
    "en-NZ": "English (New Zealand)", "en-ZA": "English (South Africa)",
    "en-CA": "English (Canada)", "en-SG": "English (Singapore)",
}


def _accent_locale() -> str:
    """The locale the recognisers should expect (from the settings window)."""
    a = str(_cfg().get("stt_accent") or "auto").strip()
    if a and a.lower() != "auto":
        return a
    return _mic_lang()


def _lang_code() -> str:
    """"en-AU" -> "en": Whisper takes a bare language code."""
    loc = _accent_locale()
    return (loc.split("-")[0] or "en").lower()


def _whisper_prompt() -> str:
    """Words the transcriber should expect — app names, brands, the user's own.

    Whisper accepts a free-text prompt as a vocabulary hint; the bench shows
    "Melbourne" and "WhatsApp" survive noise because of it.
    """
    bits = _contextual() + [w.strip() for w in str(_cfg().get("stt_prompt") or "").split(",") if w.strip()]
    seen, out = set(), []
    for b in bits:
        k = b.lower()
        if k and k not in seen:
            seen.add(k)
            out.append(b)
    return ", ".join(out[:60])


def whisper_cfgs() -> list:
    """Transcription back-ends, best first: Groq (free, fast) then OpenAI.

    Same key resolution as app.py::_whisper_cfg — the bar reuses the keys the
    rest of JMAK5 is already configured with.  An empty list means no key is
    configured and the bar stays on Apple Speech.
    """
    st = {}
    try:
        agent = _CONTEXT.get("agent")
        if agent is not None:
            st = dict(agent.settings or {})
    except Exception:
        st = {}
    if not st:
        try:
            st = json.load(open(os.path.join(store.home(), "settings.json")))
        except Exception:
            st = {}
    keys = st.get("keys") or {}
    overrides = st.get("provider_overrides") or {}
    want = str(_cfg().get("stt_model") or "").strip()
    out = []
    for prov, default_base, default_model, serves in (
            ("groq", "https://api.groq.com/openai/v1", "whisper-large-v3",
             ("whisper-large-v3", "whisper-large-v3-turbo")),
            ("openai", "https://api.openai.com/v1", "whisper-1", ("whisper-1",))):
        key = str(keys.get(prov) or "").strip()
        if not key:
            continue
        base = str((overrides.get(prov) or {}).get("base_url") or default_base).strip()
        for suffix in ("/chat/completions", "/responses", "/completions"):
            if base.endswith(suffix):
                base = base[: -len(suffix)]
        # a model name only counts for the provider that actually serves it
        model = want if want in serves else default_model
        out.append({"api_key": key, "base_url": base or default_base,
                    "model": model, "provider": prov})
    return out


def whisper_cfg() -> dict:
    """The first (preferred) transcription back-end, or ``{}``."""
    c = whisper_cfgs()
    return c[0] if c else {}


def whisper_ready() -> bool:
    """True when the accurate pass can run (a key is configured)."""
    return bool(whisper_cfgs())


def whisper_text(wav: bytes, timeout: float = 9.0):
    """Transcribe one WAV with Whisper.  Returns ``(text, error)``.

    Tries each configured back-end in turn, so a Groq rate limit (free tier:
    100 requests a day) silently falls through to OpenAI instead of leaving
    the bar with nothing.
    """
    cfgs = whisper_cfgs()
    if not cfgs:
        return "", "no OpenAI/Groq key configured (Settings ▸ Voice)"
    if not wav:
        return "", "no audio was captured"
    try:
        import requests
    except Exception as e:
        return "", f"requests is not installed ({e})"
    errs = []
    for cfg in cfgs:
        data = {"model": cfg["model"], "response_format": "json",
                "language": _lang_code(), "temperature": "0"}
        prompt = _whisper_prompt()
        if prompt:
            data["prompt"] = prompt
        t0 = time.perf_counter()
        try:
            r = requests.post(str(cfg["base_url"]).rstrip("/") + "/audio/transcriptions",
                              headers={"Authorization": "Bearer " + str(cfg["api_key"])},
                              files={"file": ("speech.wav", wav, "audio/wav")},
                              data=data, timeout=timeout)
        except Exception as e:
            errs.append(f"{cfg['provider']}: {type(e).__name__}: {e}")
            continue
        _ST["whisper_ms"] = round((time.perf_counter() - t0) * 1000.0, 1)
        if r.status_code == 429 and "per minute" in r.text.lower():
            # Groq's free tier allows 10 requests a minute: one short wait and
            # one retry, rather than dropping the accurate sentence.
            time.sleep(1.8)
            try:
                r = requests.post(str(cfg["base_url"]).rstrip("/") + "/audio/transcriptions",
                                  headers={"Authorization": "Bearer " + str(cfg["api_key"])},
                                  files={"file": ("speech.wav", wav, "audio/wav")},
                                  data=data, timeout=timeout)
                _ST["whisper_ms"] = round((time.perf_counter() - t0) * 1000.0, 1)
            except Exception as e:
                errs.append(f"{cfg['provider']}: {type(e).__name__}: {e}")
                continue
        if r.status_code >= 400:
            errs.append(f"{cfg['provider']} {r.status_code}: {r.text[:100]}")
            continue
        try:
            text = str((r.json() or {}).get("text") or "").strip()
        except Exception:
            errs.append(f"{cfg['provider']}: unexpected reply")
            continue
        if text:
            _ST["stt_by"] = f"{cfg['provider']}:{cfg['model']}"
            return text, ""
        errs.append(f"{cfg['provider']}: empty transcript")
    return "", "; ".join(errs)[:300]


def _refine(wav: bytes, timeout: float = 9.0):
    """The accurate sentence for an utterance.  Returns ``(text, error)``."""
    c = _cfg()
    if not c.get("stt_refine", True):
        return "", ""
    if str(c.get("stt_engine", "hybrid")) not in ("hybrid", "whisper"):
        return "", ""
    return whisper_text(wav, timeout)


def _block_bytes(buf):
    """Raw float32 bytes of the first channel of one captured buffer.

    **No numpy here on purpose.**  The AVAudioEngine tap runs on CoreAudio's
    realtime queue (``RealtimeMessenger.mServiceQueue``); touching numpy there
    crashed the process ~1 run in 3 with SIGSEGV/SIGILL inside libopenblas
    (crash reports Python-2026-12-29-171145 / -171205).  ``ctypes.string_at``
    is a plain memcpy, and ``array.array`` below is C too — no allocator, no
    thread pool, no BLAS.

    pyobjc hands back the *slot* that holds the channel pointer, so the float
    samples are one dereference further on.
    """
    try:
        n = int(buf.frameLength())
        if n <= 0:
            return None
        fcd = buf.floatChannelData()
        if not fcd:
            return None
        addr = int.from_bytes(fcd[0].as_buffer(8)[:8], "little")
        if not addr:
            return None
        import ctypes
        return ctypes.string_at(addr, n * 4)
    except Exception:
        return None


def _rms_bytes(raw) -> float:
    """RMS of raw float32 bytes — every ~256th sample, pure Python."""
    try:
        if not raw:
            return 0.0
        import array
        a = array.array("f")
        a.frombytes(raw)
        n = len(a)
        if not n:
            return 0.0
        step = max(1, n // 256)
        tot = 0.0
        cnt = 0
        for i in range(0, n, step):
            x = a[i]
            tot += x * x
            cnt += 1
        return (tot / cnt) ** 0.5 if cnt else 0.0
    except Exception:
        return 0.0


def _rms_of(buf) -> float:
    """Root-mean-square of one captured buffer, 0..1 (numpy-free)."""
    return _rms_bytes(_block_bytes(buf))


def _wav16k(chunks, sr: int, target: int = 16000) -> bytes:
    """Float blocks captured at ``sr`` -> a 16 kHz mono 16-bit WAV.

    Whisper takes 16 kHz mono and normalises loudness itself, so this is a
    plain decimate + int16 pack (``audioop.ratecv`` is C, ~2 ms for a 10 s
    utterance).  A peak louder than 0.98 is scaled down instead of clipped —
    clipping is what turns a plosive into a wrong word.
    """
    try:
        import numpy as np
        if not chunks:
            return b""
        parts = []
        for c in chunks:
            if isinstance(c, (bytes, bytearray)):
                if len(c) >= 4:
                    parts.append(np.frombuffer(c, dtype="<f4"))
            else:
                a = np.asarray(c, dtype=np.float32).ravel()
                if a.size:
                    parts.append(a)
        if not parts:
            return b""
        x = np.concatenate(parts).astype(np.float32)
        if x.size == 0:
            return b""
        # the mic can hand over a block of silence at the head/tail: leave it,
        # whisper uses it as a natural lead-in
        peak = float(np.max(np.abs(x))) or 0.0
        g = 1.0
        if peak > 0.98:
            g = 0.98 / peak
        if peak < 0.02 and peak > 0.0:
            g = min(8.0, 0.30 / peak)          # a quiet mic in a quiet room
        if g != 1.0:
            x = x * g
        pcm = np.clip(x * 32767.0, -32768, 32767).astype("<i2").tobytes()
        if sr and int(sr) and int(sr) != int(target):
            import audioop
            pcm, _ = audioop.ratecv(pcm, 2, 1, int(sr), int(target), None)
        import io
        import wave as _wave
        buf = io.BytesIO()
        with _wave.open(buf, "wb") as w:
            w.setnchannels(1)
            w.setsampwidth(2)
            w.setframerate(int(target))
            w.writeframes(pcm)
        return buf.getvalue()
    except Exception:
        return b""


def _set_level(rms: float) -> None:
    """Publish a smoothed 0..1 microphone level for the paint thread."""
    lv = min(1.0, max(0.0, rms * 4.6))
    prev = float(_ST.get("level") or 0.0)
    # fast attack, slow release — exactly how a hardware meter behaves
    out = lv if lv > prev else prev * 0.86 + lv * 0.14
    _ST["level"] = round(out, 4)


class _HotMic:
    """``SFSpeechRecognizer`` session whose ``AVAudioEngine`` stays running.

    ``arm()``    pay the one-off costs (recogniser, CoreAudio graph, engine
                 start) **now** — done when the bar is shown.
    ``begin()``  open a new utterance: allocate a recognition request + task
                 and start feeding the already-flowing audio.  ~0.5 ms.
    ``end()``    close the request and return the transcript as soon as the
                 recogniser delivers its final result (hard ceiling ``timeout``),
                 and keep the *audio* in ``last_wav`` for the accurate pass.
    ``disarm()`` stop the engine so the microphone is really off.

    Accuracy + smoothness (the 1.0 rewrite)
    ---------------------------------------
    * **the audio is kept.**  Every buffer of the utterance is copied into
      ``last_wav`` (16 kHz mono WAV) so Whisper can re-read the *same* audio
      and produce the sentence.  Apple's on-device model scored 52.6 % WER on
      noisy accented English in _sky_accent_bench.py; whisper-large-v3 scored
      1.8 % on the identical audio.
    * **a pause never ends the dictation.**  Apple closes its task by itself
      (silence, the server's ~60 s ceiling, a transient 1101/203).  The old
      code just left the finished task in place, so everything said after the
      pause was thrown away.  The result handler now *commits* the text and
      immediately opens a fresh task — the transcript keeps growing, smoothly.
    * **transient errors restart instead of freezing** (same mechanism).
    * punctuation, dictation task hint, contextual words and an explicit
      accent/locale are all applied to every request (``_configure``).
    """

    #: how many times one utterance may re-open its task (pause / error)
    MAX_RESTARTS = 12

    def __init__(self, lang: str = "en-US"):
        self.lang = lang or "en-US"
        self._lock = threading.RLock()
        self._recognizer = None
        self._engine = None
        self._input = None
        self._thread = None
        self._stop = threading.Event()
        self._arm_evt = threading.Event()
        self._arm_err = ""
        self._armed = False
        self._req = None
        self._task = None
        self._partial = ""
        self._partial_t = 0.0        # perf_counter of the last partial change
        self._committed = ""         # text of utterances Apple already closed
        self._final = ""
        self._err = ""
        self._final_evt = threading.Event()
        self._listening = False
        self._warmed = False
        self._ready = False
        # --- the audio of the utterance in flight ------------------------
        self._rec = False
        self._chunks = []
        self._sr = 0
        self._restarts = 0
        self.last_wav = b""          # 16 kHz mono WAV of the last utterance

    # -- lifecycle ---------------------------------------------------------
    def _live(self) -> bool:
        """The audio engine is running (may still be priming the recogniser)."""
        return bool(self._armed and self._engine is not None)

    def is_hot(self) -> bool:
        """Running *and* primed — a click right now costs ~1 ms."""
        return bool(self._live() and self._ready)

    def arm(self, timeout: float = 8.0):
        with self._lock:
            if self.is_hot():
                return True, ""
            self._arm_evt = threading.Event()
            self._arm_err = ""
            self._stop.clear()
            self._thread = threading.Thread(target=self._run, name="sky-mic",
                                            daemon=True)
            self._thread.start()
            evt = self._arm_evt
        _wait_event(evt, timeout)
        if self._arm_err:
            return False, self._arm_err
        if not evt.is_set():
            return False, "the microphone did not start in time"
        if not self._warmed:
            self._warmed = True
            self.warm()          # open + close one throwaway utterance
            self.warm(0.02)      # and prime once more: the next begin() is ~1 ms
        self._ready = True
        return True, ""

    def disarm(self, timeout: float = 2.0) -> None:
        self._stop.set()
        t = self._thread
        if t is not None and t.is_alive():
            t.join(timeout)
        with self._lock:
            self._armed = False
            self._engine = None
            self._input = None
            self._thread = None
            self._req = None
            self._task = None
            self._listening = False
            self._warmed = False

    # -- one utterance -----------------------------------------------------
    def _configure(self, req) -> None:
        """Every accuracy setting, applied identically to every request."""
        try:
            req.setShouldReportPartialResults_(True)
        except Exception:
            pass
        try:
            import Speech as _Sp
            # dictation, not "search": the dictation model is the one with
            # punctuation, casing and the better language model
            req.setTaskHint_(_Sp.SFSpeechRecognitionTaskHintDictation)
        except Exception:
            pass
        if _cfg().get("stt_punctuation", True):
            try:
                req.setAddsPunctuation_(True)
            except Exception:
                pass
        hints = _contextual()
        if hints:
            try:
                req.setContextualStrings_(hints)
            except Exception:
                pass
        mode = str(_cfg().get("on_device", "auto") or "auto").lower()
        try:
            supports = bool(self._recognizer.supportsOnDeviceRecognition())
            if mode == "always":
                req.setRequiresOnDeviceRecognition_(True)
            elif mode == "never":
                req.setRequiresOnDeviceRecognition_(False)
            elif supports:
                # auto: on-device.  In the default hybrid mode Apple is only
                # the *live preview* (Whisper writes the sentence), so the
                # local model's speed matters more than its accuracy.
                req.setRequiresOnDeviceRecognition_(True)
        except Exception:
            pass

    def begin(self):
        with self._lock:
            if not self._live():
                return False, "the microphone is not warm"
            try:
                import Speech
                req = Speech.SFSpeechAudioBufferRecognitionRequest.alloc().init()
            except Exception as e:
                return False, f"Apple Speech unavailable ({e})"
            self._configure(req)
            self._partial = ""
            self._partial_t = 0.0
            self._committed = ""
            self._final = ""
            self._err = ""
            self._restarts = 0
            self._chunks = []
            self._sr = int(getattr(self, "_sr", 0) or 0)
            self._rec = True
            self._final_evt.clear()
            self._req = req
            try:
                self._task = self._recognizer.recognitionTaskWithRequest_resultHandler_(
                    req, self._handler)
            except Exception as e:
                self._req = None
                self._rec = False
                return False, f"{type(e).__name__}: {e}"
            self._listening = True
        return True, ""

    def warm(self, hold: float = 0.35) -> None:
        """Open + close one throwaway utterance so the *first* real click does
        not pay the speech service's one-off connect cost.

        Measured without this: the first begin() costs ~112 ms and every later
        one ~0.9 ms.  With it, all of them are ~1 ms.
        """
        try:
            ok, _ = self.begin()
            if not ok:
                return
            time.sleep(hold)
            self.cancel()
        except Exception:
            pass

    def partial(self) -> str:
        return self._full_text(self._partial)

    def end(self, timeout: float = 0.9, stable: float = 0.35) -> str:
        """Close the utterance and return the sentence as fast as possible.

        Two shortcuts:
          * if the partial has not changed for ``stable`` seconds the
            recogniser has converged and that text *is* the sentence — return
            it immediately instead of waiting for the final callback;
          * otherwise wait for the final result, but only ``timeout`` (0.9 s).
            The old 2.0 s ceiling was hit often, and it was dead time: the
            words were already on screen.

        The utterance's audio is kept in ``last_wav`` whatever happens, so the
        caller can hand it to Whisper for the accurate sentence.
        """
        with self._lock:
            if not self._listening and self._req is None:
                return ""
            self._listening = False
            self._rec = False
            req, task = self._req, self._task
            part = (self._partial or "").strip()
            part_t = float(self._partial_t or 0.0)
            self._req = None
            self._task = None
            chunks, sr = self._chunks, self._sr
            self._chunks = []
        # the wav is cheap (one concat) and must not be lost if the final
        # callback is slow
        try:
            self.last_wav = _wav16k(chunks, sr)
        except Exception:
            self.last_wav = b""
        if part and (time.perf_counter() - part_t) >= stable:
            self._cancel_task(task)
            return self._full_text(part)
        if req is not None:
            try:
                req.endAudio()
            except Exception:
                pass
            _wait_event(self._final_evt, timeout)
        with self._lock:
            text = self._full_text(self._final or self._partial or part)
        self._cancel_task(task)
        return text

    @staticmethod
    def _cancel_task(task) -> None:
        if task is not None:
            try:
                task.cancel()
            except Exception:
                pass

    def cancel(self) -> None:
        with self._lock:
            self._listening = False
            self._rec = False
            req, task = self._req, self._task
            self._req = None
            self._task = None
            self._chunks = []
        try:
            if req is not None:
                req.endAudio()
        except Exception:
            pass
        try:
            if task is not None:
                task.cancel()
        except Exception:
            pass

    # -- text bookkeeping (the smoothness part) -----------------------------
    def _full_text(self, extra: str = "") -> str:
        head = str(self._committed or "").strip()
        tail = str(extra or "").strip()
        if head and tail and tail.lower().startswith(head.lower()):
            tail = tail[len(head):].strip()
        return " ".join((head + " " + tail).split()) if (head or tail) else ""

    def _commit(self, text: str) -> None:
        """Append a finished fragment so the next task continues after it."""
        text = " ".join(str(text or "").split())
        if not text:
            return
        head = str(self._committed or "")
        if head and (text.lower() == head.lower() or head.lower().endswith(text.lower())):
            return
        self._committed = (head + " " + text).strip() if head else text

    def _restart(self) -> None:
        """Open a fresh recognition task — the transcript keeps going.

        Runs on the main queue (the result handler's queue), which is where
        SFSpeechRecognizer wants its tasks created.
        """
        with self._lock:
            if not self._listening or self._restarts >= self.MAX_RESTARTS:
                return
            self._restarts += 1
            old = self._task
            rec = self._recognizer
        self._cancel_task(old)
        if rec is None:
            return
        try:
            import Speech
            req = Speech.SFSpeechAudioBufferRecognitionRequest.alloc().init()
        except Exception as e:
            self._err = f"{type(e).__name__}: {e}"
            return
        self._configure(req)
        with self._lock:
            if not self._listening:
                return
            self._req = req
            self._partial = ""
            self._partial_t = time.perf_counter()
            self._final_evt.clear()
            try:
                self._task = rec.recognitionTaskWithRequest_resultHandler_(
                    req, self._handler)
            except Exception as e:
                self._err = f"{type(e).__name__}: {e}"

    # -- internals ---------------------------------------------------------
    def _handler(self, result, error):
        try:
            if error is not None:
                try:
                    self._err = str(error.localizedDescription() or error)
                except Exception:
                    self._err = str(error)
                if self._listening:
                    # a transient error (1101/203/1110 "no speech") must not
                    # freeze the bar: carry the words over and listen on
                    self._commit(self._partial)
                    self._partial = ""
                    self._restart()
                return
            if result is None:
                return
            try:
                text = str(result.bestTranscription().formattedString() or "")
            except Exception:
                text = ""
            if text:
                if text != self._partial:
                    self._partial_t = time.perf_counter()
                self._partial = text
                if str(_cfg().get("stt_engine", "hybrid")) != "whisper":
                    _ST["transcript"] = self._full_text(text)
                    _repaint()
            try:
                if bool(result.isFinal()):
                    self._final = text
                    if self._listening:
                        # Apple closed the utterance by itself (a pause, the
                        # server's ceiling).  Keep the words and re-open.
                        self._commit(text)
                        self._partial = ""
                        self._restart()
                        return
                    self._final_evt.set()
            except Exception:
                pass
        except Exception:
            pass

    def _run(self):
        try:
            import Speech
            import Foundation
            import AVFoundation
        except Exception as e:
            self._arm_err = f"Apple Speech framework is not available ({e})"
            self._arm_evt.set()
            return
        engine = None
        inp = None
        try:
            rec = Speech.SFSpeechRecognizer.alloc().initWithLocale_(
                Foundation.NSLocale.localeWithLocaleIdentifier_(self.lang))
            if rec is None or not rec.isAvailable():
                self._arm_err = f"Apple speech recognition is not available for '{self.lang}'"
                self._arm_evt.set()
                return
            self._recognizer = rec

            engine = AVFoundation.AVAudioEngine.alloc().init()
            inp = engine.inputNode()
            fmt = inp.outputFormatForBus_(0)
            try:
                self._sr = int(fmt.sampleRate())
            except Exception:
                self._sr = 0

            def _tap(buffer, _when):
                r = self._req
                # the meter: measured on every buffer, whether or not a
                # recognition request is open, so the bar breathes even
                # before you tap
                try:
                    _set_level(_rms_of(buffer))
                except Exception:
                    pass
                if self._rec:
                    # keep the audio of this utterance for the accurate pass
                    # (a raw memcpy — numpy must stay off this thread)
                    try:
                        blk = _block_bytes(buffer)
                        if blk:
                            self._chunks.append(blk)
                    except Exception:
                        pass
                if r is not None:
                    try:
                        r.appendAudioPCMBuffer_(buffer)
                    except Exception:
                        pass
            # The input node ignores this and hands over the device block
            # (measured: 4800 frames = 100 ms on this Mac); the smaller ask is
            # kept for devices that honour it.
            inp.installTapOnBus_bufferSize_format_block_(0, 512, fmt, _tap)
            engine.prepare()
            ok, err = engine.startAndReturnError_(None)
            if not ok:
                self._arm_err = f"could not start the microphone ({err})"
                self._arm_evt.set()
                return
            self._engine = engine
            self._input = inp
            self._armed = True
            _ST["warm"] = True
            self._arm_evt.set()

            # idle: audio keeps flowing into the tap, nothing is recognised
            # until begin() installs a request.
            while not self._stop.is_set():
                self._stop.wait(0.2)
        except Exception as e:
            self._arm_err = f"{type(e).__name__}: {e}"
        finally:
            self._armed = False
            _ST["warm"] = False
            try:
                if engine is not None:
                    engine.stop()
            except Exception:
                pass
            try:
                if inp is not None:
                    inp.removeTapOnBus_(0)
            except Exception:
                pass
            try:
                self._arm_evt.set()
            except Exception:
                pass


def _mic_lang() -> str:
    """The speech language the rest of JMAK5 is configured with."""
    try:
        agent = _CONTEXT.get("agent")
        s = (agent.settings.get("voice") or {}) if agent is not None else {}
        return str(s.get("stt_lang") or "en-US")
    except Exception:
        return "en-US"


def _hot(timeout: float = 8.0):
    """Return the armed+primed keep-warm session (creating it if needed).

    The lock is held for the whole arm+prime cycle (~1.1 s) so two callers can
    never start two audio engines: a click that arrives while the bar is still
    warming waits here and then finds the microphone ready.
    """
    global _HOT
    with _HOT_LOCK:
        if _HOT is None:
            _HOT = _HotMic(_mic_lang())
        hot = _HOT
        ok, err = hot.arm(timeout)
    return (hot if ok else None), err


def _arm_quiet() -> None:
    try:
        _hot()
    except Exception:
        pass


def _disarm_quiet() -> None:
    global _HOT
    with _HOT_LOCK:
        hot = _HOT
    if hot is not None:
        try:
            hot.cancel()
            hot.disarm()
        except Exception:
            pass


# ---------------------------------------------------------------------------
# fallback: the app's own hold-to-talk engine (only if Apple Speech is out)
# ---------------------------------------------------------------------------
def _fallback_ptt():
    """A private PttEngine bound to the agent's voice settings (no hotkey)."""
    global _PTT
    if _PTT is not None:
        return _PTT
    try:
        import ptt as _ptt_mod
    except Exception:
        return None
    agent = _CONTEXT.get("agent")

    def _notify(d):
        try:
            if d.get("partial"):
                _ST["transcript"] = str(d["partial"])[:400]
                _repaint()
        except Exception:
            pass

    def _settings():
        try:
            return (agent.settings.get("voice") or {}) if agent is not None else {}
        except Exception:
            return {}

    _PTT = _ptt_mod.PttEngine(settings_getter=_settings, notify=_notify)
    return _PTT


# ---------------------------------------------------------------------------
# speaking
# ---------------------------------------------------------------------------
_SENT_RE = re.compile(r"(?<=[.!?\u2026])\s+")

#: characters of streamed speech allowed before the run ends; a longer answer
#: is handed to the summariser at the end instead of being read out in full
_STREAM_SPEECH_CAP = 700


def _norm(s: str) -> str:
    return " ".join(str(s or "").lower().split())


def _sentences(text: str):
    """Split into (complete sentences, unfinished tail)."""
    text = " ".join(str(text or "").split())
    if not text:
        return [], ""
    parts = _SENT_RE.split(text)
    if text[-1:] in ".!?\u2026":
        return [p for p in parts if p], ""
    return [p for p in parts[:-1] if p], (parts[-1] if parts else "")


class _Tts:
    """Progressive speech: one ``say`` per sentence, in order, while the agent
    is still writing.

    ``say`` cannot be streamed through stdin: fed on a pipe it waits for EOF
    before it makes a sound (measured: 0.27 s of CPU on a 2.4 s held-open pipe,
    then all the audio at once).  So the queue spawns one ``say`` per finished
    sentence — the ~270 ms process start is paid while the *next* sentence is
    still being generated, which is why the voice starts on the first full stop
    instead of after the whole answer.
    """

    def __init__(self):
        self.cv = threading.Condition()
        self.q = []
        self.proc = None
        self.thread = None
        self.streaming = False
        self.said = ""          # what has already been handed to `say`
        self.pend = ""          # an unfinished sentence waiting for its full stop

    # -- public ------------------------------------------------------------
    def enqueue(self, sentence: str) -> None:
        sentence = " ".join(str(sentence or "").split())
        if not sentence:
            return
        with self.cv:
            self.q.append(sentence)
            self._kick()

    def hold(self) -> None:
        with self.cv:
            self.streaming = True

    def feed(self, text: str) -> None:
        """Speak whatever part of ``text`` is complete, sentence by sentence."""
        text = " ".join(str(text or "").split())
        if not text or len(self.said) >= _STREAM_SPEECH_CAP:
            return
        said_key, key = _norm(self.said), _norm(text)
        if said_key and key.startswith(said_key):
            delta = text[len(self.said):].strip()
        elif said_key and key == said_key:
            return
        else:
            delta = text                      # a new round: new content
            self.pend = ""
        body = (self.pend + " " + delta).strip() if self.pend else delta
        done, tail = _sentences(body)
        self.pend = tail
        for s in done:
            if len(self.said) >= _STREAM_SPEECH_CAP:
                break
            self.said = (self.said + " " + s).strip()
            self.enqueue(s)

    def flush(self, rest: str = "") -> None:
        """End of the run: say whatever is still owed, then go quiet."""
        rest = " ".join(str(rest or "").split())
        tail = self.pend
        self.pend = ""
        body = (tail + " " + rest).strip() if (tail and rest) else (rest or tail)
        if body:
            self.said = (self.said + " " + body).strip()
            self.enqueue(body)
        with self.cv:
            self.streaming = False
            self.cv.notify_all()

    def hush(self) -> None:
        """Interrupt: drop the queue and kill the sentence being spoken."""
        with self.cv:
            self.q = []
            self.streaming = False
            self.pend = ""
            self.said = ""
            p = self.proc
            self.cv.notify_all()
        if p is not None:
            try:
                p.terminate()
            except Exception:
                pass

    def busy(self) -> bool:
        with self.cv:
            return bool(self.q or self.proc is not None or self.streaming)

    # -- internals ----------------------------------------------------------
    def _kick(self):
        if self.thread is None or not self.thread.is_alive():
            self.thread = threading.Thread(target=self._run, daemon=True,
                                           name="sky-tts")
            self.thread.start()
        self.cv.notify_all()

    def _args(self):
        """``say`` argv from the settings window (voice + rate).

        ``voice.tts_rate`` is a *multiplier* (0.5 = half speed, 2.0 = double).
        The old code handed it to ``say -r`` unchanged: int(1.05) == 1, and
        ``say -r 1`` is the slowest rate the synthesizer allows — measured 7.2 s
        for a 13-word sentence against 4.4 s at the normal ~180 wpm.  That is
        what made the bar's voice drag.  The multiplier is now converted.
        """
        argv = ["/usr/bin/say"]
        name, mult = "", 1.0
        try:
            c = _cfg()
            name = str(c.get("tts_voice") or "").strip()
            mult = float(c.get("tts_rate") or 1.0)
        except Exception:
            pass
        if not name or abs(mult - 1.0) < 0.01:
            try:
                agent = _CONTEXT.get("agent")
                v = (agent.settings.get("voice") or {}) if agent is not None else {}
                if not name:
                    name = str(v.get("tts_voice") or v.get("say_voice") or "").strip()
                if abs(mult - 1.0) < 0.01:
                    mult = float(v.get("tts_rate") or 1.0)
            except Exception:
                pass
        if name:
            argv += ["-v", name]
        try:
            mult = max(0.5, min(2.0, float(mult or 1.0)))
        except Exception:
            mult = 1.0
        if abs(mult - 1.0) > 0.01:
            argv += ["-r", str(int(round(180.0 * mult)))]
        return argv

    def _run(self):
        while True:
            with self.cv:
                while not self.q and self.streaming:
                    self.cv.wait(0.4)
                if not self.q:
                    self.thread = None
                    self.proc = None
                    break
                sentence = self.q.pop(0)
            try:
                p = subprocess.Popen(self._args() + [sentence])
                with self.cv:
                    self.proc = p
                p.wait(timeout=180)
            except Exception:
                pass
            with self.cv:
                self.proc = None
        # the queue drained — if the run is over there is nothing left to say
        if not _RUN["active"] and _ST["phase"] == "speaking":
            _set_phase("idle")
            _anim(False)
            _repaint()


_TTS = _Tts()


def _spoken(text: str) -> str:
    """Shorten a long answer with JMAK5's own summariser (voice.py)."""
    try:
        import voice
        d = voice.summarize_for_speech(text or "")
        out = str((d or {}).get("spoken") or "").strip()
        if out:
            return out
    except Exception:
        pass
    return _clip(text, 600)


def _speak_stream(text: str) -> None:
    """Called for every streamed chunk of the answer (agent still working)."""
    try:
        if not _cfg().get("auto_speak", True):
            return
        _TTS.hold()
        _TTS.feed(text)
        if _ST["phase"] != "speaking":
            _set_phase("speaking")
        _anim(True)
        _repaint()
    except Exception as e:
        _UI["err"] = f"stream-speak: {type(e).__name__}: {e}"


def _speak(text: str) -> None:
    """Speak a finished answer from the start (no streaming happened)."""
    spoken = _spoken(text)
    if not spoken:
        return
    _SPEAK["text"] = spoken
    _TTS.hold()
    _TTS.enqueue(spoken)
    _set_phase("speaking")
    _anim(True)
    _repaint()
    _TTS.flush("")


def _speak_final(text: str) -> None:
    """End of the run: say whatever the streaming pass did not already say."""
    try:
        if not _cfg().get("auto_speak", True):
            return
        full = _spoken(text)
        said = _TTS.said
        rest = ""
        if not said:
            rest = full
        elif _norm(full).startswith(_norm(said)):
            rest = full[len(said):].strip()
        if rest:
            _TTS.flush(rest)
        else:
            _TTS.flush("")
        if _ST["phase"] != "speaking":
            _set_phase("speaking")
        _anim(True)
        _repaint()
    except Exception as e:
        _UI["err"] = f"speak-final: {type(e).__name__}: {e}"


def _shut_up() -> None:
    """Stop talking right now (interrupt / hide / new utterance)."""
    try:
        _TTS.hush()
    except Exception:
        pass
    p = _SPEAK.get("proc")
    _SPEAK["proc"] = None
    if p is not None:
        try:
            p.terminate()
        except Exception:
            pass
    _SPEAK["text"] = ""


def listen_start() -> dict:
    """Click #1 — the microphone is hot in the same event-loop turn."""
    t0 = time.perf_counter()
    _shut_up()
    _set_phase("listening", transcript="", reply="", error="", hot_ms=None,
               stop_ms=None, first_ms=None, progress="", streaming=False)
    _anim(True)
    _repaint()                                   # paint first, pay later
    _ST["paint_ms"] = round((time.perf_counter() - t0) * 1000.0, 2)

    hot = _HOT
    if hot is not None and hot.is_hot():
        ok, err = hot.begin()                    # ~0.5 ms, stays on this thread
        _ST["engine"] = "keepwarm"
        _ST["hot_ms"] = round((time.perf_counter() - t0) * 1000.0, 2)
        if not ok:
            return _fail(err)
        _repaint()
        return {"ok": True, "engine": "keepwarm", "hot_ms": _ST["hot_ms"],
                "paint_ms": _ST["paint_ms"]}

    # cold: nothing warm yet (bar was just shown, or keep_warm is off)
    def _work():
        h, err = _hot()
        if h is None:
            p = _fallback_ptt()
            if p is None:
                _fail(err or "no speech recognition engine is available")
                return
            r = p.start_recording(source="sky")
            _ST["engine"] = "ptt"
            _ST["hot_ms"] = round((time.perf_counter() - t0) * 1000.0, 2)
            if not r.get("ok"):
                _fail(str(r.get("error") or "could not start the microphone"))
            _repaint()
            return
        ok, e = h.begin()
        _ST["engine"] = "keepwarm"
        _ST["hot_ms"] = round((time.perf_counter() - t0) * 1000.0, 2)
        if not ok:
            _fail(e)
        _repaint()
    threading.Thread(target=_work, daemon=True, name="sky-start").start()
    return {"ok": True, "starting": True, "paint_ms": _ST["paint_ms"]}


def listen_stop() -> dict:
    """Click #2 — release the mic, get the sentence, send it to the agent."""
    if _ST["phase"] != "listening":
        return {"ok": False, "error": f"not listening (phase={_ST['phase']})"}
    _set_phase("stopping")
    _repaint()

    def _work():
        t0 = time.perf_counter()
        text = ""
        wav = b""
        hot = _HOT
        if hot is not None and _ST.get("engine") == "keepwarm":
            text = hot.end()                 # 0.9 s ceiling + converge shortcut
            wav = getattr(hot, "last_wav", b"") or b""
        else:
            p = _PTT
            if p is not None:
                text = str(p.stop_recording().get("text") or "")
        _ST["stop_ms"] = round((time.perf_counter() - t0) * 1000.0, 1)
        text = " ".join(str(text or "").split())
        mode = str(_cfg().get("stt_engine", "hybrid") or "hybrid").lower()
        if text and mode != "whisper":
            _ST["transcript"] = text          # on screen in the same frame
            _repaint()
        # ---- the accurate pass: Whisper re-reads the SAME audio ----------
        # Apple's live text is instant but its on-device model mishears accented
        # speech (52.6 % WER in _sky_accent_bench.py).  Whisper scores 1.8 % on
        # that audio, so it gets the last word — with Apple's text kept as the
        # fallback if the request fails or times out.
        if wav and mode in ("hybrid", "whisper"):
            _ST["progress"] = "refining the sentence\u2026"
            _repaint()
            w, err = _refine(wav)
            _ST["refine_ms"] = round((time.perf_counter() - t0) * 1000.0, 1)
            _ST["progress"] = ""
            if w:
                text = w
                _ST["refine_err"] = ""
                _ST["transcript"] = text
                _repaint()
            elif err:
                _ST["refine_err"] = _clip(err, 160)
        if not text:
            _set_phase("error", error="did not catch that — tap the mic and speak again")
            _anim(False)
            _repaint()
            return
        _ST["transcript"] = text
        _repaint()
        if not _cfg().get("auto_send", True):
            _set_phase("idle")
            _anim(False)
            _repaint()
            return
        _submit(text)

    threading.Thread(target=_work, daemon=True, name="sky-stop").start()
    return {"ok": True, "stopping": True}


def _submit(text: str) -> dict:
    """Send one sentence to the agent, stream the answer, speak it as it comes."""
    runner = _CONTEXT.get("run_agent")
    if not callable(runner):
        return _fail("no AI runner is configured — start JMAK5 with "
                     "`python3 app.py` (or open the app) so the bar can talk to the agent")
    _set_phase("thinking", progress="", first_ms=None, streaming=False)
    _anim(True)
    _repaint()
    t0 = time.perf_counter()
    _RUN["active"] = True
    _RUN["t0"] = t0
    _RUN["id"] = int(_RUN.get("id", 0)) + 1
    run_id = _RUN["id"]
    if _cfg().get("stream", True):
        _start_stream_watch(run_id)

    def _work():
        ok, out = False, ""
        try:
            ok, out = runner(text, "")
        except Exception as e:
            ok, out = False, f"{type(e).__name__}: {e}"
        _ST["run_ms"] = round((time.perf_counter() - t0) * 1000.0, 1)
        out = str(out or "").strip()
        _RUN["active"] = False
        _ST["streaming"] = False
        _ST["progress"] = ""
        if out:
            _ST["reply"] = _clip(out, 400)
        if not ok and not out:
            _shut_up()
            _set_phase("error", error="the run failed")
            _anim(False)
            _repaint()
            return
        if _cfg().get("auto_speak", True):
            _speak_final(out)
        else:
            _set_phase("idle")
            _anim(False)
            _repaint()
    threading.Thread(target=_work, daemon=True, name="sky-run").start()
    return {"ok": True, "thinking": True, "run_id": run_id}


# ---------------------------------------------------------------------------
# live streaming — the answer is drawn (and spoken) while the agent writes it
# ---------------------------------------------------------------------------
def _start_stream_watch(run_id: int) -> None:
    """One watcher per run: read the app's event bus and mirror the answer."""
    bus = _CONTEXT.get("bus")
    if bus is None:
        return
    try:
        since = int(getattr(bus, "_id", 0) or 0)
    except Exception:
        since = 0

    def _loop():
        nonlocal since
        while _RUN["active"] and _RUN["id"] == run_id:
            try:
                evts, since = bus.poll(since, 0.35)
            except Exception:
                time.sleep(0.2)
                continue
            for e in evts:
                try:
                    if e.get("type") != "agent_event":
                        continue
                    kind, payload = e.get("kind"), e.get("payload")
                    if kind == "stream":
                        _on_stream_text(payload)
                    elif kind == "phase":
                        _ST["progress"] = _clip(payload, 70)
                        _repaint()
                    elif kind == "step":
                        try:
                            rnd, tot, tool, _st = payload
                            _ST["progress"] = _clip(
                                f"step {rnd}/{tot} \u00b7 {tool}", 70)
                        except Exception:
                            pass
                        _repaint()
                except Exception:
                    pass

    threading.Thread(target=_loop, daemon=True, name="sky-stream").start()


def _on_stream_text(text) -> None:
    """One streamed chunk of the answer arrived — show it, start saying it."""
    text = str(text or "").strip()
    if not text:
        return
    if _ST.get("first_ms") is None and _RUN.get("t0"):
        _ST["first_ms"] = round(
            (time.perf_counter() - float(_RUN["t0"])) * 1000.0, 1)
    _ST["reply"] = _clip(text, 400)
    _ST["streaming"] = True
    _ST["progress"] = ""
    if _ST["phase"] in ("thinking", "stopping"):
        _set_phase("speaking", streaming=True)
    _anim(True)
    _repaint()
    _speak_stream(text)


def interrupt() -> dict:
    """Stop whatever the bar is doing (mic, run, voice)."""
    _shut_up()
    try:
        fn = _CONTEXT.get("cancel_run")
        if callable(fn):
            fn()
    except Exception:
        pass
    hot = _HOT
    try:
        if hot is not None:
            hot.cancel()
    except Exception:
        pass
    if _PTT is not None and _ST.get("engine") == "ptt":
        try:
            _PTT.stop_recording(cancel=True)
        except Exception:
            pass
    _RUN["active"] = False
    _set_phase("idle", streaming=False, progress="", level=0.0)
    _anim(False)
    _repaint()
    return {"ok": True}


def _fail(msg: str) -> dict:
    _set_phase("error", error=_clip(msg, 300))
    _anim(False)
    _repaint()
    return {"ok": False, "error": msg}


def on_click() -> dict:
    """The one thing the mic button does."""
    phase = _ST["phase"]
    if phase in ("idle", "error"):
        return listen_start()
    if phase == "listening":
        return listen_stop()
    return interrupt()


# ---------------------------------------------------------------------------
# the native panel — AppKit, drawn by hand, no subviews, no web view
# ---------------------------------------------------------------------------
# ---------------------------------------------------------------------------
# painting — plain functions (see the note in _build_panel about selectors)
# ---------------------------------------------------------------------------
# ---------------------------------------------------------------------------
# painting — plain functions (see the note in _build_panel about selectors)
# ---------------------------------------------------------------------------
def _p_col(C, r, g, b, a=1.0):
    return C.NSColor.colorWithCalibratedRed_green_blue_alpha_(r, g, b, a)


def _p_ring(C, cx, cy, r, width, color):
    p = C.NSBezierPath.bezierPathWithOvalInRect_(C.NSMakeRect(cx - r, cy - r, 2 * r, 2 * r))
    p.setLineWidth_(width)
    color.set()
    p.stroke()


def _p_disc(C, cx, cy, r, color):
    p = C.NSBezierPath.bezierPathWithOvalInRect_(C.NSMakeRect(cx - r, cy - r, 2 * r, 2 * r))
    color.set()
    p.fill()


def _p_round(C, x, y, w, h, r):
    """A rounded-rect path (radius clamped so it can never invert)."""
    r = max(0.0, min(float(r), min(w, h) / 2.0))
    return C.NSBezierPath.bezierPathWithRoundedRect_xRadius_yRadius_(
        C.NSMakeRect(x, y, w, h), r, r)


def _p_card(C, x, y, w, h, r, c_top, c_bot):
    """Fill a rounded rect with a vertical two-stop gradient."""
    p = _p_round(C, x, y, w, h, r)
    try:
        g = C.NSGradient.alloc().initWithStartingColor_endingColor_(c_bot, c_top)
        g.drawInBezierPath_angle_(p, 90.0)
    except Exception:
        c_top.set()
        p.fill()
    return p


def _p_mic(C, cx, cy, color, scale=1.0):
    """A microphone glyph: capsule body + cradle arc + stem."""
    bw, bh = 11.0 * scale, 19.0 * scale
    body = C.NSBezierPath.bezierPathWithRoundedRect_xRadius_yRadius_(
        C.NSMakeRect(cx - bw / 2.0, cy - bh / 2.0 + 3.5 * scale, bw, bh),
        bw / 2.0, bw / 2.0)
    color.set()
    body.fill()
    cradle = C.NSBezierPath.bezierPath()
    cradle.appendBezierPathWithArcWithCenter_radius_startAngle_endAngle_clockwise_(
        C.NSMakePoint(cx, cy + 1.0 * scale), 10.5 * scale, 200.0, 340.0, False)
    cradle.setLineWidth_(2.2 * scale)
    cradle.setLineCapStyle_(1)
    color.set()
    cradle.stroke()
    stem = C.NSBezierPath.bezierPath()
    stem.moveToPoint_(C.NSMakePoint(cx, cy - 9.5 * scale))
    stem.lineToPoint_(C.NSMakePoint(cx, cy - 13.5 * scale))
    stem.setLineWidth_(2.2 * scale)
    stem.setLineCapStyle_(1)
    color.set()
    stem.stroke()


def _p_wave(C, cx, cy, color, level, t, n=5, bw=3.4, gap=4.4, span=30.0, floor=2.4):
    """A live level meter: ``n`` rounded bars that breathe with the audio.

    ``level`` is the real RMS of the microphone buffer (0..1).  When there is
    no audio to read (the speaking phase, or a silent room) the bars fall back
    to a gentle synthetic wobble so the control never looks frozen.
    """
    total = n * bw + (n - 1) * gap
    x0 = cx - total / 2.0
    lv = max(0.0, min(1.0, float(level or 0.0)))
    for i in range(n):
        wob = 0.5 + 0.5 * math.sin(t * 8.5 + i * 1.55)
        if lv <= 0.001:
            amp = 0.16 + 0.30 * wob            # breathing, no input yet
        else:
            # centre bars react hardest, like a real voice meter
            shape = 1.0 - abs(i - (n - 1) / 2.0) / max(1.0, (n - 1) / 2.0) * 0.55
            amp = 0.18 + 0.82 * lv * shape * (0.45 + 0.55 * wob)
        hgt = max(floor, span * amp)
        color.set()
        C.NSBezierPath.bezierPathWithRoundedRect_xRadius_yRadius_(
            C.NSMakeRect(x0 + i * (bw + gap), cy - hgt / 2.0, bw, hgt),
            bw / 2.0, bw / 2.0).fill()


def _p_grid(C, cx, cy, color, s=1.0):
    """A four-tile "dashboard" glyph."""
    d = 4.6 * s
    gap = 1.9 * s
    for ix in (-1, 1):
        for iy in (-1, 1):
            ccx = cx + ix * (d + gap) / 2.0
            ccy = cy + iy * (d + gap) / 2.0
            color.set()
            C.NSBezierPath.bezierPathWithRoundedRect_xRadius_yRadius_(
                C.NSMakeRect(ccx - d / 2.0, ccy - d / 2.0, d, d),
                1.5 * s, 1.5 * s).fill()


def _p_gear(C, cx, cy, color, s=1.0):
    """A cog: a disc with eight teeth and a hole — the settings glyph."""
    import math as _m
    color.set()
    for i in range(8):
        a = i * (_m.pi / 4.0)
        tx = cx + _m.cos(a) * 5.0 * s
        ty = cy + _m.sin(a) * 5.0 * s
        tooth = C.NSBezierPath.bezierPathWithRoundedRect_xRadius_yRadius_(
            C.NSMakeRect(tx - 1.5 * s, ty - 1.5 * s, 3.0 * s, 3.0 * s),
            0.8 * s, 0.8 * s)
        tooth.fill()
    _p_disc(C, cx, cy, 4.0 * s, color)
    try:
        C.NSColor.windowBackgroundColor().set()
    except Exception:
        pass


def _p_x(C, cx, cy, color, s=1.0):
    x = C.NSBezierPath.bezierPath()
    x.moveToPoint_(C.NSMakePoint(cx - 4.0 * s, cy - 4.0 * s))
    x.lineToPoint_(C.NSMakePoint(cx + 4.0 * s, cy + 4.0 * s))
    x.moveToPoint_(C.NSMakePoint(cx + 4.0 * s, cy - 4.0 * s))
    x.lineToPoint_(C.NSMakePoint(cx - 4.0 * s, cy + 4.0 * s))
    x.setLineWidth_(1.7 * s)
    x.setLineCapStyle_(1)
    color.set()
    x.stroke()


def _p_text(C, s, x, y, tw, th, size, color, weight=None, align=0):
    """One line of text, tail-truncated to fit."""
    try:
        font = (C.NSFont.systemFontOfSize_weight_(size, weight)
                if weight is not None else C.NSFont.systemFontOfSize_(size))
        para = C.NSMutableParagraphStyle.alloc().init()
        para.setLineBreakMode_(C.NSLineBreakByTruncatingTail)
        if align:
            para.setAlignment_(align)
        attrs = {C.NSFontAttributeName: font,
                 C.NSForegroundColorAttributeName: color,
                 C.NSParagraphStyleAttributeName: para}
        C.NSString.stringWithString_(s or "").drawInRect_withAttributes_(
            C.NSMakeRect(x, y, tw, th), attrs)
    except Exception as e:
        _UI["err"] = f"text: {type(e).__name__}: {e}"


def _p_wrap(C, s, x, y, tw, th, size, color, weight=None, spacing=2.0):
    """Word-wrapped text that truncates its last visible line."""
    try:
        font = (C.NSFont.systemFontOfSize_weight_(size, weight)
                if weight is not None else C.NSFont.systemFontOfSize_(size))
        para = C.NSMutableParagraphStyle.alloc().init()
        para.setLineBreakMode_(C.NSLineBreakByWordWrapping)
        try:
            para.setLineSpacing_(spacing)
        except Exception:
            pass
        attrs = {C.NSFontAttributeName: font,
                 C.NSForegroundColorAttributeName: color,
                 C.NSParagraphStyleAttributeName: para}
        C.NSString.stringWithString_(s or "").drawWithRect_options_attributes_(
            C.NSMakeRect(x, y, tw, th),
            C.NSStringDrawingUsesLineFragmentOrigin
            | C.NSStringDrawingTruncatesLastVisibleLine,
            attrs)
    except Exception as e:
        _UI["err"] = f"wrap: {type(e).__name__}: {e}"


_ACCENTS = {
    "listening": (0.36, 0.58, 1.00),
    "stopping":  (0.60, 0.64, 0.80),
    "thinking":  (0.58, 0.52, 1.00),
    "speaking":  (0.18, 0.84, 0.58),
    "error":     (1.00, 0.42, 0.38),
}
_IDLE_ACCENT = (0.78, 0.82, 0.95)


def _accent_rgb():
    return _ACCENTS.get(_ST["phase"], _IDLE_ACCENT)


def _accent(C):
    r, g, b = _accent_rgb()
    return _p_col(C, r, g, b)


def _dots(C, x, y, color, t, n=3):
    """Three dots that light up in sequence — the "working" tell."""
    for i in range(n):
        ph = (t * 2.6 - i * 0.22) % 1.0
        a = 0.25 + 0.75 * max(0.0, 1.0 - abs(ph - 0.25) * 3.2)
        _p_disc(C, x + i * 8.0, y, 2.1, _p_col(C, color[0], color[1], color[2],
                                               max(0.15, min(1.0, a))))


# the layout is computed once here so the paint and the hit-test can never drift
def _geom(w, h):
    return {
        "mic_x": 50.0, "mic_y": h / 2.0, "mic_r": 31.0,
        "card_x": 96.0, "card_y": 14.0,
        "card_w": w - 96.0 - 16.0, "card_h": h - 50.0 - 14.0,
        "card_r": 21.0,
        "text_x": 96.0 + 16.0, "text_w": w - 96.0 - 16.0 - 32.0,
        "row_y": h - 40.0, "row_h": 26.0, "row_w": w - 96.0 - 128.0,
        "dash_x": w - 60.0, "dash_y": h - 24.0,
        "gear_x": w - 94.0, "gear_y": h - 24.0,
        "close_x": w - 26.0, "close_y": h - 24.0,
        "btn_r": 13.0,
    }


def hit_test(px: float, py: float, w: float, h: float) -> str:
    """Which control is at this point of the bar: close | dash | gear | mic.

    Split out of the view's ``mouseDown_`` so the geometry can be tested
    without a mouse (synthetic clicks need Accessibility permission, which
    this machine does not have).
    """
    g = _geom(w, h)
    for name, key in (("close", "close"), ("dash", "dash"), ("gear", "gear")):
        cx, cy = g[key + "_x"], g[key + "_y"]
        if (px - cx) ** 2 + (py - cy) ** 2 <= 15.0 ** 2:
            return name
    if (px - g["mic_x"]) ** 2 + (py - g["mic_y"]) ** 2 <= (g["mic_r"] + 6.0) ** 2:
        return "mic"
    return ""


def _paint(view, C, rect, w, h):
    g = _geom(w, h)
    ph = _ST["phase"]
    ar, ag, ab = _accent_rgb()
    acc = _p_col(C, ar, ag, ab)
    t = time.perf_counter() - float(_UI.get("t0") or 0.0)
    lvl = float(_ST.get("level") or 0.0)
    white = _p_col(C, 1, 1, 1, 0.96)
    soft = _p_col(C, 1, 1, 1, 0.62)
    dim = _p_col(C, 1, 1, 1, 0.46)
    faint = _p_col(C, 1, 1, 1, 0.30)

    mcx, mcy, mcr = g["mic_x"], g["mic_y"], g["mic_r"]
    cx0, cy0, cw, ch = g["card_x"], g["card_y"], g["card_w"], g["card_h"]

    # =====================================================================
    # 1. the reply surface — its OWN tinted card (never the user's glass)
    # =====================================================================
    if ph == "thinking" or ph == "stopping":
        top = _p_col(C, ar, ag, ab, 0.26)
        bot = _p_col(C, ar, ag, ab, 0.12)
    elif ph == "speaking":
        top = _p_col(C, ar, ag, ab, 0.22)
        bot = _p_col(C, ar, ag, ab, 0.10)
    elif ph == "error":
        top = _p_col(C, ar, ag, ab, 0.22)
        bot = _p_col(C, ar, ag, ab, 0.11)
    elif _ST.get("reply"):
        top = _p_col(C, 0.62, 0.66, 1.00, 0.16)
        bot = _p_col(C, 0.62, 0.66, 1.00, 0.07)
    else:
        top = _p_col(C, 1, 1, 1, 0.055)
        bot = _p_col(C, 1, 1, 1, 0.025)

    card = _p_card(C, cx0, cy0, cw, ch, g["card_r"], top, bot)

    # hairline rim, brighter while the bar is working
    try:
        rim_a = 0.20 if ph in ("thinking", "stopping", "speaking", "listening") else 0.10
        rim = _p_round(C, cx0 + 0.5, cy0 + 0.5, cw - 1.0, ch - 1.0, g["card_r"] - 0.5)
        rim.setLineWidth_(1.0)
        _p_col(C, 1, 1, 1, rim_a).set()
        rim.stroke()
    except Exception:
        pass

    # a slow sheen sweeping the card while JMAK5 is working (thinking/speaking)
    if ph in ("thinking", "stopping", "speaking"):
        try:
            C.NSGraphicsContext.saveGraphicsState()
            card.addClip()
            sweep = (t * 0.42) % 1.0
            sx = cx0 - 90.0 + (cw + 180.0) * sweep
            g1 = C.NSGradient.alloc().initWithStartingColor_endingColor_(
                _p_col(C, 1, 1, 1, 0.0), _p_col(C, 1, 1, 1, 0.085))
            g2 = C.NSGradient.alloc().initWithStartingColor_endingColor_(
                _p_col(C, 1, 1, 1, 0.085), _p_col(C, 1, 1, 1, 0.0))
            g1.drawInRect_angle_(C.NSMakeRect(sx - 46.0, cy0, 46.0, ch), 0.0)
            g2.drawInRect_angle_(C.NSMakeRect(sx, cy0, 46.0, ch), 0.0)
            C.NSGraphicsContext.restoreGraphicsState()
        except Exception:
            try:
                C.NSGraphicsContext.restoreGraphicsState()
            except Exception:
                pass

    # =====================================================================
    # 2. the mic — the only control — with the live voice animation in it
    # =====================================================================
    _p_disc(C, mcx, mcy, mcr, _p_col(C, 1, 1, 1, 0.09))

    if ph == "listening":
        # two ripples that expand and fade with the level
        for i in range(2):
            pr = (t * 0.85 + i * 0.5) % 1.0
            _p_ring(C, mcx, mcy, mcr + (6.0 + 12.0 * lvl) * pr, 2.0,
                    _p_col(C, ar, ag, ab, 0.36 * (1.0 - pr)))
        _p_disc(C, mcx, mcy, mcr, _p_col(C, ar, ag, ab, 0.92))
        _p_wave(C, mcx, mcy, C.NSColor.whiteColor(), lvl, t, span=28.0)
    elif ph in ("thinking", "stopping"):
        _p_ring(C, mcx, mcy, mcr, 2.0, _p_col(C, 1, 1, 1, 0.16))
        a0 = (t * 250.0) % 360.0
        arc = C.NSBezierPath.bezierPath()
        arc.appendBezierPathWithArcWithCenter_radius_startAngle_endAngle_clockwise_(
            C.NSMakePoint(mcx, mcy), mcr - 3.0, a0, a0 + 100.0, False)
        arc.setLineWidth_(3.0)
        arc.setLineCapStyle_(1)
        acc.set()
        arc.stroke()
        _p_mic(C, mcx, mcy, _p_col(C, 1, 1, 1, 0.50), 0.84)
    elif ph == "speaking":
        _p_disc(C, mcx, mcy, mcr, _p_col(C, ar, ag, ab, 0.92))
        _p_ring(C, mcx, mcy, mcr + 2.0 + 2.0 * math.sin(t * 6.0), 2.0,
                _p_col(C, 1, 1, 1, 0.28))
        # JMAK5's own voice: the bars run off a synthetic envelope
        env = 0.35 + 0.55 * abs(math.sin(t * 5.2) * math.sin(t * 1.7 + 0.6))
        _p_wave(C, mcx, mcy, C.NSColor.whiteColor(), env, t, span=28.0)
    elif ph == "error":
        _p_disc(C, mcx, mcy, mcr, _p_col(C, ar, ag, ab, 0.20))
        _p_ring(C, mcx, mcy, mcr, 2.0, acc)
        _p_mic(C, mcx, mcy, acc)
    else:
        # idle: a slow breath so the control is alive but calm
        br = 0.5 + 0.5 * math.sin(t * 1.6)
        _p_ring(C, mcx, mcy, mcr + 1.0 + 2.5 * br, 1.6,
                _p_col(C, 1, 1, 1, 0.10 + 0.10 * br))
        _p_mic(C, mcx, mcy, _p_col(C, 1, 1, 1, 0.90))

    # =====================================================================
    # 3. the user's own words — on the bare glass, above the card
    # =====================================================================
    tr = _clip(_ST.get("transcript") or "", 150)
    if tr:
        _p_text(C, tr, g["text_x"], g["row_y"], g["row_w"], g["row_h"], 14.0,
                white if ph != "stopping" else _p_col(C, 1, 1, 1, 0.72),
                C.NSFontWeightMedium)
    else:
        _p_text(C, "Tap the mic and talk", g["text_x"], g["row_y"], g["row_w"],
                g["row_h"], 14.0, _p_col(C, 1, 1, 1, 0.40), C.NSFontWeightMedium)

    # =====================================================================
    # 4. inside the reply card
    # =====================================================================
    # leave the bottom strip of the card to the timing badge
    tx, ty, tw, th = g["text_x"], cy0 + 20.0, g["text_w"], ch - 30.0
    reply = _clip(_ST.get("reply") or "", 400)

    if ph in ("thinking", "stopping"):
        _p_text(C, "JMAK5.1 is thinking", tx, cy0 + ch - 44.0, tw - 30.0, 24.0, 13.5,
                _p_col(C, 1, 1, 1, 0.86), C.NSFontWeightMedium)
        _dots(C, tx + 118.0, cy0 + ch - 33.0, (1, 1, 1), t)
        sub = _clip(_ST.get("progress") or "", 70)
        if not sub:
            el = max(0.0, time.time() - float(_ST.get("since") or time.time()))
            sub = "%.0f s" % el if el >= 1.0 else "starting\u2026"
        _p_text(C, sub, tx, cy0 + 13.0, tw, 18.0, 11.0, _p_col(C, 1, 1, 1, 0.44))
    elif ph == "speaking":
        shown = reply or _clip(_ST.get("transcript") or "", 90)
        _p_wrap(C, shown, tx, ty, tw, th, 13.5, _p_col(C, 1, 1, 1, 0.95),
                C.NSFontWeightMedium)
    elif ph == "error":
        _p_wrap(C, _clip(_ST.get("error") or "something went wrong", 160),
                tx, ty, tw, th, 13.0, _p_col(C, 1, 0.80, 0.78, 0.95))
    elif reply:
        _p_wrap(C, reply, tx, ty, tw, th, 13.5, _p_col(C, 1, 1, 1, 0.93),
                C.NSFontWeightMedium)
    elif ph == "listening":
        _p_text(C, "Listening \u2014 tap the mic again to send", tx, mcy + 4.0, tw, 22.0,
                13.0, _p_col(C, 1, 1, 1, 0.66), C.NSFontWeightMedium)
        _p_text(C, "JMAK5.1 answers here, in this card", tx, mcy - 20.0, tw, 18.0,
                11.0, _p_col(C, 1, 1, 1, 0.34))
    else:
        _p_text(C, "JMAK5.1 answers here", tx, mcy + 4.0, tw, 22.0, 13.0,
                _p_col(C, 1, 1, 1, 0.52), C.NSFontWeightMedium)
        _p_text(C, "and reads it back out loud", tx, mcy - 20.0, tw, 18.0, 11.0,
                _p_col(C, 1, 1, 1, 0.32))

    # =====================================================================
    # 5. the two small buttons — dashboard + close
    # =====================================================================
    bx, by, br = g["dash_x"], g["dash_y"], g["btn_r"]
    _p_disc(C, bx, by, br, _p_col(C, 1, 1, 1, 0.085))
    _p_grid(C, bx, by, _p_col(C, 1, 1, 1, 0.72), 1.0)

    gx, gy = g["gear_x"], g["gear_y"]
    _p_disc(C, gx, gy, br, _p_col(C, 1, 1, 1, 0.085))
    _p_gear(C, gx, gy, _p_col(C, 1, 1, 1, 0.72), 0.92)

    cxx, ccy = g["close_x"], g["close_y"]
    _p_disc(C, cxx, ccy, br, _p_col(C, 1, 1, 1, 0.085))
    _p_x(C, cxx, ccy, _p_col(C, 1, 1, 1, 0.56), 1.0)

    # =====================================================================
    # 6. the timing badge (proof of responsiveness, bottom-right of the card)
    # =====================================================================
    if _cfg().get("show_latency", True) and _ST.get("hot_ms") is not None:
        bits = ["mic hot %.1f ms" % float(_ST["hot_ms"])]
        if _ST.get("stop_ms") is not None:
            bits.append("text %.0f ms" % float(_ST["stop_ms"]))
        if _ST.get("refine_ms") is not None:
            bits.append("refined %.1f s" % (float(_ST["refine_ms"]) / 1000.0))
        if _ST.get("first_ms") is not None:
            bits.append("answer %.1f s" % (float(_ST["first_ms"]) / 1000.0))
        _p_text(C, " \u00b7 ".join(bits), cx0 + cw - 300.0, cy0 + 4.0, 290.0, 12.0,
                8.5, _p_col(C, 1, 1, 1, 0.26), None, 1)


def _round_layer(layer, rad):
    """Give a layer the continuous-curve corner every Apple HUD uses."""
    try:
        layer.setCornerRadius_(float(rad))
    except Exception:
        pass
    try:
        layer.setCornerCurve_("continuous")     # kCACornerCurveContinuous
    except Exception:
        pass
    try:
        layer.setMasksToBounds_(True)
    except Exception:
        pass


def _rim_layer(layer, rad):
    """A hairline rim: the edge that makes glass read as a real surface."""
    try:
        import Quartz
        layer.setBorderWidth_(1.0)
        layer.setBorderColor_(
            Quartz.CGColorCreateGenericRGB(1.0, 1.0, 1.0, 0.10))
    except Exception:
        pass


def _build_panel():
    """Create the NSPanel once.  MUST run on the Cocoa main thread."""
    if _UI["panel"] is not None:
        return True
    try:
        import Cocoa
    except Exception as e:
        _UI["err"] = f"pyobjc AppKit missing: {e}"
        _ST["native"] = False
        return False
    try:
        cfg = _cfg()
        w = float(cfg["width"])
        h = float(cfg["height"])

        win = Cocoa.NSPanel.alloc().initWithContentRect_styleMask_backing_defer_(
            Cocoa.NSMakeRect(0, 0, w, h),
            Cocoa.NSWindowStyleMaskBorderless | Cocoa.NSWindowStyleMaskNonactivatingPanel,
            Cocoa.NSBackingStoreBuffered, False)
        win.setLevel_(Cocoa.NSStatusWindowLevel)
        win.setOpaque_(False)
        win.setBackgroundColor_(Cocoa.NSColor.clearColor())
        win.setHasShadow_(True)
        win.setHidesOnDeactivate_(False)
        win.setMovableByWindowBackground_(True)
        try:
            win.setBecomesKeyOnlyIfNeeded_(True)
        except Exception:
            pass
        try:
            win.setCollectionBehavior_(
                Cocoa.NSWindowCollectionBehaviorCanJoinAllSpaces
                | Cocoa.NSWindowCollectionBehaviorFullScreenAuxiliary
                | Cocoa.NSWindowCollectionBehaviorStationary)
        except Exception:
            pass

        # --- glass background -------------------------------------------
        # The silhouette is a rounded CARD with a *continuous* corner curve.
        # h/2 would be a capsule (a stadium/pill) — the earlier look — so the
        # radius is its own setting now, and the curve is the Apple squircle
        # (CALayer.cornerCurve = kCACornerCurveContinuous) rather than a plain
        # circular arc butted onto the straight edges.
        rad = float(cfg.get("radius") or PANEL_R)
        try:
            bg = Cocoa.NSVisualEffectView.alloc().initWithFrame_(
                Cocoa.NSMakeRect(0, 0, w, h))
            bg.setMaterial_(Cocoa.NSVisualEffectMaterialHUDWindow)
            bg.setBlendingMode_(Cocoa.NSVisualEffectBlendingModeBehindWindow)
            bg.setState_(Cocoa.NSVisualEffectStateActive)
            bg.setWantsLayer_(True)
            _round_layer(bg.layer(), rad)
            _rim_layer(bg.layer(), rad)
            win.setContentView_(bg)
            host = bg
        except Exception:
            host = Cocoa.NSView.alloc().initWithFrame_(Cocoa.NSMakeRect(0, 0, w, h))
            host.setWantsLayer_(True)
            host.layer().setBackgroundColor_(
                Cocoa.NSColor.colorWithCalibratedRed_green_blue_alpha_(
                    0.075, 0.085, 0.115, 0.94).CGColor())
            _round_layer(host.layer(), rad)
            _rim_layer(host.layer(), rad)
            win.setContentView_(host)

        # --- the one view that draws everything --------------------------
        # Every drawing helper lives at module level (plain Python functions).
        # A method on an NSObject subclass must follow pyobjc's selector rule
        # (one underscore per colon), otherwise calling it raises
        # BadPrototypeError — so the painters are NOT methods.
        class _SkyView(Cocoa.NSView):
            _w = w
            _h = h

            # a single click must land even while another app still has focus
            def acceptsFirstMouse_(self, event):
                return True

            def isFlipped(self):
                return False

            def tick_(self, _timer):
                _UI["tick"] += 1
                try:
                    self.setNeedsDisplay_(True)
                except Exception:
                    pass

            def mouseDown_(self, event):
                try:
                    p = self.convertPoint_fromView_(event.locationInWindow(), None)
                    what = hit_test(p.x, p.y, self._w, self._h)
                    if what == "close":          # the X in the top-right corner
                        hide()
                        return
                    if what == "dash":           # the four-tile dashboard button
                        open_dashboard()
                        return
                    if what == "gear":           # voice settings
                        open_settings()
                        return
                    on_click()
                except Exception as e:
                    _ST["error"] = f"{type(e).__name__}: {e}"
                    try:
                        self.setNeedsDisplay_(True)
                    except Exception:
                        pass

            def drawRect_(self, rect):
                try:
                    _paint(self, Cocoa, rect, self._w, self._h)
                except Exception as e:
                    _UI["err"] = f"draw: {type(e).__name__}: {e}"

        view = _SkyView.alloc().initWithFrame_(Cocoa.NSMakeRect(0, 0, w, h))
        try:
            view.setWantsLayer_(True)
        except Exception:
            pass
        host.addSubview_(view)
        _UI["panel"] = win
        _UI["view"] = view
        _ST["native"] = True
        return True
    except Exception as e:
        _UI["err"] = f"panel: {type(e).__name__}: {e}"
        _ST["native"] = False
        return False


def _place(win) -> None:
    """Bottom-centre of the screen the user is working on."""
    try:
        import Cocoa
        cfg = _cfg()
        w = float(cfg["width"])
        h = float(cfg["height"])
        scr = Cocoa.NSScreen.mainScreen() or Cocoa.NSScreen.screens()[0]
        f = scr.visibleFrame()
        x = f.origin.x + (f.size.width - w) / 2.0
        y = f.origin.y + float(cfg.get("margin_bottom", MARGIN_BOTTOM))
        win.setFrame_display_(Cocoa.NSMakeRect(x, y, w, h), True)
    except Exception as e:
        _UI["err"] = f"place: {type(e).__name__}: {e}"


# ---------------------------------------------------------------------------
# the Voice settings window — opened by the gear in the bar
# ---------------------------------------------------------------------------
#: control references of the open window (None when it is closed)
_SET = {"panel": None, "ctrl": None, "fields": {}, "monitor": None,
        "capturing": False, "err": ""}
#: the `say -v ?` list is slow (~180 ms) — read it once
_VOICES = {"at": 0.0, "list": []}


def voice_list() -> list:
    """Installed macOS voices as ``[(name, locale), ...]``, English first."""
    now = time.time()
    if _VOICES["list"] and now - float(_VOICES["at"]) < 300.0:
        return list(_VOICES["list"])
    out = []
    try:
        txt = subprocess.run(["/usr/bin/say", "-v", "?"], capture_output=True,
                             text=True, timeout=12).stdout or ""
        for line in txt.splitlines():
            m = re.match(r"^(.+?)\s{2,}([a-z]{2}_[A-Z]{2})\s+#", line)
            if not m:
                continue
            name = m.group(1).strip()
            loc = m.group(2)
            # the novelty voices (Bells, Boing, Whisper…) are not speech
            if loc.startswith("en") and name.split(" ")[0] in (
                    "Bells", "Boing", "Bubbles", "Cellos", "Good", "Bad", "Bahh",
                    "Jester", "Organ", "Superstar", "Trinoids", "Wobble",
                    "Albert", "Fred", "Junior", "Kathy", "Ralph", "Grandma",
                    "Grandpa", "Rocko", "Sandy", "Shelley", "Flo", "Eddy", "Reed"):
                continue
            out.append((name, loc))
    except Exception:
        pass
    out.sort(key=lambda t: (0 if t[1].startswith("en") else 1, t[0]))
    _VOICES["list"] = out
    _VOICES["at"] = time.time()
    return list(out)


def settings_state() -> dict:
    """Everything the settings window shows, as plain data (HTTP + tests)."""
    c = _cfg()
    return {
        "stt_engine": c.get("stt_engine", "hybrid"),
        "stt_accent": c.get("stt_accent", "auto"),
        "stt_model": c.get("stt_model", "whisper-large-v3"),
        "stt_refine": bool(c.get("stt_refine", True)),
        "stt_punctuation": bool(c.get("stt_punctuation", True)),
        "on_device": c.get("on_device", "auto"),
        "tts_voice": c.get("tts_voice", ""),
        "tts_rate": float(c.get("tts_rate", 1.0) or 1.0),
        "auto_speak": bool(c.get("auto_speak", True)),
        "hotkey": c.get("hotkey", DEFAULT_HOTKEY),
        "hotkey_mode": c.get("hotkey_mode", "toggle"),
        "whisper_ready": whisper_ready(),
        "whisper_provider": (whisper_cfgs()[0]["provider"] if whisper_cfgs() else ""),
        "hotkey_ok": bool(_HOTKEY.get("ok")),
        "hotkey_error": _HOTKEY.get("error", ""),
        "language": _accent_locale(),
        "layout": c.get("layout", LAYOUT_VERSION),
    }


def open_settings() -> dict:
    """Show the Voice settings window (STT · TTS · hotkey)."""
    r = {"ok": False}
    box = {}

    def _do():
        try:
            box["r"] = _build_settings()
        except Exception as e:
            _SET["err"] = f"{type(e).__name__}: {e}"
            box["r"] = {"ok": False, "error": _SET["err"]}
    if _main(_do) and "r" not in box:
        box["r"] = {"ok": True, "native": True, "error": ""}
    return box.get("r", {"ok": False, "error": _UI.get("err") or "could not open the settings window"})


def close_settings() -> dict:
    p = _SET.get("panel")
    if p is None:
        return {"ok": True, "open": False}
    try:
        _stop_capture()
        p.orderOut_(None)
    except Exception:
        pass
    return {"ok": True, "open": False}


def _stop_capture() -> None:
    m = _SET.get("monitor")
    _SET["monitor"] = None
    _SET["capturing"] = False
    if m is not None:
        try:
            import Cocoa
            Cocoa.NSEvent.removeMonitor_(m)
        except Exception:
            pass


def _build_settings():
    """Create (or re-focus) the settings window.  MUST be on the main thread."""
    import Cocoa

    if _SET.get("panel") is not None:
        try:
            _sync_settings()
            _SET["panel"].makeKeyAndOrderFront_(None)
            Cocoa.NSApplication.sharedApplication().activateIgnoringOtherApps_(True)
            return {"ok": True, "native": True, "reused": True}
        except Exception as e:
            _SET["err"] = f"{type(e).__name__}: {e}"
            return {"ok": False, "error": _SET["err"]}

    W, H = 540.0, 596.0
    st = settings_state()
    _SET["ctrl"] = _ctrl()

    win = Cocoa.NSPanel.alloc().initWithContentRect_styleMask_backing_defer_(
        Cocoa.NSMakeRect(0, 0, W, H),
        Cocoa.NSWindowStyleMaskTitled | Cocoa.NSWindowStyleMaskClosable,
        Cocoa.NSBackingStoreBuffered, False)
    win.setTitle_("Sky voice — settings")
    win.setLevel_(Cocoa.NSFloatingWindowLevel)
    win.setReleasedWhenClosed_(False)
    try:
        win.setAppearance_(Cocoa.NSAppearance.appearanceNamed_("NSAppearanceNameDarkAqua"))
    except Exception:
        pass
    try:
        win.setBackgroundColor_(Cocoa.NSColor.colorWithCalibratedRed_green_blue_alpha_(
            0.086, 0.094, 0.118, 1.0))
    except Exception:
        pass
    win.center()
    root = win.contentView()

    SECT = Cocoa.NSFont.systemFontOfSize_weight_(11.0, Cocoa.NSFontWeightBold)
    LBL = Cocoa.NSFont.systemFontOfSize_(12.5)
    HINT = Cocoa.NSFont.systemFontOfSize_(11.0)
    col_sec = Cocoa.NSColor.colorWithCalibratedRed_green_blue_alpha_(0.55, 0.72, 1.0, 1.0)
    col_txt = Cocoa.NSColor.colorWithCalibratedWhite_alpha_(0.92, 1.0)
    col_dim = Cocoa.NSColor.colorWithCalibratedWhite_alpha_(0.62, 1.0)
    col_warn = Cocoa.NSColor.colorWithCalibratedRed_green_blue_alpha_(1.0, 0.66, 0.52, 1.0)

    def lab(text, x, y, w=200.0, h=18.0, font=None, color=None):
        f = Cocoa.NSTextField.labelWithString_(text)
        f.setFrame_(Cocoa.NSMakeRect(x, y, w, h))
        try:
            f.setFont_(font or LBL)
        except Exception:
            pass
        try:
            f.setTextColor_(color or col_txt)
        except Exception:
            pass
        try:
            f.setDrawsBackground_(False)
        except Exception:
            pass
        root.addSubview_(f)
        return f

    def section(text, y):
        lab(text.upper(), 22.0, y, W - 44.0, 16.0, SECT, col_sec)
        line = Cocoa.NSBox.alloc().initWithFrame_(Cocoa.NSMakeRect(22.0, y - 6.0, W - 44.0, 1.0))
        try:
            line.setBoxType_(Cocoa.NSBoxSeparator)
        except Exception:
            pass
        try:
            root.addSubview_(line)
        except Exception:
            pass

    def popup(x, y, w, items, selected, action):
        p = Cocoa.NSPopUpButton.alloc().initWithFrame_pullsDown_(
            Cocoa.NSMakeRect(x, y, w, 26.0), False)
        p.addItemsWithTitles_(items)
        if selected in items:
            p.selectItemWithTitle_(selected)
        p.setTarget_(_SET["ctrl"])
        p.setAction_(action)
        root.addSubview_(p)
        return p

    def check(x, y, w, title, on, action):
        b = Cocoa.NSButton.alloc().initWithFrame_(Cocoa.NSMakeRect(x, y, w, 22.0))
        try:
            b.setButtonType_(getattr(Cocoa, "NSButtonTypeSwitch", 3))
        except Exception:
            pass
        b.setTitle_(title)
        try:
            b.setFont_(LBL)
        except Exception:
            pass
        b.setState_(1 if on else 0)
        b.setTarget_(_SET["ctrl"])
        b.setAction_(action)
        root.addSubview_(b)
        return b

    fields = {}

    # ---------------- voice to text --------------------------------------
    y = H - 44.0
    section("Voice to text", y)
    y -= 40.0
    lab("Engine", 24.0, y)
    fields["stt_engine"] = popup(140.0, y - 4.0, 376.0, [
        "Hybrid — Apple live + Whisper accurate",
        "Apple Speech only (fast, offline)",
        "Whisper only (most accurate)",
    ], {
        "hybrid": "Hybrid — Apple live + Whisper accurate",
        "apple": "Apple Speech only (fast, offline)",
        "whisper": "Whisper only (most accurate)",
    }.get(st["stt_engine"], "Hybrid — Apple live + Whisper accurate"), "onChange:")

    y -= 36.0
    lab("Accent", 24.0, y)
    fields["stt_accent"] = popup(140.0, y - 4.0, 376.0,
                                  [ACCENT_LABELS.get(a, a) for a in ACCENTS],
                                  ACCENT_LABELS.get(st["stt_accent"], ACCENT_LABELS["auto"]),
                                  "onChange:")

    y -= 36.0
    lab("Whisper model", 24.0, y)
    fields["stt_model"] = popup(140.0, y - 4.0, 376.0, list(WHISPER_MODELS),
                                st["stt_model"] if st["stt_model"] in WHISPER_MODELS
                                else WHISPER_MODELS[0], "onChange:")

    y -= 34.0
    fields["stt_refine"] = check(140.0, y, 376.0,
                                 "Let Whisper write the sentence (much better with accents)",
                                 st["stt_refine"], "onChange:")
    y -= 28.0
    fields["stt_punctuation"] = check(140.0, y, 376.0, "Add punctuation",
                                       st["stt_punctuation"], "onChange:")
    y -= 28.0
    fields["on_device"] = check(140.0, y, 376.0,
                                 "On-device recognition only (faster, less accurate)",
                                 st["on_device"] == "always", "onChange:")
    y -= 24.0
    hint = ("Whisper key: " + (st["whisper_provider"] or "none configured")
            ) if st["whisper_ready"] else "No OpenAI/Groq key — add one in Settings ▸ Keys to enable Whisper"
    lab(hint, 140.0, y, 376.0, 16.0, HINT, col_dim if st["whisper_ready"] else col_warn)

    # ---------------- text to voice ---------------------------------------
    y -= 36.0
    section("Text to voice", y)
    y -= 40.0
    voices = voice_list()
    v_items = ["System default"] + ["%s  (%s)" % (n, l) for n, l in voices]
    cur_voice = st["tts_voice"]
    cur_sel = "System default"
    for n, l in voices:
        if n == cur_voice:
            cur_sel = "%s  (%s)" % (n, l)
    lab("Voice", 24.0, y)
    fields["tts_voice"] = popup(140.0, y - 4.0, 376.0, v_items, cur_sel, "onChange:")
    fields["_voices"] = voices

    y -= 38.0
    lab("Rate", 24.0, y)
    sl = Cocoa.NSSlider.alloc().initWithFrame_(Cocoa.NSMakeRect(140.0, y - 2.0, 300.0, 22.0))
    sl.setMinValue_(0.5)
    sl.setMaxValue_(2.0)
    sl.setDoubleValue_(float(st["tts_rate"]))
    try:
        sl.setContinuous_(True)
    except Exception:
        pass
    sl.setTarget_(_SET["ctrl"])
    sl.setAction_("onRate:")
    root.addSubview_(sl)
    fields["tts_rate"] = sl
    fields["rate_lbl"] = lab("%.2fx" % float(st["tts_rate"]), 448.0, y, 70.0, 18.0, LBL, col_txt)

    y -= 30.0
    fields["auto_speak"] = check(140.0, y, 220.0, "Speak the answer",
                                  st["auto_speak"], "onChange:")
    pv = Cocoa.NSButton.alloc().initWithFrame_(Cocoa.NSMakeRect(370.0, y - 2.0, 146.0, 26.0))
    pv.setTitle_("Preview voice")
    pv.setBezelStyle_(getattr(Cocoa, "NSBezelStyleRounded", 1))
    pv.setTarget_(_SET["ctrl"])
    pv.setAction_("onPreview:")
    root.addSubview_(pv)

    # ---------------- hotkey ----------------------------------------------
    y -= 40.0
    section("Hotkey", y)
    y -= 40.0
    lab("Mode", 24.0, y)
    fields["hotkey_mode"] = popup(140.0, y - 4.0, 376.0, [
        "Tap to toggle — tap once to talk, again to send",
        "Hold to talk — hold the key while you speak",
    ], ("Hold to talk — hold the key while you speak"
        if st["hotkey_mode"] == "hold" else
        "Tap to toggle — tap once to talk, again to send"), "onChange:")

    y -= 38.0
    lab("Key", 24.0, y)
    fields["hotkey_lbl"] = lab(_pretty_hotkey(st["hotkey"]), 140.0, y, 240.0, 20.0, LBL, col_txt)
    cap = Cocoa.NSButton.alloc().initWithFrame_(Cocoa.NSMakeRect(386.0, y - 4.0, 130.0, 26.0))
    cap.setTitle_("Capture key…")
    cap.setBezelStyle_(getattr(Cocoa, "NSBezelStyleRounded", 1))
    cap.setTarget_(_SET["ctrl"])
    cap.setAction_("onCapture:")
    root.addSubview_(cap)
    fields["capture_btn"] = cap

    y -= 26.0
    fields["status"] = lab("", 140.0, y, 376.0, 17.0, HINT, col_dim)

    # ---------------- close ------------------------------------------------
    cb = Cocoa.NSButton.alloc().initWithFrame_(Cocoa.NSMakeRect(W - 130.0, 20.0, 108.0, 30.0))
    cb.setTitle_("Close")
    cb.setBezelStyle_(getattr(Cocoa, "NSBezelStyleRounded", 1))
    try:
        cb.setKeyEquivalent_("\r")
    except Exception:
        pass
    cb.setTarget_(_SET["ctrl"])
    cb.setAction_("onClose:")
    root.addSubview_(cb)

    _SET["fields"] = fields
    _SET["panel"] = win
    _refresh_status()
    win.makeKeyAndOrderFront_(None)
    try:
        Cocoa.NSApplication.sharedApplication().activateIgnoringOtherApps_(True)
    except Exception:
        pass
    _ST["settings_open"] = True
    return {"ok": True, "native": True, "reused": False, "size": [W, H]}


def _pretty_hotkey(spec: str) -> str:
    try:
        import ptt
        return ptt.pretty_key_spec(spec or "")
    except Exception:
        return str(spec or "")


def _refresh_status() -> None:
    f = (_SET.get("fields") or {}).get("status")
    if f is None:
        return
    try:
        ok = bool(_HOTKEY.get("ok"))
        err = str(_HOTKEY.get("error") or "")
        if _SET.get("capturing"):
            f.setStringValue_("Press the key combination now… (Esc cancels)")
            try:
                f.setTextColor_(Cocoa_warn())
            except Exception:
                pass
            return
        if ok:
            f.setStringValue_("Active — %s" % _pretty_hotkey(_HOTKEY.get("spec") or _cfg().get("hotkey") or ""))
        else:
            f.setStringValue_("Not registered: " + (err or "no permission"))
    except Exception:
        pass


def Cocoa_warn():
    import Cocoa
    return Cocoa.NSColor.colorWithCalibratedRed_green_blue_alpha_(1.0, 0.66, 0.52, 1.0)


def _sync_settings() -> None:
    """Re-read the config into the open window (after an external change)."""
    f = _SET.get("fields") or {}
    st = settings_state()
    try:
        f["stt_refine"].setState_(1 if st["stt_refine"] else 0)
        f["stt_punctuation"].setState_(1 if st["stt_punctuation"] else 0)
        f["on_device"].setState_(1 if st["on_device"] == "always" else 0)
        f["auto_speak"].setState_(1 if st["auto_speak"] else 0)
        f["tts_rate"].setDoubleValue_(float(st["tts_rate"]))
        f["rate_lbl"].setStringValue_("%.2fx" % float(st["tts_rate"]))
        f["hotkey_lbl"].setStringValue_(_pretty_hotkey(st["hotkey"]))
    except Exception:
        pass
    _refresh_status()


def capture_hotkey_result(spec: str) -> dict:
    """A captured key combination was pressed in the settings window."""
    try:
        import ptt
        norm = ptt.normalize_key_spec(spec)
    except Exception:
        norm = ""
    if not norm:
        return {"ok": False, "error": "that key cannot be used as a global shortcut"}
    r = set_settings({"hotkey": norm})
    f = (_SET.get("fields") or {}).get("hotkey_lbl")
    if f is not None:
        try:
            f.setStringValue_(_pretty_hotkey(norm))
        except Exception:
            pass
    _refresh_status()
    return {"ok": bool(r.get("settings", {}).get("hotkey") == norm), "hotkey": norm,
            "hotkey_ok": bool(_HOTKEY.get("ok")), "error": _HOTKEY.get("error", "")}


# --- the controls' target ------------------------------------------------
_CTRL = {"obj": None}
_ENGINES = ["hybrid", "apple", "whisper"]
_MOD_KEYS = {55, 54, 56, 60, 58, 61, 59, 62}


def _ctrl():
    """One NSObject target for every control in the window (selectors!)."""
    if _CTRL["obj"] is not None:
        return _CTRL["obj"]
    import Cocoa

    class _SkySettingsCtrl(Cocoa.NSObject):
        def onChange_(self, sender):
            try:
                _apply_from_ui()
            except Exception as e:
                _SET["err"] = f"{type(e).__name__}: {e}"

        def onRate_(self, sender):
            try:
                v = round(float(sender.doubleValue()), 2)
                f = (_SET.get("fields") or {}).get("rate_lbl")
                if f is not None:
                    f.setStringValue_("%.2fx" % v)
                set_settings({"tts_rate": v})
            except Exception:
                pass

        def onPreview_(self, sender):
            _preview_tts()

        def onCapture_(self, sender):
            _start_capture()

        def onClose_(self, sender):
            close_settings()
            _ST["settings_open"] = False

    _CTRL["obj"] = _SkySettingsCtrl.alloc().init()
    return _CTRL["obj"]


def _apply_from_ui() -> dict:
    """Read every control and save it (one config write per change)."""
    f = _SET.get("fields") or {}
    if not f:
        return {}
    out = {}
    for key, table in (("stt_engine", _ENGINES), ("stt_accent", ACCENTS),
                       ("stt_model", WHISPER_MODELS)):
        try:
            i = int(f[key].indexOfSelectedItem())
            if 0 <= i < len(table):
                out[key] = table[i]
        except Exception:
            pass
    try:
        out["stt_refine"] = bool(f["stt_refine"].state())
        out["stt_punctuation"] = bool(f["stt_punctuation"].state())
        out["on_device"] = "always" if f["on_device"].state() else "auto"
        out["auto_speak"] = bool(f["auto_speak"].state())
    except Exception:
        pass
    try:
        i = int(f["tts_voice"].indexOfSelectedItem())
        voices = f.get("_voices") or []
        out["tts_voice"] = "" if i <= 0 else voices[i - 1][0]
    except Exception:
        pass
    try:
        out["tts_rate"] = round(float(f["tts_rate"].doubleValue()), 2)
    except Exception:
        pass
    try:
        i = int(f["hotkey_mode"].indexOfSelectedItem())
        out["hotkey_mode"] = "hold" if i == 1 else "toggle"
    except Exception:
        pass
    return set_settings(out)


def _preview_tts() -> dict:
    """Say one sentence with the current voice + rate (the preview button)."""
    sentence = "This is how JMAK5.1 will sound when it answers you."
    try:
        _shut_up()
        argv = _Tts()._args() + [sentence]
        p = subprocess.Popen(argv)
        _SPEAK["proc"] = p
        return {"ok": True, "argv": argv[:-1]}
    except Exception as e:
        return {"ok": False, "error": f"{type(e).__name__}: {e}"}


def _start_capture() -> dict:
    """Arm the key monitor: the next combination becomes the hotkey."""
    import Cocoa
    if _SET.get("capturing"):
        _stop_capture()
        _refresh_status()
        return {"ok": True, "capturing": False}
    try:
        mon = Cocoa.NSEvent.addLocalMonitorForEventsMatchingMask_handler_(
            getattr(Cocoa, "NSEventMaskKeyDown", 1 << 10), _capture_handler)
        _SET["monitor"] = mon
        _SET["capturing"] = True
    except Exception as e:
        _SET["capturing"] = False
        _SET["err"] = f"{type(e).__name__}: {e}"
        return {"ok": False, "error": _SET["err"]}
    _refresh_status()
    return {"ok": True, "capturing": True}


def _capture_handler(event):
    """One keyDown while capturing: build the spec, save it, stop listening."""
    import Cocoa
    try:
        kc = int(event.keyCode())
        if kc == 53:                                   # Esc cancels
            _stop_capture()
            _refresh_status()
            return None
        if kc in _MOD_KEYS:                            # a bare modifier
            return None
        fl = int(event.modifierFlags())
        mods = []
        if fl & int(getattr(Cocoa, "NSEventModifierFlagControl", 1 << 18)):
            mods.append("ctrl")
        if fl & int(getattr(Cocoa, "NSEventModifierFlagOption", 1 << 19)):
            mods.append("alt")
        if fl & int(getattr(Cocoa, "NSEventModifierFlagShift", 1 << 17)):
            mods.append("shift")
        if fl & int(getattr(Cocoa, "NSEventModifierFlagCommand", 1 << 20)):
            mods.append("cmd")
        key = ""
        try:
            import ptt
            key = ptt._MAC_VK.get(kc, "") or ""
        except Exception:
            key = ""
        if not key:
            return None
        # a bare letter would hijack typing everywhere: require a modifier,
        # unless it is a function key
        if not mods and not re.match(r"^f\d+$", key):
            try:
                f = (_SET.get("fields") or {}).get("status")
                if f is not None:
                    f.setStringValue_("Add a modifier (⌘ ⌥ ⌃ ⇧) — or use a function key")
            except Exception:
                pass
            return None
        _stop_capture()
        capture_hotkey_result("+".join(mods + [key]))
        _refresh_status()
    except Exception as e:
        _SET["err"] = f"{type(e).__name__}: {e}"
        _stop_capture()
    return None


# ---------------------------------------------------------------------------
# public control (called from the HTTP routes, the hotkey and the click)
# ---------------------------------------------------------------------------
def show() -> dict:
    """Show the bar.  Warms the microphone in the background."""
    if not _cfg().get("enabled", True):
        return {"ok": False, "error": "the Sky voice bar is turned off in its settings"}
    done = threading.Event()
    out = {"ok": False}

    def _do():
        try:
            ok = _build_panel()
            win = _UI["panel"]
            if win is not None:
                _place(win)
                win.orderFrontRegardless()
                try:
                    win.invalidateShadow()
                except Exception:
                    pass
                _ST["visible"] = True
                out["ok"] = True
                out["native"] = True
                try:
                    _UI["view"].setNeedsDisplay_(True)
                except Exception:
                    pass
        except Exception as e:
            _UI["err"] = f"{type(e).__name__}: {e}"
        finally:
            done.set()

    if not _main(_do):
        return {"ok": False, "native": False, "error": _UI["err"]}
    done.wait(3.0)
    if out.get("ok"):
        _set_phase("idle")
        _anim(False)
        if _cfg().get("keep_warm", True):
            threading.Thread(target=_arm_quiet, daemon=True, name="sky-warm").start()
    return {"ok": bool(out.get("ok")), "visible": bool(_ST["visible"]),
            "native": bool(_UI["panel"] is not None),
            "error": _UI["err"], "phase": _ST["phase"]}


def hide() -> dict:
    if _ST["phase"] in ("listening", "stopping", "thinking", "speaking"):
        interrupt()
    # never block the click / the HTTP thread while the audio engine stops
    threading.Thread(target=_disarm_quiet, daemon=True, name="sky-disarm").start()

    def _do():
        win = _UI["panel"]
        if win is not None:
            win.orderOut_(None)

    _main(_do)
    _ST["visible"] = False
    _ST["level"] = 0.0
    _anim(False)                 # stops the timer: no repaint while hidden
    return {"ok": True, "visible": False}


def toggle() -> dict:
    if _ST["visible"]:
        return hide()
    return show()


def _raise_main_window() -> bool:
    """Bring JMAK5's own window to the front (same process, same NSApp)."""
    import Cocoa
    app = Cocoa.NSApplication.sharedApplication()
    best = None
    for w in (app.windows() or []):
        try:
            t = str(w.title() or "")
        except Exception:
            t = ""
        if "JMAK5" in t or "AI Agent Automation" in t:
            best = w
            break
    if best is None:
        return False
    try:
        best.deminiaturize_(None)
    except Exception:
        pass
    try:
        best.makeKeyAndOrderFront_(None)
    except Exception:
        pass
    try:
        app.activateIgnoringOtherApps_(True)
    except Exception:
        pass
    return True


def open_dashboard() -> dict:
    """The four-tile button: bring the main JMAK5 UI up (never fails silently).

    Three ways, in order of quality:
      1. ``open_ui`` in the boot context (the app hands us its own window);
      2. the window itself — this module runs *in* the app's process, so the
         WKWebView window is right there in NSApp.windows();
      3. a browser tab on the local URL as a last resort.
    """
    errs = []
    fn = _CONTEXT.get("open_ui")
    if callable(fn):
        try:
            r = fn()
            if r is not False:
                return {"ok": True, "via": "open_ui"}
        except Exception as e:
            errs.append(f"open_ui: {type(e).__name__}: {e}")
    try:
        got = {"ok": False}

        def _do():
            got["ok"] = _raise_main_window()
        if _main(_do):
            for _ in range(40):
                if got["ok"]:
                    break
                _wait_event(threading.Event(), 0.02)
        if got["ok"]:
            return {"ok": True, "via": "nsapp-window"}
    except Exception as e:
        errs.append(f"window: {type(e).__name__}: {e}")
    port = _CONTEXT.get("port")
    url = ("http://127.0.0.1:%s/" % port) if port else "http://127.0.0.1:8791/"
    try:
        subprocess.Popen(["/usr/bin/open", url])
        return {"ok": True, "via": "url", "url": url, "errors": errs}
    except Exception as e:
        errs.append(f"open: {type(e).__name__}: {e}")
    return {"ok": False, "error": "; ".join(errs) or "could not open the dashboard"}


def state() -> dict:
    with _LOCK:
        d = dict(_ST)
    d["ok"] = True
    d["hot"] = bool(_HOT is not None and _HOT.is_hot())
    d["settings"] = _cfg()
    d["hotkey"] = dict(_HOTKEY)
    d["ui_error"] = _UI["err"]
    d["settings_open"] = bool(_SET.get("panel") is not None
                              and _SET["panel"].isVisible())
    d["voice"] = settings_state()
    d["frame"] = None
    try:
        win = _UI["panel"]
        if win is not None:
            f = win.frame()
            d["frame"] = {"x": f.origin.x, "y": f.origin.y,
                          "w": f.size.width, "h": f.size.height}
            d["level"] = int(win.level())
            d["visible"] = bool(win.isVisible())
    except Exception:
        pass
    return d


# ---------------------------------------------------------------------------
# global hotkey (same Quartz tap the rest of JMAK5 uses)
# ---------------------------------------------------------------------------
def _hk_mode() -> str:
    return "hold" if str(_cfg().get("hotkey_mode") or "toggle").lower() == "hold" else "toggle"


def hk_down() -> dict:
    """The hotkey went down.  Tap mode: show/hide the bar.  Hold mode: talk.

    Hold-to-talk is the same keep-warm microphone the mic button uses, so a
    held key is listening in the same frame (measured 1.4 ms) — the bar only
    appears if it was hidden.
    """
    if _hk_mode() != "hold":
        return toggle()
    if not _ST.get("visible"):
        show()
    if _ST["phase"] in ("idle", "error", "speaking"):
        return listen_start()          # it interrupts speech on its own
    return {"ok": True, "already": _ST["phase"]}


def hk_up() -> dict:
    """The hotkey came back up: in hold mode that ends the sentence."""
    if _hk_mode() != "hold":
        return {"ok": True, "noop": True}
    if _ST["phase"] == "listening":
        return listen_stop()
    return {"ok": True, "noop": True, "phase": _ST["phase"]}


def install_hotkey(spec: str = "") -> dict:
    spec = (spec or _cfg().get("hotkey") or DEFAULT_HOTKEY).strip()
    if not spec:
        return {"ok": False, "error": "no hotkey configured"}
    old = _HOTKEY.get("obj")
    if old is not None:
        try:
            # the callbacks follow the mode, so switching tap <-> hold is live
            old.on_down = lambda: _main(hk_down)
            old.on_up = lambda: _main(hk_up)
            if old.spec == spec:
                return {"ok": bool(_HOTKEY.get("ok")), "hotkey": spec, "reused": True,
                        "mode": _hk_mode(), "error": _HOTKEY.get("error", "")}
            old.set_spec(spec)
            _HOTKEY["spec"] = spec
            return {"ok": bool(_HOTKEY.get("ok")), "hotkey": spec, "reused": True,
                    "mode": _hk_mode(), "error": _HOTKEY.get("error", "")}
        except Exception:
            pass
    try:
        import ptt
        hk = ptt.GlobalHotkey(spec, on_down=lambda: _main(hk_down),
                              on_up=lambda: _main(hk_up))
        started = hk.start()
        alive = False
        try:
            alive = bool(hk._thread and hk._thread.is_alive())
        except Exception:
            pass
        _HOTKEY.update({"obj": hk, "spec": spec, "ok": bool(started)})
        if started:
            _HOTKEY["error"] = ""
            return {"ok": True, "hotkey": spec, "mode": _hk_mode(),
                    "backend": getattr(hk, "_backend", "") or ""}
        _HOTKEY["error"] = (hk.reason or "grant Accessibility permission to JMAK5 "
                            "(System Settings ▸ Privacy & Security ▸ Accessibility)")
        return {"ok": False, "hotkey": spec, "registered": alive,
                "error": _HOTKEY["error"]}
    except Exception as e:
        _HOTKEY["error"] = f"{type(e).__name__}: {e}"
        return {"ok": False, "error": _HOTKEY["error"]}


# ---------------------------------------------------------------------------
# boot hooks
# ---------------------------------------------------------------------------
def boot(context: dict):
    _CONTEXT.update(context or {})
    return "sky voice bar ready"


def start_background(context: dict) -> str:
    _CONTEXT.update(context or {})
    cfg = _cfg()
    if not cfg.get("enabled", True):
        return "turned off in settings"
    # pay the ~200 ms SFSpeechRecognizer initialisation now, not on the click
    def _prewarm():
        try:
            import ptt
            ptt.apple_speech_available(_mic_lang(), request=False)
        except Exception:
            pass
    threading.Thread(target=_prewarm, daemon=True, name="sky-prewarm").start()
    r = install_hotkey(cfg.get("hotkey") or DEFAULT_HOTKEY)
    return ("hotkey " + (cfg.get("hotkey") or DEFAULT_HOTKEY)) if r.get("ok") \
        else ("hotkey not registered: " + str(r.get("error", ""))[:80])


def shutdown() -> str:
    try:
        interrupt()
    except Exception:
        pass
    _disarm_quiet()
    hk = _HOTKEY.get("obj")
    if hk is not None:
        try:
            hk.stop()
        except Exception:
            pass
        _HOTKEY["obj"] = None
    return "sky voice bar stopped"


# ---------------------------------------------------------------------------
# HTTP routes  →  /api/j4/sky*
# ---------------------------------------------------------------------------
def get_state(qs):
    return state()


def post_show(body):
    return show()


def post_hide(body):
    return hide()


def post_toggle(body):
    return toggle()


def post_listen(body):
    b = body or {}
    if "on" in b and not b.get("on"):
        return listen_stop()
    return listen_start()


def post_stop(body):
    return listen_stop()


def post_interrupt(body):
    return interrupt()


def post_click(body):
    return on_click()


def post_settings(body):
    return set_settings(body or {})


def post_hotkey(body):
    return install_hotkey((body or {}).get("hotkey", ""))


def post_dashboard(body):
    return open_dashboard()


def get_voice(qs):
    """GET /api/j4/sky/voice — everything the settings window shows."""
    return {"ok": True, "voice": settings_state(), "voices": voice_list()}


def post_window(body):
    return open_settings()


def post_window_close(body):
    return close_settings()


GET = {
    "sky": get_state,
    "sky/voice": get_voice,
}
POST = {
    "sky/show": post_show,
    "sky/hide": post_hide,
    "sky/toggle": post_toggle,
    "sky/listen": post_listen,
    "sky/stop": post_stop,
    "sky/click": post_click,
    "sky/interrupt": post_interrupt,
    "sky/settings": post_settings,
    "sky/window": post_window,
    "sky/window/close": post_window_close,
    "sky/hotkey": post_hotkey,
    "sky/dashboard": post_dashboard,
}


# ---------------------------------------------------------------------------
# self-test:  python3 -m j4.skyvoice          (headless state machine)
#              python3 -m j4.skyvoice --demo   (real panel for 8 s + png)
# ---------------------------------------------------------------------------
def _selftest() -> int:
    ok = True

    def chk(name, cond, extra=""):
        nonlocal ok
        print(f"  [{'PASS' if cond else 'FAIL'}] {name} {extra}")
        ok = ok and bool(cond)

    print("skyvoice self-test")
    ns = {"seen": []}
    _CONTEXT["run_agent"] = lambda text, agent="": (ns["seen"].append(text) or (True, "run ok: " + text))
    _CONTEXT["cancel_run"] = lambda: None
    chk("routes", "sky" in GET and "sky/show" in POST and "sky/click" in POST)
    chk("settings load", isinstance(settings(), dict), str(settings()))
    r = set_settings({"auto_speak": False})
    chk("settings save", r.get("ok") and settings()["auto_speak"] is False)
    set_settings({"auto_speak": True})
    chk("initial phase idle", state()["phase"] == "idle")
    # a headless run has no NSApp: the panel is built inline and never enters
    # the screen — hide() must still always answer truthfully
    sh = show()
    chk("show() answers", "ok" in sh and "native" in sh, json.dumps(sh)[:160])
    chk("hide() answers", hide().get("visible") is False)
    set_settings({"auto_speak": False})
    _set_phase("idle", transcript="")
    # drive the state machine without a mic: fake a warm session
    class _Fake:
        is_hot = staticmethod(lambda: True)
        def begin(self): return True, ""
        def end(self, timeout=2.0): return "hello agent"
        def cancel(self): pass
    globals()["_HOT"] = _Fake()
    chk("listen_start", listen_start().get("ok"), json.dumps({k: _ST[k] for k in ("hot_ms", "paint_ms")}))
    chk("phase listening", state()["phase"] == "listening")
    chk("listen_stop", listen_stop().get("ok"))
    time.sleep(1.2)
    chk("text reached the agent", ns["seen"] and ns["seen"][0] == "hello agent", str(ns["seen"]))
    chk("reply shown", bool(state()["reply"]), state()["reply"])
    chk("back to idle", state()["phase"] == "idle", state()["phase"])
    chk("interrupt", interrupt().get("ok") and state()["phase"] == "idle")
    globals()["_HOT"] = None

    # --- the streaming path: text + speech *before* the run finishes ------
    chk("dashboard route", "sky/dashboard" in POST)
    set_settings({"auto_speak": False})          # never make noise in a test
    _set_phase("thinking")
    _RUN.update({"active": True, "t0": time.perf_counter(), "id": 99})
    _on_stream_text("The screen shows Safari. And a terminal is open.")
    chk("reply drawn mid-run", state()["reply"].startswith("The screen shows"),
        state()["reply"][:48])
    chk("phase switched to speaking", state()["phase"] == "speaking")
    chk("first-answer latency recorded", state()["first_ms"] is not None,
        str(state()["first_ms"]))
    _RUN["active"] = False
    _TTS.hush()

    # --- progressive speech splits on the full stop ----------------------
    done, tail = _sentences("one. two. three")
    chk("sentences split on the full stop", done == ["one.", "two."] and tail == "three",
        "%s | %r" % (done, tail))

    # --- the card geometry is a card, not the old capsule -----------------
    g = _geom(PANEL_W, PANEL_H)
    chk("corner radius is a card, not h/2",
        0 < float(_cfg().get("radius", 0)) < PANEL_H / 2.0,
        "r=%s of h=%s" % (_cfg().get("radius"), PANEL_H))
    chk("dashboard button is inside the card", g["dash_x"] < PANEL_W, str(g["dash_x"]))

    # --- the gear button (voice settings) is a real hit target -----------
    chk("gear button is inside the card", 0 < g["gear_x"] < g["dash_x"], str(g["gear_x"]))
    chk("click on the gear opens settings", hit_test(g["gear_x"], g["gear_y"], PANEL_W, PANEL_H) == "gear")
    chk("click on the mic is the mic", hit_test(g["mic_x"], g["mic_y"], PANEL_W, PANEL_H) == "mic")
    chk("click on the X closes", hit_test(g["close_x"], g["close_y"], PANEL_W, PANEL_H) == "close")
    chk("empty glass is not a button", hit_test(300, 60, PANEL_W, PANEL_H) == "", repr(hit_test(300, 60, PANEL_W, PANEL_H)))

    # --- the voice settings: STT / TTS / hotkey ---------------------------
    vs = settings_state()
    for k in ("stt_engine", "stt_accent", "stt_model", "stt_refine", "tts_voice",
              "tts_rate", "hotkey", "hotkey_mode"):
        chk("voice settings expose %s" % k, k in vs, str(vs.get(k)))
    chk("settings window route", "sky/window" in POST and "sky/voice" in GET)
    set_settings({"tts_rate": 1.5})
    chk("tts rate is a multiplier, not wpm", "-r" in _Tts()._args() and
        _Tts()._args()[_Tts()._args().index("-r") + 1] == "270", str(_Tts()._args()))
    set_settings({"tts_rate": 1.0})
    chk("whisper back-ends resolved", isinstance(whisper_cfgs(), list), str([c["provider"] for c in whisper_cfgs()]))
    set_settings({"hotkey_mode": "hold"})
    chk("hotkey mode hold readable", _hk_mode() == "hold")
    set_settings({"hotkey_mode": "toggle"})
    chk("hotkey mode toggle readable", _hk_mode() == "toggle")
    set_settings({"auto_speak": True})
    print("RESULT:", "PASS" if ok else "FAIL")
    return 0 if ok else 1


def _demo(seconds: float = 8.0) -> int:
    """Build the real panel, run the real run loop, save a screenshot."""
    import Cocoa
    app = Cocoa.NSApplication.sharedApplication()
    app.setActivationPolicy_(Cocoa.NSApplicationActivationPolicyAccessory)
    print("show:", show())
    print("armed:", _HOT.is_hot() if _HOT is not None else False)
    # a scripted run through the states so the screenshot has something to show
    t0 = time.time()
    step = 0
    rl = Cocoa.NSRunLoop.currentRunLoop()
    while time.time() - t0 < seconds:
        rl.runMode_beforeDate_(Cocoa.NSDefaultRunLoopMode,
                               Cocoa.NSDate.dateWithTimeIntervalSinceNow_(0.05))
        el = time.time() - t0
        if step == 0 and el > 0.7:
            _ST["transcript"] = "what is on my screen right now"
            _ST["phase"] = "listening"
            step = 1
        if step == 1 and el > 2.0:
            break
    print("state:", json.dumps({k: state()[k] for k in
                                ("phase", "visible", "native", "hot", "frame", "level")}))
    return 0


if __name__ == "__main__":
    if "--demo" in sys.argv:
        raise SystemExit(_demo(float(sys.argv[-1]) if sys.argv[-1].replace(".", "").isdigit() else 8.0))
    raise SystemExit(_selftest())
