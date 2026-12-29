"""Measure the Sky voice bar's click -> mic-hot latency, and prove the loop.

    python3 _sky_bench.py

1. arm()  — the one-off cost paid when the bar is shown (recogniser + engine)
2. begin() — what a *click* actually costs once the mic is warm (5 runs)
3. the same click through the old hold-to-talk path, for comparison
4. a real end-to-end utterance: macOS `say` is played into the microphone,
   begin() -> end() must return the words (this is the only way to test the
   recogniser without a human voice)
"""
import os
import subprocess
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import j4.skyvoice as sky                                # noqa: E402


def ms(t0):
    return round((time.perf_counter() - t0) * 1000.0, 2)


def main():
    print("== 1. arm() — paid when the bar is shown, not on the click ==")
    hot = sky._HotMic("en-US")
    t0 = time.perf_counter()
    ok, err = hot.arm(timeout=10)
    print(f"   arm: {ms(t0):8.1f} ms  ok={ok} err={err!r} hot={hot.is_hot()}")
    t0 = time.perf_counter()
    ok2, _ = hot.arm()
    print(f"   arm again (already warm): {ms(t0):8.1f} ms  ok={ok2}")
    if not ok:
        print("   cannot continue without a microphone")
        return 1

    print("== 2. begin() — the click, mic already warm (5 runs) ==")
    rows = []
    for i in range(5):
        t0 = time.perf_counter()
        b, e = hot.begin()
        d = ms(t0)
        rows.append(d)
        print(f"   run {i + 1}: click -> mic hot {d:6.2f} ms  ok={b} {e}")
        t0 = time.perf_counter()
        hot.cancel()
        print(f"          cancel           {ms(t0):6.2f} ms")
        time.sleep(0.25)
    print(f"   -> median {sorted(rows)[len(rows) // 2]:.2f} ms  max {max(rows):.2f} ms")

    print("== 3. the old hold-to-talk path, same machine, same moment ==")
    try:
        import ptt
        eng = ptt.PttEngine(settings_getter=lambda: {"ptt_enabled": True,
                                                     "stt_lang": "en-US",
                                                     "ptt_auto_send": True})
        t0 = time.perf_counter()
        r = eng.start_recording(source="bench")
        print(f"   ptt.start_recording: {ms(t0):8.1f} ms ok={r.get('ok')} engine={r.get('engine')}")
        t0 = time.perf_counter()
        eng.stop_recording(cancel=True)
        print(f"   ptt.stop_recording:  {ms(t0):8.1f} ms")
    except Exception as e:
        print("   ptt bench failed:", e)

    print("== 4. end to end: play a phrase into the mic, read it back ==")
    wav = "/tmp/_sky_bench_phrase.aiff"
    phrase = "what is on my screen right now"
    subprocess.run(["/usr/bin/say", "-o", wav, phrase], check=False)
    ok, err = hot.begin()
    t_talk = time.perf_counter()
    p = subprocess.Popen(["/usr/bin/afplay", wav])
    p.wait()
    time.sleep(0.35)
    t0 = time.perf_counter()
    text = hot.end(timeout=4.0)
    stop = ms(t0)
    print(f"   heard: {text!r}")
    print(f"   release -> text: {stop:.0f} ms   want: {phrase!r}")
    print(f"   match: {phrase.strip().lower() in (text or '').lower()}")
    hot.disarm()
    print("== done ==")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
