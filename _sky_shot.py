"""Render the real Sky voice bar and save PNGs of each state.

    python3 _sky_shot.py

Shows the panel through skyvoice's own code path, waits for the keep-warm
microphone, then screenshots the three visible phases (idle / listening /
speaking) so the rendering can be checked without the JMAK5 window.
"""
import json
import os
import subprocess
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import Cocoa                                            # noqa: E402
import j4.skyvoice as sky                               # noqa: E402

OUT = os.path.join(os.path.dirname(os.path.abspath(__file__)), "_sky_shots")
os.makedirs(OUT, exist_ok=True)


def spin(seconds):
    rl = Cocoa.NSRunLoop.currentRunLoop()
    end = time.time() + seconds
    while time.time() < end:
        rl.runMode_beforeDate_(Cocoa.NSDefaultRunLoopMode,
                               Cocoa.NSDate.dateWithTimeIntervalSinceNow_(0.02))


def shot(name, pad=26):
    st = sky.state()
    f = st.get("frame") or {}
    scr = Cocoa.NSScreen.mainScreen().frame()
    x = int(f["x"]) - pad
    y = int(scr.size.height - (f["y"] + f["h"])) - pad
    w = int(f["w"]) + pad * 2
    h = int(f["h"]) + pad * 2
    path = os.path.join(OUT, name + ".png")
    r = subprocess.run(["screencapture", "-x", "-R", f"{x},{y},{w},{h}", path],
                       capture_output=True, text=True)
    print(f"  shot {name}: rc={r.returncode} {r.stderr.strip()[:120]} "
          f"exists={os.path.exists(path)} size={os.path.getsize(path) if os.path.exists(path) else 0}")
    return path


def main():
    app = Cocoa.NSApplication.sharedApplication()
    app.setActivationPolicy_(Cocoa.NSApplicationActivationPolicyAccessory)
    print("show():", json.dumps(sky.show())[:200])
    t0 = time.time()
    while time.time() - t0 < 8.0 and not sky.state().get("hot"):
        spin(0.2)
    st = sky.state()
    print("after warm: hot=%s frame=%s level=%s visible=%s err=%r" % (
        st.get("hot"), st.get("frame"), st.get("level"), st.get("visible"),
        st.get("ui_error")))

    spin(0.4)
    shot("1_idle")

    # ---- listening ------------------------------------------------------
    sky._ST["transcript"] = "what is on my screen right now"
    sky._ST["hot_ms"] = 0.6
    sky._set_phase("listening")
    sky._anim(True)
    sky._repaint()
    spin(0.8)
    shot("2_listening")

    # ---- speaking -------------------------------------------------------
    sky._ST["transcript"] = "what is on my screen right now"
    sky._ST["reply"] = "You have JMAK5 open with the Sky voice bar at the bottom."
    sky._ST["stop_ms"] = 310.0
    sky._set_phase("speaking")
    sky._anim(True)
    sky._repaint()
    spin(0.6)
    shot("3_speaking")

    sky._anim(False)
    print("hide():", json.dumps(sky.hide())[:160])
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
