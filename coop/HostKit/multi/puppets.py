# SPDX-License-Identifier: GPL-3.0-only
"""Prepare the CDMP 0.5.115 remote character module in a private build tree.

The caller assigns one stable slot per link. Select the slot on the network
thread before servicing its link, including construction and destruction. Call
puppet_disconnect_slot once the link is quiescent and before assigning its slot
to another peer. Normal same-link reloads still use puppet_remove/forget.
"""
from hashlib import sha256
from pathlib import Path
import re


_NOTICE = "// CrimsonCoop multiplayer changes, 2026-12-18. GPL-3.0-only. See LICENSE.\n"
_CPP = "6d3d1b56cdb8d25f25bfca7c67f82790472cae02e49c4621a8a850fc5f244406"
_H = "308612f6c11a998182d3e03c730387e96434c641bd5b99cd92f66f9811313391"
_CAPTURE = "3c9eb3250dc4581d9df6fd3a1eac5be0883167772bbd2f7802e3440144619ff6"

_API = """
// Per-thread selection. Only slots 0..8 are valid. Slot zero is the primary link.
void puppet_select_slot(unsigned slot) noexcept;
unsigned puppet_current_slot() noexcept;
bool puppet_is_copy_key(uint32_t key) noexcept;
// Session thread after the old link has stopped producing events, before reuse.
void puppet_disconnect_slot();
"""

# Move these exact upstream declarations into the slot object. Keep game-wide
# properties (pause, observations of the local world, user options, diagnostics
# and existing hook handles) singletons. No DLL or hook is duplicated.
_PERSISTENT = """
offset_x mutex spawned src_player_key src_horse_key src_user_key recent_actions_mutex
sender_horse horse_enabled horse_give_up equip_mutex equip_serial_out equip_check_at
told_pos told_x told_z told_ms told_ts reload_request copy_hooked copy_pulling
gap_ref_stale reload_at_lock ride_following follow_lock follow_exit
horse_lower_mutex pre_action_mutex
"""
_SESSION = """
move_parent move_parent_ms recent_actions recent_events horse_spawned horse_pending
keep_horse horse_kept horse_not_before last_world remote_world remote_world_ms ref_pos
ts_shift sender_riding unmounted_moves hook_slot rope_seen_ms last_move last_move_ms
last_move_ts last_move_pos last_free_move enemy_placing_move last_due last_action_due
action_hold jump_track recent_gap recent_moves sender_mounts reload_at reload_at_ms
follow_pos follow_ms follow_held follow_reloads follow_exit_kept follow_free_moves
follow_origin_streak follow_judge follow_worked follow_failed follow_stay_told
follow_stays follow_exit_pos horse_ridden_until horse_lower pre_action pre_action_ms
pre_walk_action pre_walk_ms enemy_pos ride_actions_dropped relays_dropped
hooks_shown hooks_not_here hooks_released hooks_world hooks_by_scene ride_template_own
ride_moves_rebuilt ride_rotates_dropped jump_reloads jump_held jump_strays gap_fills
ride_id_drops origin_moves_dropped
"""


def _original(path, expected):
    source = path.read_text(encoding="utf-8")
    if sha256(source.encode()).hexdigest() != expected:
        raise ValueError(f"Expected unmodified CDMP 2371474f {path.name}")
    return source


def _replace(text, anchor, replacement, count=1):
    if text.count(anchor) != count:
        raise ValueError(f"Unexpected CDMP anchor: {anchor[:80]}")
    return text.replace(anchor, replacement)


def _scope_state(code):
    types = []
    for name in ("RecentGap", "MoveNote", "SeenMount"):
        definition = re.search(rf"^struct {name} \{{.*?\}};", code, re.M | re.S).group()
        types.append(definition)
        code = _replace(code, definition, "")
    fields = {}
    declarations = {"": [], "session.": []}
    for prefix, names in (("", _PERSISTENT), ("session.", _SESSION)):
        fields.update({"g_" + n: prefix for n in names.split()})
    seen = set()

    def move(match):
        declaration = match[0].split("//", 1)[0].strip()
        symbols = set(re.findall(r"\bg_\w+", declaration))
        if not symbols.intersection(fields):
            return match[0]
        if symbols.intersection(seen) or not symbols <= fields.keys():
            raise ValueError(f"Unexpected slot declaration: {declaration}")
        prefix, = {fields[s] for s in symbols}
        declarations[prefix].append("    " + declaration)
        seen.update(symbols)
        return ""

    code = re.sub(r"(?m)^(?!\s)[\w:<>, ]+?\bg_\w+[^;\n]*;[ \t]*(?://[^\n]*)?$", move, code)
    if seen != fields.keys():
        raise ValueError(f"Missing slot fields: {fields.keys() - seen}")
    # Substitute identifiers before inserting the declarations, so their types,
    # array extents, defaults, mutexes and atomics remain exactly as upstream.
    def qualify(match):
        name = match[0]
        if name in fields:
            return "puppet_peer()." + fields[name] + name
        if name.startswith("kPuppet"):
            return "puppet_keys()." + name
        return name

    keys = []
    for name in ("User", "Player", "Body", "Horse", "HorseParty"):
        line = re.search(rf"^constexpr uint32_t kPuppet{name} = (0x[0-9A-F]+);", code, re.M)
        keys.append(f"    const uint32_t kPuppet{name} = {line[1]}u + delta;")
        code = _replace(code, line[0], "")
    code = re.sub(r"\b(?:g_\w+|kPuppet\w+)\b", qualify, code)
    template = Path(__file__).with_name("puppet_slots.inl").read_text(encoding="utf-8")
    for name, lines in (("TYPES", types), ("KEYS", keys), ("SESSION", declarations["session."]),
                        ("FIELDS", declarations[""])):
        template = _replace(template, f"// @{name}@", "\n".join(lines))
    return _replace(code, "using Bytes = std::vector<uint8_t>;",
                    "using Bytes = std::vector<uint8_t>;\n" + template)


def _timers(code):
    # Function-local statics used for decisions must follow a peer too.
    for anchor, variables in (
        ("static uint64_t checked_ms = 0;", "checked_ms"),
        ("static bool present = false;", "present"),
        ("static uint64_t last_jump_reload = 0;", "last_jump_reload"),
        ("static uint64_t off_since = 0, last_reload = 0;", "off_since last_reload"),
        ("static uint64_t first_ms = 0, last_ms = 0, last_count = 0;", "first_ms last_ms last_count"),
    ):
        refs = [f"auto& {name} = puppet_peer().session.{name};" for name in variables.split()]
        code = _replace(code, anchor, "\n    ".join(refs))
    for name, field in (("log_parented_move", "logged_at"), ("watch_ride_follow", "follow_at")):
        start = code.index("void " + name + "(")
        end = code.index("\n}", start)
        code = code[:start] + _replace(code[start:end], "static uint64_t last = 0;",
                                       f"auto& last = puppet_peer().session.{field};") + code[end:]
    return code


def _queue(code):
    # All producers share the upstream queue limit, due ordering, pause detector
    # and single nonblocking consumer. Only avatar data expires on link change.
    code = _replace(code, "    Bytes packet;\n};", """    Bytes packet;
    unsigned peer = puppet_slot;
    bool avatar = false;
};""")
    batch = "void puppet_inject_s2c_batch(const std::vector<std::pair<uint16_t, std::vector<uint8_t>>>& packets) {"
    code = _replace(code, batch, batch + "\n    if (puppet_slot >= kPuppetSlots) return;")
    code = _replace(code, "void enqueue_at(Bytes packet, uint64_t due_ms, bool movement) {",
                    """void enqueue_at(Bytes packet, uint64_t due_ms, bool movement, bool avatar = true) {
    if (puppet_slot >= kPuppetSlots) return;""")
    code = _replace(code, "{due_ms, movement, std::move(packet)}",
                    "{due_ms, movement, std::move(packet), puppet_slot, avatar}")
    # Enemy relay and unrelated batches have independent lifetimes. Retain
    # terminal removals even if the same slot is closed twice before delivery.
    start, end = code.index("int puppet_enemy_start_actions("), code.index("void puppet_inject_s2c_batch(")
    section = code[start:end].replace("enqueue_at(", "enqueue_world_at(")
    code = code[:start] + """void enqueue_world_at(Bytes packet, uint64_t due_ms, bool movement) {
    enqueue_at(std::move(packet), due_ms, movement, false);
}

""" + section + code[end:]
    code = _replace(code, "enqueue_at(make_packet(off::kOpRemoveActorAck, payload), steady_ms(), /*movement=*/false);",
                    "enqueue_at(make_packet(off::kOpRemoveActorAck, payload), steady_ms(), false, false);", 2)
    code = _replace(code, "enqueue_at(make_packet(off::kOpRemovePinMarkerAck, r), now, /*movement=*/false);",
                    "enqueue_at(make_packet(off::kOpRemovePinMarkerAck, r), now, false, false);", 2)
    code = _replace(code, "if (!p.movement) return false;",
                    "if (p.peer != puppet_slot || !p.avatar || !p.movement) return false;")
    code = _replace(code, "for (Pending& item : g_queue) {",
                    "for (Pending& item : g_queue) {\n        if (item.peer != puppet_slot || !item.avatar) continue;")
    code = _replace(code, "bool puppet_take_injection(std::vector<uint8_t>& out) {",
                    "bool puppet_take_injection(std::vector<uint8_t>& out) {\n    const RestorePuppetSlot restore;")
    code = _replace(code, "out = std::move(it->packet);",
                    "puppet_slot = it->peer;\n        out = std::move(it->packet);")
    code = _replace(code, "out.size() >= 5 + 16 && out[0]", "out.size() >= 5 + off::kMoveTs + 8 && out[0]")
    code = _replace(code, "g_inject_clock.clear();", "forget_puppet_clock();")
    return _replace(code, "InjectClock g_inject_clock;", """InjectClock g_inject_clock;
void forget_puppet_clock() {  // Caller holds g_queue_lock.
    const auto& k = puppet_keys();
    for (uint32_t key : {k.kPuppetPlayer, k.kPuppetBody, k.kPuppetHorse})
        g_inject_clock.forget(key);
}""")


def _actors(code):
    # Engine callbacks do not inherit the network thread's selection. Recognize
    # only our exact reserved keys here. Keep incoming checks scoped to one peer.
    code = _replace(code, "!is_puppet_key(key) && !is_enemy_copy_key(key)",
                    "!any_puppet_key(key) && !is_enemy_copy_key(key)", 2)
    code = _replace(code, "owner_of_method(method) == puppet_keys().kPuppetUser",
                    "any_puppet_user(owner_of_method(method))")
    code = _replace(code, "if (owner == puppet_keys().kPuppetUser)", "if (any_puppet_user(owner))")
    for arg in ("user_key", "player_key", "body_key", "horse_key"):
        code = _replace(code, f"is_puppet_key(info.{arg})", f"any_puppet_key(info.{arg})")
    code = _replace(code, "keys::kClassPlayer) || is_puppet_key(key)) return;",
                    "keys::kClassPlayer) || any_puppet_key(key)) return;")
    # local_capture sends a stable primary-horse marker on the wire. Translate
    # only the exact reference fields that local_capture marked for us.
    marker = "    if (src_horse) replace_u32(payload, src_horse, puppet_keys().kPuppetHorse);"
    code = _replace(code, marker, marker + """
    if (puppet_slot && !is_horse) {
        auto horse_field = [&](size_t at) {
            if (at + 4 <= payload.size() && u32_at(payload, at) == puppet_key_table[0].kPuppetHorse)
                std::memcpy(payload.data() + at, &puppet_keys().kPuppetHorse, 4);
        };
        if (ev.kind == proto::EventKind::Move) horse_field(off::kMoveParent);
        if (ev.kind == proto::EventKind::Rotate) horse_field(0x54);
        if (ev.kind == proto::EventKind::StartAction) {
            horse_field(off::kActionParent);
            horse_field(off::kActionTarget);
        }
    }""")
    code = _replace(code, "if (f.user_at != character_no::kFirstAt", """// The client caches gear per character number, independently of actor keys.
    const uint64_t character = character_no::kPuppet + puppet_slot;
    for (const size_t at : {f.user_at, f.second_at}) {
        std::memcpy(user.data() + at, &character, sizeof character);
        std::memcpy(body.data() + f.body_base + at, &character, sizeof character);
    }
    if (f.user_at != character_no::kFirstAt""")
    for index, name in enumerate(("map", "ping")):
        suffix = " + 1" if index else ""
        code = _replace(code, f"const uint64_t id = off::kCoopPinId{suffix};",
                        f"""puppet_peer().session.{name}_owner = pos ? owner : 0;
    const uint64_t id = off::kCoopPinId + 2ull * puppet_slot{suffix};""")
    code = _replace(code, "puppet_peer().g_horse_enabled = on;", """default_horse_enabled = on;
    for (auto& peer : puppet_peers) peer.g_horse_enabled = on;""")
    code = _replace(code, "if (!on) puppet_peer().g_ride_following = false;",
                    "if (!on) for (auto& peer : puppet_peers) peer.g_ride_following = false;")
    return code


def _lifecycle(code):
    # Work on the sniffer writer thread must not race slot reset or mutate the
    # network thread's movement history. Never acquire this guard on delivery.
    for name in ("spawn", "remove", "forget", "event", "horse_give_up", "note_pre_action",
                 "note_remote_position", "map_pin", "ping_pin", "take_reload_at"):
        anchor = re.search(rf"^[\w:<>]+ puppet_{name}\([^\n]*\) \{{", code, re.M).group()
        guard = "\n    std::lock_guard slot_lock(puppet_peer().lifetime);"
        if name == "spawn":
            guard += "\n    if (puppet_slot >= kPuppetSlots) return false;"
        code = _replace(code, anchor, anchor + guard)
    code = _replace(code, "; note_pre_action(ev); }", ";\n    note_pre_action(ev);\n}")
    code = _replace(code, "void puppet_tick() {", """void puppet_tick() {
    const RestorePuppetSlot restore;
    puppet_slot = 0;""")
    check = code.index("    if (const uint64_t at = puppet_peer().g_equip_check_at.load();")
    end = code.index("\n    }", check) + len("\n    }")
    gear = code[check:end]
    code = code[:check] + code[end:]
    code = _replace(code, "    watch_ride_follow();\n    watch_horse_without_action();\n    watch_stuck();",
                    """    for (puppet_slot = 0; puppet_slot < kPuppetSlots; ++puppet_slot) {
        std::unique_lock slot_lock(puppet_peer().lifetime, std::try_to_lock);
        if (!slot_lock || !puppet_spawned()) continue;
        watch_ride_follow();
        watch_horse_without_action();
        watch_stuck();
""" + "\n".join("    " + line for line in gear.splitlines()) + """
    }
    puppet_slot = 0;""")
    return code + "\n" + Path(__file__).with_name("puppet_disconnect.inl").read_text(encoding="utf-8")


def _capture(code):
    # The writer observes the client's local projections too. Never relearn a
    # guest as the local template or let its body become a local world actor.
    code = _replace(code, """if (key == kPuppetUser || key == kPuppetBody || u32_at(payload, 0x0E) == kPuppetPlayer ||
        u32_at(payload, 0x0E) == kPuppetHorse)""", """if (puppet_is_copy_key(key) || puppet_is_copy_key(u32_at(payload, 0x0E)))""")
    code = _replace(code, "key != kPuppetBody &&\n        key != kPuppetHorse && key != g_own_horse",
                    "!puppet_is_copy_key(key) && key != g_own_horse")
    code = _replace(code, "old == kPuppetPlayer", "puppet_is_copy_key(old)")
    return _replace(code, """// Keys our own puppet uses (remote_puppet.cpp): never learn templates from those.
constexpr uint32_t kPuppetUser = 0x9010F001;
constexpr uint32_t kPuppetPlayer = 0xA010F001;
constexpr uint32_t kPuppetBody = 0xB010F001;""", "// Canonical horse marker on the wire (not a local slot assignment).")


def apply(root: Path):
    """Transform the pinned character and capture sources in a fresh checkout."""
    folder = Path(root) / "src/mod/net"
    cpp, header = folder / "remote_puppet.cpp", folder / "remote_puppet.h"
    code, api = _original(cpp, _CPP), _original(header, _H)
    capture = folder / "local_capture.cpp"
    local = _capture(_original(capture, _CAPTURE))
    api = _replace(api, "namespace cdmp::net {", "namespace cdmp::net {\n" + _API)
    for step in (_scope_state, _timers, _queue, _actors, _lifecycle):
        code = step(code)
    cpp.write_bytes((_NOTICE + code).encode())
    header.write_bytes((_NOTICE + api).encode())
    capture.write_bytes((_NOTICE + local).encode())
