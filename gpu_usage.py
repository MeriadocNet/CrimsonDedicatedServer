"""Optional per-process Windows GPU Engine telemetry via PDH."""
import ctypes as c
import math


_DOUBLE = 0x200  # PDH_FMT_DOUBLE
_MORE_DATA = 0x800007D2
_DWORD = c.c_uint32
_HANDLE = c.c_void_p


class _Item(c.Structure):
    # PDH_FMT_COUNTERVALUE_ITEM_W with the double member of the value union.
    _fields_ = [("name", c.c_wchar_p), ("status", _DWORD), ("value", c.c_double)]


def _load_pdh():
    pdh = c.WinDLL("pdh.dll")
    out_handle = c.POINTER(_HANDLE)
    out_size = c.POINTER(_DWORD)
    signatures = {
        "PdhOpenQueryW": (c.c_wchar_p, c.c_size_t, out_handle),
        "PdhAddEnglishCounterW": (_HANDLE, c.c_wchar_p, c.c_size_t, out_handle),
        "PdhCollectQueryData": (_HANDLE,),
        "PdhGetFormattedCounterArrayW": (_HANDLE, _DWORD, out_size, out_size, c.c_void_p),
        "PdhCloseQuery": (_HANDLE,),
    }
    for name, args in signatures.items():
        func = getattr(pdh, name)
        func.argtypes = args
        func.restype = _DWORD
    return pdh


def _utilization(rows, prefix):
    result = {"3d": 0.0, "compute": 0.0, "copy": 0.0}
    found = False
    for row in rows:
        # PDH_CSTATUS_VALID_DATA / PDH_CSTATUS_NEW_DATA
        if row.status not in (0, 1) or not math.isfinite(row.value) or row.value < 0:
            continue
        name = (row.name or "").lower()
        if not name.startswith(prefix):
            continue
        kind = name.partition("_engtype_")[2].split("_", 1)[0].split("#", 1)[0]
        if kind.startswith("compute") and kind[7:].isdigit():
            kind = "compute"
        if kind in result:
            result[kind] = max(result[kind], min(100.0, row.value))
            found = True
    return result if found else None


class GpuSampler:
    """Sample the busiest engine of each type for one PID, across all adapters.

    Call sample() about once a second. A driver can omit individual engine
    classes, which then contribute zero. No usable measurement returns None.
    """

    def __init__(self, pid):
        self._query = _HANDLE()
        self._counter = _HANDLE()
        if type(pid) is not int or not 0 < pid <= 0xFFFFFFFF:
            return
        self._prefix = f"pid_{pid}_"
        try:
            self._pdh = pdh = _load_pdh()
            if pdh.PdhOpenQueryW(None, 0, c.byref(self._query)):
                self._query = _HANDLE()
                return
            path = rf"\GPU Engine({self._prefix}*)\Utilization Percentage"
            if pdh.PdhAddEnglishCounterW(self._query, path, 0, c.byref(self._counter)):
                self.close()
                return
            # A process can create its graphics device after the query opens.
            # Keep the wildcard active even if the initial sample has no data.
            pdh.PdhCollectQueryData(self._query)
        except Exception:
            self.close()

    def sample(self):
        if not self._query:
            return None
        try:
            if self._pdh.PdhCollectQueryData(self._query):
                return None
            read = self._pdh.PdhGetFormattedCounterArrayW
            for _ in range(2):
                size, count = _DWORD(), _DWORD()
                args = self._counter, _DOUBLE, c.byref(size), c.byref(count)
                if read(*args, None) != _MORE_DATA or not size.value:
                    return None
                buf = c.create_string_buffer(size.value)
                status = read(*args, buf)
                if status == _MORE_DATA:
                    # New engine instances appeared between the two calls.
                    continue
                if status or count.value > len(buf) // c.sizeof(_Item):
                    return None
                return _utilization((_Item * count.value).from_buffer(buf), self._prefix)
        except Exception:
            # Optional monitoring must not interrupt the host.
            return None
        return None

    def close(self):
        query, self._query = self._query, _HANDLE()
        if query:
            try:
                self._pdh.PdhCloseQuery(query)
            except Exception:
                pass
