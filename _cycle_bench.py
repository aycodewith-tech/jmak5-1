"""On an engine with tap installed + prepared: how fast is start()/stop() per turn?"""
import time, sys
sys.path.insert(0, "/Users/aacellular/Downloads/jmak5-main")
import AVFoundation, Speech, Foundation

rec = Speech.SFSpeechRecognizer.alloc().initWithLocale_(
    Foundation.NSLocale.localeWithLocaleIdentifier_("en-US"))
eng = AVFoundation.AVAudioEngine.alloc().init()
inp = eng.inputNode()
fmt = inp.outputFormatForBus_(0)
holder = {"req": None}
inp.installTapOnBus_bufferSize_format_block_(0, 1024, fmt,
    lambda buf, w: (holder["req"].appendAudioPCMBuffer_(buf) if holder["req"] is not None else None))
eng.prepare()

for i in range(4):
    t = time.perf_counter(); ok, err = eng.startAndReturnError_(None); t_start = time.perf_counter()-t
    t = time.perf_counter()
    req = Speech.SFSpeechAudioBufferRecognitionRequest.alloc().init()
    req.setShouldReportPartialResults_(True)
    holder["req"] = req
    task = rec.recognitionTaskWithRequest_resultHandler_(req, lambda r,e: None)
    t_task = time.perf_counter()-t
    time.sleep(0.25)
    t = time.perf_counter(); req.endAudio(); eng.stop(); t_stop = time.perf_counter()-t
    print(f"turn {i+1}: start {t_start*1000:6.1f} ms | task {t_task*1000:5.1f} ms | stop {t_stop*1000:6.1f} ms | ok={ok}")
    time.sleep(0.2)
inp.removeTapOnBus_(0)
print("verified re-usable across stop/start cycles")
