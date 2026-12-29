"""Break start_recording's cost into its stages so we know what to pre-warm."""
import time, sys
sys.path.insert(0, "/Users/aacellular/Downloads/jmak5-main")
import Speech, Foundation, AVFoundation

def ms(t0): return round((time.perf_counter()-t0)*1000, 1)

# ---- stage timing on a fresh session (what ptt does every click) ----
t=time.perf_counter(); rec = Speech.SFSpeechRecognizer.alloc().initWithLocale_(
    Foundation.NSLocale.localeWithLocaleIdentifier_("en-US")); print("SFSpeechRecognizer init ", ms(t))
t=time.perf_counter(); avail = rec.isAvailable(); print("  isAvailable()        ", ms(t), avail)
t=time.perf_counter(); eng_ = AVFoundation.AVAudioEngine.alloc().init(); print("AVAudioEngine init   ", ms(t))
t=time.perf_counter(); inp = eng_.inputNode(); print("  inputNode()        ", ms(t))
t=time.perf_counter(); fmt = inp.outputFormatForBus_(0); print("  outputFormat       ", ms(t))
t=time.perf_counter()
inp.installTapOnBus_bufferSize_format_block_(0, 1024, fmt, lambda b,w: None)
print("  installTap         ", ms(t))
t=time.perf_counter(); eng_.prepare(); print("  prepare()          ", ms(t))
t=time.perf_counter(); ok,err = eng_.startAndReturnError_(None); print("  start()            ", ms(t), ok)

# ---- now: how cheap is re-arming a NEW recognition task on the HOT engine? ----
for i in range(3):
    t=time.perf_counter()
    req = Speech.SFSpeechAudioBufferRecognitionRequest.alloc().init()
    req.setShouldReportPartialResults_(True)
    t1=time.perf_counter()
    task = rec.recognitionTaskWithRequest_resultHandler_(req, lambda r,e: None)
    t2=time.perf_counter()
    print(f"rearm#{i+1}: request {round((t1-t)*1000,1)} ms + task {round((t2-t1)*1000,1)} ms = {round((t2-t)*1000,1)} ms")

eng_.stop(); inp.removeTapOnBus_(0)
print("done")
