# ---------------------------------------------------------------------------
# painting — plain functions (see the note in _build_panel about selectors)
# ---------------------------------------------------------------------------
def _p_col(C, r, g, b, a=1.0):
    return C.NSColor.colorWithCalibratedRed_green_blue_alpha_(r, g, b, a)


def _p_ring(C, cx, cy, r, width, color):
    p = C.NSBezierPath.bezierPathWithOvalInRect_(C.NSMakeRect(cx - r, cy - r, 2 * r, 2 * r))
    p.setLineWidth_(width)
    color.set()
    p.stroke()


def _p_disc(C, cx, cy, r, color):
    p = C.NSBezierPath.bezierPathWithOvalInRect_(C.NSMakeRect(cx - r, cy - r, 2 * r, 2 * r))
    color.set()
    p.fill()


def _p_round(C, x, y, w, h, r):
    """A rounded-rect path (radius clamped so it can never invert)."""
    r = max(0.0, min(float(r), min(w, h) / 2.0))
    return C.NSBezierPath.bezierPathWithRoundedRect_xRadius_yRadius_(
        C.NSMakeRect(x, y, w, h), r, r)


def _p_card(C, x, y, w, h, r, c_top, c_bot):
    """Fill a rounded rect with a vertical two-stop gradient."""
    p = _p_round(C, x, y, w, h, r)
    try:
        g = C.NSGradient.alloc().initWithStartingColor_endingColor_(c_bot, c_top)
        g.drawInBezierPath_angle_(p, 90.0)
    except Exception:
        c_top.set()
        p.fill()
    return p


def _p_mic(C, cx, cy, color, scale=1.0):
    """A microphone glyph: capsule body + cradle arc + stem."""
    bw, bh = 11.0 * scale, 19.0 * scale
    body = C.NSBezierPath.bezierPathWithRoundedRect_xRadius_yRadius_(
        C.NSMakeRect(cx - bw / 2.0, cy - bh / 2.0 + 3.5 * scale, bw, bh),
        bw / 2.0, bw / 2.0)
    color.set()
    body.fill()
    cradle = C.NSBezierPath.bezierPath()
    cradle.appendBezierPathWithArcWithCenter_radius_startAngle_endAngle_clockwise_(
        C.NSMakePoint(cx, cy + 1.0 * scale), 10.5 * scale, 200.0, 340.0, False)
    cradle.setLineWidth_(2.2 * scale)
    cradle.setLineCapStyle_(1)
    color.set()
    cradle.stroke()
    stem = C.NSBezierPath.bezierPath()
    stem.moveToPoint_(C.NSMakePoint(cx, cy - 9.5 * scale))
    stem.lineToPoint_(C.NSMakePoint(cx, cy - 13.5 * scale))
    stem.setLineWidth_(2.2 * scale)
    stem.setLineCapStyle_(1)
    color.set()
    stem.stroke()


def _p_wave(C, cx, cy, color, level, t, n=5, bw=3.4, gap=4.4, span=30.0, floor=2.4):
    """A live level meter: ``n`` rounded bars that breathe with the audio.

    ``level`` is the real RMS of the microphone buffer (0..1).  When there is
    no audio to read (the speaking phase, or a silent room) the bars fall back
    to a gentle synthetic wobble so the control never looks frozen.
    """
    total = n * bw + (n - 1) * gap
    x0 = cx - total / 2.0
    lv = max(0.0, min(1.0, float(level or 0.0)))
    for i in range(n):
        wob = 0.5 + 0.5 * math.sin(t * 8.5 + i * 1.55)
        if lv <= 0.001:
            amp = 0.16 + 0.30 * wob            # breathing, no input yet
        else:
            # centre bars react hardest, like a real voice meter
            shape = 1.0 - abs(i - (n - 1) / 2.0) / max(1.0, (n - 1) / 2.0) * 0.55
            amp = 0.18 + 0.82 * lv * shape * (0.45 + 0.55 * wob)
        hgt = max(floor, span * amp)
        color.set()
        C.NSBezierPath.bezierPathWithRoundedRect_xRadius_yRadius_(
            C.NSMakeRect(x0 + i * (bw + gap), cy - hgt / 2.0, bw, hgt),
            bw / 2.0, bw / 2.0).fill()


def _p_grid(C, cx, cy, color, s=1.0):
    """A four-tile "dashboard" glyph."""
    d = 4.6 * s
    gap = 1.9 * s
    for ix in (-1, 1):
        for iy in (-1, 1):
            ccx = cx + ix * (d + gap) / 2.0
            ccy = cy + iy * (d + gap) / 2.0
            color.set()
            C.NSBezierPath.bezierPathWithRoundedRect_xRadius_yRadius_(
                C.NSMakeRect(ccx - d / 2.0, ccy - d / 2.0, d, d),
                1.5 * s, 1.5 * s).fill()


def _p_x(C, cx, cy, color, s=1.0):
    x = C.NSBezierPath.bezierPath()
    x.moveToPoint_(C.NSMakePoint(cx - 4.0 * s, cy - 4.0 * s))
    x.lineToPoint_(C.NSMakePoint(cx + 4.0 * s, cy + 4.0 * s))
    x.moveToPoint_(C.NSMakePoint(cx + 4.0 * s, cy - 4.0 * s))
    x.lineToPoint_(C.NSMakePoint(cx - 4.0 * s, cy + 4.0 * s))
    x.setLineWidth_(1.7 * s)
    x.setLineCapStyle_(1)
    color.set()
    x.stroke()


def _p_text(C, s, x, y, tw, th, size, color, weight=None, align=0):
    """One line of text, tail-truncated to fit."""
    try:
        font = (C.NSFont.systemFontOfSize_weight_(size, weight)
                if weight is not None else C.NSFont.systemFontOfSize_(size))
        para = C.NSMutableParagraphStyle.alloc().init()
        para.setLineBreakMode_(C.NSLineBreakByTruncatingTail)
        if align:
            para.setAlignment_(align)
        attrs = {C.NSFontAttributeName: font,
                 C.NSForegroundColorAttributeName: color,
                 C.NSParagraphStyleAttributeName: para}
        C.NSString.stringWithString_(s or "").drawInRect_withAttributes_(
            C.NSMakeRect(x, y, tw, th), attrs)
    except Exception as e:
        _UI["err"] = f"text: {type(e).__name__}: {e}"


def _p_wrap(C, s, x, y, tw, th, size, color, weight=None, spacing=2.0):
    """Word-wrapped text that truncates its last visible line."""
    try:
        font = (C.NSFont.systemFontOfSize_weight_(size, weight)
                if weight is not None else C.NSFont.systemFontOfSize_(size))
        para = C.NSMutableParagraphStyle.alloc().init()
        para.setLineBreakMode_(C.NSLineBreakByWordWrapping)
        try:
            para.setLineSpacing_(spacing)
        except Exception:
            pass
        attrs = {C.NSFontAttributeName: font,
                 C.NSForegroundColorAttributeName: color,
                 C.NSParagraphStyleAttributeName: para}
        C.NSString.stringWithString_(s or "").drawWithRect_options_attributes_(
            C.NSMakeRect(x, y, tw, th),
            C.NSStringDrawingUsesLineFragmentOrigin
            | C.NSStringDrawingTruncatesLastVisibleLine,
            attrs)
    except Exception as e:
        _UI["err"] = f"wrap: {type(e).__name__}: {e}"


_ACCENTS = {
    "listening": (0.36, 0.58, 1.00),
    "stopping":  (0.60, 0.64, 0.80),
    "thinking":  (0.58, 0.52, 1.00),
    "speaking":  (0.18, 0.84, 0.58),
    "error":     (1.00, 0.42, 0.38),
}
_IDLE_ACCENT = (0.78, 0.82, 0.95)


def _accent_rgb():
    return _ACCENTS.get(_ST["phase"], _IDLE_ACCENT)


def _accent(C):
    r, g, b = _accent_rgb()
    return _p_col(C, r, g, b)


def _dots(C, x, y, color, t, n=3):
    """Three dots that light up in sequence — the "working" tell."""
    for i in range(n):
        ph = (t * 2.6 - i * 0.22) % 1.0
        a = 0.25 + 0.75 * max(0.0, 1.0 - abs(ph - 0.25) * 3.2)
        _p_disc(C, x + i * 8.0, y, 2.1, _p_col(C, color[0], color[1], color[2],
                                               max(0.15, min(1.0, a))))


# the layout is computed once here so the paint and the hit-test can never drift
def _geom(w, h):
    return {
        "mic_x": 50.0, "mic_y": h / 2.0, "mic_r": 31.0,
        "card_x": 96.0, "card_y": 14.0,
        "card_w": w - 96.0 - 16.0, "card_h": h - 50.0 - 14.0,
        "card_r": 21.0,
        "text_x": 96.0 + 16.0, "text_w": w - 96.0 - 16.0 - 32.0,
        "row_y": h - 40.0, "row_h": 26.0, "row_w": w - 96.0 - 84.0,
        "dash_x": w - 60.0, "dash_y": h - 24.0,
        "close_x": w - 26.0, "close_y": h - 24.0,
        "btn_r": 13.0,
    }


def _paint(view, C, rect, w, h):
    g = _geom(w, h)
    ph = _ST["phase"]
    ar, ag, ab = _accent_rgb()
    acc = _p_col(C, ar, ag, ab)
    t = _UI["tick"] / float(_FPS)
    lvl = float(_ST.get("level") or 0.0)
    white = _p_col(C, 1, 1, 1, 0.96)
    soft = _p_col(C, 1, 1, 1, 0.62)
    dim = _p_col(C, 1, 1, 1, 0.46)
    faint = _p_col(C, 1, 1, 1, 0.30)

    mcx, mcy, mcr = g["mic_x"], g["mic_y"], g["mic_r"]
    cx0, cy0, cw, ch = g["card_x"], g["card_y"], g["card_w"], g["card_h"]

    # =====================================================================
    # 1. the reply surface — its OWN tinted card (never the user's glass)
    # =====================================================================
    if ph == "thinking" or ph == "stopping":
        top = _p_col(C, ar, ag, ab, 0.26)
        bot = _p_col(C, ar, ag, ab, 0.12)
    elif ph == "speaking":
        top = _p_col(C, ar, ag, ab, 0.22)
        bot = _p_col(C, ar, ag, ab, 0.10)
    elif ph == "error":
        top = _p_col(C, ar, ag, ab, 0.22)
        bot = _p_col(C, ar, ag, ab, 0.11)
    elif _ST.get("reply"):
        top = _p_col(C, 0.62, 0.66, 1.00, 0.16)
        bot = _p_col(C, 0.62, 0.66, 1.00, 0.07)
    else:
        top = _p_col(C, 1, 1, 1, 0.055)
        bot = _p_col(C, 1, 1, 1, 0.025)

    card = _p_card(C, cx0, cy0, cw, ch, g["card_r"], top, bot)

    # hairline rim, brighter while the bar is working
    try:
        rim_a = 0.20 if ph in ("thinking", "stopping", "speaking", "listening") else 0.10
        rim = _p_round(C, cx0 + 0.5, cy0 + 0.5, cw - 1.0, ch - 1.0, g["card_r"] - 0.5)
        rim.setLineWidth_(1.0)
        _p_col(C, 1, 1, 1, rim_a).set()
        rim.stroke()
    except Exception:
        pass

    # a slow sheen sweeping the card while JMAK5 is working (thinking/speaking)
    if ph in ("thinking", "stopping", "speaking"):
        try:
            C.NSGraphicsContext.saveGraphicsState()
            card.addClip()
            sweep = (t * 0.42) % 1.0
            sx = cx0 - 90.0 + (cw + 180.0) * sweep
            g1 = C.NSGradient.alloc().initWithStartingColor_endingColor_(
                _p_col(C, 1, 1, 1, 0.0), _p_col(C, 1, 1, 1, 0.085))
            g2 = C.NSGradient.alloc().initWithStartingColor_endingColor_(
                _p_col(C, 1, 1, 1, 0.085), _p_col(C, 1, 1, 1, 0.0))
            g1.drawInRect_angle_(C.NSMakeRect(sx - 46.0, cy0, 46.0, ch), 0.0)
            g2.drawInRect_angle_(C.NSMakeRect(sx, cy0, 46.0, ch), 0.0)
            C.NSGraphicsContext.restoreGraphicsState()
        except Exception:
            try:
                C.NSGraphicsContext.restoreGraphicsState()
            except Exception:
                pass

    # =====================================================================
    # 2. the mic — the only control — with the live voice animation in it
    # =====================================================================
    _p_disc(C, mcx, mcy, mcr, _p_col(C, 1, 1, 1, 0.09))

    if ph == "listening":
        # two ripples that expand and fade with the level
        for i in range(2):
            pr = (t * 0.85 + i * 0.5) % 1.0
            _p_ring(C, mcx, mcy, mcr + (6.0 + 12.0 * lvl) * pr, 2.0,
                    _p_col(C, ar, ag, ab, 0.36 * (1.0 - pr)))
        _p_disc(C, mcx, mcy, mcr, _p_col(C, ar, ag, ab, 0.92))
        _p_wave(C, mcx, mcy, C.NSColor.whiteColor(), lvl, t, span=28.0)
    elif ph in ("thinking", "stopping"):
        _p_ring(C, mcx, mcy, mcr, 2.0, _p_col(C, 1, 1, 1, 0.16))
        a0 = (t * 250.0) % 360.0
        arc = C.NSBezierPath.bezierPath()
        arc.appendBezierPathWithArcWithCenter_radius_startAngle_endAngle_clockwise_(
            C.NSMakePoint(mcx, mcy), mcr - 3.0, a0, a0 + 100.0, False)
        arc.setLineWidth_(3.0)
        arc.setLineCapStyle_(1)
        acc.set()
        arc.stroke()
        _p_mic(C, mcx, mcy, _p_col(C, 1, 1, 1, 0.50), 0.84)
    elif ph == "speaking":
        _p_disc(C, mcx, mcy, mcr, _p_col(C, ar, ag, ab, 0.92))
        _p_ring(C, mcx, mcy, mcr + 2.0 + 2.0 * math.sin(t * 6.0), 2.0,
                _p_col(C, 1, 1, 1, 0.28))
        # JMAK5's own voice: the bars run off a synthetic envelope
        env = 0.35 + 0.55 * abs(math.sin(t * 5.2) * math.sin(t * 1.7 + 0.6))
        _p_wave(C, mcx, mcy, C.NSColor.whiteColor(), env, t, span=28.0)
    elif ph == "error":
        _p_disc(C, mcx, mcy, mcr, _p_col(C, ar, ag, ab, 0.20))
        _p_ring(C, mcx, mcy, mcr, 2.0, acc)
        _p_mic(C, mcx, mcy, acc)
    else:
        # idle: a slow breath so the control is alive but calm
        br = 0.5 + 0.5 * math.sin(t * 1.6)
        _p_ring(C, mcx, mcy, mcr + 1.0 + 2.5 * br, 1.6,
                _p_col(C, 1, 1, 1, 0.10 + 0.10 * br))
        _p_mic(C, mcx, mcy, _p_col(C, 1, 1, 1, 0.90))

    # =====================================================================
    # 3. the user's own words — on the bare glass, above the card
    # =====================================================================
    tr = _clip(_ST.get("transcript") or "", 150)
    if tr:
        _p_text(C, tr, g["text_x"], g["row_y"], g["row_w"], g["row_h"], 14.0,
                white if ph != "stopping" else _p_col(C, 1, 1, 1, 0.72),
                C.NSFontWeightMedium)
    else:
        _p_text(C, "Tap the mic and talk", g["text_x"], g["row_y"], g["row_w"],
                g["row_h"], 14.0, _p_col(C, 1, 1, 1, 0.40), C.NSFontWeightMedium)

    # =====================================================================
    # 4. inside the reply card
    # =====================================================================
    tx, ty, tw, th = g["text_x"], cy0 + 12.0, g["text_w"], ch - 24.0
    reply = _clip(_ST.get("reply") or "", 400)

    if ph in ("thinking", "stopping"):
        _p_text(C, "JMAK5 is thinking", tx, cy0 + ch - 44.0, tw - 30.0, 24.0, 13.5,
                _p_col(C, 1, 1, 1, 0.86), C.NSFontWeightMedium)
        _dots(C, tx + 118.0, cy0 + ch - 33.0, (1, 1, 1), t)
        sub = _clip(_ST.get("progress") or "", 70)
        if not sub:
            el = max(0.0, time.time() - float(_ST.get("since") or time.time()))
            sub = "%.0f s" % el if el >= 1.0 else "starting\u2026"
        _p_text(C, sub, tx, cy0 + 13.0, tw, 18.0, 11.0, _p_col(C, 1, 1, 1, 0.44))
    elif ph == "speaking":
        shown = reply or _clip(_ST.get("transcript") or "", 90)
        _p_wrap(C, shown, tx, ty, tw, th, 13.5, _p_col(C, 1, 1, 1, 0.95),
                C.NSFontWeightMedium)
    elif ph == "error":
        _p_wrap(C, _clip(_ST.get("error") or "something went wrong", 160),
                tx, ty, tw, th, 13.0, _p_col(C, 1, 0.80, 0.78, 0.95))
    elif reply:
        _p_wrap(C, reply, tx, ty, tw, th, 13.5, _p_col(C, 1, 1, 1, 0.93),
                C.NSFontWeightMedium)
    elif ph == "listening":
        _p_text(C, "Listening \u2014 tap the mic again to send", tx, mcy + 4.0, tw, 22.0,
                13.0, _p_col(C, 1, 1, 1, 0.66), C.NSFontWeightMedium)
        _p_text(C, "JMAK5 answers here, in this card", tx, mcy - 20.0, tw, 18.0,
                11.0, _p_col(C, 1, 1, 1, 0.34))
    else:
        _p_text(C, "JMAK5 answers here", tx, mcy + 4.0, tw, 22.0, 13.0,
                _p_col(C, 1, 1, 1, 0.52), C.NSFontWeightMedium)
        _p_text(C, "and reads it back out loud", tx, mcy - 20.0, tw, 18.0, 11.0,
                _p_col(C, 1, 1, 1, 0.32))

    # =====================================================================
    # 5. the two small buttons — dashboard + close
    # =====================================================================
    bx, by, br = g["dash_x"], g["dash_y"], g["btn_r"]
    _p_disc(C, bx, by, br, _p_col(C, 1, 1, 1, 0.085))
    _p_grid(C, bx, by, _p_col(C, 1, 1, 1, 0.72), 1.0)

    cxx, ccy = g["close_x"], g["close_y"]
    _p_disc(C, cxx, ccy, br, _p_col(C, 1, 1, 1, 0.085))
    _p_x(C, cxx, ccy, _p_col(C, 1, 1, 1, 0.56), 1.0)

    # =====================================================================
    # 6. the timing badge (proof of responsiveness, bottom-right of the card)
    # =====================================================================
    if _cfg().get("show_latency", True) and _ST.get("hot_ms") is not None:
        bits = ["mic hot %.1f ms" % float(_ST["hot_ms"])]
        if _ST.get("stop_ms") is not None:
            bits.append("text %.0f ms" % float(_ST["stop_ms"]))
        if _ST.get("first_ms") is not None:
            bits.append("answer %.1f s" % (float(_ST["first_ms"]) / 1000.0))
        _p_text(C, " \u00b7 ".join(bits), cx0 + cw - 210.0, cy0 + 4.0, 200.0, 12.0,
                8.5, _p_col(C, 1, 1, 1, 0.26), None, 1)

