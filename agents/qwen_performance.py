"""Read-only local dashboard telemetry. No sampling until the view requests it."""

import base64
import csv
import json
import math
import os
from pathlib import Path
import subprocess
import threading
import time


_WINDOWS_COUNTERS = r"""
$ErrorActionPreference='SilentlyContinue'
$cpu = Get-CimInstance Win32_PerfFormattedData_PerfOS_Processor -Filter "Name='_Total'"
$os = Get-CimInstance Win32_OperatingSystem
$disk = Get-CimInstance Win32_PerfFormattedData_PerfDisk_PhysicalDisk -Filter "Name='_Total'"
$net = @(Get-CimInstance Win32_PerfFormattedData_Tcpip_NetworkInterface)
$gpu = @(Get-CimInstance Win32_PerfFormattedData_GPUPerformanceCounters_GPUAdapterMemory)
[ordered]@{
    cpu = $(if ($cpu) { $cpu.PercentProcessorTime })
    ram_total = $(if ($os) { [double]$os.TotalVisibleMemorySize * 1024 })
    ram_used = $(if ($os) { ([double]$os.TotalVisibleMemorySize - [double]$os.FreePhysicalMemory) * 1024 })
    disk = $(if ($disk) { [Math]::Max(0, [Math]::Min(100, 100 - [double]$disk.PercentIdleTime)) })
    disk_read = $(if ($disk) { $disk.DiskReadBytesPersec })
    disk_write = $(if ($disk) { $disk.DiskWriteBytesPersec })
    net_rx = $(if ($net.Count) { ($net | Measure-Object BytesReceivedPersec -Sum).Sum })
    net_tx = $(if ($net.Count) { ($net | Measure-Object BytesSentPersec -Sum).Sum })
    shared_gpu = $(if ($gpu.Count) { ($gpu | Measure-Object SharedUsage -Sum).Sum })
} | ConvertTo-Json -Compress
"""
_gpu_query = "name,utilization.gpu,memory.used,memory.total,temperature.gpu,utilization.encoder,utilization.decoder,driver_version"
_lock = threading.Lock()
_cache = None
_next_sample = 0.0


def _number(raw):
    try:
        number = float(raw)
        return number if math.isfinite(number) and number >= 0 else None
    except (TypeError, ValueError, OverflowError):
        return None


def _gpu_rows(raw):
    rows = []
    for row in csv.reader(raw.splitlines(), skipinitialspace=True):
        if len(row) != 8:
            continue
        name, load, used, total, temp, encoder, decoder, driver = row
        rows.append({
            "name": name.strip(), "load": _number(load), "used_mib": _number(used),
            "total_mib": _number(total), "temp": _number(temp), "encode": _number(encoder),
            "decode": _number(decoder), "driver": driver.strip(),
        })
    return rows


def _output(args, timeout):
    try:
        return subprocess.run(
            [str(arg) for arg in args], capture_output=True, text=True,
            encoding="utf-8", errors="replace", timeout=timeout, check=True,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        ).stdout
    except (OSError, subprocess.SubprocessError):
        return ""


def _collect():
    if os.name != "nt":
        return {"available": False, "reason": "Live performance counters are available on Windows."}
    system = Path(os.environ.get("SystemRoot", r"C:\Windows")) / "System32"
    try:
        system_values = json.loads(_output(
            [system / "WindowsPowerShell/v1.0/powershell.exe", "-NoProfile", "-NonInteractive",
             "-EncodedCommand", base64.b64encode(_WINDOWS_COUNTERS.encode("utf-16le")).decode("ascii")], 5,
        ))
    except ValueError:
        system_values = {}
    if not isinstance(system_values, dict):
        system_values = {}
    gpu = _gpu_rows(_output(
        [system / "nvidia-smi.exe", "--query-gpu=" + _gpu_query, "--format=csv,noheader,nounits"], 2,
    ))
    metrics = {key: _number(val) for key, val in system_values.items()}
    return {"available": any(v is not None for v in metrics.values()) or bool(gpu),
            "metrics": metrics, "gpu": gpu, "sampled_at": time.time(),
            "reason": "Windows and NVIDIA counters did not respond."}


def snapshot():
    # Share one collection across tabs and bound the cost of polling.
    global _cache, _next_sample
    if not _lock.acquire(blocking=False):
        return _cache or {"available": False, "reason": "Collecting first sample…"}
    try:
        if _cache is None or time.monotonic() >= _next_sample:
            _cache = _collect()
            _next_sample = time.monotonic() + 2
        return _cache
    finally:
        _lock.release()

