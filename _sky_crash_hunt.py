"""Hunt the intermittent SIGSEGV: show the bar (arm the mic), hide, repeat.

    python3 -u _sky_crash_hunt.py [rounds]

faulthandler prints the Python stack of every thread when the crash lands, so
the offending call is named instead of guessed.
"""
import faulthandler
import os
import sys
import threading
import time

faulthandler.enable()
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import Cocoa                                            # noqa: E402
import j4.skyvoice as sky                               # noqa: E402


def spin(seconds):
    rl = Cocoa.NSRunLoop.currentRunLoop()
    end = time.time() + seconds
    while time.time() < end:
        rl.runMode_beforeDate_(Cocoa.NSDefaultRunLoopMode,
                               Cocoa.NSDate.dateWithTimeIntervalSinceNow_(0.01))


def main():
    rounds = int(sys.argv[1]) if len(sys.argv) > 1 else 6
    app = Cocoa.NSApplication.sharedApplication()
    app.setActivationPolicy_(Cocoa.NSApplicationActivationPolicyAccessory)
    print("threads at start:", [t.name for t in threading.enumerate()])
    for i in range(rounds):
        t0 = time.time()
        sky.show()
        while time.time() - t0 < 8.0 and not sky.state().get("hot"):
            spin(0.05)
        print(f"round {i}: hot={sky.state().get('hot')} in {time.time()-t0:.2f}s err={sky._UI['err']!r}")
        spin(0.5)
        # a fake utterance so the tap really copies audio blocks
        sky._HOT.begin()
        spin(0.6)
        print(f"round {i}: audio blocks kept={len(sky._HOT._chunks)} "
              f"level={sky._ST.get('level')}")
        sky._HOT.cancel()
        sky.hide()
        spin(0.3)
    print("no crash in", rounds, "rounds")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
