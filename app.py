"""Pulse Monitor - modern Windows system dashboard (Python UI + C++ core)."""

from __future__ import annotations

import argparse
import ctypes
import logging
import os
import sys
import threading
import time
from ctypes import wintypes
from dataclasses import dataclass
from logging.handlers import RotatingFileHandler
from pathlib import Path
from typing import Any

from collector import SystemCollector
from pulse_core import resource_root

APP_NAME = "Pulse Monitor"
APP_VERSION = "1.0.0"

SPI_GETWORKAREA = 0x0030
WM_SETICON = 0x0080
ICON_SMALL = 0
ICON_BIG = 1
IMAGE_ICON = 1
LR_LOADFROMFILE = 0x0010
DWMWA_USE_IMMERSIVE_DARK_MODE = 20
DWMWA_WINDOW_CORNER_PREFERENCE = 33
DWMWCP_ROUND = 2

LOG = logging.getLogger("pulse")

_user32: Any = None
_dwmapi: Any = None
_window_icons: list[int] = []
_hwnd: int = 0


def app_data_dir() -> Path:
    base = os.environ.get("LOCALAPPDATA") or str(Path.home() / "AppData" / "Local")
    path = Path(base) / "PulseMonitor"
    path.mkdir(parents=True, exist_ok=True)
    return path


def configure_logging(debug: bool) -> None:
    handlers: list[logging.Handler] = [
        RotatingFileHandler(
            app_data_dir() / "pulse.log",
            maxBytes=512 * 1024,
            backupCount=2,
            encoding="utf-8",
        )
    ]
    if sys.stderr is not None:
        handlers.append(logging.StreamHandler())
    logging.basicConfig(
        level=logging.DEBUG if debug else logging.INFO,
        format="%(asctime)s %(levelname)s %(name)s: %(message)s",
        handlers=handlers,
    )
    logging.getLogger("webview").setLevel(logging.WARNING)


def show_error(title: str, message: str) -> None:
    if os.name == "nt":
        try:
            user32 = ctypes.WinDLL("user32", use_last_error=True)
            user32.MessageBoxW.argtypes = [
                wintypes.HWND,
                wintypes.LPCWSTR,
                wintypes.LPCWSTR,
                wintypes.UINT,
            ]
            user32.MessageBoxW.restype = ctypes.c_int
            user32.MessageBoxW(None, message, title, 0x10)
            return
        except (AttributeError, OSError):
            pass
    print(f"{title}: {message}", file=sys.stderr)


# --------------------------------------------------------------------- Win32


def _win_libs() -> tuple[Any, Any]:
    """Load and type the few Win32 functions used for window chrome."""
    global _user32, _dwmapi
    if os.name != "nt":
        raise OSError("Windows APIs are not available on this platform")
    if _user32 is None:
        user32 = ctypes.WinDLL("user32", use_last_error=True)
        user32.FindWindowW.argtypes = [wintypes.LPCWSTR, wintypes.LPCWSTR]
        user32.FindWindowW.restype = wintypes.HWND
        user32.IsWindow.argtypes = [wintypes.HWND]
        user32.IsWindow.restype = wintypes.BOOL
        user32.IsZoomed.argtypes = [wintypes.HWND]
        user32.IsZoomed.restype = wintypes.BOOL
        user32.LoadImageW.argtypes = [
            wintypes.HINSTANCE,
            wintypes.LPCWSTR,
            wintypes.UINT,
            ctypes.c_int,
            ctypes.c_int,
            wintypes.UINT,
        ]
        user32.LoadImageW.restype = wintypes.HANDLE
        user32.SendMessageW.argtypes = [wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM]
        user32.SendMessageW.restype = wintypes.LPARAM
        user32.SystemParametersInfoW.argtypes = [wintypes.UINT, wintypes.UINT, ctypes.c_void_p, wintypes.UINT]
        user32.SystemParametersInfoW.restype = wintypes.BOOL
        user32.GetDpiForSystem.argtypes = []
        user32.GetDpiForSystem.restype = wintypes.UINT
        _user32 = user32

        dwmapi = ctypes.WinDLL("dwmapi")
        dwmapi.DwmSetWindowAttribute.argtypes = [wintypes.HWND, wintypes.DWORD, ctypes.c_void_p, wintypes.DWORD]
        dwmapi.DwmSetWindowAttribute.restype = ctypes.c_long
        _dwmapi = dwmapi
    return _user32, _dwmapi


def enable_dpi_awareness() -> None:
    """Make window geometry calculations use real pixels on scaled displays."""
    if os.name != "nt":
        return
    try:
        ctypes.WinDLL("shcore").SetProcessDpiAwareness(2)  # PROCESS_PER_MONITOR_DPI_AWARE
    except (OSError, AttributeError):
        try:
            ctypes.WinDLL("user32").SetProcessDPIAware()
        except (OSError, AttributeError):
            LOG.debug("DPI awareness could not be enabled")


@dataclass(frozen=True)
class WindowGeometry:
    """Window placement in logical pixels (pywebview scales by the window DPI)."""

    width: int
    height: int
    x: int
    y: int
    min_width: int
    min_height: int


def compute_window_geometry() -> WindowGeometry:
    """Pick a window size that fits the primary work area at any display scale."""
    logical_w, logical_h = 1280, 720
    origin_x, origin_y = 0, 0
    if os.name == "nt":
        user32, _ = _win_libs()
        work = wintypes.RECT()
        if user32.SystemParametersInfoW(SPI_GETWORKAREA, 0, ctypes.byref(work), 0):
            scale = max(int(user32.GetDpiForSystem()) / 96.0, 1.0)
            logical_w = max(640, int((work.right - work.left) / scale))
            logical_h = max(480, int((work.bottom - work.top) / scale))
            origin_x = int(work.left / scale)
            origin_y = int(work.top / scale)

    width = max(min(880, logical_w), min(1280, logical_w - 64))
    height = max(min(560, logical_h), min(820, logical_h - 56))
    width = min(width, logical_w)
    height = min(height, logical_h)
    x = origin_x + max(0, (logical_w - width) // 2)
    y = origin_y + max(0, (logical_h - height) // 2)
    return WindowGeometry(
        width=width,
        height=height,
        x=x,
        y=y,
        min_width=min(1024, width),
        min_height=min(640, height),
    )


def find_window_handle(title: str, timeout: float = 0.0) -> int:
    if os.name != "nt":
        return 0
    user32, _ = _win_libs()
    deadline = time.monotonic() + timeout
    while True:
        hwnd = int(user32.FindWindowW(None, title) or 0)
        if hwnd:
            return hwnd
        if time.monotonic() >= deadline:
            return 0
        time.sleep(0.1)


def current_window_handle() -> int:
    global _hwnd
    if os.name != "nt" or _user32 is None:
        return 0
    if _hwnd and _user32.IsWindow(_hwnd):
        return _hwnd
    _hwnd = find_window_handle(APP_NAME)
    return _hwnd


def apply_window_chrome(title: str, icon_path: Path) -> None:
    """Apply the custom taskbar icon and Windows 11 rounded corners."""
    global _hwnd
    hwnd = find_window_handle(title, timeout=3.0)
    if not hwnd:
        LOG.warning("Could not find the native window handle for %s", title)
        return
    _hwnd = hwnd
    user32, dwmapi = _win_libs()

    # Keep HICON handles alive for the lifetime of the window.
    if icon_path.is_file():
        for size, kind in ((16, ICON_SMALL), (48, ICON_BIG)):
            icon = user32.LoadImageW(None, str(icon_path), IMAGE_ICON, size, size, LR_LOADFROMFILE)
            if icon:
                _window_icons.append(int(icon))
                user32.SendMessageW(hwnd, WM_SETICON, kind, icon)

    try:
        dark_mode = ctypes.c_int(1)
        dwmapi.DwmSetWindowAttribute(
            hwnd, DWMWA_USE_IMMERSIVE_DARK_MODE, ctypes.byref(dark_mode), ctypes.sizeof(dark_mode)
        )
        if sys.getwindowsversion().build >= 22000:
            corners = ctypes.c_int(DWMWCP_ROUND)
            dwmapi.DwmSetWindowAttribute(
                hwnd, DWMWA_WINDOW_CORNER_PREFERENCE, ctypes.byref(corners), ctypes.sizeof(corners)
            )
    except (AttributeError, OSError) as exc:
        LOG.debug("DWM chrome customization skipped: %s", exc)


# ------------------------------------------------------------------ JS bridge


class PulseApi:
    """Methods exposed to JavaScript as window.pywebview.api.*"""

    def __init__(self, collector: SystemCollector) -> None:
        self._collector = collector
        self._window: Any = None
        self._lock = threading.Lock()
        self._maximized = False
        self._pinned = False

    def attach_window(self, window: Any) -> None:
        self._window = window

    # ------------------------------------------------------------ JS bridge

    def static_info(self) -> dict[str, Any]:
        return self._collector.static_info()

    def snapshot(self, include_processes: bool = False) -> dict[str, Any]:
        return self._collector.snapshot(include_processes=bool(include_processes))

    def window_control(self, action: str, value: bool = False) -> dict[str, Any]:
        window = self._window
        if window is None:
            return {"ok": False, "error": "no window"}
        with self._lock:
            try:
                if action == "state":
                    return {"ok": True, **self._state()}
                if action == "minimize":
                    window.minimize()
                elif action == "close":
                    threading.Timer(0.05, window.destroy).start()
                    return {"ok": True, "closing": True}
                elif action == "maximize":
                    hwnd = current_window_handle()
                    maximized = bool(_user32.IsZoomed(hwnd)) if hwnd and _user32 is not None else self._maximized
                    if maximized:
                        window.restore()
                    else:
                        window.maximize()
                    self._maximized = not maximized
                elif action == "pin":
                    self._pinned = bool(value)
                    window.on_top = self._pinned
                else:
                    return {"ok": False, "error": f"unknown action: {action}"}
            except Exception as exc:  # pragma: no cover - defensive bridge guard
                LOG.exception("Window action %s failed", action)
                return {"ok": False, "error": str(exc)}
            return {"ok": True, "maximized": self._maximized, "pinned": self._pinned}

    def _state(self) -> dict[str, Any]:
        hwnd = current_window_handle()
        maximized = bool(_user32.IsZoomed(hwnd)) if hwnd and _user32 is not None else self._maximized
        return {"maximized": maximized, "pinned": self._pinned}

    # ------------------------------------------------- Window event handlers

    def on_maximized(self) -> None:
        with self._lock:
            self._maximized = True

    def on_restored(self) -> None:
        with self._lock:
            self._maximized = False


def on_webview_started(window: Any, api: PulseApi, icon_path: Path) -> None:
    window.events.maximized += api.on_maximized
    window.events.restored += api.on_restored
    window.events.loaded.wait(15)
    time.sleep(0.15)
    apply_window_chrome(APP_NAME, icon_path)


# ----------------------------------------------------------------------- main


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Pulse Monitor - system dashboard")
    parser.add_argument("--debug", action="store_true", help="Enable DevTools (F12) and verbose logging")
    args = parser.parse_args(argv)

    configure_logging(args.debug)
    LOG.info("Starting %s %s", APP_NAME, APP_VERSION)

    try:
        import webview
    except ImportError as exc:
        LOG.exception("pywebview is missing")
        show_error(APP_NAME, f"Λείπει η βιβλιοθήκη pywebview.\n\n{exc}")
        return 1

    root = resource_root()
    index_file = root / "web" / "index.html"
    icon_file = root / "assets" / "pulse.ico"
    if not index_file.is_file():
        message = f"Δεν βρέθηκε το UI: {index_file}"
        LOG.error(message)
        show_error(APP_NAME, message)
        return 1

    data_dir = app_data_dir()
    try:
        collector = SystemCollector()
    except Exception as exc:
        LOG.exception("Collector initialization failed")
        show_error(APP_NAME, f"Αποτυχία αρχικοποίησης μετρήσεων.\n\n{exc}")
        return 1

    enable_dpi_awareness()
    geometry = compute_window_geometry()
    LOG.info(
        "Window geometry: %sx%s at (%s, %s), min %sx%s",
        geometry.width,
        geometry.height,
        geometry.x,
        geometry.y,
        geometry.min_width,
        geometry.min_height,
    )

    api = PulseApi(collector)
    window = webview.create_window(
        APP_NAME,
        url=index_file.as_uri(),
        js_api=api,
        width=geometry.width,
        height=geometry.height,
        x=geometry.x,
        y=geometry.y,
        min_size=(geometry.min_width, geometry.min_height),
        resizable=True,
        frameless=True,
        easy_drag=False,
        shadow=True,
        background_color="#050814",
        confirm_close=False,
        text_select=True,
        zoomable=False,
    )
    if window is None:
        LOG.error("pywebview could not create the window")
        show_error(APP_NAME, "Δεν ήταν δυνατή η δημιουργία του παραθύρου.")
        return 1
    api.attach_window(window)

    try:
        webview.start(
            func=on_webview_started,
            args=(window, api, icon_file),
            gui="edgechromium",
            debug=args.debug,
            icon=str(icon_file) if icon_file.is_file() else None,
            private_mode=False,
            storage_path=str(data_dir / "webview"),
        )
    except Exception as exc:
        LOG.exception("WebView startup failed")
        show_error(
            APP_NAME,
            "Δεν ήταν δυνατή η εκκίνηση του WebView2. "
            "Βεβαιώσου ότι είναι εγκατεστημένο το Microsoft Edge WebView2 Runtime.\n\n"
            f"{exc}",
        )
        return 1

    LOG.info("Pulse Monitor closed")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
