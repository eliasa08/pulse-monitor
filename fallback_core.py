"""Pure-Python fallback for the native C++ core.

Produces the same snapshot shape as pulse_core.dll using psutil, so the app
still works from source on machines without a compiled DLL. Storage
temperatures are not available in this mode.
"""

from __future__ import annotations

import os
import time
from typing import Any

import psutil


class PythonCore:
    source = "python"

    def __init__(self) -> None:
        self.version = f"psutil {psutil.__version__}"
        self.error: str | None = None
        self._previous_io = self._read_io_totals()
        self._previous_io_time = time.monotonic()
        # Prime psutil's delta-based CPU counters.
        psutil.cpu_percent(interval=None, percpu=True)

    @staticmethod
    def _read_io_totals() -> tuple[int, int]:
        counters = psutil.disk_io_counters()
        if counters is None:
            return (0, 0)
        return (int(counters.read_bytes), int(counters.write_bytes))

    @staticmethod
    def _volume_letter(mountpoint: str) -> str:
        stripped = mountpoint.rstrip("\\/")
        return stripped[:2] if len(stripped) >= 2 and stripped[1] == ":" else stripped

    def snapshot(self) -> dict[str, Any]:
        now = time.monotonic()
        elapsed = max(now - self._previous_io_time, 0.001)
        read_total, write_total = self._read_io_totals()
        read_bps = max(read_total - self._previous_io[0], 0) / elapsed
        write_bps = max(write_total - self._previous_io[1], 0) / elapsed
        self._previous_io = (read_total, write_total)
        self._previous_io_time = now

        per_core = [round(float(value), 1) for value in psutil.cpu_percent(interval=None, percpu=True)]
        cpu_percent = round(sum(per_core) / len(per_core), 1) if per_core else 0.0
        frequency = psutil.cpu_freq()
        current_mhz = float(frequency.current) if frequency else 0.0
        max_mhz = float(frequency.max) if frequency else 0.0

        memory = psutil.virtual_memory()
        swap = psutil.swap_memory()
        total = int(memory.total)
        available = int(memory.available)

        system_drive = os.environ.get("SystemDrive", "C:").upper()
        volumes: list[dict[str, Any]] = []
        for partition in psutil.disk_partitions(all=False):
            if "cdrom" in partition.opts or not partition.fstype:
                continue
            try:
                usage = psutil.disk_usage(partition.mountpoint)
            except (OSError, PermissionError):
                continue
            letter = self._volume_letter(partition.mountpoint)
            if not letter:
                continue
            volumes.append(
                {
                    "letter": letter,
                    "label": "",
                    "fs": partition.fstype,
                    "total": int(usage.total),
                    "free": int(usage.free),
                    "physical_index": 0,
                    "system": letter.upper() == system_drive,
                    "bus": "Disk",
                    "bus_type": 0,
                }
            )

        physical_disks: list[dict[str, Any]] = []
        if volumes:
            physical_disks.append(
                {
                    "index": 0,
                    "model": "",
                    "bus": "Disk",
                    "bus_type": 0,
                    "size": sum(volume["total"] for volume in volumes),
                    "temp_c": None,
                    "has_temp_limits": False,
                    "temp_warn_c": None,
                    "temp_crit_c": None,
                    "perf_ok": True,
                    "read_bps": round(read_bps, 0),
                    "write_bps": round(write_bps, 0),
                }
            )

        battery = psutil.sensors_battery()
        if battery is not None:
            percent = int(round(float(battery.percent)))
            plugged = bool(battery.power_plugged)
            battery_info = {
                "present": True,
                "percent": max(0, min(100, percent)),
                "ac_online": plugged,
                "charging": plugged and percent < 100,
            }
        else:
            battery_info = {"present": False, "percent": None, "ac_online": True, "charging": False}

        return {
            "ok": True,
            "core_version": self.version,
            "cpu": {
                "ok": True,
                "percent": cpu_percent,
                "per_core": per_core,
                "cores": len(per_core),
                "mhz": round(current_mhz, 0),
                "max_mhz": round(max_mhz, 0),
            },
            "memory": {
                "total": total,
                "available": available,
                "used": max(total - available, 0),
                "percent": round(100.0 * max(total - available, 0) / total, 1) if total else 0.0,
                "cache": int(getattr(memory, "cached", 0) or 0),
                "commit_used": int(swap.used),
                "commit_limit": int(swap.total),
            },
            "physical_disks": physical_disks,
            "volumes": volumes,
            "battery": battery_info,
        }
