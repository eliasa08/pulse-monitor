"""One-time static system information (hardware, OS, RAM modules, GPU)."""

from __future__ import annotations

import ctypes
import json
import logging
import os
import platform
import re
import socket
import subprocess
import threading
from typing import Any

import psutil

LOG = logging.getLogger(__name__)

_CREATE_NO_WINDOW = 0x08000000 if os.name == "nt" else 0

_MEMORY_TYPES: dict[int, str] = {
    20: "DDR",
    21: "DDR2",
    22: "DDR2 FB-DIMM",
    24: "DDR3",
    26: "DDR4",
    27: "LPDDR",
    28: "LPDDR2",
    29: "LPDDR3",
    30: "LPDDR4",
    34: "DDR5",
    35: "LPDDR5",
}

_JEDEC_VENDORS: tuple[tuple[str, str], ...] = (
    ("80AD", "SK hynix"),
    ("AD80", "SK hynix"),
    ("80CE", "Samsung"),
    ("CE80", "Samsung"),
    ("802C", "Micron"),
    ("2C80", "Micron"),
)

_HARDWARE_PS_SCRIPT = r"""
[Console]::OutputEncoding = [System.Text.Encoding]::UTF8
$ErrorActionPreference = 'SilentlyContinue'
$gpu = @(Get-CimInstance Win32_VideoController |
    Where-Object { $_.Name -and $_.Name -notmatch 'Basic Display|Remote Display|Virtual Display' } |
    ForEach-Object { [string]$_.Name })
$mem = @(Get-CimInstance Win32_PhysicalMemory | ForEach-Object {
    @{
        slot = [string]$_.DeviceLocator
        capacity = [int64]$_.Capacity
        speed = [int]$_.Speed
        configured_speed = [int]$_.ConfiguredClockSpeed
        manufacturer = ([string]$_.Manufacturer).Trim()
        part_number = ([string]$_.PartNumber).Trim()
        memory_type = [int]$_.SMBIOSMemoryType
    }
})
$cs = Get-CimInstance Win32_ComputerSystem | Select-Object -First 1
$bios = Get-CimInstance Win32_BIOS | Select-Object -First 1
@{
    gpu = $gpu
    memory_modules = $mem
    manufacturer = [string]$cs.Manufacturer
    model = [string]$cs.Model
    bios_version = ([string]$bios.SMBIOSBIOSVersion).Trim()
} | ConvertTo-Json -Depth 5 -Compress
"""


def is_admin() -> bool:
    if os.name != "nt":
        return False
    try:
        return bool(ctypes.windll.shell32.IsUserAnAdmin())
    except (AttributeError, OSError):
        return False


def _read_registry(path: str, name: str) -> str:
    if os.name != "nt":
        return ""
    try:
        import winreg

        with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, path) as key:
            value, _ = winreg.QueryValueEx(key, name)
        return str(value).strip()
    except OSError:
        return ""


def _windows_version() -> tuple[str, str, str]:
    path = r"SOFTWARE\Microsoft\Windows NT\CurrentVersion"
    product = _read_registry(path, "ProductName")
    display = _read_registry(path, "DisplayVersion") or _read_registry(path, "ReleaseId")
    build = _read_registry(path, "CurrentBuild") or _read_registry(path, "CurrentBuildNumber")
    ubr = _read_registry(path, "UBR") or "0"

    # Windows 11 still reports "Windows 10 ..." as ProductName in the registry.
    if build.isdigit() and int(build) >= 22000 and product.startswith("Windows 10"):
        product = product.replace("Windows 10", "Windows 11", 1)
    if not product:
        product = f"Windows {platform.release()}"

    build_full = f"{build}.{ubr}" if build else platform.version()
    return product, display, build_full


def _cpu_name() -> str:
    name = _read_registry(r"HARDWARE\DESCRIPTION\System\CentralProcessor\0", "ProcessorNameString")
    if not name:
        name = platform.processor()
    return " ".join(name.split()) or "Άγνωστος επεξεργαστής"


def _as_list(value: Any) -> list[Any]:
    if value is None:
        return []
    if isinstance(value, list):
        return value
    return [value]


def _friendly_memory_vendor(raw: str) -> str:
    text = raw.strip()
    if not text:
        return ""
    if re.fullmatch(r"[0-9A-Fa-f]{8,16}", text):
        upper = text.upper()
        for prefix, name in _JEDEC_VENDORS:
            if upper.startswith(prefix):
                return name
        return ""
    return text


def _short_maker(maker: str) -> str:
    generic = {"inc", "incorporated", "corporation", "corp", "ltd", "limited", "co", "gmbh", "plc", "llc"}
    words = [word for word in maker.split() if word.lower().strip(".,") not in generic]
    return " ".join(words).strip()


def _query_hardware_details() -> dict[str, Any]:
    if os.name != "nt":
        return {}
    try:
        result = subprocess.run(
            [
                "powershell.exe",
                "-NoProfile",
                "-NonInteractive",
                "-ExecutionPolicy",
                "Bypass",
                "-Command",
                _HARDWARE_PS_SCRIPT,
            ],
            capture_output=True,
            timeout=25,
            creationflags=_CREATE_NO_WINDOW,
            check=False,
        )
    except (OSError, subprocess.SubprocessError) as exc:
        LOG.info("Hardware PowerShell query failed: %s", exc)
        return {}

    if result.returncode != 0:
        LOG.info("Hardware PowerShell query exited with %s", result.returncode)
        return {}

    text = result.stdout.decode("utf-8", errors="replace").strip()
    if not text:
        return {}
    try:
        data = json.loads(text)
    except json.JSONDecodeError as exc:
        LOG.info("Hardware PowerShell query returned invalid JSON: %s", exc)
        return {}
    return data if isinstance(data, dict) else {}


def collect_static_info() -> dict[str, Any]:
    """Collect hardware identity and specs. Safe to call from a worker thread."""
    os_name, os_version, os_build = _windows_version()
    details = _query_hardware_details()

    modules: list[dict[str, Any]] = []
    for item in _as_list(details.get("memory_modules")):
        if not isinstance(item, dict):
            continue
        memory_type = int(item.get("memory_type") or 0)
        speed = int(item.get("speed") or 0)
        modules.append(
            {
                "slot": str(item.get("slot") or f"Module {len(modules) + 1}").strip(),
                "capacity": int(item.get("capacity") or 0),
                "speed": speed,
                "configured_speed": int(item.get("configured_speed") or speed),
                "manufacturer": _friendly_memory_vendor(str(item.get("manufacturer") or "")),
                "part_number": str(item.get("part_number") or "").strip(),
                "memory_type": memory_type,
                "type_name": _MEMORY_TYPES.get(memory_type, ""),
            }
        )
    modules.sort(key=lambda module: module["slot"])

    gpu: list[str] = []
    for item in _as_list(details.get("gpu")):
        name = str(item).strip()
        if name and name not in gpu:
            gpu.append(name)

    maker = str(details.get("manufacturer") or "").strip()
    model = str(details.get("model") or "").strip()
    maker_short = _short_maker(maker)
    if maker_short and model and not model.lower().startswith(maker_short.lower()):
        system_model = f"{maker_short} {model}"
    else:
        system_model = model or maker_short or "Windows PC"

    hostname = socket.gethostname() or platform.node() or "PC"
    total_memory = int(psutil.virtual_memory().total)
    return {
        "hostname": hostname,
        "user": os.environ.get("USERNAME") or os.environ.get("USER") or "",
        "os_name": os_name,
        "os_version": os_version,
        "os_build": os_build,
        "architecture": platform.machine() or "x86_64",
        "cpu_name": _cpu_name(),
        "physical_cores": int(psutil.cpu_count(logical=False) or 0),
        "logical_cores": int(psutil.cpu_count(logical=True) or 0),
        "total_memory": total_memory,
        "gpu": gpu,
        "memory_modules": modules,
        "manufacturer": maker,
        "model": model,
        "system_model": system_model,
        "bios_version": str(details.get("bios_version") or "").strip(),
        "is_admin": is_admin(),
        "system_drive": os.environ.get("SystemDrive", "C:").upper(),
        "python_version": platform.python_version(),
    }


class SystemInfoProvider:
    """Starts the slow WMI/PowerShell query in the background at app launch."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._info: dict[str, Any] | None = None
        self._thread = threading.Thread(target=self._load, name="static-info", daemon=True)
        self._thread.start()

    def _load(self) -> None:
        info = collect_static_info()
        with self._lock:
            self._info = info

    def get(self) -> dict[str, Any]:
        self._thread.join(timeout=30)
        with self._lock:
            if self._info is not None:
                return dict(self._info)
        # The background query timed out; compute synchronously as a last resort.
        info = collect_static_info()
        with self._lock:
            self._info = info
        return dict(info)
