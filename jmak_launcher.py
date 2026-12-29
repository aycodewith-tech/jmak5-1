"""
JMAK5 — launcher used by the .app bundle
==================================================
The macOS app bundle runs windowed: there is no terminal, so ``sys.stdout`` and
``sys.stderr`` are ``None``.  This launcher sends them to a log file
(``~/Library/Logs/JMAK5/jmak.log``) and then starts the real app.

Run ``python3 app.py`` while developing — this file is only the frozen entry
point (see ``JMAK.spec``).
"""
from __future__ import annotations

import os
import sys
import time


def _fix_path() -> None:
    """Give the bundled app the PATH a terminal would have.

    A .app opened from Finder / the Dock inherits launchd's minimal PATH
    (``/usr/bin:/bin:/usr/sbin:/sbin``), so the Homebrew tools JMAK5 shells out
    to — ``cliclick`` (mouse/keyboard), ``node`` (JS syntax check), ``ollama``
    (local models), ``brew`` (self-repair) — would not be found, although they
    work when the app is started from a terminal.  Appending the standard
    locations makes the double-clicked app behave exactly like the terminal run.
    Nothing else in the app is touched.
    """
    try:
        home = os.path.expanduser("~")
        wanted = ["/usr/local/bin", "/opt/homebrew/bin", "/opt/homebrew/sbin",
                  "/usr/local/sbin", os.path.join(home, ".local", "bin"),
                  "/Library/Frameworks/Python.framework/Versions/Current/bin"]
        cur = os.environ.get("PATH", "")
        parts = [p for p in cur.split(os.pathsep) if p]
        extra = [d for d in wanted if os.path.isdir(d) and d not in parts]
        if extra:
            os.environ["PATH"] = os.pathsep.join(parts + extra)
    except Exception:
        pass


_fix_path()


def _bootstrap_logging() -> None:
    """Redirect stdout/stderr to a log file when running as the bundled app.

    A windowed .app has no terminal: the streams are None (or /dev/null), so
    every ``print`` would be lost.  When frozen we always log to
    ``~/Library/Logs/JMAK5/jmak.log`` instead.
    """
    if not getattr(sys, "frozen", False) and sys.stdout is not None and sys.stderr is not None:
        return
    try:
        folder = os.path.expanduser("~/Library/Logs/JMAK5")
        os.makedirs(folder, exist_ok=True)
        path = os.path.join(folder, "jmak.log")
        try:
            if os.path.exists(path) and os.path.getsize(path) > 2 * 1024 * 1024:
                os.replace(path, path + ".1")
        except Exception:
            pass
        fh = open(path, "a", buffering=1, encoding="utf-8", errors="replace")
        fh.write("\n==== %s — JMAK5 starting ====\n"
                 % time.strftime("%Y-%m-%d %H:%M:%S"))
        # a windowed bundle usually has None or /dev/null streams — always log
        sys.stdout = fh
        sys.stderr = fh
    except Exception:
        pass


_bootstrap_logging()

import app  # noqa: E402  (import after the streams exist)


def _run() -> int:
    try:
        return int(app.main() or 0)
    except SystemExit as e:                                   # argparse --help etc.
        return int(e.code or 0)
    except Exception:
        import traceback
        traceback.print_exc()
        return 1


if __name__ == "__main__":
    sys.exit(_run())
