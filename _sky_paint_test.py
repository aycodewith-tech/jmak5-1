"""Render every phase of the Sky panel offscreen — proves the paint path is clean.

    python3 _sky_paint_test.py

_paint() is called inside a real NSBitmapImageRep graphics context, exactly
like drawRect: would.  Any pyobjc selector error ("_ring", "unrecognized
selector", wrong argument count) propagates as an exception here, and anything
_p_text() swallowed lands in _UI["err"] — both are treated as failures.
"""
import os
import sys
import traceback

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import Cocoa                                              # noqa: E402
import j4.skyvoice as sky                                 # noqa: E402

PHASES = ["idle", "listening", "stopping", "thinking", "speaking", "error"]
#: the reply surface must be visibly its own card, so give it a real answer
SAMPLE = {
    "idle": dict(transcript="", reply="", error=""),
    "listening": dict(transcript="what is on my screen right now", reply="", error=""),
    "stopping": dict(transcript="what is on my screen right now", reply="", error=""),
    "thinking": dict(transcript="what is on my screen right now", reply="", error=""),
    "speaking": dict(transcript="what is on my screen right now",
                     reply="You have Safari and Terminal open, and Firefox is in front.",
                     error=""),
    "error": dict(transcript="", reply="", error="microphone permission denied"),
}


def main():
    out = os.path.join(os.path.dirname(os.path.abspath(__file__)), "_sky_shots")
    os.makedirs(out, exist_ok=True)
    w, h = sky.PANEL_W, sky.PANEL_H
    rect = Cocoa.NSMakeRect(0, 0, w, h)
    failures = []
    for ph in PHASES:
        sky._UI["err"] = ""
        sky._UI["tick"] = 12; sky._UI["t0"] = __import__("time").perf_counter() - 1.7
        sky._ST["phase"] = ph
        sky._ST.update(SAMPLE[ph])
        sky._ST["hot_ms"] = 0.98
        sky._ST["first_ms"] = 1850.0 if ph in ("thinking", "speaking") else None
        sky._ST["level"] = 0.62 if ph == "listening" else 0.0
        sky._ST["progress"] = "step 2/40 \u00b7 click_text" if ph == "thinking" else ""
        sky._ST["stop_ms"] = 240.0 if ph in ("thinking", "speaking") else None
        rep = Cocoa.NSBitmapImageRep.alloc() \
            .initWithBitmapDataPlanes_pixelsWide_pixelsHigh_bitsPerSample_samplesPerPixel_hasAlpha_isPlanar_colorSpaceName_bytesPerRow_bitsPerPixel_(
                None, w, h, 8, 4, True, False, Cocoa.NSCalibratedRGBColorSpace, 0, 0)
        ctx = Cocoa.NSGraphicsContext.graphicsContextWithBitmapImageRep_(rep)
        Cocoa.NSGraphicsContext.saveGraphicsState()
        Cocoa.NSGraphicsContext.setCurrentContext_(ctx)
        try:
            sky._paint(None, Cocoa, rect, w, h)
            err = "clean"
        except Exception:
            err = "EXCEPTION:\n" + traceback.format_exc()
            failures.append((ph, err))
        finally:
            Cocoa.NSGraphicsContext.restoreGraphicsState()
        if sky._UI["err"]:
            failures.append((ph, "swallowed in _UI['err']: " + sky._UI["err"]))
            err = "swallowed: " + sky._UI["err"]
        png = rep.representationUsingType_properties_(Cocoa.NSBitmapImageFileTypePNG, {})
        path = os.path.join(out, f"paint_{ph}.png")
        ok = bool(png) and png.writeToFile_atomically_(path, True)
        print(f"  {ph:10s} -> {err:30s} png={ok} {path}")
    print("\nRESULT:", "PASS" if not failures else "FAIL")
    for ph, e in failures:
        print(" ", ph, e)
    return 0 if not failures else 1


if __name__ == "__main__":
    raise SystemExit(main())
