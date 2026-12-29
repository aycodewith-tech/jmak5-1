"""Hotkey mapping: tap-to-toggle vs hold-to-talk, driven through the real
GlobalHotkey callbacks (the same on_down/on_up the Quartz tap fires).

    python3 _sky_hotkey_test.py
"""
import json
import os
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import j4.skyvoice as sky

ok = True


def chk(name, cond, extra=""):
    global ok
    print(f"  [{'PASS' if cond else 'FAIL'}] {name} {extra}")
    ok = ok and bool(cond)


class Fake:
    is_hot = staticmethod(lambda: True)

    def begin(self):
        return True, ""

    def end(self, timeout=2.0):
        return "hold to talk works"

    def cancel(self):
        pass


def main():
    before = dict(sky.settings())
    sky._CONTEXT["run_agent"] = lambda text, agent="": (True, "ok")
    sky._CONTEXT["cancel_run"] = lambda: None
    sky.set_settings({"auto_speak": False, "auto_send": False})
    sky._HOT = Fake()
    sky._set_phase("idle", transcript="")

    r = sky.install_hotkey(sky.settings()["hotkey"])
    hk = sky._HOTKEY.get("obj")
    print("  install:", json.dumps(r), "obj:", type(hk).__name__)
    chk("hotkey object exists", hk is not None)

    # ---------------- tap to toggle ---------------------------------------
    sky.set_settings({"hotkey_mode": "toggle"})
    chk("mode toggle", sky._hk_mode() == "toggle")
    sky.hide()
    sky._ST["phase"] = "idle"
    hk._fire_down()
    time.sleep(0.05)
    chk("tap: bar shown", sky.state().get("visible") is True, str(sky.state().get("visible")))
    hk._fire_down()
    time.sleep(0.05)
    chk("tap twice: bar hidden", sky.state().get("visible") is False)
    hk._fire_up()
    chk("tap: key-up does nothing", sky.state()["phase"] == "idle", sky.state()["phase"])

    # ---------------- hold to talk -----------------------------------------
    sky.set_settings({"hotkey_mode": "hold"})
    chk("mode hold", sky._hk_mode() == "hold")
    chk("callbacks swapped live", hk.on_down is not None and hk.on_up is not None)
    sky.hide()
    sky._set_phase("idle")
    t0 = time.perf_counter()
    hk._fire_down()
    ms = (time.perf_counter() - t0) * 1000.0
    chk("hold: listening on key-down", sky.state()["phase"] == "listening",
        "%s in %.1f ms" % (sky.state()["phase"], ms))
    chk("hold: bar came up", sky.state().get("visible") is True)
    hk._fire_up()
    time.sleep(0.4)
    st = sky.state()
    chk("hold: key-up ends the sentence", st["phase"] == "idle", st["phase"])
    chk("hold: transcript captured", st["transcript"] == "hold to talk works",
        repr(st["transcript"]))
    sky.hide()

    sky.set_settings({"hotkey_mode": "toggle"})
    chk("hotkey mode restored", sky.settings()["hotkey_mode"] == "toggle")
    sky.set_settings({k: before[k] for k in ("auto_speak", "auto_send", "hotkey", "hotkey_mode")})
    sky._HOT = None
    print("RESULT:", "PASS" if ok else "FAIL")
    return 0 if ok else 1


if __name__ == "__main__":
    raise SystemExit(main())
