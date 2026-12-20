"""Combines the C++ core metrics with Python/psutil data into UI snapshots."""

from __future__ import annotations

import logging
import os
import threading
import time
from typing import Any

import psutil

from fallback_core import PythonCore
from pulse_core import NativeCore
from system_info import SystemInfoProvider
from thermal import ThermalMonitor

LOG = logging.getLogger(__name__)

_GIB = 1024**3
_PROCESS_LIMIT = 40


def _round(value: float, digits: int = 1) -> float:
    result = round(float(value), digits)
    return 0.0 if result == 0 else result


def _number(value: Any, default: float = 0.0) -> float:
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        return float(value)
    return default


def _integer(value: Any, default: int = 0) -> int:
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        return int(value)
    return default


def _optional_number(value: Any) -> float | None:
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        return float(value)
    return None


def _dict(value: Any) -> dict[str, Any]:
    return value if isinstance(value, dict) else {}


def _list(value: Any) -> list[Any]:
    return value if isinstance(value, list) else []


class SystemCollector:
    """Thread-safe metrics collector used by the pywebview JavaScript API."""

    def __init__(self) -> None:
        self._lock = threading.RLock()
        self._native = NativeCore()
        self._python_core = PythonCore()
        self._static_info = SystemInfoProvider()
        self._thermal = ThermalMonitor()
        self._boot_time = psutil.boot_time()
        self._previous_network: dict[str, tuple[int, int]] | None = None
        self._previous_network_time: float | None = None
        self._network_meta: tuple[dict[str, Any], dict[str, Any]] | None = None
        self._network_meta_time = 0.0
        self._prime()

    def _prime(self) -> None:
        # First native call establishes CPU/disk deltas for the next sample.
        if self._native.available:
            self._native.snapshot()
        self._collect_network(time.monotonic())

    # ------------------------------------------------------------------ API

    def static_info(self) -> dict[str, Any]:
        return self._static_info.get()

    def snapshot(self, include_processes: bool = False) -> dict[str, Any]:
        with self._lock:
            now = time.time()
            monotonic_now = time.monotonic()

            native = self._native.snapshot() if self._native.available else None
            if native is not None:
                raw = native
                source = "cpp"
            else:
                raw = self._python_core.snapshot()
                source = "python"

            cpu = self._normalize_cpu(raw)
            memory = self._normalize_memory(raw)
            physical_disks, volumes, storage, temperature = self._normalize_storage(raw)
            network = self._collect_network(monotonic_now)
            battery = self._normalize_battery(raw)

            core_info = {
                "source": source,
                "version": self._native.version if source == "cpp" else self._python_core.version,
                "native_available": self._native.available,
                "error": None if source == "cpp" else self._native.error,
            }

            process_count = (
                _integer(raw.get("process_count"), 0) if source == "cpp" else len(psutil.pids())
            )

            payload: dict[str, Any] = {
                "timestamp": now,
                "uptime_seconds": max(0.0, now - self._boot_time),
                "core": core_info,
                "cpu": cpu,
                "memory": memory,
                "physical_disks": physical_disks,
                "volumes": volumes,
                "storage": storage,
                "temperature": temperature,
                "network": network,
                "battery": battery,
                "processes": [],
                "process_count": process_count,
            }

            if include_processes:
                if source == "cpp":
                    payload["processes"] = self._normalize_processes(_list(raw.get("processes")))
                else:
                    payload["processes"], payload["process_count"] = self._collect_processes()

            return payload

    # ---------------------------------------------------------- Normalizers

    def _normalize_cpu(self, raw: dict[str, Any]) -> dict[str, Any]:
        cpu = _dict(raw.get("cpu"))
        per_core = [
            _round(min(max(_number(value), 0.0), 100.0), 1)
            for value in _list(cpu.get("per_core"))
        ]
        temperature, source = self._thermal.read()
        return {
            "percent": _round(min(max(_number(cpu.get("percent")), 0.0), 100.0), 1),
            "per_core": per_core,
            "cores": _integer(cpu.get("cores"), len(per_core)),
            "mhz": _round(_number(cpu.get("mhz")), 0),
            "max_mhz": _round(_number(cpu.get("max_mhz")), 0),
            "temp_c": temperature,
            "temp_source": source,
        }

    def _normalize_memory(self, raw: dict[str, Any]) -> dict[str, Any]:
        memory = _dict(raw.get("memory"))
        total = _integer(memory.get("total"))
        available = _integer(memory.get("available"))
        used = _integer(memory.get("used"), max(total - available, 0))
        fallback_percent = (100.0 * used / total) if total else 0.0
        percent = _round(min(max(_number(memory.get("percent"), fallback_percent), 0.0), 100.0), 1)
        return {
            "total": total,
            "used": used,
            "available": available,
            "percent": percent,
            "cache": _integer(memory.get("cache")),
            "commit_used": _integer(memory.get("commit_used")),
            "commit_limit": _integer(memory.get("commit_limit")),
        }

    def _normalize_storage(
        self, raw: dict[str, Any]
    ) -> tuple[list[dict[str, Any]], list[dict[str, Any]], dict[str, Any], dict[str, Any]]:
        disks_by_index: dict[int, dict[str, Any]] = {}
        physical_disks: list[dict[str, Any]] = []

        for item in _list(raw.get("physical_disks")):
            disk_raw = _dict(item)
            index = _integer(disk_raw.get("index"), -1)
            if index < 0:
                continue
            temperature = _optional_number(disk_raw.get("temp_c"))
            disk: dict[str, Any] = {
                "index": index,
                "model": str(disk_raw.get("model") or "").strip() or "Τοπικός δίσκος",
                "bus": str(disk_raw.get("bus") or "Disk"),
                "size": max(_integer(disk_raw.get("size")), 0),
                "temp_c": _round(temperature, 1) if temperature is not None else None,
                "temp_warn_c": _optional_number(disk_raw.get("temp_warn_c")),
                "temp_crit_c": _optional_number(disk_raw.get("temp_crit_c")),
                "perf_ok": bool(disk_raw.get("perf_ok", False)),
                "read_bps": max(_number(disk_raw.get("read_bps")), 0.0),
                "write_bps": max(_number(disk_raw.get("write_bps")), 0.0),
                "letters": [],
                "is_system": False,
            }
            physical_disks.append(disk)
            disks_by_index[index] = disk

        volumes: list[dict[str, Any]] = []
        for item in _list(raw.get("volumes")):
            volume_raw = _dict(item)
            letter = str(volume_raw.get("letter") or "").strip().upper()
            if not letter:
                continue
            total = _integer(volume_raw.get("total"))
            if total <= 0:
                continue
            free = max(min(_integer(volume_raw.get("free")), total), 0)
            used = total - free

            raw_index = volume_raw.get("physical_index")
            physical_index = _integer(raw_index, -1) if raw_index is not None else -1
            disk = disks_by_index.get(physical_index)
            label = str(volume_raw.get("label") or "").strip() or "Τοπικός δίσκος"

            volumes.append(
                {
                    "id": letter,
                    "letter": letter,
                    "label": label,
                    "fs": str(volume_raw.get("fs") or ""),
                    "total": total,
                    "used": used,
                    "free": free,
                    "percent": _round(100.0 * used / total, 1),
                    "physical_index": disk["index"] if disk else None,
                    "model": disk["model"] if disk else "Τοπικός δίσκος",
                    "bus": disk["bus"] if disk else str(volume_raw.get("bus") or "Disk"),
                    "temp_c": disk["temp_c"] if disk else None,
                    "temp_warn_c": disk["temp_warn_c"] if disk else None,
                    "temp_crit_c": disk["temp_crit_c"] if disk else None,
                    "read_bps": disk["read_bps"] if disk else 0.0,
                    "write_bps": disk["write_bps"] if disk else 0.0,
                    "is_system": bool(volume_raw.get("system", False)),
                }
            )

        # Hide tiny recovery/utility partitions unless they are the system volume.
        display_volumes = [volume for volume in volumes if volume["total"] >= _GIB or volume["is_system"]]
        if display_volumes:
            volumes = display_volumes
        volumes.sort(key=lambda volume: volume["letter"])

        if volumes and not any(volume["is_system"] for volume in volumes):
            system_drive = os.environ.get("SystemDrive", "C:").upper()
            fallback = next((volume for volume in volumes if volume["letter"] == system_drive), volumes[0])
            fallback["is_system"] = True

        for volume in volumes:
            disk = disks_by_index.get(volume["physical_index"]) if volume["physical_index"] is not None else None
            if disk is not None:
                disk["letters"].append(volume["letter"])
                disk["is_system"] = disk["is_system"] or volume["is_system"]

        for disk in physical_disks:
            if disk["size"] <= 0:
                disk["size"] = sum(volume["total"] for volume in volumes if volume["physical_index"] == disk["index"])
        physical_disks = [disk for disk in physical_disks if disk["letters"]]

        system_volume = next((volume for volume in volumes if volume["is_system"]), volumes[0] if volumes else None)
        system_disk = (
            disks_by_index.get(system_volume["physical_index"])
            if system_volume is not None and system_volume["physical_index"] is not None
            else None
        )
        if system_disk is not None and system_disk not in physical_disks:
            system_disk = None

        temperature_disk = system_disk if system_disk is not None and system_disk["temp_c"] is not None else None
        if temperature_disk is None:
            temperature_disk = next((disk for disk in physical_disks if disk["temp_c"] is not None), None)

        storage_source = system_disk or temperature_disk
        storage = {
            "model": storage_source["model"] if storage_source else (system_volume["model"] if system_volume else ""),
            "bus": storage_source["bus"] if storage_source else (system_volume["bus"] if system_volume else "Disk"),
            "size": storage_source["size"] if storage_source else (system_volume["total"] if system_volume else 0),
            "temp_c": temperature_disk["temp_c"] if temperature_disk else None,
            "temp_warn_c": temperature_disk["temp_warn_c"] if temperature_disk else None,
            "temp_crit_c": temperature_disk["temp_crit_c"] if temperature_disk else None,
            "read_bps": storage_source["read_bps"] if storage_source else 0.0,
            "write_bps": storage_source["write_bps"] if storage_source else 0.0,
        }

        cpu_temperature, cpu_source = self._thermal.read()
        storage_temperature = storage["temp_c"]
        if storage_temperature is not None:
            primary_c, primary_source = storage_temperature, "storage"
        elif cpu_temperature is not None:
            primary_c, primary_source = cpu_temperature, "cpu"
        else:
            primary_c, primary_source = None, None

        temperature = {
            "primary_c": primary_c,
            "primary_source": primary_source,
            "cpu_c": cpu_temperature,
            "cpu_source": cpu_source,
            "storage_c": storage_temperature,
            "storage_warn_c": storage["temp_warn_c"],
            "storage_crit_c": storage["temp_crit_c"],
        }
        return physical_disks, volumes, storage, temperature

    def _normalize_battery(self, raw: dict[str, Any]) -> dict[str, Any]:
        battery = _dict(raw.get("battery"))
        present = bool(battery.get("present", False))
        percent_value = _optional_number(battery.get("percent"))
        percent = None
        if present and percent_value is not None:
            percent = max(0, min(100, int(round(percent_value))))
        return {
            "present": present,
            "percent": percent,
            "plugged": bool(battery.get("ac_online", False)),
            "charging": bool(battery.get("charging", False)),
        }

    # -------------------------------------------------------------- Network

    def _collect_network(self, now: float) -> dict[str, Any]:
        counters = psutil.net_io_counters(pernic=True) or {}
        # Interface addresses/link state change rarely and each psutil call
        # costs ~12 ms on Windows, so refresh that metadata every few seconds.
        if self._network_meta is None or (now - self._network_meta_time) > 5.0:
            self._network_meta = (psutil.net_if_addrs() or {}, psutil.net_if_stats() or {})
            self._network_meta_time = now
        addresses, stats = self._network_meta

        previous = self._previous_network
        elapsed = (now - self._previous_network_time) if self._previous_network_time is not None else 0.0

        adapters: list[dict[str, Any]] = []
        total_up_bps = 0.0
        total_down_bps = 0.0
        total_sent = 0
        total_received = 0

        for name, counter in counters.items():
            if "loopback" in name.lower():
                continue

            sent = int(counter.bytes_sent)
            received = int(counter.bytes_recv)
            total_sent += sent
            total_received += received

            sent_bps = 0.0
            received_bps = 0.0
            if previous is not None and name in previous and elapsed > 0.02:
                previous_sent, previous_received = previous[name]
                if sent >= previous_sent:
                    sent_bps = (sent - previous_sent) / elapsed
                if received >= previous_received:
                    received_bps = (received - previous_received) / elapsed
            total_up_bps += sent_bps
            total_down_bps += received_bps

            stats_item = stats.get(name)
            is_up = bool(stats_item.isup) if stats_item is not None else False
            speed_mbps = int(stats_item.speed) if stats_item is not None else 0

            ipv4: list[str] = []
            ipv6: str | None = None
            for address in addresses.get(name, []):
                family = getattr(address.family, "name", str(address.family))
                value = str(address.address)
                if family == "AF_INET":
                    if not value.startswith("127.") and not value.startswith("169.254."):
                        ipv4.append(value)
                elif family == "AF_INET6":
                    cleaned = value.split("%", 1)[0]
                    if ipv6 is None and not cleaned.lower().startswith("fe80"):
                        ipv6 = cleaned

            if not (is_up or ipv4 or received_bps > 512 or sent_bps > 512):
                continue

            adapters.append(
                {
                    "name": name,
                    "is_up": is_up,
                    "speed_mbps": speed_mbps,
                    "ipv4": ipv4,
                    "ipv6": ipv6,
                    "up_bps": _round(sent_bps, 0),
                    "down_bps": _round(received_bps, 0),
                    "total_sent": sent,
                    "total_recv": received,
                }
            )

        adapters.sort(key=lambda adapter: (not adapter["is_up"], adapter["name"].lower()))
        active = next((adapter for adapter in adapters if adapter["is_up"] and adapter["ipv4"]), None)
        if active is None and adapters:
            active = adapters[0]

        self._previous_network = {
            name: (int(counter.bytes_sent), int(counter.bytes_recv))
            for name, counter in counters.items()
        }
        self._previous_network_time = now

        return {
            "up_bps": _round(total_up_bps, 0),
            "down_bps": _round(total_down_bps, 0),
            "total_sent": total_sent,
            "total_recv": total_received,
            "adapters": adapters,
            "active": active,
        }

    # ------------------------------------------------------------ Processes

    @staticmethod
    def _normalize_processes(items: list[Any]) -> list[dict[str, Any]]:
        processes: list[dict[str, Any]] = []
        for item in items:
            process = _dict(item)
            pid = _integer(process.get("pid"), -1)
            if pid < 0:
                continue
            processes.append(
                {
                    "pid": pid,
                    "name": str(process.get("name") or f"PID {pid}"),
                    "cpu": _round(max(_number(process.get("cpu")), 0.0), 1),
                    "memory": max(_integer(process.get("memory")), 0),
                }
            )
        processes.sort(key=lambda process: (-process["cpu"], -process["memory"], process["name"].lower()))
        return processes[:_PROCESS_LIMIT]

    def _collect_processes(self) -> tuple[list[dict[str, Any]], int]:
        """Slow psutil fallback, used only when the native C++ core is unavailable."""
        processes: list[dict[str, Any]] = []
        attrs = ["pid", "name", "cpu_percent", "memory_info"]
        try:
            iterator = psutil.process_iter(attrs)
        except (psutil.Error, OSError):
            LOG.exception("psutil process enumeration failed")
            return ([], 0)
        for process in iterator:
            try:
                info = process.info
                pid = int(info.get("pid") or 0)
                if pid == 0:
                    continue
                name = str(info.get("name") or f"PID {pid}")
                cpu_percent = float(info.get("cpu_percent") or 0.0)
                memory_info = info.get("memory_info")
                rss = int(getattr(memory_info, "rss", 0) or 0) if memory_info is not None else 0
            except (psutil.NoSuchProcess, psutil.AccessDenied, TypeError, ValueError):
                continue
            processes.append(
                {
                    "pid": pid,
                    "name": name,
                    "cpu": _round(max(cpu_percent, 0.0), 1),
                    "memory": rss,
                }
            )

        process_count = len(processes)
        processes.sort(key=lambda process: (-process["cpu"], -process["memory"], process["name"].lower()))
        return processes[:_PROCESS_LIMIT], process_count
