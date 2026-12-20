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
// Per-thread selection. Only slots 0..16 are valid. Slot zero is the primary link.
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
    # After a stall, skip superseded positions only within a contiguous run.
    # Never cross a state/action packet, a different avatar or a world update.
    code = _replace(code, "const uint64_t due = it->due_ms;", """if (!paused && it->avatar && it->movement && now-it->due_ms > 300 &&
            g_queue.size() > 1 && it->packet.size() >= 5 + off::kMoveTs + 8) {
            const auto& next = g_queue[1];
            if (next.avatar && next.movement && next.peer == it->peer && next.due_ms <= now &&
                next.packet.size() == it->packet.size() &&
                it->packet[0] == (off::kOpMoveActorAck & 255) && it->packet[1] == (off::kOpMoveActorAck >> 8) &&
                std::memcmp(it->packet.data(),next.packet.data(),2)==0 &&
                std::memcmp(it->packet.data()+5,next.packet.data()+5,4)==0) {
                uint64_t earlier, later;
                std::memcpy(&earlier,it->packet.data()+5+off::kMoveTs,8);
                std::memcpy(&later,next.packet.data()+5+off::kMoveTs,8);
                if (later > earlier) {
                    g_queue.pop_front();
                    ++g_stale_dropped;
                    continue;
                }
            }
        }
        const uint64_t due = it->due_ms;""")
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
    code=_replace(code,"    replace_u32(payload, src, puppet_keys().kPuppetPlayer);","""    if (ev.kind==proto::EventKind::Relay && payload.size()==281 &&
        payload[0]==(2509u&255u) && payload[1]==(2509u>>8)) {
        if (is_horse) return;
        std::memcpy(payload.data()+2,&puppet_keys().kPuppetPlayer,4);
    } else {
    replace_u32(payload, src, puppet_keys().kPuppetPlayer);""")
    code=_replace(code,"    puppet_peer().session.g_ts_shift = ts_shift_ms;\n    const uint64_t now = steady_ms();\n    // How long Moves wait","    }\n    puppet_peer().session.g_ts_shift = ts_shift_ms;\n    const uint64_t now = steady_ms();\n    // How long Moves wait")
    # Native tracking pins (group 1, only shape 0) have their own marker
    # list. Never turn a player's manual ping or destination into a tracker.
    start=code.index("void puppet_map_pin(")
    end=code.index("void puppet_ping_pin(",start)
    pin=code[start:end]
    pin=_replace(pin,"off::kPinGroupNormal","group",2)
    pin=_replace(pin,"    const uint64_t id = off::kCoopPinId;", """    const uint8_t group = puppet_slot ? 1u : off::kPinGroupNormal;
    const uint64_t id = off::kCoopPinId;""")
    pin=_replace(pin,"c[26] = g_pin_shape.load();","c[26] = group ? 0 : g_pin_shape.load();")
    pin=_replace(pin,"c[27] = g_pin_colour.load();","""c[27] = group ? static_cast<uint8_t>((puppet_slot-1)%off::kPinColourCount)
                  : g_pin_colour.load();""")
    code=code[:start]+pin+code[end:]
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
    # A record index is not a character selection command. Publish it only
    # when the game's controlled actor agrees with the complete local load.
    code = _replace(code, "Bytes g_user;", """std::atomic<uint64_t> party_hero_sample{0};
std::atomic<uint64_t> party_focus_until{0};
Bytes party_appearance; // guarded by g_mutex; 2509 + one complete native look
// Writer-thread only. The actor and the child index can both stay constant.
struct PartySwitch {
    uint32_t actor=0;
    uint64_t until=0;
    unsigned mask=0,role=0;
    void request(uint32_t key,uint64_t now) {
        actor=key; until=now+250; mask=role=0;
    }
    void status(uint32_t key,uint32_t id,bool applied,uint64_t now) {
        if (!actor || actor!=key || !until || now>until) return;
        unsigned bit=id==265 ? 1u : id==1201 ? 2u : id==250 ? 4u : 0u;
        if (!bit) return;
        mask|=applied ? bit : bit<<3;
        // Repeated identical acknowledgements are normal. Require all three.
        if (mask==(1|4|(2<<3))) role=2;
        if (mask==(2|((1|4)<<3))) role=1;
        if (role) until=0;
    }
};
PartySwitch party_switch;
""" + Path(__file__).with_name("party_model.inl").read_text(encoding="utf-8") + """
PartySelection party_choice;
std::atomic<uint32_t> party_active{0};
Bytes g_user;""")
    code = _replace(code, "    for (const auto& r : off::kRelayedAcks) {", """    if (op==2509 && size==284) {
        uint32_t subject=0;
        std::memcpy(&subject,packet+5,4);
        if ((subject&0xfff00000u)==0xa0100000u && (subject&0xfffffu)<0x8000 && subject!=0xa0100000u) {
            std::lock_guard lock(g_mutex);
            if (!g_player_key || subject==g_player_key || !g_local_in_world.load()) {
                party_appearance.resize(281);
                std::memcpy(party_appearance.data(),packet,2);
                std::memcpy(party_appearance.data()+2,packet+5,279);
            }
        }
    }
    for (const auto& r : off::kRelayedAcks) {""")
    code = _replace(code, "uint32_t capture_template_generation() {", """std::vector<uint8_t> party_current_look(uint32_t player) {
    std::lock_guard lock(g_mutex);
    if (party_active.load() || !player || player!=g_player_key || party_appearance.size()!=281 || u32_at(party_appearance,2)!=player) return {};
    return party_appearance;
}
uint32_t capture_template_generation() {""")
    code = _replace(code, "if (op == kOpChangedEquipByQuickSlotAck && size == 5 + 6) {", """if ((op==2872 || op==2696) && size==5+77) {
        uint32_t who=0,id=0;
        std::memcpy(&who,packet+5,4);
        std::memcpy(&id,packet+9,4);
        party_switch.status(who,id,op==2872,GetTickCount64());
        uint32_t active=0;
        if (party_switch.actor==g_controlled_key.load() && party_choice.confirm(party_switch.role,active)) {
            std::lock_guard lock(g_mutex);
            party_active.store(active);
            g_last_move.clear();
            party_focus_until.store(0);
        }
    }
    if (op == kOpChangedEquipByQuickSlotAck && size == 5 + 6) {""")
    code = _replace(code, "if (op == kOpReviveLoadingStartReq || op == kOpGameLoadingStartReqOwn) ++g_own_self_revives;", """if (op == kOpReviveLoadingStartReq || op == kOpGameLoadingStartReqOwn) {
        ++g_own_self_revives;
        if(op==kOpGameLoadingStartReqOwn) {
            std::lock_guard lock(g_mutex);
            party_appearance.clear(); party_choice={}; party_active.store(0); g_last_move.clear();
        }
        party_switch={}; party_hero_sample.store(0); party_focus_until.store(0);
    }
    if (op==2967 && size==10) {
        uint32_t model=0;
        std::memcpy(&model,packet+5,4);
        party_choice.select(model,GetTickCount64());
    }
    if (op==2769 && size==5+55) {
        party_choice.begin(GetTickCount64());
        auto current=g_controlled_key.load();
        party_switch.request(g_local_in_world.load() && current==g_own_key ? current : 0,GetTickCount64());
        party_hero_sample.fetch_and(~uint64_t(0x300));
        party_focus_until.store(0);
    }""")
    code = _replace(code, "g_user = std::move(payload);", """party_switch={}; party_hero_sample.store(0);
        party_choice={}; party_active.store(0); g_last_move.clear();
        g_user = std::move(payload);""")
    code = _replace(code, "if (!g_own_key || key != g_own_key) return;", """if (!g_own_key || key != g_own_key) return;
    if (kind==proto::EventKind::StartAction && payload.size()==729) {
        // 4090: taps also start this action. Require a matching sustain pulse.
        static uint64_t last=0;
        static uint32_t actor=0;
        const auto now=GetTickCount64();
        const auto upper=u32_at(payload,8);
        if (upper==0xA045F0F3u && u32_at(payload,0x4d)==0xB3363BAFu) {
            actor=key; last=now; party_focus_until.store(0);
        } else if (upper==0x006ED9F6u && actor==key && now-last<=900) {
            last=now; party_focus_until.store(now+850);
        } else if (upper || actor!=key) {
            actor=0; party_focus_until.store(0);
        }
    }""")
    code = _replace(code, "if (ck && ck != g_controlled_key.exchange(ck)) {", """{
            std::lock_guard lock(g_mutex);
            unsigned encoded=0;
            if (ck && ck==g_player_key && g_local_in_world.load() && g_user.size()>=23 &&
                g_user[0]==9 && !g_user[1] && g_user[2]==0 && g_user[13]==1 &&
                u32_at(g_user,14)==ck && u32_at(g_user,18)==g_user_key && g_user[22]<32 &&
                13u+g_user[11]+256u*g_user[12]==g_user.size()) encoded=g_user[22]+1u;
            if (!encoded || ck!=g_controlled_key.load()) party_focus_until.store(0);
            if (!encoded || ck!=party_switch.actor) party_switch={};
            const unsigned role=party_active.load() ? 2u : party_header(g_user,g_user_key,1,1) ? 1u : 0u;
            party_hero_sample.store((GetTickCount64()<<10)|(role<<8)|encoded);
        }
        if (ck && ck != g_controlled_key.exchange(ck)) {""")
    code += """
namespace cdmp::net {
bool party_pose(proto::Vec3& p,proto::Quat& r) {
    const auto key=party_active.load();
    proto::Vec3 pos{}; proto::Quat rot{};
    if (!key || !g_local_in_world.load() || !game::actor_world_transform(key,pos,rot) ||
        !(std::abs(pos.x)<100000 && std::abs(pos.y)<100000 && std::abs(pos.z)<100000) ||
        key!=party_active.load()) return false;
    p=pos; r=rot; return true;
}
extern "C" __declspec(dllexport) bool cdmp_party_position(float* xyz) noexcept {
    proto::Vec3 p{}; proto::Quat r{};
    if (!xyz || !party_pose(p,r)) return false;
    xyz[0]=p.x; xyz[1]=p.y; xyz[2]=p.z; return true;
}
extern "C" __declspec(dllexport) unsigned cdmp_party_hero_record() noexcept {
    const auto sample=party_hero_sample.load();
    const auto now=GetTickCount64();
    if (!g_local_in_world.load() || now-(sample>>10)>=2000 || !(sample&255u)) return 0u;
    return unsigned(sample&1023u) | (now<party_focus_until.load() ? 64u : 0u);
}
}
"""
    marker="    if (keys::is_class(key, keys::kClassUser) && payload[0x0D] == off::kLoadKindMount) {"
    code=_replace(code,marker,"""    if (key==g_user_key && party_header(payload,key,4,4) &&
        keys::is_game_world_key(u32_at(payload,14))) {
        party_choice.owned=u32_at(payload,14);
        if (party_active.load()) party_active.store(party_choice.owned);
    }
""" + marker)
    marker="    const uint32_t key = u32_at(payload, 0);"
    code=_replace(code,marker,"""    if (const auto active=party_active.load()) {
        const auto source=u32_at(payload,0);
        if (source==g_own_key) return;
        if (source==active && g_own_key) std::memcpy(payload.data(),&g_own_key,4);
    }
""" + marker)
    code=_replace(code,"    info.body = g_body;","""    info.body = g_body;
    if (party_active.load() && !party_model_copy(info.user,info.body,g_user_key,g_player_key)) {
        static std::atomic<bool> warned{false};
        if (!warned.exchange(true)) log::warn("Damiane template rejected: incompatible player/body records");
        return std::nullopt;
    }""")
    code=_replace(code,"return g_generation.load(); }","""const auto gen=g_generation.load();
    return gen ? gen*2u+unsigned(party_active.load()!=0) : 0u; }""")
    code=_replace(code,"    if (g_last_move.empty() ||","    if (party_active.load() || g_last_move.empty() ||")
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
    # Verified 4090 owner-child records from fresh loads followed by local
    # movement. Keep the complete user/body/owner and local identity checks.
    code = _replace(code, "else if (!head_is((*u)[1], 1, kPuppetPlayer, kPuppetUser, 0))",
        """else if (!head_is((*u)[1], 1, kPuppetPlayer, kPuppetUser, 0) &&
                 !(info.player_key == 0xA0100006u && head_is((*u)[1], 1, kPuppetPlayer, kPuppetUser, 5)))""")
    capture = folder / "local_capture.cpp"
    local = _capture(_original(capture, _CAPTURE))
    pause = folder / "menu_pause.cpp"
    timing = _original(pause, "d4c6db083e1a794e73657c07468fc141f7bbba104e132e38c298b8f6f2ed23cf")
    timing = _replace(timing, "SafetyHookInline g_hook;", """SafetyHookInline g_hook;
std::atomic<uint64_t> party_slow_until{0};""")
    timing = _replace(timing, "const float v = g_hook.call<float>(self);", """const float v = g_hook.call<float>(self);
    if (g_active.load() && GetTickCount64()<party_slow_until.load()) return 0.5f;""")
    timing = _replace(timing, "void menu_pause_set_active(bool on) {", """extern "C" __declspec(dllexport) void cdmp_party_slow(unsigned active) noexcept {
    party_slow_until.store(active ? GetTickCount64()+450 : 0);
}
void menu_pause_set_active(bool on) {
    if (!on) party_slow_until.store(0);""")
    pause.write_bytes((_NOTICE + timing).encode())
    minimap = folder / "puppet_minimap.cpp"
    icons = _original(minimap, "c7d05a6fd657a19114d30c2ff0b9ffe3014a932b4052c2d528a64a71a8635fd3")
    icons = _replace(icons, "constexpr uint32_t kPuppetPlayer = 0xA010F001;", """constexpr uint32_t kPuppetPlayer = 0xA010F001;
constexpr bool party_arrow(uint32_t key) {
    const uint32_t d = key - kPuppetPlayer;
    return d <= 16u*16u && d%16u == 0;
}
static_assert(party_arrow(kPuppetPlayer) && party_arrow(kPuppetPlayer + 0x100) &&
              !party_arrow(kPuppetPlayer + 1) && !party_arrow(kPuppetPlayer + 0x110));""")
    icons = _replace(icons, "actor != kPuppetPlayer", "!party_arrow(actor)", 2)
    api = _replace(api, "namespace cdmp::net {", "namespace cdmp::net {\n" + _API)
    for step in (_scope_state, _timers, _queue, _actors, _lifecycle):
        code = step(code)
    cpp.write_bytes((_NOTICE + code).encode())
    header.write_bytes((_NOTICE + api).encode())
    capture.write_bytes((_NOTICE + local).encode())
    minimap.write_bytes((_NOTICE + icons).encode())
