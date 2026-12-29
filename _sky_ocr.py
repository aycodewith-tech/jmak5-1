"""Read the text back out of the Sky bar screenshots (Vision framework OCR)."""
import os
import sys

import Quartz
import Vision
from Foundation import NSURL


def ocr(path):
    url = NSURL.fileURLWithPath_(path)
    src = Quartz.CGImageSourceCreateWithURL(url, None)
    if src is None:
        return ["<cannot open>"]
    img = Quartz.CGImageSourceCreateImageAtIndex(src, 0, None)
    handler = Vision.VNImageRequestHandler.alloc().initWithCGImage_options_(img, None)
    req = Vision.VNRecognizeTextRequest.alloc().init()
    req.setRecognitionLevel_(1)          # accurate
    req.setUsesLanguageCorrection_(False)
    ok, err = handler.performRequests_error_([req], None)
    out = []
    for obs in (req.results() or []):
        try:
            out.append(str(obs.topCandidates_(1)[0].string()))
        except Exception:
            pass
    return out


if __name__ == "__main__":
    for p in sys.argv[1:]:
        print(os.path.basename(p), "->")
        for line in ocr(p):
            print("   ", repr(line))
