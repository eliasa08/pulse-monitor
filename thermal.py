"""Best-effort CPU temperature reader.

Windows does not expose CPU package temperature to standard user processes.
When Pulse Monitor is started as administrator we can query the ACPI thermal
zone (root\\WMI) or a running LibreHardwareMonitor instance in the background.
If neither is available the UI simply shows "N/A".
"""

from __future__ import annotations

import json
import logging
import subprocess
import threading
import time
from typing import Any

from system_info import is_admin

LOG = logging.getLogger(__name__)

_CREATE_NO_WINDOW = 0x08000000

_THERMAL_PS_SCRIPT = r"""
[Console]::OutputEncoding = [System.Text.Encoding]::UTF8
$ErrorActionPreference = 'SilentlyContinue'
$lhm = @()
try {
    $lhm = @(Get-CimInstance -Namespace 'root/LibreHardwareMonitor' -ClassName Sensor -Filter "SensorType='Temperature'" -ErrorAction Stop |
        Where-Object { $_.Name -match 'CPU Package|Core Max|Tctl|Tdie|CPU' } |
        ForEach-Object { [double]$_.Value })
} catch {}
$acpi = @()
try {
    $acpi = @(Get-CimInstance -Namespace 'root/WMI' -ClassName MSAcpi_ThermalZoneTemperature -ErrorAction Stop |
        ForEach-Object { ([double]$_.CurrentTemperature / 10.0) - 273.15 })
} catch {}
@{ lhm = $lhm; acpi = $acpi } | ConvertTo-Json -Depth 4 -Compress
"""


def _as_temperatures(value: Any) -> list[float]:
    if value is None:
        return []
    items = value if isinstance(value, list) else [value]
    temperatures: list[float] = []
    for item in items:
        try:
            temperature = float(item)
        except (TypeError, ValueError):
            continue
        if 1.0 <= temperature <= 125.0:
            temperatures.append(temperature)
    return temperatures


def _query_cpu_temperature() -> tuple[float | None, str | None]:
    try:
        result = subprocess.run(
            [
                "powershell.exe",
                "-NoProfile",
                "-NonInteractive",
                "-ExecutionPolicy",
                "Bypass",
                "-Command",
                _THERMAL_PS_SCRIPT,
            ],
            capture_output=True,
            timeout=15,
            creationflags=_CREATE_NO_WINDOW,
            check=False,
        )
    except (OSError, subprocess.SubprocessError):
        return (None, None)
    if result.returncode != 0:
        return (None, None)

    text = result.stdout.decode("utf-8", errors="replace").strip()
    if not text:
        return (None, None)
    try:
        data = json.loads(text)
    except json.JSONDecodeError:
        return (None, None)
    if not isinstance(data, dict):
        return (None, None)

    lhm = _as_temperatures(data.get("lhm"))
    if lhm:
        return (round(max(lhm), 1), "LibreHardwareMonitor")
    acpi = _as_temperatures(data.get("acpi"))
    if acpi:
        return (round(max(acpi), 1), "ACPI thermal zone")
    return (None, None)


class ThermalMonitor:
    """Polls CPU temperature in the background (administrator sessions only)."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._temperature: float | None = None
        self._source: str | None = None
        if is_admin():
            LOG.info("Administrator session detected; probing CPU thermal sensors")
            threading.Thread(target=self._run, name="thermal-monitor", daemon=True).start()

    def read(self) -> tuple[float | None, str | None]:
        with self._lock:
            return (self._temperature, self._source)

    def _run(self) -> None:
        while True:
            temperature, source = _query_cpu_temperature()
            with self._lock:
                self._temperature = temperature
                self._source = source
            time.sleep(8.0 if temperature is not None else 30.0)
