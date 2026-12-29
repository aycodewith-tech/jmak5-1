# ---------------------------------------------------------------------------
# the Voice settings window — opened by the gear in the bar
# ---------------------------------------------------------------------------
#: control references of the open window (None when it is closed)
_SET = {"panel": None, "ctrl": None, "fields": {}, "monitor": None,
        "capturing": False, "err": ""}
#: the `say -v ?` list is slow (~180 ms) — read it once
_VOICES = {"at": 0.0, "list": []}


def voice_list() -> list:
    """Installed macOS voices as ``[(name, locale), ...]``, English first."""
    now = time.time()
    if _VOICES["list"] and now - float(_VOICES["at"]) < 300.0:
        return list(_VOICES["list"])
    out = []
    try:
        txt = subprocess.run(["/usr/bin/say", "-v", "?"], capture_output=True,
                             text=True, timeout=12).stdout or ""
        for line in txt.splitlines():
            m = re.match(r"^(.+?)\s{2,}([a-z]{2}_[A-Z]{2})\s+#", line)
            if not m:
                continue
            name = m.group(1).strip()
            loc = m.group(2)
            # the novelty voices (Bells, Boing, Whisper…) are not speech
            if loc.startswith("en") and name.split(" ")[0] in (
                    "Bells", "Boing", "Bubbles", "Cellos", "Good", "Bad", "Bahh",
                    "Jester", "Organ", "Superstar", "Trinoids", "Wobble",
                    "Albert", "Fred", "Junior", "Kathy", "Ralph", "Grandma",
                    "Grandpa", "Rocko", "Sandy", "Shelley", "Flo", "Eddy", "Reed"):
                continue
            out.append((name, loc))
    except Exception:
        pass
    out.sort(key=lambda t: (0 if t[1].startswith("en") else 1, t[0]))
    _VOICES["list"] = out
    _VOICES["at"] = time.time()
    return list(out)


def settings_state() -> dict:
    """Everything the settings window shows, as plain data (HTTP + tests)."""
    c = _cfg()
    return {
        "stt_engine": c.get("stt_engine", "hybrid"),
        "stt_accent": c.get("stt_accent", "auto"),
        "stt_model": c.get("stt_model", "whisper-large-v3"),
        "stt_refine": bool(c.get("stt_refine", True)),
        "stt_punctuation": bool(c.get("stt_punctuation", True)),
        "on_device": c.get("on_device", "auto"),
        "tts_voice": c.get("tts_voice", ""),
        "tts_rate": float(c.get("tts_rate", 1.0) or 1.0),
        "auto_speak": bool(c.get("auto_speak", True)),
        "hotkey": c.get("hotkey", DEFAULT_HOTKEY),
        "hotkey_mode": c.get("hotkey_mode", "toggle"),
        "whisper_ready": whisper_ready(),
        "whisper_provider": (whisper_cfgs()[0]["provider"] if whisper_cfgs() else ""),
        "hotkey_ok": bool(_HOTKEY.get("ok")),
        "hotkey_error": _HOTKEY.get("error", ""),
        "language": _accent_locale(),
        "layout": c.get("layout", LAYOUT_VERSION),
    }


def open_settings() -> dict:
    """Show the Voice settings window (STT · TTS · hotkey)."""
    r = {"ok": False}
    box = {}

    def _do():
        try:
            box["r"] = _build_settings()
        except Exception as e:
            _SET["err"] = f"{type(e).__name__}: {e}"
            box["r"] = {"ok": False, "error": _SET["err"]}
    if _main(_do) and "r" not in box:
        box["r"] = {"ok": True, "native": True, "error": ""}
    return box.get("r", {"ok": False, "error": _UI.get("err") or "could not open the settings window"})


def close_settings() -> dict:
    p = _SET.get("panel")
    if p is None:
        return {"ok": True, "open": False}
    try:
        _stop_capture()
        p.orderOut_(None)
    except Exception:
        pass
    return {"ok": True, "open": False}


def _stop_capture() -> None:
    m = _SET.get("monitor")
    _SET["monitor"] = None
    _SET["capturing"] = False
    if m is not None:
        try:
            import Cocoa
            Cocoa.NSEvent.removeMonitor_(m)
        except Exception:
            pass


def _build_settings():
    """Create (or re-focus) the settings window.  MUST be on the main thread."""
    import Cocoa

    if _SET.get("panel") is not None:
        try:
            _sync_settings()
            _SET["panel"].makeKeyAndOrderFront_(None)
            Cocoa.NSApplication.sharedApplication().activateIgnoringOtherApps_(True)
            return {"ok": True, "native": True, "reused": True}
        except Exception as e:
            _SET["err"] = f"{type(e).__name__}: {e}"
            return {"ok": False, "error": _SET["err"]}

    W, H = 540.0, 596.0
    st = settings_state()

    win = Cocoa.NSPanel.alloc().initWithContentRect_styleMask_backing_defer_(
        Cocoa.NSMakeRect(0, 0, W, H),
        Cocoa.NSWindowStyleMaskTitled | Cocoa.NSWindowStyleMaskClosable,
        Cocoa.NSBackingStoreBuffered, False)
    win.setTitle_("Sky voice — settings")
    win.setLevel_(Cocoa.NSFloatingWindowLevel)
    win.setReleasedWhenClosed_(False)
    try:
        win.setAppearance_(Cocoa.NSAppearance.appearanceNamed_("NSAppearanceNameDarkAqua"))
    except Exception:
        pass
    try:
        win.setBackgroundColor_(Cocoa.NSColor.colorWithCalibratedRed_green_blue_alpha_(
            0.086, 0.094, 0.118, 1.0))
    except Exception:
        pass
    win.center()
    root = win.contentView()

    SECT = Cocoa.NSFont.systemFontOfSize_weight_(11.0, Cocoa.NSFontWeightBold)
    LBL = Cocoa.NSFont.systemFontOfSize_(12.5)
    HINT = Cocoa.NSFont.systemFontOfSize_(11.0)
    col_sec = Cocoa.NSColor.colorWithCalibratedRed_green_blue_alpha_(0.55, 0.72, 1.0, 1.0)
    col_txt = Cocoa.NSColor.colorWithCalibratedWhite_alpha_(0.92, 1.0)
    col_dim = Cocoa.NSColor.colorWithCalibratedWhite_alpha_(0.62, 1.0)
    col_warn = Cocoa.NSColor.colorWithCalibratedRed_green_blue_alpha_(1.0, 0.66, 0.52, 1.0)

    def lab(text, x, y, w, h=18.0, font=None, color=None):
        f = Cocoa.NSTextField.labelWithString_(text)
        f.setFrame_(Cocoa.NSMakeRect(x, y, w, h))
        try:
            f.setFont_(font or LBL)
        except Exception:
            pass
        try:
            f.setTextColor_(color or col_txt)
        except Exception:
            pass
        try:
            f.setDrawsBackground_(False)
        except Exception:
            pass
        root.addSubview_(f)
        return f

    def section(text, y):
        lab(text.upper(), 22.0, y, W - 44.0, 16.0, SECT, col_sec)
        line = Cocoa.NSBox.alloc().initWithFrame_(Cocoa.NSMakeRect(22.0, y - 6.0, W - 44.0, 1.0))
        try:
            line.setBoxType_(Cocoa.NSBoxSeparator)
        except Exception:
            pass
        try:
            root.addSubview_(line)
        except Exception:
            pass

    def popup(x, y, w, items, selected, action):
        p = Cocoa.NSPopUpButton.alloc().initWithFrame_pullsDown_(
            Cocoa.NSMakeRect(x, y, w, 26.0), False)
        p.addItemsWithTitles_(items)
        if selected in items:
            p.selectItemWithTitle_(selected)
        p.setTarget_(_SET["ctrl"])
        p.setAction_(action)
        root.addSubview_(p)
        return p

    def check(x, y, w, title, on, action):
        b = Cocoa.NSButton.alloc().initWithFrame_(Cocoa.NSMakeRect(x, y, w, 22.0))
        try:
            b.setButtonType_(getattr(Cocoa, "NSButtonTypeSwitch", 3))
        except Exception:
            pass
        b.setTitle_(title)
        try:
            b.setFont_(LBL)
        except Exception:
            pass
        b.setState_(1 if on else 0)
        b.setTarget_(_SET["ctrl"])
        b.setAction_(action)
        root.addSubview_(b)
        return b

    fields = {}

    # ---------------- voice to text --------------------------------------
    y = H - 44.0
    section("Voice to text", y)
    y -= 40.0
    lab("Engine", 24.0, y)
    fields["stt_engine"] = popup(140.0, y - 4.0, 376.0, [
        "Hybrid — Apple live + Whisper accurate",
        "Apple Speech only (fast, offline)",
        "Whisper only (most accurate)",
    ], {
        "hybrid": "Hybrid — Apple live + Whisper accurate",
        "apple": "Apple Speech only (fast, offline)",
        "whisper": "Whisper only (most accurate)",
    }.get(st["stt_engine"], "Hybrid — Apple live + Whisper accurate"), "onChange:")

    y -= 36.0
    lab("Accent", 24.0, y)
    fields["stt_accent"] = popup(140.0, y - 4.0, 376.0,
                                  [ACCENT_LABELS.get(a, a) for a in ACCENTS],
                                  ACCENT_LABELS.get(st["stt_accent"], ACCENT_LABELS["auto"]),
                                  "onChange:")

    y -= 36.0
    lab("Whisper model", 24.0, y)
    fields["stt_model"] = popup(140.0, y - 4.0, 376.0, list(WHISPER_MODELS),
                                st["stt_model"] if st["stt_model"] in WHISPER_MODELS
                                else WHISPER_MODELS[0], "onChange:")

    y -= 34.0
    fields["stt_refine"] = check(140.0, y, 376.0,
                                 "Let Whisper write the sentence (much better with accents)",
                                 st["stt_refine"], "onChange:")
    y -= 28.0
    fields["stt_punctuation"] = check(140.0, y, 376.0, "Add punctuation",
                                       st["stt_punctuation"], "onChange:")
    y -= 28.0
    fields["on_device"] = check(140.0, y, 376.0,
                                 "On-device recognition only (faster, less accurate)",
                                 st["on_device"] == "always", "onChange:")
    y -= 24.0
    hint = ("Whisper key: " + (st["whisper_provider"] or "none configured")
            ) if st["whisper_ready"] else "No OpenAI/Groq key — add one in Settings ▸ Keys to enable Whisper"
    lab(hint, 140.0, y, 376.0, 16.0, HINT, col_dim if st["whisper_ready"] else col_warn)

    # ---------------- text to voice ---------------------------------------
    y -= 36.0
    section("Text to voice", y)
    y -= 40.0
    voices = voice_list()
    v_items = ["System default"] + ["%s  (%s)" % (n, l) for n, l in voices]
    cur_voice = st["tts_voice"]
    cur_sel = "System default"
    for n, l in voices:
        if n == cur_voice:
            cur_sel = "%s  (%s)" % (n, l)
    lab("Voice", 24.0, y)
    fields["tts_voice"] = popup(140.0, y - 4.0, 376.0, v_items, cur_sel, "onChange:")
    fields["_voices"] = voices

    y -= 38.0
    lab("Rate", 24.0, y)
    sl = Cocoa.NSSlider.alloc().initWithFrame_(Cocoa.NSMakeRect(140.0, y - 2.0, 300.0, 22.0))
    sl.setMinValue_(0.5)
    sl.setMaxValue_(2.0)
    sl.setDoubleValue_(float(st["tts_rate"]))
    try:
        sl.setContinuous_(True)
    except Exception:
        pass
    sl.setTarget_(_SET["ctrl"])
    sl.setAction_("onRate:")
    root.addSubview_(sl)
    fields["tts_rate"] = sl
    fields["rate_lbl"] = lab("%.2fx" % float(st["tts_rate"]), 448.0, y, 70.0, 18.0, LBL, col_txt)

    y -= 30.0
    fields["auto_speak"] = check(140.0, y, 220.0, "Speak the answer",
                                  st["auto_speak"], "onChange:")
    pv = Cocoa.NSButton.alloc().initWithFrame_(Cocoa.NSMakeRect(370.0, y - 2.0, 146.0, 26.0))
    pv.setTitle_("Preview voice")
    pv.setBezelStyle_(getattr(Cocoa, "NSBezelStyleRounded", 1))
    pv.setTarget_(_SET["ctrl"])
    pv.setAction_("onPreview:")
    root.addSubview_(pv)

    # ---------------- hotkey ----------------------------------------------
    y -= 40.0
    section("Hotkey", y)
    y -= 40.0
    lab("Mode", 24.0, y)
    fields["hotkey_mode"] = popup(140.0, y - 4.0, 376.0, [
        "Tap to toggle — tap once to talk, again to send",
        "Hold to talk — hold the key while you speak",
    ], ("Hold to talk — hold the key while you speak"
        if st["hotkey_mode"] == "hold" else
        "Tap to toggle — tap once to talk, again to send"), "onChange:")

    y -= 38.0
    lab("Key", 24.0, y)
    fields["hotkey_lbl"] = lab(_pretty_hotkey(st["hotkey"]), 140.0, y, 240.0, 20.0, LBL, col_txt)
    cap = Cocoa.NSButton.alloc().initWithFrame_(Cocoa.NSMakeRect(386.0, y - 4.0, 130.0, 26.0))
    cap.setTitle_("Capture key…")
    cap.setBezelStyle_(getattr(Cocoa, "NSBezelStyleRounded", 1))
    cap.setTarget_(_SET["ctrl"])
    cap.setAction_("onCapture:")
    root.addSubview_(cap)
    fields["capture_btn"] = cap

    y -= 26.0
    fields["status"] = lab("", 140.0, y, 376.0, 17.0, HINT, col_dim)

    # ---------------- close ------------------------------------------------
    cb = Cocoa.NSButton.alloc().initWithFrame_(Cocoa.NSMakeRect(W - 130.0, 20.0, 108.0, 30.0))
    cb.setTitle_("Close")
    cb.setBezelStyle_(getattr(Cocoa, "NSBezelStyleRounded", 1))
    try:
        cb.setKeyEquivalent_("\r")
    except Exception:
        pass
    cb.setTarget_(_SET["ctrl"])
    cb.setAction_("onClose:")
    root.addSubview_(cb)

    _SET["fields"] = fields
    _SET["panel"] = win
    _refresh_status()
    win.makeKeyAndOrderFront_(None)
    try:
        Cocoa.NSApplication.sharedApplication().activateIgnoringOtherApps_(True)
    except Exception:
        pass
    _ST["settings_open"] = True
    return {"ok": True, "native": True, "reused": False, "size": [W, H]}


def _pretty_hotkey(spec: str) -> str:
    try:
        import ptt
        return ptt.pretty_key_spec(spec or "")
    except Exception:
        return str(spec or "")


def _refresh_status() -> None:
    f = (_SET.get("fields") or {}).get("status")
    if f is None:
        return
    try:
        ok = bool(_HOTKEY.get("ok"))
        err = str(_HOTKEY.get("error") or "")
        if _SET.get("capturing"):
            f.setStringValue_("Press the key combination now… (Esc cancels)")
            try:
                f.setTextColor_(Cocoa_warn())
            except Exception:
                pass
            return
        if ok:
            f.setStringValue_("Active — %s" % _pretty_hotkey(_HOTKEY.get("spec") or _cfg().get("hotkey") or ""))
        else:
            f.setStringValue_("Not registered: " + (err or "no permission"))
    except Exception:
        pass


def Cocoa_warn():
    import Cocoa
    return Cocoa.NSColor.colorWithCalibratedRed_green_blue_alpha_(1.0, 0.66, 0.52, 1.0)


def _sync_settings() -> None:
    """Re-read the config into the open window (after an external change)."""
    f = _SET.get("fields") or {}
    st = settings_state()
    try:
        f["stt_refine"].setState_(1 if st["stt_refine"] else 0)
        f["stt_punctuation"].setState_(1 if st["stt_punctuation"] else 0)
        f["on_device"].setState_(1 if st["on_device"] == "always" else 0)
        f["auto_speak"].setState_(1 if st["auto_speak"] else 0)
        f["tts_rate"].setDoubleValue_(float(st["tts_rate"]))
        f["rate_lbl"].setStringValue_("%.2fx" % float(st["tts_rate"]))
        f["hotkey_lbl"].setStringValue_(_pretty_hotkey(st["hotkey"]))
    except Exception:
        pass
    _refresh_status()


def capture_hotkey_result(spec: str) -> dict:
    """A captured key combination was pressed in the settings window."""
    try:
        import ptt
        norm = ptt.normalize_key_spec(spec)
    except Exception:
        norm = ""
    if not norm:
        return {"ok": False, "error": "that key cannot be used as a global shortcut"}
    r = set_settings({"hotkey": norm})
    f = (_SET.get("fields") or {}).get("hotkey_lbl")
    if f is not None:
        try:
            f.setStringValue_(_pretty_hotkey(norm))
        except Exception:
            pass
    _refresh_status()
    return {"ok": bool(r.get("settings", {}).get("hotkey") == norm), "hotkey": norm,
            "hotkey_ok": bool(_HOTKEY.get("ok")), "error": _HOTKEY.get("error", "")}


# --- the controls' target ------------------------------------------------
_CTRL = {"obj": None}
_ENGINES = ["hybrid", "apple", "whisper"]
_MOD_KEYS = {55, 54, 56, 60, 58, 61, 59, 62}


def _ctrl():
    """One NSObject target for every control in the window (selectors!)."""
    if _CTRL["obj"] is not None:
        return _CTRL["obj"]
    import Cocoa

    class _SkySettingsCtrl(Cocoa.NSObject):
        def onChange_(self, sender):
            try:
                _apply_from_ui()
            except Exception as e:
                _SET["err"] = f"{type(e).__name__}: {e}"

        def onRate_(self, sender):
            try:
                v = round(float(sender.doubleValue()), 2)
                f = (_SET.get("fields") or {}).get("rate_lbl")
                if f is not None:
                    f.setStringValue_("%.2fx" % v)
                set_settings({"tts_rate": v})
            except Exception:
                pass

        def onPreview_(self, sender):
            _preview_tts()

        def onCapture_(self, sender):
            _start_capture()

        def onClose_(self, sender):
            close_settings()
            _ST["settings_open"] = False

    _CTRL["obj"] = _SkySettingsCtrl.alloc().init()
    return _CTRL["obj"]


def _apply_from_ui() -> dict:
    """Read every control and save it (one config write per change)."""
    f = _SET.get("fields") or {}
    if not f:
        return {}
    out = {}
    for key, table in (("stt_engine", _ENGINES), ("stt_accent", ACCENTS),
                       ("stt_model", WHISPER_MODELS)):
        try:
            i = int(f[key].indexOfSelectedItem())
            if 0 <= i < len(table):
                out[key] = table[i]
        except Exception:
            pass
    try:
        out["stt_refine"] = bool(f["stt_refine"].state())
        out["stt_punctuation"] = bool(f["stt_punctuation"].state())
        out["on_device"] = "always" if f["on_device"].state() else "auto"
        out["auto_speak"] = bool(f["auto_speak"].state())
    except Exception:
        pass
    try:
        i = int(f["tts_voice"].indexOfSelectedItem())
        voices = f.get("_voices") or []
        out["tts_voice"] = "" if i <= 0 else voices[i - 1][0]
    except Exception:
        pass
    try:
        out["tts_rate"] = round(float(f["tts_rate"].doubleValue()), 2)
    except Exception:
        pass
    try:
        i = int(f["hotkey_mode"].indexOfSelectedItem())
        out["hotkey_mode"] = "hold" if i == 1 else "toggle"
    except Exception:
        pass
    return set_settings(out)


def _preview_tts() -> dict:
    """Say one sentence with the current voice + rate (the preview button)."""
    sentence = "This is how JMAK5 will sound when it answers you."
    try:
        _shut_up()
        argv = _Tts()._args() + [sentence]
        p = subprocess.Popen(argv)
        _SPEAK["proc"] = p
        return {"ok": True, "argv": argv[:-1]}
    except Exception as e:
        return {"ok": False, "error": f"{type(e).__name__}: {e}"}


def _start_capture() -> dict:
    """Arm the key monitor: the next combination becomes the hotkey."""
    import Cocoa
    if _SET.get("capturing"):
        _stop_capture()
        _refresh_status()
        return {"ok": True, "capturing": False}
    try:
        mon = Cocoa.NSEvent.addLocalMonitorForEventsMatchingMask_handler_(
            getattr(Cocoa, "NSEventMaskKeyDown", 1 << 10), _capture_handler)
        _SET["monitor"] = mon
        _SET["capturing"] = True
    except Exception as e:
        _SET["capturing"] = False
        _SET["err"] = f"{type(e).__name__}: {e}"
        return {"ok": False, "error": _SET["err"]}
    _refresh_status()
    return {"ok": True, "capturing": True}


def _capture_handler(event):
    """One keyDown while capturing: build the spec, save it, stop listening."""
    import Cocoa
    try:
        kc = int(event.keyCode())
        if kc == 53:                                   # Esc cancels
            _stop_capture()
            _refresh_status()
            return None
        if kc in _MOD_KEYS:                            # a bare modifier
            return None
        fl = int(event.modifierFlags())
        mods = []
        if fl & int(getattr(Cocoa, "NSEventModifierFlagControl", 1 << 18)):
            mods.append("ctrl")
        if fl & int(getattr(Cocoa, "NSEventModifierFlagOption", 1 << 19)):
            mods.append("alt")
        if fl & int(getattr(Cocoa, "NSEventModifierFlagShift", 1 << 17)):
            mods.append("shift")
        if fl & int(getattr(Cocoa, "NSEventModifierFlagCommand", 1 << 20)):
            mods.append("cmd")
        key = ""
        try:
            import ptt
            key = ptt._MAC_VK.get(kc, "") or ""
        except Exception:
            key = ""
        if not key:
            return None
        # a bare letter would hijack typing everywhere: require a modifier,
        # unless it is a function key
        if not mods and not re.match(r"^f\d+$", key):
            try:
                f = (_SET.get("fields") or {}).get("status")
                if f is not None:
                    f.setStringValue_("Add a modifier (⌘ ⌥ ⌃ ⇧) — or use a function key")
            except Exception:
                pass
            return None
        _stop_capture()
        capture_hotkey_result("+".join(mods + [key]))
        _refresh_status()
    except Exception as e:
        _SET["err"] = f"{type(e).__name__}: {e}"
        _stop_capture()
    return None
