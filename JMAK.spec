# -*- mode: python ; coding: utf-8 -*-
"""
PyInstaller spec for **JMAK5.app** (macOS)

    pyinstaller --noconfirm --clean JMAK.spec

Produces  dist/JMAK5.app  — a double-clickable native macOS app that

  * opens JMAK5 in its own window (pywebview / WKWebView) — no browser tab,
  * shows no terminal (windowed bundle: stdout/stderr go to
    ~/Library/Logs/JMAK5/jmak.log, see jmak_launcher.py),
  * carries the TCC usage strings it needs (microphone + speech recognition +
    Apple Events for the automation tools),
  * bundles pyobjc (Quartz / AppKit / Vision / Speech / AVFoundation), pywebview
    and pynput so the hold-to-talk key and the native speech recognition work.

Updated for JMAK5 5.0.1: the dead trading hidden-imports (strategy / desk /
mt5auto / mt5locate / tradersbot / botscript) are gone, the new j4/ feature
package and its 13 feature modules are listed explicitly (they are imported
dynamically through importlib, so the bundler cannot see them), and the bundle
version / identifier match the app (JMAK5 5.0.1).
"""
import os

from PyInstaller.utils.hooks import collect_all

PROJECT = os.path.abspath(".")
VERSION = "5.0.1"
BUNDLE_ID = "com.jmak5.app"

# ── pywebview: its JS + localization data files and platform backends ──
wv_datas, wv_binaries, wv_hidden = collect_all("webview")

# ── pyobjc: every framework JMAK5 touches (native window, TCC prompts,
#    speech, screen capture, OCR, accessibility tree, global hotkeys) ──
PYOBJC = [
    "objc", "Foundation", "AppKit", "Cocoa", "WebKit", "Quartz",
    "ApplicationServices", "Vision", "Speech", "AVFoundation",
    "CoreFoundation", "CoreServices", "PyObjCTools",
]
pyo_datas, pyo_binaries, pyo_hidden = [], [], []
for _fw in PYOBJC:
    try:
        d, b, h = collect_all(_fw)
        pyo_datas += d
        pyo_binaries += b
        pyo_hidden += h
    except Exception as _e:          # a framework that is not installed
        print(f"[spec] skip pyobjc framework {_fw}: {_e}")

# ── hold-to-talk Whisper fallback (portaudio dylib ships in the wheel) ──
extra_datas, extra_binaries, extra_hidden = [], [], []
for _pkg in ("sounddevice", "_sounddevice_data"):
    try:
        d, b, h = collect_all(_pkg)
        extra_datas += d
        extra_binaries += b
        extra_hidden += h
    except Exception as _e:
        print(f"[spec] skip optional package {_pkg}: {_e}")

# ── the app's own modules ─────────────────────────────────────────────
APP_MODULES = [
    "app", "tools", "brain", "voice", "ptt", "profiles", "selfrepair",
    "journal", "j4_ui",
    # JMAK5 feature hub — imported with importlib.import_module("j4.<name>")
    "j4", "j4.store", "j4.agents", "j4.cognition", "j4.knowledge",
    "j4.workflow", "j4.sysmon", "j4.security", "j4.overlay", "j4.devenv",
    "j4.integration", "j4.workspaces", "j4.brainbox", "j4.dashboard",
    # JMAK5 additions
    "j4.prompt", "j4.skills", "j4.appstore", "j4.appearance",
]

# ── lazily imported modules the bundler cannot see by scanning ──
hidden = APP_MODULES + PYOBJC + [
    "PyObjCTools.AppHelper", "PyObjCTools.MachSignals",
    # global push-to-talk key (fallback backend)
    "pynput", "pynput.keyboard", "pynput.keyboard._darwin",
    "pynput.mouse", "pynput.mouse._darwin", "pynput._util", "pynput._util.darwin",
    # hold-to-talk Whisper fallback
    "sounddevice", "numpy",
    # webview dependencies
    "bottle", "proxy_tools", "typing_extensions", "webview",
    "webview.platforms.cocoa", "webview.platforms", "webview.http",
    "webview.js", "webview.menu", "webview.util", "webview.window",
    # monitoring / crypto used by the JMAK5 features
    "psutil", "cryptography", "cryptography.fernet",
    # misc
    "requests", "PIL", "PIL.Image", "PIL.ImageDraw", "PIL.ImageFont",
    "importlib.metadata", "importlib.util", "email.mime.text",
] + list(wv_hidden) + list(extra_hidden)

a = Analysis(
    ["jmak_launcher.py"],
    pathex=[PROJECT],
    binaries=list(wv_binaries) + list(pyo_binaries) + list(extra_binaries),
    datas=list(wv_datas) + list(pyo_datas) + list(extra_datas),
    hiddenimports=hidden,
    hookspath=[],
    hooksconfig={},
    runtime_hooks=[],
    excludes=[
        # other GUI toolkits — JMAK5 draws its own UI in WKWebView
        "tkinter", "turtle", "PyQt5", "PyQt6", "PySide2", "PySide6", "wx", "gi",
        # heavy analytics / ML stacks that are installed on this Mac but that
        # JMAK5 never imports — excluding them keeps the bundle small
        "matplotlib", "pandas", "scipy", "torch", "transformers", "chromadb",
        "IPython", "jupyter", "notebook", "pytest",
        # Windows-only automation package (lazily imported inside try/except)
        "uiautomation", "pythoncom", "pywintypes", "win32api", "win32gui",
    ],
    noarchive=False,
)

pyz = PYZ(a.pure)

exe = EXE(
    pyz,
    a.scripts,
    [],
    exclude_binaries=True,
    name="JMAK5",
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=False,
    console=False,               # ← no terminal window
    disable_windowed_traceback=False,
    argv_emulation=False,
    target_arch=None,
    codesign_identity=None,
    entitlements_file=None,
)

coll = COLLECT(
    exe,
    a.binaries,
    a.datas,
    strip=False,
    upx=False,
    upx_exclude=[],
    name="JMAK5",
)

INFO_PLIST = {
    "CFBundleName": "JMAK5",
    "CFBundleDisplayName": "JMAK5",
    "CFBundleExecutable": "JMAK5",
    "CFBundleShortVersionString": VERSION,
    "CFBundleVersion": VERSION,
    "NSHumanReadableCopyright": "JMAK5 — AI Agent Automation Harness",
    "NSHighResolutionCapable": True,
    "LSMinimumSystemVersion": "12.0",
    "LSApplicationCategoryType": "public.app-category.productivity",
    "NSPrincipalClass": "NSApplication",
    "LSMultipleInstancesProhibited": True,
    # TCC usage strings — without these macOS kills the app on first use
    "NSMicrophoneUsageDescription":
        "JMAK5 uses the microphone for hold-to-talk voice input.",
    "NSSpeechRecognitionUsageDescription":
        "JMAK5 turns your hold-to-talk speech into text with Apple’s speech recognition.",
    "NSAppleEventsUsageDescription":
        "JMAK5 controls other apps on this Mac (clicking, typing, opening apps) through Apple Events.",
    "NSContactsUsageDescription": "JMAK5 can look up a contact when you ask it to message someone.",
    "NSCalendarsUsageDescription": "JMAK5 can read your calendar when you ask about your schedule.",
    "NSRemindersUsageDescription": "JMAK5 can read your reminders when you ask about them.",
    "NSAppleMusicUsageDescription": "JMAK5 can control Music when you ask it to.",
    "NSDocumentsFolderUsageDescription": "JMAK5 reads files you point it at.",
    "NSDownloadsFolderUsageDescription": "JMAK5 reads files you point it at.",
    "NSDesktopFolderUsageDescription": "JMAK5 reads files you point it at.",
    # WKWebView loads the UI from http://127.0.0.1 — allow local networking
    "NSAppTransportSecurity": {
        "NSAllowsLocalNetworking": True,
        "NSAllowsArbitraryLoads": True,
    },
}

_icon = os.path.join(PROJECT, "jmak_icon.icns")
app = BUNDLE(
    coll,
    name="JMAK5.app",
    icon=_icon if os.path.exists(_icon) else None,
    bundle_identifier=BUNDLE_ID,
    version=VERSION,
    info_plist=INFO_PLIST,
)
