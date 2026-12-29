"""Does a pause / a transient error really restart the dictation instead of
freezing the transcript?  Drives the REAL _HotMic._handler with fake results.

    python3 _sky_restart_test.py
"""
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from j4 import skyvoice as S

ok = True


def chk(name, cond, extra=""):
    global ok
    print(f"  [{'PASS' if cond else 'FAIL'}] {name} {extra}")
    ok = ok and bool(cond)


class FakeTr:
    def __init__(self, text):
        self._t = text

    def formattedString(self):
        return self._t


class FakeResult:
    def __init__(self, text, final=False):
        self._t, self._f = text, final

    def bestTranscription(self):
        return FakeTr(self._t)

    def isFinal(self):
        return self._f


class FakeErr:
    def localizedDescription(self):
        return "kAFAssistantErrorDomain error 1101"


h = S._HotMic("en-AU")
restarts = []
h._restart = lambda: restarts.append(1)          # no recognizer needed
h._listening = True

# 1. live partial
h._handler(FakeResult("open safari and search"), None)
chk("partial is published", h.partial() == "open safari and search", repr(h.partial()))

# 2. Apple closes the utterance by itself (silence / the ~60 s ceiling)
h._handler(FakeResult("open safari and search for", final=True), None)
chk("final while listening restarts the task", len(restarts) == 1, str(restarts))
chk("the words are kept", h._committed == "open safari and search for", repr(h._committed))
chk("not treated as the end of the utterance", h._final_evt.is_set() is False)

# 3. the next task continues the sentence
h._handler(FakeResult("the weather in melbourne"), None)
chk("the transcript keeps growing", h.partial() ==
    "open safari and search for the weather in melbourne", repr(h.partial()))

# 4. a transient error mid-sentence restarts too
h._handler(None, FakeErr())
chk("error restarts", len(restarts) == 2, str(restarts))
chk("committed text survives the error", "the weather in melbourne" in h._committed,
    repr(h._committed))

# 5. when the user has released, isFinal IS the end
h._listening = False
h._handler(FakeResult("done", final=True), None)
chk("release: final is the final answer", h._final_evt.is_set() is True)
chk("no restart after release", len(restarts) == 2, str(restarts))

# 6. the restart counter is bounded
h2 = S._HotMic("en-AU")
h2._listening = True
h2._recognizer = None
for i in range(S._HotMic.MAX_RESTARTS + 5):
    h2._restart()
chk("restarts are capped", h2._restarts <= S._HotMic.MAX_RESTARTS, str(h2._restarts))

print("RESULT:", "PASS" if ok else "FAIL")
sys.exit(0 if ok else 1)
