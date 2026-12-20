"""ctypes bridge to the native C++ monitoring core (pulse_core.dll)."""

from __future__ import annotations

import ctypes
import json
import logging
import os
import sys
from pathlib import Path
from typing import Any

LOG = logging.getLogger(__name__)


def resource_root() -> Path:
    """Directory containing bundled resources (PyInstaller temp dir or project root)."""
    bundle_dir = getattr(sys, "_MEIPASS", None)
    if isinstance(bundle_dir, str) and bundle_dir:
        return Path(bundle_dir)
    return Path(__file__).resolve().parent


def find_core_dll() -> Path | None:
    candidates: list[Path] = []
    override = os.environ.get("PULSE_CORE_DLL")
    if override:
        candidates.append(Path(override))
    root = resource_root()
    candidates.extend([root / "pulse_core.dll", root / "native" / "pulse_core.dll"])
    for candidate in candidates:
        if candidate.is_file():
            return candidate
    return None


def _version_string(code: int) -> str:
    return f"{code // 10000}.{code // 100 % 100}.{code % 100}"


class NativeCore:
    """Thin, typed wrapper around the exported C ABI of pulse_core.dll."""

    source = "cpp"

    def __init__(self, dll_path: Path | None = None) -> None:
        self.version: str | None = None
        self.error: str | None = None
        self._dll: ctypes.CDLL | None = None
        self._snapshot_fn: Any = None
        self._warned = False

        path = dll_path or find_core_dll()
        if path is None:
            self.error = "pulse_core.dll not found"
            LOG.info("Native core not available: %s", self.error)
            return

        try:
            dll = ctypes.CDLL(str(path))
            snapshot_fn = dll.pulse_snapshot_json
            snapshot_fn.argtypes = []
            snapshot_fn.restype = ctypes.c_char_p
            version_fn = dll.pulse_core_version
            version_fn.argtypes = []
            version_fn.restype = ctypes.c_int
            self.version = _version_string(int(version_fn()))
            self._dll = dll
            self._snapshot_fn = snapshot_fn
            LOG.info("Loaded native core %s from %s", self.version, path)
        except (OSError, AttributeError, ValueError) as exc:
            self.error = f"Δεν ήταν δυνατή η φόρτωση του C++ core: {exc}"
            LOG.warning("Failed to load native core from %s: %s", path, exc)

    @property
    def available(self) -> bool:
        return self._snapshot_fn is not None

    def snapshot(self) -> dict[str, Any] | None:
        """Collect a native metric snapshot, or return None on failure."""
        if self._snapshot_fn is None:
            return None
        try:
            raw = self._snapshot_fn()
            if not raw:
                raise ValueError("empty native snapshot")
            data = json.loads(raw.decode("utf-8"))
            if not isinstance(data, dict) or not data.get("ok"):
                detail = data.get("error") if isinstance(data, dict) else None
                raise ValueError(str(detail or "native core reported an error"))
            self.error = None
            self._warned = False
            return data
        except (ValueError, UnicodeDecodeError, json.JSONDecodeError) as exc:
            self.error = str(exc)
            if not self._warned:
                LOG.warning("Native snapshot failed: %s", exc)
                self._warned = True
            return None
