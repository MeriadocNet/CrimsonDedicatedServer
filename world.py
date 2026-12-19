"""Conservative checks for session 1 on the pinned 4090 build."""
from server_native import SERVER_NET_SLOT


def memory_reader(read):
    def number(addr, size=8):
        if addr < 0x10000 or addr + size > 2**47:
            raise OSError("invalid pointer")
        raw = read(addr, size)
        if len(raw) != size:
            raise OSError("short read")
        return int.from_bytes(raw, "little")
    return number


def read_flag(number, addr):
    """A missing optional probe must not invalidate the enclosing object."""
    try:
        value = number(addr, 1)
    except OSError:
        return None
    return bool(value) if value in (0, 1) else None


def field_state(base, read, observe=None):
    """Notify an internal observer only after rechecking the field binding."""
    number = memory_reader(read)

    try:
        net = number(base + SERVER_NET_SLOT)
        if not net:
            return "no_server"
        session = number(net + 0x18)
        if not session:
            return "no_session"
        if number(session) != base + 0x5D1A4E8:
            return "unknown_session"
        user = number(session + 0x90)
        if not user:
            return "no_user"
        if number(user) != base + 0x60E2930 or number(user + 0x1F8) != session:
            return "unknown_user"
        actor = number(user + 0xD0)
        if not actor:
            return "no_actor"
        if number(actor + 0xA0) != user:
            return "unknown_actor"
        components = number(actor + 0x68)
        ts = number(components + 0x1A0)
        if number(ts + 8) != actor or number(ts + 0x518) != ts:
            return "unknown_components"
        field = number(ts + 0x528)
        if not field:
            return "no_field"
        if number(field) != base + 0x60E5EE8:
            return "unknown_field"
        if number(field + 0x4A, 1) != 1:
            return "unknown_owner"
        owner = number(user + 0x60, 4)
        if number(field + 0x168, 4) != owner:
            return "unknown_owner"
        if number(ts + 0x570, 1):
            return "transition"
        scene = number(field + 0x2E8, 4)
        if number(ts + 0x520, 4) != scene:
            return "transition"
        level = number(field + 0x2F0)
        if not level:
            return "no_level"
        if observe is not None:
            paused = read_flag(number, field + 0x164)
            # The event loop at 0x3074A70 is called from 0x30B0825.
            phase = read_flag(number, base + 0x6EF3EF8)
        if (number(base + SERVER_NET_SLOT) != net or number(net + 0x18) != session
                or number(session + 0x90) != user or number(ts + 0x528) != field):
            return "transition"
        if observe is not None:
            if (number(user + 0xD0) != actor or number(user + 0x60, 4) != owner
                    or number(field + 0x168, 4) != owner or number(ts + 0x570, 1)
                    or number(ts + 0x520, 4) != scene or number(field + 0x2E8, 4) != scene
                    or number(field + 0x2F0) != level):
                return "transition"
            observe((session, user, owner, actor, field, scene, level), phase, paused)
        return "field_bound"
    except OSError:
        return "unreadable"
