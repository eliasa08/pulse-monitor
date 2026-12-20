# A modern Windows system dashboard, written in Python (UI) with a native C++ core for fast metric collection.

[![Platform](https://img.shields.io/badge/platform-Windows%2010%2F11-blue)](https://img.shields.io/badge/platform-Windows%2010%2F11-blue)
[![Python](https://img.shields.io/badge/python-3.10%2B-blue)](https://img.shields.io/badge/python-3.10%2B-blue)
[![License](https://img.shields.io/badge/license-MIT-green)](https://img.shields.io/badge/license-MIT-green)



## ✨ Features

- **Real-time monitoring** – CPU, RAM, disks, network, battery, and temperatures.
- **Native C++ core (`pulse_core.dll`)** for fast metric collection, with automatic fallback to pure Python/psutil.
- **Modern frameless UI** with custom window chrome (rounded corners, dark mode, custom icon).
- **Process list** with CPU and memory usage.
- **Hardware information** – CPU model, RAM modules (type, speed, manufacturer), GPU, BIOS, and motherboard.
- **Temperature monitoring** – disk temperatures (via C++ core) and CPU temperatures (via LibreHardwareMonitor or ACPI thermal zone, when running as administrator).
- **Network monitoring** – per-adapter upload/download speeds, IP addresses, and link speed.
- **DPI-aware** – proper scaling on any display.
- **Logging** to a rotating log file (`%LOCALAPPDATA%\PulseMonitor\pulse.log`).

## 🚀 Installation



### Requirements

- Windows 10 or 11 (64-bit).
- Microsoft Edge WebView2 Runtime (usually preinstalled on Windows 11).
- Python 3.10+ (only required when running from source).

### From Source

```bash
git clone https://github.com/eliasa08/pulse-monitor.git
cd pulse-monitor
pip install -r requirements.txt
python app.py
```

### From Release

Download the latest `PulseMonitor.exe` from the Releases section and run it. No installation is required.

## 🧱 Project Structure

```text
pulse-monitor/
├── app.py              # Entry point, pywebview window, Win32 chrome, JS bridge
├── collector.py        # Combines native and Python metrics into UI snapshots
├── pulse_core.py       # ctypes bridge to pulse_core.dll
├── fallback_core.py    # Pure-Python fallback (psutil)
├── system_info.py      # Static hardware/


