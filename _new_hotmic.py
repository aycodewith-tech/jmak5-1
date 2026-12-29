def _block_floats(buf):
    """The first channel of one captured buffer as a float32 numpy array.

    pyobjc hands back the *slot* that holds the channel pointer, so the float
    samples are one dereference further on (verified: reading the slot as
    floats gives pointer bits; dereferencing it gives RMS 0.01-0.04, which is
    room noise).  Cost measured: ~20 us for a 4800-frame block.
    """
    try:
        n = int(buf.frameLength())
        if n <= 0:
            return None
        fcd = buf.floatChannelData()
        if not fcd:
            return None
        addr = int.from_bytes(fcd[0].as_buffer(8)[:8], "little")
        if not addr:
            return None
        import ctypes
        import numpy as np
        arr = (ctypes.c_float * n).from_address(addr)
        return np.frombuffer(arr, dtype=np.float32).copy()
    except Exception:
        return None


def _rms_of(buf) -> float:
    """Root-mean-square of one captured buffer, 0..1."""
    try:
        a = _block_floats(buf)
        if a is None or a.size == 0:
            return 0.0
        import numpy as np
        return float(np.sqrt(float(np.mean(a.astype(np.float64) ** 2))))
    except Exception:
        return 0.0


def _wav16k(chunks, sr: int, target: int = 16000) -> bytes:
    """Float blocks captured at ``sr`` -> a 16 kHz mono 16-bit WAV.

    Whisper takes 16 kHz mono and normalises loudness itself, so this is a
    plain decimate + int16 pack (``audioop.ratecv`` is C, ~2 ms for a 10 s
    utterance).  A peak louder than 0.98 is scaled down instead of clipped —
    clipping is what turns a plosive into a wrong word.
    """
    try:
        import numpy as np
        if not chunks:
            return b""
        x = np.concatenate([c for c in chunks if getattr(c, "size", 0)]).astype(np.float32)
        if x.size == 0:
            return b""
        # the mic can hand over a block of silence at the head/tail: leave it,
        # whisper uses it as a natural lead-in
        peak = float(np.max(np.abs(x))) or 0.0
        g = 1.0
        if peak > 0.98:
            g = 0.98 / peak
        if peak < 0.02 and peak > 0.0:
            g = min(8.0, 0.30 / peak)          # a quiet mic in a quiet room
        if g != 1.0:
            x = x * g
        pcm = np.clip(x * 32767.0, -32768, 32767).astype("<i2").tobytes()
        if sr and int(sr) and int(sr) != int(target):
            import audioop
            pcm, _ = audioop.ratecv(pcm, 2, 1, int(sr), int(target), None)
        import io
        import wave as _wave
        buf = io.BytesIO()
        with _wave.open(buf, "wb") as w:
            w.setnchannels(1)
            w.setsampwidth(2)
            w.setframerate(int(target))
            w.writeframes(pcm)
        return buf.getvalue()
    except Exception:
        return b""


class _HotMic:
    """``SFSpeechRecognizer`` session whose ``AVAudioEngine`` stays running.

    ``arm()``    pay the one-off costs (recogniser, CoreAudio graph, engine
                 start) **now** — done when the bar is shown.
    ``begin()``  open a new utterance: allocate a recognition request + task
                 and start feeding the already-flowing audio.  ~0.5 ms.
    ``end()``    close the request and return the transcript as soon as the
                 recogniser delivers its final result (hard ceiling ``timeout``),
                 and keep the *audio* in ``last_wav`` for the accurate pass.
    ``disarm()`` stop the engine so the microphone is really off.

    Accuracy + smoothness (the 1.0 rewrite)
    ---------------------------------------
    * **the audio is kept.**  Every buffer of the utterance is copied into
      ``last_wav`` (16 kHz mono WAV) so Whisper can re-read the *same* audio
      and produce the sentence.  Apple's on-device model scored 52.6 % WER on
      noisy accented English in _sky_accent_bench.py; whisper-large-v3 scored
      1.8 % on the identical audio.
    * **a pause never ends the dictation.**  Apple closes its task by itself
      (silence, the server's ~60 s ceiling, a transient 1101/203).  The old
      code just left the finished task in place, so everything said after the
      pause was thrown away.  The result handler now *commits* the text and
      immediately opens a fresh task — the transcript keeps growing, smoothly.
    * **transient errors restart instead of freezing** (same mechanism).
    * punctuation, dictation task hint, contextual words and an explicit
      accent/locale are all applied to every request (``_configure``).
    """

    #: how many times one utterance may re-open its task (pause / error)
    MAX_RESTARTS = 12

    def __init__(self, lang: str = "en-US"):
        self.lang = lang or "en-US"
        self._lock = threading.RLock()
        self._recognizer = None
        self._engine = None
        self._input = None
        self._thread = None
        self._stop = threading.Event()
        self._arm_evt = threading.Event()
        self._arm_err = ""
        self._armed = False
        self._req = None
        self._task = None
        self._partial = ""
        self._partial_t = 0.0        # perf_counter of the last partial change
        self._committed = ""         # text of utterances Apple already closed
        self._final = ""
        self._err = ""
        self._final_evt = threading.Event()
        self._listening = False
        self._warmed = False
        self._ready = False
        # --- the audio of the utterance in flight ------------------------
        self._rec = False
        self._chunks = []
        self._sr = 0
        self._restarts = 0
        self.last_wav = b""          # 16 kHz mono WAV of the last utterance

    # -- lifecycle ---------------------------------------------------------
    def _live(self) -> bool:
        """The audio engine is running (may still be priming the recogniser)."""
        return bool(self._armed and self._engine is not None)

    def is_hot(self) -> bool:
        """Running *and* primed — a click right now costs ~1 ms."""
        return bool(self._live() and self._ready)

    def arm(self, timeout: float = 8.0):
        with self._lock:
            if self.is_hot():
                return True, ""
            self._arm_evt = threading.Event()
            self._arm_err = ""
            self._stop.clear()
            self._thread = threading.Thread(target=self._run, name="sky-mic",
                                            daemon=True)
            self._thread.start()
            evt = self._arm_evt
        _wait_event(evt, timeout)
        if self._arm_err:
            return False, self._arm_err
        if not evt.is_set():
            return False, "the microphone did not start in time"
        if not self._warmed:
            self._warmed = True
            self.warm()          # open + close one throwaway utterance
            self.warm(0.02)      # and prime once more: the next begin() is ~1 ms
        self._ready = True
        return True, ""

    def disarm(self, timeout: float = 2.0) -> None:
        self._stop.set()
        t = self._thread
        if t is not None and t.is_alive():
            t.join(timeout)
        with self._lock:
            self._armed = False
            self._engine = None
            self._input = None
            self._thread = None
            self._req = None
            self._task = None
            self._listening = False
            self._warmed = False

    # -- one utterance -----------------------------------------------------
    def _configure(self, req) -> None:
        """Every accuracy setting, applied identically to every request."""
        try:
            req.setShouldReportPartialResults_(True)
        except Exception:
            pass
        try:
            import Speech as _Sp
            # dictation, not "search": the dictation model is the one with
            # punctuation, casing and the better language model
            req.setTaskHint_(_Sp.SFSpeechRecognitionTaskHintDictation)
        except Exception:
            pass
        if _cfg().get("stt_punctuation", True):
            try:
                req.setAddsPunctuation_(True)
            except Exception:
                pass
        hints = _contextual()
        if hints:
            try:
                req.setContextualStrings_(hints)
            except Exception:
                pass
        mode = str(_cfg().get("on_device", "auto") or "auto").lower()
        try:
            supports = bool(self._recognizer.supportsOnDeviceRecognition())
            if mode == "always":
                req.setRequiresOnDeviceRecognition_(True)
            elif mode == "never":
                req.setRequiresOnDeviceRecognition_(False)
            elif supports:
                # auto: on-device.  In the default hybrid mode Apple is only
                # the *live preview* (Whisper writes the sentence), so the
                # local model's speed matters more than its accuracy.
                req.setRequiresOnDeviceRecognition_(True)
        except Exception:
            pass

    def begin(self):
        with self._lock:
            if not self._live():
                return False, "the microphone is not warm"
            try:
                import Speech
                req = Speech.SFSpeechAudioBufferRecognitionRequest.alloc().init()
            except Exception as e:
                return False, f"Apple Speech unavailable ({e})"
            self._configure(req)
            self._partial = ""
            self._partial_t = 0.0
            self._committed = ""
            self._final = ""
            self._err = ""
            self._restarts = 0
            self._chunks = []
            self._sr = int(getattr(self, "_sr", 0) or 0)
            self._rec = True
            self._final_evt.clear()
            self._req = req
            try:
                self._task = self._recognizer.recognitionTaskWithRequest_resultHandler_(
                    req, self._handler)
            except Exception as e:
                self._req = None
                self._rec = False
                return False, f"{type(e).__name__}: {e}"
            self._listening = True
        return True, ""

    def warm(self, hold: float = 0.35) -> None:
        """Open + close one throwaway utterance so the *first* real click does
        not pay the speech service's one-off connect cost.

        Measured without this: the first begin() costs ~112 ms and every later
        one ~0.9 ms.  With it, all of them are ~1 ms.
        """
        try:
            ok, _ = self.begin()
            if not ok:
                return
            time.sleep(hold)
            self.cancel()
        except Exception:
            pass

    def partial(self) -> str:
        return self._full_text(self._partial)

    def end(self, timeout: float = 0.9, stable: float = 0.35) -> str:
        """Close the utterance and return the sentence as fast as possible.

        Two shortcuts:
          * if the partial has not changed for ``stable`` seconds the
            recogniser has converged and that text *is* the sentence — return
            it immediately instead of waiting for the final callback;
          * otherwise wait for the final result, but only ``timeout`` (0.9 s).
            The old 2.0 s ceiling was hit often, and it was dead time: the
            words were already on screen.

        The utterance's audio is kept in ``last_wav`` whatever happens, so the
        caller can hand it to Whisper for the accurate sentence.
        """
        with self._lock:
            if not self._listening and self._req is None:
                return ""
            self._listening = False
            self._rec = False
            req, task = self._req, self._task
            part = (self._partial or "").strip()
            part_t = float(self._partial_t or 0.0)
            self._req = None
            self._task = None
            chunks, sr = self._chunks, self._sr
            self._chunks = []
        # the wav is cheap (one concat) and must not be lost if the final
        # callback is slow
        try:
            self.last_wav = _wav16k(chunks, sr)
        except Exception:
            self.last_wav = b""
        if part and (time.perf_counter() - part_t) >= stable:
            self._cancel_task(task)
            return self._full_text(part)
        if req is not None:
            try:
                req.endAudio()
            except Exception:
                pass
            _wait_event(self._final_evt, timeout)
        with self._lock:
            text = self._full_text(self._final or self._partial or part)
        self._cancel_task(task)
        return text

    @staticmethod
    def _cancel_task(task) -> None:
        if task is not None:
            try:
                task.cancel()
            except Exception:
                pass

    def cancel(self) -> None:
        with self._lock:
            self._listening = False
            self._rec = False
            req, task = self._req, self._task
            self._req = None
            self._task = None
            self._chunks = []
        try:
            if req is not None:
                req.endAudio()
        except Exception:
            pass
        try:
            if task is not None:
                task.cancel()
        except Exception:
            pass

    # -- text bookkeeping (the smoothness part) -----------------------------
    def _full_text(self, extra: str = "") -> str:
        head = str(self._committed or "").strip()
        tail = str(extra or "").strip()
        if head and tail and tail.lower().startswith(head.lower()):
            tail = tail[len(head):].strip()
        return " ".join((head + " " + tail).split()) if (head or tail) else ""

    def _commit(self, text: str) -> None:
        """Append a finished fragment so the next task continues after it."""
        text = " ".join(str(text or "").split())
        if not text:
            return
        head = str(self._committed or "")
        if head and (text.lower() == head.lower() or head.lower().endswith(text.lower())):
            return
        self._committed = (head + " " + text).strip() if head else text

    def _restart(self) -> None:
        """Open a fresh recognition task — the transcript keeps going.

        Runs on the main queue (the result handler's queue), which is where
        SFSpeechRecognizer wants its tasks created.
        """
        with self._lock:
            if not self._listening or self._restarts >= self.MAX_RESTARTS:
                return
            self._restarts += 1
            old = self._task
            rec = self._recognizer
        self._cancel_task(old)
        if rec is None:
            return
        try:
            import Speech
            req = Speech.SFSpeechAudioBufferRecognitionRequest.alloc().init()
        except Exception as e:
            self._err = f"{type(e).__name__}: {e}"
            return
        self._configure(req)
        with self._lock:
            if not self._listening:
                return
            self._req = req
            self._partial = ""
            self._partial_t = time.perf_counter()
            self._final_evt.clear()
            try:
                self._task = rec.recognitionTaskWithRequest_resultHandler_(
                    req, self._handler)
            except Exception as e:
                self._err = f"{type(e).__name__}: {e}"

    # -- internals ---------------------------------------------------------
    def _handler(self, result, error):
        try:
            if error is not None:
                try:
                    self._err = str(error.localizedDescription() or error)
                except Exception:
                    self._err = str(error)
                if self._listening:
                    # a transient error (1101/203/1110 "no speech") must not
                    # freeze the bar: carry the words over and listen on
                    self._commit(self._partial)
                    self._partial = ""
                    self._restart()
                return
            if result is None:
                return
            try:
                text = str(result.bestTranscription().formattedString() or "")
            except Exception:
                text = ""
            if text:
                if text != self._partial:
                    self._partial_t = time.perf_counter()
                self._partial = text
                _ST["transcript"] = self._full_text(text)
                _repaint()
            try:
                if bool(result.isFinal()):
                    self._final = text
                    if self._listening:
                        # Apple closed the utterance by itself (a pause, the
                        # server's ceiling).  Keep the words and re-open.
                        self._commit(text)
                        self._partial = ""
                        self._restart()
                        return
                    self._final_evt.set()
            except Exception:
                pass
        except Exception:
            pass

    def _run(self):
        try:
            import Speech
            import Foundation
            import AVFoundation
        except Exception as e:
            self._arm_err = f"Apple Speech framework is not available ({e})"
            self._arm_evt.set()
            return
        engine = None
        inp = None
        try:
            rec = Speech.SFSpeechRecognizer.alloc().initWithLocale_(
                Foundation.NSLocale.localeWithLocaleIdentifier_(self.lang))
            if rec is None or not rec.isAvailable():
                self._arm_err = f"Apple speech recognition is not available for '{self.lang}'"
                self._arm_evt.set()
                return
            self._recognizer = rec

            engine = AVFoundation.AVAudioEngine.alloc().init()
            inp = engine.inputNode()
            fmt = inp.outputFormatForBus_(0)
            try:
                self._sr = int(fmt.sampleRate())
            except Exception:
                self._sr = 0

            def _tap(buffer, _when):
                r = self._req
                # the meter: measured on every buffer, whether or not a
                # recognition request is open, so the bar breathes even
                # before you tap
                try:
                    _set_level(_rms_of(buffer))
                except Exception:
                    pass
                if self._rec:
                    # keep the audio of this utterance for the accurate pass
                    try:
                        blk = _block_floats(buffer)
                        if blk is not None:
                            self._chunks.append(blk)
                    except Exception:
                        pass
                if r is not None:
                    try:
                        r.appendAudioPCMBuffer_(buffer)
                    except Exception:
                        pass
            # The input node ignores this and hands over the device block
            # (measured: 4800 frames = 100 ms on this Mac); the smaller ask is
            # kept for devices that honour it.
            inp.installTapOnBus_bufferSize_format_block_(0, 512, fmt, _tap)
            engine.prepare()
            ok, err = engine.startAndReturnError_(None)
            if not ok:
                self._arm_err = f"could not start the microphone ({err})"
                self._arm_evt.set()
                return
            self._engine = engine
            self._input = inp
            self._armed = True
            _ST["warm"] = True
            self._arm_evt.set()

            # idle: audio keeps flowing into the tap, nothing is recognised
            # until begin() installs a request.
            while not self._stop.is_set():
                self._stop.wait(0.2)
        except Exception as e:
            self._arm_err = f"{type(e).__name__}: {e}"
        finally:
            self._armed = False
            _ST["warm"] = False
            try:
                if engine is not None:
                    engine.stop()
            except Exception:
                pass
            try:
                if inp is not None:
                    inp.removeTapOnBus_(0)
            except Exception:
                pass
            try:
                self._arm_evt.set()
            except Exception:
                pass
