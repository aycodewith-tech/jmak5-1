#!/usr/bin/env python3
"""
_sky_accent_bench.py — how well does each speech engine understand accents?

Synthesises the same English sentences with macOS voices that carry different
accents (en-AU Karen, en-GB Daniel, en-IE Moira, en-IN Rishi, en-ZA Tessa,
en-US Samantha), then runs each WAV through:

  * Apple SFSpeechRecognizer, requiresOnDeviceRecognition = True   (old sky path)
  * Apple SFSpeechRecognizer, requiresOnDeviceRecognition = False  (server)
  * Groq whisper-large-v3
  * Groq whisper-large-v3-turbo

and prints the word error rate per voice.

    python3 _sky_accent_bench.py            # full run
    python3 _sky_accent_bench.py --quick    # 2 voices, 2 sentences
"""
from __future__ import annotations

import difflib
import json
import os
import re
import sys
import tempfile
import time

HERE = os.path.dirname(os.path.abspath(__file__))

VOICES = [
    ("Karen", "en_AU"),
    ("Daniel", "en_GB"),
    ("Moira", "en_IE"),
    ("Rishi", "en_IN"),
    ("Tessa", "en_ZA"),
    ("Samantha", "en_US"),
]

SENTENCES = [
    "What is on my screen right now?",
    "Open Safari and search for the weather in Melbourne.",
    "Remind me to call the dentist tomorrow at half past three.",
    "Write a short email to my sister about the weekend barbecue.",
    "Take a screenshot and put it in my downloads folder.",
    "Read out the last message from WhatsApp and reply that I will be there in twenty minutes.",
]


def norm(s: str) -> str:
    s = str(s or "").lower()
    s = re.sub(r"[^a-z0-9' ]+", " ", s)
    return " ".join(s.split())


def wer(ref: str, hyp: str) -> float:
    r, h = norm(ref).split(), norm(hyp).split()
    if not r:
        return 0.0 if not h else 1.0
    sm = difflib.SequenceMatcher(a=r, b=h, autojunk=False)
    errs = 0
    for tag, i1, i2, j1, j2 in sm.get_opcodes():
        if tag == "delete":
            errs += i2 - i1
        elif tag == "insert":
            errs += j2 - j1
        elif tag == "replace":
            errs += max(i2 - i1, j2 - j1)
    return errs / float(len(r))


# ---------------------------------------------------------------------------
# TTS → wav
# ---------------------------------------------------------------------------
def synth(voice: str, text: str, path: str) -> str:
    import subprocess
    subprocess.run(["/usr/bin/say", "-v", voice, "-o", path,
                    "--data-format=LEI16@16000", text],
                   check=True, timeout=120)
    return path



def add_noise(wav: str, snr_db: float = 8.0, out: str = "") -> str:
    """Mix white noise into the wav at a realistic SNR (a room, a laptop mic).

    Clean synthesis is trivially recognised by every engine (0 % WER), so the
    comparison has to be made on audio that sounds like a real microphone in a
    real room.
    """
    import wave
    import numpy as np
    with wave.open(wav, "rb") as w:
        n, sr = w.getnframes(), w.getframerate()
        raw = w.readframes(n)
    x = np.frombuffer(raw, dtype="<i2").astype(np.float32)
    if x.size == 0:
        return wav
    rms = float(np.sqrt(np.mean(x ** 2))) or 1.0
    noise_rms = rms / (10.0 ** (snr_db / 20.0))
    rng = np.random.default_rng(7)
    y = x + rng.normal(0.0, noise_rms, size=x.shape).astype(np.float32)
    y = np.clip(y, -32768, 32767).astype("<i2")
    out = out or (wav[:-4] + "_n%d.wav" % int(snr_db))
    with wave.open(out, "wb") as w:
        w.setnchannels(1); w.setsampwidth(2); w.setframerate(sr)
        w.writeframes(y.tobytes())
    return out


# ---------------------------------------------------------------------------
# Apple Speech (file based, so no microphone is needed)
# ---------------------------------------------------------------------------
def apple_auth() -> int:
    import Speech
    try:
        return int(Speech.SFSpeechRecognizer.authorizationStatus())
    except Exception:
        return -1


def apple_recognize(wav: str, locale: str = "en-US", on_device: bool = True,
                    timeout: float = 12.0) -> str:
    """Transcribe one wav file with SFSpeechRecognizer (runs the run loop)."""
    import Cocoa
    import Foundation
    import Speech

    box = {"text": "", "done": False, "err": ""}
    rec = Speech.SFSpeechRecognizer.alloc().initWithLocale_(
        Foundation.NSLocale.localeWithLocaleIdentifier_(locale))
    if rec is None or not rec.isAvailable():
        return ""
    url = Foundation.NSURL.fileURLWithPath_(wav)
    req = Speech.SFSpeechURLRecognitionRequest.alloc().initWithURL_(url)
    try:
        req.setTaskHint_(Speech.SFSpeechRecognitionTaskHintDictation)
    except Exception:
        pass
    try:
        req.setAddsPunctuation_(True)
    except Exception:
        pass
    try:
        if on_device:
            req.setRequiresOnDeviceRecognition_(True)
        else:
            req.setRequiresOnDeviceRecognition_(False)
    except Exception:
        pass

    def handler(result, error):
        try:
            if error is not None:
                box["err"] = str(error.localizedDescription() or error)
                box["done"] = True
                return
            if result is None:
                return
            t = str(result.bestTranscription().formattedString() or "")
            if t:
                box["text"] = t
            if bool(result.isFinal()):
                box["done"] = True
        except Exception as e:
            box["err"] = str(e)
            box["done"] = True

    task = rec.recognitionTaskWithRequest_resultHandler_(req, handler)
    rl = Cocoa.NSRunLoop.currentRunLoop()
    t0 = time.time()
    while not box["done"] and time.time() - t0 < timeout:
        rl.runMode_beforeDate_(Cocoa.NSDefaultRunLoopMode,
                               Cocoa.NSDate.dateWithTimeIntervalSinceNow_(0.02))
    try:
        task.cancel()
    except Exception:
        pass
    if not box["text"] and box["err"]:
        return "[err] " + box["err"][:90]
    return box["text"]



def sky_pipeline(wav: str) -> str:
    """The sentence JMAK5's Sky bar produces now: wav -> _wav16k -> Whisper.

    This calls the *real* j4.skyvoice functions (the same ones the bar runs
    when you release the mic), not a copy.
    """
    import wave
    import numpy as np
    sys.path.insert(0, HERE)
    from j4 import skyvoice as S
    with wave.open(wav, "rb") as w:
        sr, n = w.getframerate(), w.getnframes()
        x = np.frombuffer(w.readframes(n), dtype="<i2").astype(np.float32) / 32768.0
    # hand it over in 100 ms blocks, exactly like the AVAudioEngine tap does
    step = max(1, int(sr * 0.1))
    blocks = [x[i:i + step] for i in range(0, len(x), step)]
    wav16 = S._wav16k(blocks, sr)
    for attempt in range(3):
        txt, err = S.whisper_text(wav16)
        if not err:
            return txt
        if "per minute" not in err and "429" not in err:
            break
        time.sleep(7.0)          # Groq free tier: 10 requests a minute
    return "[err] " + err[:80]


# ---------------------------------------------------------------------------
# Whisper (Groq / OpenAI compatible)
# ---------------------------------------------------------------------------
def whisper_cfg() -> dict | None:
    try:
        st = json.load(open(os.path.expanduser("~/.jmak5/settings.json")))
    except Exception:
        return None
    keys = st.get("keys") or {}
    for prov, base in (("groq", "https://api.groq.com/openai/v1"),
                       ("openai", "https://api.openai.com/v1")):
        k = str(keys.get(prov) or "").strip()
        if k:
            return {"api_key": k, "base_url": base,
                    "model": "whisper-large-v3" if prov == "groq" else "whisper-1"}
    return None


def whisper_recognize(wav: str, cfg: dict, model: str | None = None,
                      lang: str = "en", prompt: str = "") -> str:
    import requests
    base = str(cfg.get("base_url") or "https://api.openai.com/v1").rstrip("/")
    data = {"model": model or cfg.get("model") or "whisper-large-v3",
            "response_format": "json", "language": lang,
            "temperature": "0"}
    if prompt:
        data["prompt"] = prompt
    with open(wav, "rb") as fh:
        r = requests.post(base + "/audio/transcriptions",
                          headers={"Authorization": "Bearer " + str(cfg.get("api_key"))},
                          files={"file": ("speech.wav", fh, "audio/wav")},
                          data=data, timeout=120)
    if r.status_code >= 400:
        raise RuntimeError(f"{r.status_code}: {r.text[:200]}")
    return str((r.json() or {}).get("text") or "").strip()


# ---------------------------------------------------------------------------
def main() -> int:
    quick = "--quick" in sys.argv
    voices = VOICES[:2] if quick else VOICES
    only = [v.strip() for v in os.environ.get("VOICES", "").split(",") if v.strip()]
    if only:
        voices = [v for v in VOICES if v[0] in only]
    sents = SENTENCES[:2] if quick else SENTENCES
    cfg = whisper_cfg()
    print("apple speech auth status:", apple_auth(), "(3 = authorised)")
    print("whisper cfg:", "yes (%s / %s)" % (cfg["base_url"], cfg["model"]) if cfg else "NO KEY")

    tmp = tempfile.mkdtemp(prefix="skyaccent_")
    rows = []
    engines = ["apple_ondevice", "apple_server", "whisper_v3", "whisper_turbo",
               "sky_pipeline"]
    only = os.environ.get("ENGINES", "").strip()
    if only:
        engines = [e for e in engines if e in only.split(",")]
    totals = {e: [] for e in engines}
    lat = {e: [] for e in engines}

    for voice, loc in voices:
        for i, sent in enumerate(sents):
            wav = os.path.join(tmp, f"{voice}_{i}.wav")
            synth(voice, sent, wav)
            if not "--clean" in sys.argv:
                wav = add_noise(wav, float(os.environ.get("SNR", "8")))
            # what the recogniser is told to expect (JMAK5 contextual hints)
            prompt = "JMAK5, TikTok, WhatsApp, Safari, Spotify, ChatGPT, YouTube, Melbourne"
            rec = {"voice": voice, "locale": loc, "ref": sent}
            for e in engines:
                if e.startswith("apple"):
                    time.sleep(0.8)          # let the speech service breathe
                t0 = time.perf_counter()
                try:
                    if e == "apple_ondevice":
                        hyp = apple_recognize(wav, "en-US", True)
                    elif e == "apple_server":
                        hyp = apple_recognize(wav, "en-US", False)
                    elif e == "sky_pipeline":
                        hyp = sky_pipeline(wav)
                    elif e == "whisper_v3":
                        hyp = whisper_recognize(wav, cfg, "whisper-large-v3", "en", prompt) if cfg else ""
                    else:
                        hyp = whisper_recognize(wav, cfg, "whisper-large-v3-turbo", "en", prompt) if cfg else ""
                except Exception as ex:
                    hyp = ""
                    rec[e + "_err"] = str(ex)[:120]
                dt = (time.perf_counter() - t0) * 1000.0
                if hyp.startswith("[err]"):
                    rec[e + "_err"] = hyp
                    hyp = ""
                w = wer(sent, hyp)
                rec[e] = hyp
                rec[e + "_wer"] = round(w, 3)
                totals[e].append(w)
                lat[e].append(dt)
            rows.append(rec)
            print(f"{voice:9s} {loc} {i}: " + " | ".join(
                f"{e.split('_')[0][:5]}{e.split('_')[-1][:3]} WER {rec[e + '_wer']:.2f}"
                for e in engines))
            print("    ref:", sent)
            for e in engines:
                print(f"    {e:16s}: {rec[e][:110]!r}")

    print("\n=== MEAN WER (lower is better) ===")
    summary = {}
    for e in engines:
        if totals[e]:
            m = sum(totals[e]) / len(totals[e])
            ml = sum(lat[e]) / len(lat[e])
            summary[e] = {"wer": round(m, 4), "ms": round(ml, 1)}
            print(f"  {e:16s}  WER {m:6.1%}   avg {ml:7.0f} ms   worst {max(totals[e]):.2f}")
    out = os.path.join(HERE, "_sky_accent_bench.json")
    json.dump({"summary": summary, "rows": rows}, open(out, "w"), indent=1)
    print("\nwrote", out)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
