"""Open the Sky voice settings window, photograph it, drive its controls.

    python3 _sky_settings_test.py

Runs the REAL window (j4/skyvoice.open_settings on the main thread), takes a
screenshot + OCR so the contents can be read back, then exercises the controls
the way a hand would: change a popup, tick a checkbox, move the rate slider,
and check that the config, the bar's `say` arguments and the hotkey all follow.
"""
import json
import os
import subprocess
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import Cocoa                                            # noqa: E402
import j4.skyvoice as sky                               # noqa: E402
from _sky_ocr import ocr                                # noqa: E402

OUT = os.path.join(os.path.dirname(os.path.abspath(__file__)), "_sky_shots")
os.makedirs(OUT, exist_ok=True)
ok = True


def chk(name, cond, extra=""):
    global ok
    print(f"  [{'PASS' if cond else 'FAIL'}] {name} {extra}")
    ok = ok and bool(cond)


def spin(seconds):
    rl = Cocoa.NSRunLoop.currentRunLoop()
    end = time.time() + seconds
    while time.time() < end:
        rl.runMode_beforeDate_(Cocoa.NSDefaultRunLoopMode,
                               Cocoa.NSDate.dateWithTimeIntervalSinceNow_(0.02))


def shot(name):
    win = sky._SET.get("panel")
    f = win.frame()
    scr = Cocoa.NSScreen.mainScreen().frame()
    pad = 6
    x = int(f.origin.x) - pad
    y = int(scr.size.height - (f.origin.y + f.size.height)) - pad
    w = int(f.size.width) + pad * 2
    h = int(f.size.height) + pad * 2
    path = os.path.join(OUT, name + ".png")
    subprocess.run(["screencapture", "-x", "-R", f"{x},{y},{w},{h}", path],
                   capture_output=True, text=True)
    return path


def main():
    app = Cocoa.NSApplication.sharedApplication()
    app.setActivationPolicy_(Cocoa.NSApplicationActivationPolicyAccessory)

    before = dict(sky.settings())
    print("open_settings():", json.dumps(sky.open_settings())[:200])
    spin(0.6)
    win = sky._SET.get("panel")
    chk("window exists", win is not None)
    chk("window visible", bool(win.isVisible()))
    chk("state says open", sky.state().get("settings_open") is True)
    f = win.frame()
    print("  frame %sx%s at %.0f,%.0f" % (f.size.width, f.size.height, f.origin.x, f.origin.y))

    p = shot("4_settings")
    lines = ocr(p)
    print("  OCR:")
    for l in lines:
        print("     ", l)
    joined = " ".join(lines).lower()
    for want in ("voice to text", "text to voice", "hotkey", "engine", "accent",
                 "whisper", "rate", "mode", "capture", "close"):
        chk("ocr sees %r" % want, want in joined)

    # ---- drive the controls ------------------------------------------------
    fld = sky._SET["fields"]
    idx = {"hybrid": 0, "apple": 1, "whisper": 2}

    fld["stt_engine"].selectItemAtIndex_(idx["apple"])
    sky._apply_from_ui()
    chk("engine -> apple", sky.settings()["stt_engine"] == "apple", sky.settings()["stt_engine"])

    fld["stt_engine"].selectItemAtIndex_(idx["hybrid"])
    sky._apply_from_ui()
    chk("engine -> hybrid", sky.settings()["stt_engine"] == "hybrid")

    fld["stt_accent"].selectItemAtIndex_(sky.ACCENTS.index("en-GB"))
    sky._apply_from_ui()
    chk("accent -> en-GB", sky.settings()["stt_accent"] == "en-GB", sky.settings()["stt_accent"])

    fld["stt_refine"].setState_(0)
    sky._apply_from_ui()
    chk("refine off", sky.settings()["stt_refine"] is False)
    fld["stt_refine"].setState_(1)
    sky._apply_from_ui()
    chk("refine on", sky.settings()["stt_refine"] is True)

    fld["on_device"].setState_(1)
    sky._apply_from_ui()
    chk("on-device -> always", sky.settings()["on_device"] == "always")
    fld["on_device"].setState_(0)
    sky._apply_from_ui()
    chk("on-device -> auto", sky.settings()["on_device"] == "auto")

    # the rate slider
    fld["tts_rate"].setDoubleValue_(1.6)
    sky._CTRL["obj"].onRate_(fld["tts_rate"])
    chk("rate -> 1.6", abs(sky.settings()["tts_rate"] - 1.6) < 1e-6, str(sky.settings()["tts_rate"]))
    argv = sky._Tts()._args()
    chk("say argv carries -r 288", ("-r" in argv and argv[argv.index("-r") + 1] == "288"), str(argv))
    print("  say argv:", argv)
    pv = sky._preview_tts()
    chk("preview runs", pv.get("ok") is True, str(pv.get("argv")))
    time.sleep(0.4)

    # the voice picker (first real voice after "System default")
    voices = fld.get("_voices") or []
    chk("voice list has entries", len(voices) > 4, "%d voices" % len(voices))
    if voices:
        fld["tts_voice"].selectItemAtIndex_(1)
        sky._apply_from_ui()
        chk("voice -> %s" % voices[0][0], sky.settings()["tts_voice"] == voices[0][0],
            sky.settings()["tts_voice"])
        print("  say argv:", sky._Tts()._args())

    # the hotkey mode popup
    fld["hotkey_mode"].selectItemAtIndex_(1)
    sky._apply_from_ui()
    chk("hotkey mode -> hold", sky.settings()["hotkey_mode"] == "hold",
        sky.settings()["hotkey_mode"])
    fld["hotkey_mode"].selectItemAtIndex_(0)
    sky._apply_from_ui()
    chk("hotkey mode -> toggle", sky.settings()["hotkey_mode"] == "toggle")

    # the captured-key path (what the key monitor calls)
    r = sky.capture_hotkey_result("ctrl+alt+space")
    chk("capture sets the hotkey", sky.settings()["hotkey"] == "ctrl+alt+space", str(r))
    chk("capture re-registers", sky._HOTKEY.get("spec") == "ctrl+alt+space",
        str(sky._HOTKEY.get("spec")))
    chk("label shows it", "Ctrl" in fld["hotkey_lbl"].stringValue(),
        fld["hotkey_lbl"].stringValue())
    r = sky.capture_hotkey_result("not-a-key")
    chk("bogus capture rejected", r.get("ok") is False, str(r))
    sky.capture_hotkey_result(before["hotkey"])

    # capture arming / disarming
    print("  _start_capture():", json.dumps(sky._start_capture()))
    chk("capture armed", sky._SET.get("capturing") is True)
    sky._stop_capture()
    chk("capture stopped", sky._SET.get("capturing") is False)

    spin(0.3)
    p = shot("5_settings_changed")
    print("  shot:", p)

    # ---- close -------------------------------------------------------------
    print("  close:", json.dumps(sky.close_settings()))
    spin(0.2)
    chk("window hidden", not bool(win.isVisible()))
    chk("state says closed", sky.state().get("settings_open") is False)

    # put the original settings back
    sky.set_settings({k: before[k] for k in (
        "stt_engine", "stt_accent", "stt_model", "stt_refine", "stt_punctuation",
        "on_device", "tts_voice", "tts_rate", "auto_speak", "hotkey", "hotkey_mode")})
    print("restored:", json.dumps({k: sky.settings()[k] for k in (
        "stt_engine", "stt_accent", "stt_refine", "tts_voice", "tts_rate",
        "hotkey", "hotkey_mode")}))
    print("RESULT:", "PASS" if ok else "FAIL")
    return 0 if ok else 1


if __name__ == "__main__":
    raise SystemExit(main())
