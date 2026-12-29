_SENT_RE = re.compile(r"(?<=[.!?\u2026])\s+")

#: characters of streamed speech allowed before the run ends; a longer answer
#: is handed to the summariser at the end instead of being read out in full
_STREAM_SPEECH_CAP = 700


def _norm(s: str) -> str:
    return " ".join(str(s or "").lower().split())


def _sentences(text: str):
    """Split into (complete sentences, unfinished tail)."""
    text = " ".join(str(text or "").split())
    if not text:
        return [], ""
    parts = _SENT_RE.split(text)
    if text[-1:] in ".!?\u2026":
        return [p for p in parts if p], ""
    return [p for p in parts[:-1] if p], (parts[-1] if parts else "")


class _Tts:
    """Progressive speech: one ``say`` per sentence, in order, while the agent
    is still writing.

    ``say`` cannot be streamed through stdin: fed on a pipe it waits for EOF
    before it makes a sound (measured: 0.27 s of CPU on a 2.4 s held-open pipe,
    then all the audio at once).  So the queue spawns one ``say`` per finished
    sentence — the ~270 ms process start is paid while the *next* sentence is
    still being generated, which is why the voice starts on the first full stop
    instead of after the whole answer.
    """

    def __init__(self):
        self.cv = threading.Condition()
        self.q = []
        self.proc = None
        self.thread = None
        self.streaming = False
        self.said = ""          # what has already been handed to `say`
        self.pend = ""          # an unfinished sentence waiting for its full stop

    # -- public ------------------------------------------------------------
    def enqueue(self, sentence: str) -> None:
        sentence = " ".join(str(sentence or "").split())
        if not sentence:
            return
        with self.cv:
            self.q.append(sentence)
            self._kick()

    def hold(self) -> None:
        with self.cv:
            self.streaming = True

    def feed(self, text: str) -> None:
        """Speak whatever part of ``text`` is complete, sentence by sentence."""
        text = " ".join(str(text or "").split())
        if not text or len(self.said) >= _STREAM_SPEECH_CAP:
            return
        said_key, key = _norm(self.said), _norm(text)
        if said_key and key.startswith(said_key):
            delta = text[len(self.said):].strip()
        elif said_key and key == said_key:
            return
        else:
            delta = text                      # a new round: new content
            self.pend = ""
        body = (self.pend + " " + delta).strip() if self.pend else delta
        done, tail = _sentences(body)
        self.pend = tail
        for s in done:
            if len(self.said) >= _STREAM_SPEECH_CAP:
                break
            self.said = (self.said + " " + s).strip()
            self.enqueue(s)

    def flush(self, rest: str = "") -> None:
        """End of the run: say whatever is still owed, then go quiet."""
        rest = " ".join(str(rest or "").split())
        tail = self.pend
        self.pend = ""
        body = (tail + " " + rest).strip() if (tail and rest) else (rest or tail)
        if body:
            self.said = (self.said + " " + body).strip()
            self.enqueue(body)
        with self.cv:
            self.streaming = False
            self.cv.notify_all()

    def hush(self) -> None:
        """Interrupt: drop the queue and kill the sentence being spoken."""
        with self.cv:
            self.q = []
            self.streaming = False
            self.pend = ""
            self.said = ""
            p = self.proc
            self.cv.notify_all()
        if p is not None:
            try:
                p.terminate()
            except Exception:
                pass

    def busy(self) -> bool:
        with self.cv:
            return bool(self.q or self.proc is not None or self.streaming)

    # -- internals ----------------------------------------------------------
    def _kick(self):
        if self.thread is None or not self.thread.is_alive():
            self.thread = threading.Thread(target=self._run, daemon=True,
                                           name="sky-tts")
            self.thread.start()
        self.cv.notify_all()

    def _args(self):
        argv = ["/usr/bin/say"]
        try:
            agent = _CONTEXT.get("agent")
            v = (agent.settings.get("voice") or {}) if agent is not None else {}
            name = str(v.get("tts_voice") or v.get("say_voice") or "").strip()
            if name:
                argv += ["-v", name]
            rate = int(v.get("tts_rate") or 0)
            if rate:
                argv += ["-r", str(rate)]
        except Exception:
            pass
        return argv

    def _run(self):
        while True:
            with self.cv:
                while not self.q and self.streaming:
                    self.cv.wait(0.4)
                if not self.q:
                    self.thread = None
                    self.proc = None
                    break
                sentence = self.q.pop(0)
            try:
                p = subprocess.Popen(self._args() + [sentence])
                with self.cv:
                    self.proc = p
                p.wait(timeout=180)
            except Exception:
                pass
            with self.cv:
                self.proc = None
        # the queue drained — if the run is over there is nothing left to say
        if not _RUN["active"] and _ST["phase"] == "speaking":
            _set_phase("idle")
            _anim(False)
            _repaint()


_TTS = _Tts()


def _spoken(text: str) -> str:
    """Shorten a long answer with JMAK5's own summariser (voice.py)."""
    try:
        import voice
        d = voice.summarize_for_speech(text or "")
        out = str((d or {}).get("spoken") or "").strip()
        if out:
            return out
    except Exception:
        pass
    return _clip(text, 600)


def _speak_stream(text: str) -> None:
    """Called for every streamed chunk of the answer (agent still working)."""
    try:
        if not _cfg().get("auto_speak", True):
            return
        _TTS.hold()
        _TTS.feed(text)
        if _ST["phase"] != "speaking":
            _set_phase("speaking")
        _anim(True)
        _repaint()
    except Exception as e:
        _UI["err"] = f"stream-speak: {type(e).__name__}: {e}"


def _speak(text: str) -> None:
    """Speak a finished answer from the start (no streaming happened)."""
    spoken = _spoken(text)
    if not spoken:
        return
    _SPEAK["text"] = spoken
    _TTS.hold()
    _TTS.enqueue(spoken)
    _set_phase("speaking")
    _anim(True)
    _repaint()
    _TTS.flush("")


def _speak_final(text: str) -> None:
    """End of the run: say whatever the streaming pass did not already say."""
    try:
        if not _cfg().get("auto_speak", True):
            return
        full = _spoken(text)
        said = _TTS.said
        rest = ""
        if not said:
            rest = full
        elif _norm(full).startswith(_norm(said)):
            rest = full[len(said):].strip()
        if rest:
            _TTS.flush(rest)
        else:
            _TTS.flush("")
        if _ST["phase"] != "speaking":
            _set_phase("speaking")
        _anim(True)
        _repaint()
    except Exception as e:
        _UI["err"] = f"speak-final: {type(e).__name__}: {e}"


def _shut_up() -> None:
    """Stop talking right now (interrupt / hide / new utterance)."""
    try:
        _TTS.hush()
    except Exception:
        pass
    p = _SPEAK.get("proc")
    _SPEAK["proc"] = None
    if p is not None:
        try:
            p.terminate()
        except Exception:
            pass
    _SPEAK["text"] = ""
