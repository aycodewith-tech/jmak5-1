"""Measure the CURRENT click -> mic-hot latency of ptt.PttEngine.start_recording."""
import time, json, sys
sys.path.insert(0, "/Users/aacellular/Downloads/jmak5-main")
import ptt

eng = ptt.PttEngine(settings_getter=lambda: {"ptt_enabled": True, "stt_lang": "en-US",
                                             "ptt_auto_send": True})
print("apple_speech_available:", ptt.apple_speech_available("en-US", request=True))
out = []
for i in range(3):
    t0 = time.perf_counter()
    r = eng.start_recording(source="bench")
    dt = (time.perf_counter() - t0) * 1000
    out.append({"run": i + 1, "ms": round(dt, 1), "ok": r.get("ok"),
                "engine": r.get("engine"), "err": r.get("error", "")})
    print(f"run {i+1}: {dt:8.1f} ms  ok={r.get('ok')} engine={r.get('engine')} err={r.get('error','')}")
    t1 = time.perf_counter()
    eng.stop_recording(cancel=True)
    print(f"         stop/cancel: {(time.perf_counter()-t1)*1000:8.1f} ms")
    time.sleep(0.4)
print(json.dumps(out))
