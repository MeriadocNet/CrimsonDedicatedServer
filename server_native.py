"""Read-only network diagnostics for Crimson Desert 1.0.0.4090 (Windows x64).

The caller must verify the executable hash before using these RVAs. No thread
is suspended. A transition between two reads can invalidate a whole sample.
"""

from collections.abc import Callable
from struct import unpack_from

SERVER_NET_SLOT = 0x70AAAA8
CLIENT_NET_SLOT = 0x70AA590

# Name, ServerNet group field, thread descriptor RVA, callback RVA.
# The Windows thread entry (0x16F1520) is common to all these workers.
_GROUPS = (
    ("ServerRunThread", 0x48, 0x72E2CB0, 0x2B54FE0),
    ("ServerWalkThread", 0x50, 0x72E2CF0, 0x2B53970),
    ("ServerRepeatTimerThread", 0x40, 0x72E2D30, 0x2B53A40),
)
_CLIENT = "ClientRunThread"
_NAMES = tuple(group[0] for group in _GROUPS) + (_CLIENT,)
_MAX_THREADS = 256  # Bound reads even if the application is deleting a group.
_THREAD_SIZE = 0x90
_THREAD_VT = 0x5D1A218
_SESSION_VT = 0x5D1A4E8


class _InvalidSample(Exception):
    pass


def _ptr(data: bytes, offset: int = 0) -> int:
    return unpack_from("<Q", data, offset)[0]


def _empty(status: str) -> dict:
    return {
        "status": status,
        "threads": {name: [] for name in _NAMES},
        "client_running": False,
        "session": False,
        "user": False,
        "queues": dict.fromkeys(("Q0", "Q1", "Q2", "Q3")),
        "registered": [],
        "pause_requested": [],
        "paused": [],
        "processing": [],
    }


def snapshot(base: int, read: Callable[[int, int], bytes], tids: set[int]) -> dict:
    """Return a JSON-safe sample. 'running' means live workers, not a loaded map.

    'user' is the presence of the host session's actor reference. Pause flags
    describe the save/worker barrier, which is independent of the menu clock.
    Queue depths are instantaneous. An empty queue is not proof of inactivity.
    """
    result = _empty("starting")
    threads = result["threads"]
    seen = set()

    def get(address: int, size: int) -> bytes:
        if address < 0x10000 or address + size > 1 << 47:
            raise _InvalidSample("address range")
        data = read(address, size)
        if len(data) != size:
            raise OSError("short read")
        return data

    def pointer(address: int) -> int:
        return _ptr(get(address, 8))

    def identify(data: bytes, name: str, descriptor: int) -> None:
        tid = unpack_from("<I", data, 8)[0]
        if not data[0x70] or tid in (0, 0xFFFFFFFF):
            return
        if (_ptr(data) != base + _THREAD_VT or
                _ptr(data, 0x80) != base + descriptor or
                data[0x20:0x60].split(b"\0", 1)[0] != name.encode("ascii") or
                tid in seen):
            raise _InvalidSample(f"{name} identity")
        seen.add(tid)
        if tid in tids:
            threads[name].append(tid)

    try:
        net = pointer(base + SERVER_NET_SLOT)
        if not net:
            return _empty("absent")
        server = get(net, 0x10B)
        if server[0x10A]:
            return _empty("stopping")

        # 0xDEBB1B0 builds three groups. 0x2B57840 allocates contiguous
        # NetworkThread objects. The timer thread has no pause registry entry.
        for name, offset, descriptor, callback in _GROUPS:
            group = _ptr(server, offset)
            if not group:
                continue
            data, count = unpack_from("<QI", get(group, 12))
            if not count:
                continue
            if count > _MAX_THREADS:
                raise _InvalidSample(f"{name} count")
            desc = get(base + descriptor, 0x38)
            if _ptr(desc, 8) != base + callback or _ptr(desc, 0x30) != net:
                raise _InvalidSample(f"{name} descriptor")
            for i in range(count):
                identify(get(data + i * _THREAD_SIZE, _THREAD_SIZE), name, descriptor)

        # 0x2B56FC0 adds {thread ID, pointer to three TLS bytes}.
        table, count, capacity = unpack_from("<QII", server, 0xF8)
        if count > min(capacity, _MAX_THREADS):
            raise _InvalidSample("worker registry size")
        if count:
            entries = get(table, count * 16)
            for i in range(0, len(entries), 16):
                tid, flags = unpack_from("<I4xQ", entries, i)
                if tid not in seen or tid not in tids:
                    continue
                result["registered"].append(tid)
                for field, flag in zip(("pause_requested", "paused", "processing"), get(flags, 3)):
                    if flag:
                        result[field].append(tid)

        session = _ptr(server, 0x18)
        q1 = 0
        if session:
            state = get(session, 0xD0)
            if _ptr(state) != base + _SESSION_VT:
                raise _InvalidSample("session type")
            result["session"] = True
            result["user"] = bool(_ptr(state, 0x90))
            q1 = _ptr(state, 0xC8)
        queues = (_ptr(server, 0x20), q1, _ptr(server, 0x80), _ptr(server, 0x78))
        for name, q in zip(result["queues"], queues):
            if q:
                result["queues"][name] = unpack_from("<I", get(q + 0x58, 4))[0]

        client_net = pointer(base + CLIENT_NET_SLOT)
        if client_net:
            client = get(client_net, 0x120)
            worker = _ptr(client, 0x118)
            if worker:
                identify(get(worker, _THREAD_SIZE), _CLIENT, 0x7115640)
            result["client_running"] = bool(client[0x110] and threads[_CLIENT])
            if result["client_running"] and server[0x108]:
                if unpack_from("<QQQ", client, 0x18) != queues[1:]:
                    raise _InvalidSample("client and server queues")

        # Discard partial observations across teardown and session changes.
        if (pointer(base + SERVER_NET_SLOT) != net or
                pointer(net + 0x18) != session or
                get(net + 0x108, 3) != server[0x108:0x10B]):
            raise _InvalidSample("server changed during sample")
        if server[0x108] and all(threads[name] for name, *_ in _GROUPS):
            result["status"] = "running"
        return result
    except OSError:
        return _empty("unreadable")
    except _InvalidSample as exc:
        return {**_empty("inconsistent"), "reason": str(exc)}
