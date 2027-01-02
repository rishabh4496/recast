"""How much graphics memory each program holds, from the counters Task Manager reads (Windows only).

NVIDIA's own library cannot tell this on Windows. `shared` is memory of the graphics card that had to go into the
computer's memory instead: when it grows, the card is full and everything on it slows down."""
import ctypes
import os

FMT_LARGE = 0x400
MORE_DATA = 0x800007D2
PATHS = (r"\GPU Process Memory(*)\Dedicated Usage", r"\GPU Process Memory(*)\Shared Usage")


class _Value(ctypes.Structure):
    _fields_ = [("status", ctypes.c_uint32), ("large", ctypes.c_int64)]


class _Item(ctypes.Structure):
    _fields_ = [("name", ctypes.c_wchar_p), ("value", _Value)]


def pid_of(instance):
    """The process number in a counter name like `pid_1234_luid_0x0_0xD5F4_phys_0`, or None."""
    parts = instance.split("_")
    return int(parts[1]) if len(parts) > 1 and parts[0] == "pid" and parts[1].isdigit() else None


class ProcessMemory:
    """`read()` answers {process number: [dedicated bytes, shared bytes]}, empty where Windows cannot tell."""

    def __init__(self):
        self._pdh = self._query = None
        self._counters = []
        if os.name != "nt":
            return
        try:
            pdh = ctypes.WinDLL("pdh")
            pdh.PdhOpenQueryW.argtypes = [ctypes.c_wchar_p, ctypes.c_void_p, ctypes.POINTER(ctypes.c_void_p)]
            pdh.PdhAddEnglishCounterW.argtypes = [ctypes.c_void_p, ctypes.c_wchar_p, ctypes.c_void_p,
                                                  ctypes.POINTER(ctypes.c_void_p)]
            pdh.PdhCollectQueryData.argtypes = [ctypes.c_void_p]
            pdh.PdhGetFormattedCounterArrayW.argtypes = [
                ctypes.c_void_p, ctypes.c_uint32, ctypes.POINTER(ctypes.c_uint32), ctypes.POINTER(ctypes.c_uint32),
                ctypes.c_void_p]
            pdh.PdhCloseQuery.argtypes = [ctypes.c_void_p]
            query = ctypes.c_void_p()
            if pdh.PdhOpenQueryW(None, None, ctypes.byref(query)):
                return
            self._pdh, self._query = pdh, query
            for path in PATHS:
                counter = ctypes.c_void_p()
                if pdh.PdhAddEnglishCounterW(query, path, None, ctypes.byref(counter)):
                    self.close()
                    return
                self._counters.append(counter)
        except (OSError, AttributeError):
            self.close()

    def close(self):
        if self._pdh is not None and self._query is not None:
            self._pdh.PdhCloseQuery(self._query)
        self._pdh = self._query = None

    def read(self):
        if self._pdh is None or self._pdh.PdhCollectQueryData(self._query):
            return {}
        out = {}
        for column, counter in enumerate(self._counters):
            size, count = ctypes.c_uint32(0), ctypes.c_uint32(0)
            answer = self._pdh.PdhGetFormattedCounterArrayW(counter, FMT_LARGE, ctypes.byref(size),
                                                            ctypes.byref(count), None)
            if answer & 0xFFFFFFFF != MORE_DATA or not size.value:
                continue
            buffer = ctypes.create_string_buffer(size.value)
            if self._pdh.PdhGetFormattedCounterArrayW(counter, FMT_LARGE, ctypes.byref(size), ctypes.byref(count),
                                                      buffer):
                continue
            items = ctypes.cast(buffer, ctypes.POINTER(_Item))
            for index in range(count.value):
                pid = pid_of(items[index].name or "")
                if pid is not None and items[index].value.large > 0:
                    out.setdefault(pid, [0, 0])[column] += items[index].value.large
        return out
