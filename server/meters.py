"""Live numbers for the panel: the graphics card, the processor, the memory and the free space of the output folder.

The card is read through NVIDIA's own library (nvml.dll on Windows, libnvidia-ml.so.1 on Linux) with ctypes, so
nothing is started as a subprocess and no package is needed. Every number is optional: a computer without that
library, or a driver that refuses one reading, gives None for it. The library is looked for once, when the meters
are made, and never again every second; `read()` never waits on it, so it stays cheap."""
import ctypes
import os
import shutil
import threading
import time
from collections import deque

try:
    import psutil
except ImportError:     # the panel then shows no processor or memory numbers
    psutil = None

GB = 1024 ** 3
NVML_OK = 0
GPU_TEMPERATURE = 0     # NVML's sensor number for the GPU itself
NAMES = ("gpu_name", "gpu", "gpu_temp", "gpu_watts", "vram_used", "vram_total", "cpu", "ram_used", "ram_total", "disk_free")


class _Utilization(ctypes.Structure):
    _fields_ = [("gpu", ctypes.c_uint), ("memory", ctypes.c_uint)]


class _Memory(ctypes.Structure):
    _fields_ = [("total", ctypes.c_ulonglong), ("free", ctypes.c_ulonglong), ("used", ctypes.c_ulonglong)]


class _PciInfo(ctypes.Structure):
    _fields_ = [("legacy_id", ctypes.c_char * 16), ("domain", ctypes.c_uint), ("bus", ctypes.c_uint),
                ("device", ctypes.c_uint), ("device_id", ctypes.c_uint), ("subsystem_id", ctypes.c_uint),
                ("bus_id", ctypes.c_char * 32)]


def _load_nvml():
    """NVIDIA's library. Raises OSError when there is none (no NVIDIA driver, or no NVIDIA card)."""
    if os.name == "nt":
        root = os.environ.get("SystemRoot", r"C:\Windows")
        names = [os.path.join(root, "System32", "nvml.dll"), "nvml.dll",
                 os.path.join(os.environ.get("ProgramFiles", r"C:\Program Files"), "NVIDIA Corporation", "NVSMI", "nvml.dll")]
    else:
        names = ["libnvidia-ml.so.1", "libnvidia-ml.so"]
    error = OSError("NVML library not found")
    for name in names:
        try:
            return ctypes.CDLL(name)    # cdecl calling convention on Windows too, as NVIDIA's Python binding uses
        except OSError as exc:
            error = exc
    raise error


def _api(lib, name):
    """A function by its name, preferring the `_v2` version where there is one with the same arguments.
    The memory call is not in this list: its `_v2` needs a struct with a version number, so v1 is called directly."""
    return getattr(lib, name + "_v2", None) or getattr(lib, name)


def _open(load):
    """(library, device handle, card name) for the first card. Raises when any step fails."""
    lib = load()
    if _api(lib, "nvmlInit")() != NVML_OK:
        raise OSError("NVML would not start")
    handle = ctypes.c_void_p()
    if _api(lib, "nvmlDeviceGetHandleByIndex")(0, ctypes.pointer(handle)) != NVML_OK:
        raise OSError("no NVIDIA card at index 0")
    buffer = ctypes.create_string_buffer(96)
    name = buffer.value.decode(errors="replace") if _api(lib, "nvmlDeviceGetName")(handle, buffer, 96) == NVML_OK else None
    return lib, handle, name or None


def _free_gb(folder):
    """Free space where `folder` is, or where its nearest existing parent is, since the folder may not exist yet."""
    if folder is None:
        return None
    path = os.path.abspath(folder)
    while not os.path.isdir(path) and os.path.dirname(path) != path:
        path = os.path.dirname(path)
    try:
        return round(shutil.disk_usage(path).free / GB, 2)
    except OSError:
        return None


class Meters:
    """The numbers the panel shows. `read()` samples at most once a second and gives the last numbers in between,
    so the panel can ask as often as it likes. `gpu_history` keeps the last 240 graphics-card readings for a graph.

    `folder` is the output folder whose free space is shown. `load` finds the NVML library (tests pass a fake) and
    `clock` tells the time (tests pass a fake that they can move on)."""

    EVERY_S = 1.0
    HISTORY = 240

    def __init__(self, folder=None, load=_load_nvml, clock=time.monotonic):
        self.folder = folder
        self._clock = clock
        self._lock = threading.Lock()
        self._last = None
        self._values = dict.fromkeys(NAMES)
        self._history = deque(maxlen=self.HISTORY)
        self._nvml = self._handle = None    # None once the card is given up on, so it is never asked again
        self._gpu_name = None
        if psutil is not None:
            psutil.cpu_percent(interval=None)   # the first reading is always 0, so it is taken now
        try:
            self._nvml, self._handle, self._gpu_name = _open(load)
        except Exception:   # no library, no driver or no card: the graphics-card numbers stay None
            self._nvml = None

    def card_place(self):
        """(PCI bus, PCI device) of the card these numbers are about, or None."""
        with self._lock:
            if self._nvml is None:
                return None
            info = _PciInfo()
            try:
                if self._nvml.nvmlDeviceGetPciInfo_v3(self._handle, ctypes.pointer(info)) != NVML_OK:
                    return None
            except Exception:
                return None
            return info.bus, info.device

    @property
    def gpu_history(self):
        with self._lock:
            return list(self._history)

    def read(self):
        """The numbers as a new dict. Never raises: a number that cannot be read is None."""
        now = self._clock()
        with self._lock:
            if self._last is None or now - self._last >= self.EVERY_S:
                self._last = now
                self._sample()
            return dict(self._values)

    def _sample(self):
        values = dict.fromkeys(NAMES)
        values["gpu_name"] = self._gpu_name
        if self._nvml is not None:
            try:
                values.update(self._gpu())
            except Exception:   # the card stopped answering, so it is not asked again
                self._nvml = None
                self._gpu_name = None
        values.update(self._host())
        values["disk_free"] = _free_gb(self.folder)
        self._values = values
        self._history.append(values["gpu"])

    def _gpu(self):
        """One reading of the card. A reading the card refuses is None; only an exception gives the card up."""
        lib, handle, out = self._nvml, self._handle, {}
        util, temp, power, memory = _Utilization(), ctypes.c_uint(), ctypes.c_uint(), _Memory()
        if _api(lib, "nvmlDeviceGetUtilizationRates")(handle, ctypes.pointer(util)) == NVML_OK:
            out["gpu"] = float(util.gpu)
        if _api(lib, "nvmlDeviceGetTemperature")(handle, GPU_TEMPERATURE, ctypes.pointer(temp)) == NVML_OK:
            out["gpu_temp"] = float(temp.value)
        if _api(lib, "nvmlDeviceGetPowerUsage")(handle, ctypes.pointer(power)) == NVML_OK:   # milliwatts
            out["gpu_watts"] = round(power.value / 1000, 1)
        if lib.nvmlDeviceGetMemoryInfo(handle, ctypes.pointer(memory)) == NVML_OK:
            out["vram_used"], out["vram_total"] = round(memory.used / GB, 2), round(memory.total / GB, 2)
        return out

    def _host(self):
        """Processor and memory. Each part is separate, so one that fails leaves the other."""
        out = {}
        if psutil is None:
            return out
        try:
            out["cpu"] = float(psutil.cpu_percent(interval=None))
        except Exception:
            pass
        try:
            memory = psutil.virtual_memory()
            out["ram_used"] = round((memory.total - memory.available) / GB, 2)
            out["ram_total"] = round(memory.total / GB, 2)
        except Exception:
            pass
        return out
