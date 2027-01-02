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


class _Luid(ctypes.Structure):
    _fields_ = [("low", ctypes.c_uint32), ("high", ctypes.c_int32)]


class _Adapter(ctypes.Structure):
    _fields_ = [("handle", ctypes.c_uint32), ("luid", _Luid), ("sources", ctypes.c_uint32), ("precise", ctypes.c_int32)]


class _Adapters(ctypes.Structure):
    _fields_ = [("count", ctypes.c_uint32), ("list", ctypes.POINTER(_Adapter))]


class _Address(ctypes.Structure):
    _fields_ = [("bus", ctypes.c_uint32), ("device", ctypes.c_uint32), ("function", ctypes.c_uint32)]


class _Query(ctypes.Structure):
    _fields_ = [("handle", ctypes.c_uint32), ("kind", ctypes.c_int32), ("data", ctypes.c_void_p),
                ("size", ctypes.c_uint32)]


ADAPTER_ADDRESS = 6     # KMTQAITYPE_ADAPTERADDRESS


def adapter_of(place):
    """The part `luid_0x..._0x...` that Windows' counter names carry for the graphics card at `place` (PCI bus,
    PCI device), or None where Windows cannot tell. The counters cover every adapter of the computer."""
    if os.name != "nt" or place is None:
        return None
    try:
        gdi = ctypes.WinDLL("gdi32")
        found = _Adapters()
        if gdi.D3DKMTEnumAdapters2(ctypes.byref(found)) or not found.count:
            return None
        listed = (_Adapter * found.count)()
        found.list = ctypes.cast(listed, ctypes.POINTER(_Adapter))
        if gdi.D3DKMTEnumAdapters2(ctypes.byref(found)):
            return None
        match = None
        for adapter in listed[:found.count]:
            address = _Address()
            query = _Query(adapter.handle, ADAPTER_ADDRESS, ctypes.addressof(address), ctypes.sizeof(address))
            if not gdi.D3DKMTQueryAdapterInfo(ctypes.byref(query)) and (address.bus, address.device) == tuple(place):
                match = f"luid_0x{adapter.luid.high & 0xFFFFFFFF:08x}_0x{adapter.luid.low:08x}"
            gdi.D3DKMTCloseAdapter(ctypes.byref(ctypes.c_uint32(adapter.handle)))
        return match
    except (OSError, AttributeError):
        return None


def pid_of(instance, adapter=None):
    """The process number in a counter name like `pid_1234_luid_0x0_0xD5F4_phys_0`, or None. With `adapter`, also
    None for a counter of another graphics card."""
    if adapter and adapter not in instance.lower():
        return None
    parts = instance.split("_")
    return int(parts[1]) if len(parts) > 1 and parts[0] == "pid" and parts[1].isdigit() else None


class ProcessMemory:
    """`read()` answers {process number: [dedicated bytes, shared bytes]}, empty where Windows cannot tell."""

    def __init__(self, adapter=None):
        self.adapter = adapter      # count only this card's memory; None counts every adapter's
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
                pid = pid_of(items[index].name or "", self.adapter)
                if pid is not None and items[index].value.large > 0:
                    out.setdefault(pid, [0, 0])[column] += items[index].value.large
        return out
