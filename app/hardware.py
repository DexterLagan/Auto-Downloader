"""What this PC has: processor, memory and graphics cards (standard library only, Windows).

Graphics cards come from the display-adapter registry keys, which give the true video memory (WMI caps it at 4 GB), and
from nvidia-smi for NVIDIA driver versions. Detection only decides what is worth trying: engine.py then asks llama.cpp
itself which devices it can use, and falls back to the CPU if the GPU does not work."""
import ctypes
import os
import platform
import re
import shutil
import subprocess
import winreg

DISPLAY_CLASS = r"SYSTEM\CurrentControlSet\Control\Class\{4d36e968-e325-11ce-bfc1-08002be10318}"
VENDORS = {"10de": "nvidia", "1002": "amd", "1022": "amd", "8086": "intel"}
MIN_VRAM_GB = 3.5   # less than this (integrated graphics) is slower than the processor alone
NO_WINDOW = 0x08000000
_CACHE: dict | None = None


def ram_gb() -> float:
    class Status(ctypes.Structure):
        _fields_ = [("dwLength", ctypes.c_uint32), ("dwMemoryLoad", ctypes.c_uint32)] + [
            (n, ctypes.c_uint64) for n in ("total", "avail", "tpf", "apf", "tv", "av", "aev")]

    st = Status()
    st.dwLength = ctypes.sizeof(st)
    ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(st))
    return round(st.total / 2**30, 1)


def cpu_name() -> str:
    try:
        with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, r"HARDWARE\DESCRIPTION\System\CentralProcessor\0") as k:
            return " ".join(winreg.QueryValueEx(k, "ProcessorNameString")[0].split())
    except OSError:
        return platform.processor() or "unknown processor"


def _value(key, name):
    try:
        return winreg.QueryValueEx(key, name)[0]
    except OSError:
        return None


def _as_int(v) -> int:
    if isinstance(v, bytes):
        return int.from_bytes(v, "little")
    return int(v) if isinstance(v, int) else 0


def _registry_gpus() -> list[dict]:
    out = []
    try:
        root = winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, DISPLAY_CLASS)
    except OSError:
        return out
    with root:
        for i in range(64):
            try:
                key = winreg.OpenKey(root, f"{i:04d}")
            except OSError:
                continue
            with key:
                name = _value(key, "DriverDesc")
                m = re.search(r"ven_([0-9a-f]{4})", str(_value(key, "MatchingDeviceId") or ""), re.I)
                vendor = VENDORS.get(m.group(1).lower()) if m else None
                if not name or not vendor:  # virtual and remote-desktop adapters have no PCI vendor
                    continue
                mem = _as_int(_value(key, "HardwareInformation.qwMemorySize")) or _as_int(_value(key, "HardwareInformation.MemorySize"))
                out.append({"name": str(name), "vendor": vendor, "vram_gb": round(mem / 2**30, 1), "driver": None})
    return out


def _nvidia_smi() -> list[dict]:
    exe = shutil.which("nvidia-smi") or os.path.join(os.environ.get("SystemRoot", r"C:\Windows"), "System32", "nvidia-smi.exe")
    if not os.path.exists(exe):
        return []
    try:
        r = subprocess.run([exe, "--query-gpu=name,memory.total,driver_version", "--format=csv,noheader,nounits"],
                           capture_output=True, text=True, timeout=20, creationflags=NO_WINDOW)
    except (OSError, subprocess.TimeoutExpired):
        return []
    out = []
    for line in r.stdout.splitlines() if r.returncode == 0 else []:
        parts = [p.strip() for p in line.split(",")]
        if len(parts) == 3 and parts[1].replace(".", "").isdigit():
            out.append({"name": parts[0], "vendor": "nvidia", "vram_gb": round(float(parts[1]) / 1024, 1), "driver": parts[2]})
    return out


def usable(gpu: dict) -> bool:
    """Worth running the model on: a card with its own memory. Integrated graphics are left alone."""
    if gpu["vram_gb"] < MIN_VRAM_GB:
        return False
    return gpu["vendor"] != "intel" or "arc" in gpu["name"].lower()


def detect(refresh=False) -> dict:
    global _CACHE
    if _CACHE is None or refresh:
        gpus = _registry_gpus()
        smi = _nvidia_smi()
        if smi:  # authoritative for NVIDIA (and ignores stale registry entries of removed cards)
            gpus = smi + [g for g in gpus if g["vendor"] != "nvidia"]
        seen, unique = set(), []
        for g in gpus:
            key = (g["name"], g["vram_gb"])
            if key not in seen or g["driver"]:
                seen.add(key)
                unique.append(g)
        unique.sort(key=lambda g: (usable(g), g["vram_gb"]), reverse=True)
        _CACHE = {"cpu": cpu_name(), "threads": os.cpu_count() or 0, "ram_gb": ram_gb(), "gpus": unique}
    return _CACHE
