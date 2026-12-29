"""Click the real Sky panel the way AppKit does (NSEvent -> mouseDown:).

The OS-level synthetic click cannot be used here (cliclick reports
"Accessibility privileges not enabled"), so the event is handed straight to
the view — that still exercises the whole handler: coordinate conversion,
the close-button hit test, acceptsFirstMouse_ and on_click() -> listen_start().

    python3 _sky_click_test.py
"""
import json
import os
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import Cocoa                                            # noqa: E402
import j4.skyvoice as sky                               # noqa: E402


def spin(seconds):
    rl = Cocoa.NSRunLoop.currentRunLoop()
    end = time.time() + seconds
    while time.time() < end:
        rl.runMode_beforeDate_(Cocoa.NSDefaultRunLoopMode,
                               Cocoa.NSDate.dateWithTimeIntervalSinceNow_(0.01))


def click(view, win, x, y):
    ev = Cocoa.NSEvent.mouseEventWithType_location_modifierFlags_timestamp_windowNumber_context_eventNumber_clickCount_pressure_(
        Cocoa.NSEventTypeLeftMouseDown, Cocoa.NSMakePoint(x, y), 0, 0.0,
        win.windowNumber(), None, 1, 1, 1.0)
    view.mouseDown_(ev)


def main():
    app = Cocoa.NSApplication.sharedApplication()
    app.setActivationPolicy_(Cocoa.NSApplicationActivationPolicyAccessory)
    print("show:", json.dumps(sky.show())[:160])
    t0 = time.time()
    while time.time() - t0 < 8 and not sky.state().get("hot"):
        spin(0.1)
    st = sky.state()
    win, view = sky._UI["panel"], sky._UI["view"]
    h = st["frame"]["h"]
    print(f"armed hot={st['hot']} frame={st['frame']} level={st['level']} "
          f"styleMask={int(win.styleMask())} collection={int(win.collectionBehavior())}")
    print("acceptsFirstMouse:", view.acceptsFirstMouse_(None))

    print("\n-- click 1 (the mic, centre-left) --")
    click(view, win, 52, h / 2.0)
    st = sky.state()
    print("   phase:", st["phase"], "| paint_ms:", st["paint_ms"], "| hot_ms:", st["hot_ms"])
    print("   state right after the click:", json.dumps(
        {k: st[k] for k in ("phase", "paint_ms", "hot_ms", "engine", "transcript")}))
    spin(0.4)
    st = sky.state()
    print("   after 0.4 s:", st["phase"], "hot_ms:", st["hot_ms"], "hot:", st["hot"])

    print("\n-- click 2 (stop; no speech in this run, so it must say so) --")
    click(view, win, 52, h / 2.0)
    spin(0.1)
    print("   phase:", sky.state()["phase"])
    spin(2.6)
    st = sky.state()
    print("   phase:", st["phase"], "| error:", repr(st["error"]), "| stop_ms:", st["stop_ms"])

    print("\n-- click 3 (the x, top-right) --")
    click(view, win, st["frame"]["w"] - 22.0, h - 22.0)
    spin(1.0)
    st = sky.state()
    print("   visible:", st["visible"], "| hot (mic released):", st["hot"])
    print("\nfinal:", json.dumps({k: st[k] for k in
                                  ("phase", "visible", "hot", "error")}))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
