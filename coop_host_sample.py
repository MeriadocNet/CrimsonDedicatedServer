"""Optional, read-only 4090 host pilot for an active co-op run.

Only caller-owned game reads are used. The data layout and units match
coop/Native/Telemetry.cpp. Binding identities never leave the monitor.
"""
import math
from struct import Struct

from world import field_state, memory_reader


_POSE = Struct("<4f3f2h12x3f4f3f2h")
_STAT = Struct("<Qq8xq")


def _block(read, address, size):
    if not 0x10000 <= address <= 2**47 - size:
        raise OSError("invalid data range")
    data = read(address, size)
    if len(data) != size:
        raise OSError("short read")
    return data


def _rotate(q, vector):
    x, y, z, w = q
    a, b, c = vector
    # q * vector * conjugate(q), using two cross products.
    i, j, k = 2*(y*c - z*b), 2*(z*a - x*c), 2*(x*b - y*a)
    return a + w*i + y*k - z*j, b + w*j + z*i - x*k, c + w*k + x*j - y*i


def _unit(q):
    length_sq = sum(v*v for v in q)
    if not 0.98 < length_sq < 1.02:
        return None
    length = math.sqrt(length_sq)
    return tuple(v / length for v in q)


def _point(raw):
    x, y, z, sx, sz = raw
    return x + 1000*sx, y, z + 1000*sz


def _pose(read, transform):
    try:
        raw = _block(read, transform + 0xA4, _POSE.size)
        if raw != _block(read, transform + 0xA4, _POSE.size):
            return None
    except OSError:
        return None
    values = _POSE.unpack(raw)
    rotation, parent = _unit(values[:4]), _unit(values[12:16])
    scale = values[9:12]
    if not rotation or not parent or not all(0 < s < 1000 for s in scale):
        return None
    scaled = tuple(v*s for v, s in zip(_point(values[4:9]), scale))
    pos = tuple(a+b for a, b in zip(_rotate(parent, scaled), _point(values[16:])))
    if not any(pos) or not all(abs(v) <= 100000 for v in pos):
        return None
    forward = _rotate(parent, _rotate(rotation, (0, 0, 1)))
    return *pos, math.atan2(forward[0], forward[2])


def _vitals(read, number, actor, components):
    try:
        status = number(components + 0x20)
        container = number(status + 0x18)
        if number(status + 8) != actor or number(container) != status:
            return None
        entries, count = number(container + 0x58), number(container + 0x60, 4)
        if not 1 <= count <= 64:
            return None
        data = _block(read, entries, count * 0x90)
        for offset in range(0, len(data), 0x90):
            stat, hp, maximum = _STAT.unpack_from(data, offset)
            if stat != 0:
                continue
            if (0 <= hp <= maximum and 0 < maximum <= 1_000_000_000
                    and number(container + 0x58) == entries and number(status + 0x18) == container
                    and number(components + 0x20) == status):
                return hp / 1000, maximum / 1000
            break
    except OSError:
        pass
    return None


def host_sample(base, read, identity, paused):
    """Read between two confirmed field_state callbacks. Drop a changed binding."""
    if identity is None or paused is None:
        return None
    _, _, _, actor, _, scene, _ = identity
    number = memory_reader(read)
    try:
        components = number(actor + 0x68)
        transform = number(components + 0x1A0)
        if number(transform + 8) != actor or number(transform + 0x518) != transform:
            return None
        position = _pose(read, transform)
        vitals = _vitals(read, number, actor, components)
        if number(actor + 0x68) != components or number(components + 0x1A0) != transform:
            return None
    except OSError:
        return None
    confirmed = False

    def confirm(current, _phase, current_paused):
        nonlocal confirmed
        confirmed = current == identity and paused == current_paused

    if field_state(base, read, confirm) != "field_bound" or not confirmed:
        return None
    x, y, z, yaw = position or (0, 0, 0, 0)
    if abs(x) < 5 and abs(z) < 5 and abs(y - 1000) < 5:
        return None  # The temporary parking point during loading.
    hp, maximum = vitals or (0, 0)
    return dict(InWorld=True, Paused=paused, Scene=scene,
                HasPosition=position is not None, X=x, Y=y, Z=z, Yaw=yaw,
                HasVitals=vitals is not None, Hp=hp, MaxHp=maximum)
