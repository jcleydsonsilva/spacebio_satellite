"""What this computer has, what its owner lets SpaceBio use, and keeping the work inside that budget.

* ``detect()`` reads the cores, the memory, the free disk space of the data folder, the kind of graphics acceleration and whether the
  computer runs on battery. It uses only the standard library (no extra package) and never reads a name, model or serial.
* ``Budget`` is what the owner allows (``--max-cpu``, ``--max-ram``); by default **half** the cores and half the memory.
* ``profile()`` is the only part sent to SpaceBio, with each claim: the budget, so the server offers only work that fits, and the
  computer's cores and memory, so the processing lent can be counted (whole numbers, nothing that identifies the machine).
* ``apply_threads()`` caps the threads of the numeric libraries (OpenMP, BLAS, Accelerate, PyTorch) to the budget, and
  ``lower_priority()`` makes the work give way to whatever you are doing on the computer.
"""
from __future__ import annotations

import ctypes
import os
import platform
import re
import shutil
import subprocess
import sys
from dataclasses import dataclass
from pathlib import Path

GIB = 1024 ** 3
THREAD_VARIABLES = ("OMP_NUM_THREADS", "OPENBLAS_NUM_THREADS", "MKL_NUM_THREADS", "VECLIB_MAXIMUM_THREADS", "NUMEXPR_NUM_THREADS")
ENV_MAX_CPU = "SPACEBIO_SATELLITE_MAX_CPU"
ENV_MAX_RAM = "SPACEBIO_SATELLITE_MAX_RAM"
ENV_ALLOW_BATTERY = "SPACEBIO_SATELLITE_ALLOW_BATTERY"


@dataclass
class Machine:
    cpus: int
    ram_gb: float | None          # None: could not be read
    disk_free_gb: float | None
    gpu: str                      # "mps" (Apple silicon), "cuda" (an NVIDIA driver is installed) or "none"


@dataclass
class Budget:
    threads: int
    ram_gb: float | None


# ---------------------------------------------------------------------------------------------------- reading the machine
def _ram_bytes():
    try:
        return os.sysconf("SC_PAGE_SIZE") * os.sysconf("SC_PHYS_PAGES")          # macOS and Linux
    except (AttributeError, ValueError, OSError):
        pass
    if sys.platform == "win32":
        class Status(ctypes.Structure):
            _fields_ = [("length", ctypes.c_ulong), ("load", ctypes.c_ulong), ("total", ctypes.c_ulonglong), ("free", ctypes.c_ulonglong),
                        ("page_total", ctypes.c_ulonglong), ("page_free", ctypes.c_ulonglong), ("virtual_total", ctypes.c_ulonglong),
                        ("virtual_free", ctypes.c_ulonglong), ("extended", ctypes.c_ulonglong)]
        status = Status()
        status.length = ctypes.sizeof(Status)
        if ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(status)):
            return status.total
    return None


def _gpu():
    if sys.platform == "darwin" and platform.machine() == "arm64":
        return "mps"
    if shutil.which("nvidia-smi"):
        return "cuda"
    return "none"


def detect(data_dir=None) -> Machine:
    ram = _ram_bytes()
    try:
        folder = Path(data_dir) if data_dir else Path.home()
        while not folder.exists() and folder != folder.parent:
            folder = folder.parent
        disk = shutil.disk_usage(folder).free / GIB
    except OSError:
        disk = None
    return Machine(cpus=os.cpu_count() or 1, ram_gb=round(ram / GIB, 1) if ram else None, disk_free_gb=round(disk, 1) if disk is not None else None, gpu=_gpu())


def on_battery():
    """True on battery, False on mains power, None when it cannot be told (a desktop, or an unknown system)."""
    try:
        if sys.platform == "darwin":
            text = subprocess.run(["pmset", "-g", "batt"], capture_output=True, text=True, timeout=5).stdout
            return "Battery Power" in text if "Power" in text else None
        if sys.platform.startswith("linux"):
            supplies = Path("/sys/class/power_supply")
            mains = [p for p in supplies.glob("*") if (p / "type").exists() and (p / "type").read_text().strip() == "Mains"]
            if not mains:
                return None
            return not any((p / "online").read_text().strip() == "1" for p in mains)
        if sys.platform == "win32":
            class Power(ctypes.Structure):
                _fields_ = [("ac", ctypes.c_byte), ("flag", ctypes.c_byte), ("percent", ctypes.c_byte), ("saver", ctypes.c_byte),
                            ("life", ctypes.c_ulong), ("full", ctypes.c_ulong)]
            power = Power()
            if ctypes.windll.kernel32.GetSystemPowerStatus(ctypes.byref(power)) and power.ac in (0, 1):
                return power.ac == 0
    except (OSError, subprocess.SubprocessError, ValueError):
        return None
    return None


# ---------------------------------------------------------------------------------------------------- the owner's budget
def parse_cpu(text, cpus):
    """'50%' or '4' -> a number of cores between 1 and ``cpus``."""
    text = str(text).strip()
    match = re.fullmatch(r"(\d+(?:\.\d+)?)\s*%", text)
    try:
        value = cpus * float(match.group(1)) / 100 if match else float(text)
    except ValueError:
        raise ValueError(f"--max-cpu takes a number of cores (4) or a share (50%), not {text!r}") from None
    if value <= 0:
        raise ValueError("--max-cpu must be more than zero")
    return max(1, min(cpus, int(value)))


def parse_ram(text, ram_gb):
    """'8', '8G', '8GB' or '50%' -> gigabytes, at most what the computer has."""
    text = str(text).strip()
    match = re.fullmatch(r"(\d+(?:\.\d+)?)\s*(%|g|gb|gib)?", text, re.I)
    if not match:
        raise ValueError(f"--max-ram takes gigabytes (8, 8G) or a share (50%), not {text!r}")
    number, unit = float(match.group(1)), (match.group(2) or "").lower()
    if number <= 0:
        raise ValueError("--max-ram must be more than zero")
    if unit == "%":
        if ram_gb is None:
            raise ValueError("the memory of this computer could not be read: give --max-ram in gigabytes")
        return round(ram_gb * number / 100, 1)
    return round(min(number, ram_gb) if ram_gb else number, 1)


def budget(machine: Machine, max_cpu=None, max_ram=None) -> Budget:
    max_cpu = max_cpu or os.environ.get(ENV_MAX_CPU)
    max_ram = max_ram or os.environ.get(ENV_MAX_RAM)
    threads = parse_cpu(max_cpu, machine.cpus) if max_cpu else max(1, machine.cpus // 2)
    ram = parse_ram(max_ram, machine.ram_gb) if max_ram else (round(machine.ram_gb / 2, 1) if machine.ram_gb else None)
    return Budget(threads=threads, ram_gb=ram)


def profile(machine: Machine, plan: Budget) -> dict:
    """What is sent to SpaceBio, in whole units and with nothing that identifies the computer: the budget (which decides the work offered),
    and the computer's own cores and memory (kept to count the processing lent)."""
    data = {"cpus": plan.threads, "cpus_total": machine.cpus, "gpu": machine.gpu}
    if machine.ram_gb is not None:
        data["ram_total_gb"] = float(int(machine.ram_gb))
    if plan.ram_gb is not None:
        data["ram_gb"] = float(int(plan.ram_gb))
    if machine.disk_free_gb is not None:
        data["disk_free_gb"] = float(int(machine.disk_free_gb))
    return data


def missing(need: dict, data: dict) -> str:
    """The same rule as the server's: what ``data`` (a profile) lacks for a kind that needs ``need``; '' when it fits."""
    short = []
    for key, label in (("cpus", "cores"), ("ram_gb", "GB of memory"), ("disk_free_gb", "GB of free disk")):
        if key in need and key in data and data[key] < need[key]:
            short.append(f"{need[key]:g} {label} (you allow {data[key]:g})")
    if need.get("gpu") and data.get("gpu", "none") not in need["gpu"]:
        short.append(f"graphics acceleration ({' or '.join(need['gpu'])})")
    return "needs " + ", ".join(short) if short else ""


# ---------------------------------------------------------------------------------------------------- keeping inside it
def apply_threads(threads: int):
    """Caps OpenMP / BLAS / Accelerate threads (for libraries loaded from now on) and PyTorch's (if it is already loaded)."""
    for name in THREAD_VARIABLES:
        os.environ[name] = str(threads)
    torch = sys.modules.get("torch")
    if torch is not None:
        try:
            torch.set_num_threads(threads)
        except Exception:                                               # noqa: BLE001 - an odd build must not stop the run
            pass


def lower_priority(step=10):
    """Lets the computer's owner come first: a lower scheduling priority for this program (not on Windows)."""
    try:
        os.nice(step)
        return True
    except (AttributeError, OSError):
        return False


def describe(machine: Machine, plan: Budget, battery) -> str:
    ram = f"{machine.ram_gb:g} GB memory (up to {plan.ram_gb:g} allowed)" if machine.ram_gb and plan.ram_gb else "memory unknown"
    disk = f"{machine.disk_free_gb:g} GB free disk" if machine.disk_free_gb is not None else "free disk unknown"
    power = {True: "on battery", False: "on power", None: "power unknown"}[battery]
    return f"{machine.cpus} cores ({plan.threads} allowed) · {ram} · {disk} · acceleration {machine.gpu} · {power}"
