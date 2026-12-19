"""Generate source changes for the bundled CDMP revision in a private build tree."""
# SPDX-License-Identifier: GPL-3.0-only
from pathlib import Path
import shutil
import sys

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import puppets
import relay8


def once(code, find, replacement):
    if code.count(find) != 1:
        raise ValueError(f"Unexpected upstream source: {find[:65]}")
    return code.replace(find, replacement)


def transform_link(net):
    header = net / "coop.h"
    api = header.read_text("utf-8")
    api = once(api, "float offset_m, bool map_pin);", """float offset_m, bool map_pin,
             unsigned local_slot = 255, unsigned peer_slot = 255);
    void enqueue_capture(const proto::GameEvent& ev);""")
    api = once(api, "    ClientSession& session_;", """    ClientSession& session_;
    const unsigned local_slot_, peer_slot_;
    bool multi() const { return local_slot_ != 255; }
    bool dedicated() const { return local_slot_ == 0; }
    bool player_pair() const { return multi() && local_slot_ && peer_slot_; }
    bool world_consumer() const { return !multi() || peer_slot_ == 0; }""")
    api = once(api, "class CoopLink {", "void host_world_tick(uint32_t now, bool in_world);\n\nclass CoopLink {")
    header.write_text(api, "utf-8")
    path = net / "coop.cpp"
    code = path.read_text("utf-8")
    code = once(code, '#include "mod/net/coop.h"', '#include "mod/net/coop.h"\n#include "common/mesh.h"')
    code = once(code, "CoopLink::CoopLink(ClientSession&", '#include "host_world.inl"\n\nCoopLink::CoopLink(ClientSession&')
    code = once(code, "float offset_m, bool map_pin)\n    : session_(session),",
                """float offset_m, bool map_pin,
                   unsigned local_slot, unsigned peer_slot)
    : session_(session), local_slot_(local_slot), peer_slot_(peer_slot),""")
    a = code.index("    capture_set_sink([this](const proto::GameEvent& ev) {")
    b = code.index("        const bool must_arrive", a)
    c = code.index("    });", b)
    body = code[b:c]
    code = code[:a] + """    if (!multi()) capture_set_sink([this](const proto::GameEvent& ev) { enqueue_capture(ev); });""" + code[c+7:]
    code = once(code, "CoopLink::~CoopLink() {", "void CoopLink::enqueue_capture(const proto::GameEvent& ev) {\n" +
                body + "}\n\nCoopLink::~CoopLink() {")
    code = once(code, "    suppress_stop(/*restore=*/true);\n    capture_set_sink({});", """    if (dedicated()) hub.detach(peer_slot_);
    if (world_consumer()) {
        suppress_stop(/*restore=*/true);
        if (multi()) enemy_reset_partner();
    }
    if (!multi()) capture_set_sink({});""")
    code = once(code, "    capture_note_in_world(local_in_world_);",
                "    if (!player_pair()) capture_note_in_world(local_in_world_);")
    code = once(code, "    if (!connected) partner_.clear();", """    if (!connected) partner_.clear();
    if (dedicated()) hub.bind(peer_slot_,session_);""")
    code = once(code, "void CoopLink::forget_partner(uint32_t now_ms) {\n    remove_puppet(now_ms);",
                """void CoopLink::forget_partner(uint32_t now_ms) {
    remove_puppet(now_ms);
    if (multi()) {
        puppet_disconnect_slot();
        spawns_in_.clear();
        last_remote_states_ = 0;
        copy_wait_until_ms_ = 0;
        copy_failures_ = 0;
        std::lock_guard lock(outbox_mutex_);
        outbox_.clear();
    }""")
    code = once(code, "    update_quick_chat(connected, now_ms);", """    if (!multi()) {
    update_quick_chat(connected, now_ms);""")
    code = once(code, "    // Our own events go out first:", "    }\n\n    // Our own events go out first:")
    code = once(code, "    enemy_set_linked(connected && g_ready);", "    if (world_consumer()) {\n    enemy_set_linked(connected && g_ready);")
    code = once(code, "    update_enemy_zone(connected && g_ready, local_pos, now_ms);",
                "    update_enemy_zone(connected && g_ready, local_pos, now_ms);\n    }")
    code = once(code, "    enemy_tick();", "    if (world_consumer()) {\n    enemy_tick();")
    code = once(code, "    send_out();  // what came in meanwhile", "    }\n    send_out();  // what came in meanwhile")
    code = once(code, "    suppress_stop(/*restore=*/true);\n    enemy_reset_partner();",
                """    if (world_consumer()) {
        suppress_stop(/*restore=*/true);
        enemy_reset_partner();
    }
    if (dedicated()) hub.detach(peer_slot_);""")
    # Guest-to-guest sessions can only change the avatar they own. World
    # events can originate on slot 0 only, regardless of who initiated a pair.
    code = once(code, "bool CoopLink::accepts(proto::EventKind kind) const {", """bool CoopLink::accepts(proto::EventKind kind) const {
    if (player_pair()) return mesh::avatar(kind);
    if (multi() && peer_slot_ == 0 && mesh::avatar(kind)) return false;""")
    code = once(code, "bool CoopLink::accepts(proto::RelKind kind) const {", """bool CoopLink::accepts(proto::RelKind kind) const {
    if (player_pair()) return mesh::avatar(kind);
    if (multi() && kind != proto::RelKind::Loading && mesh::avatar(kind)) return peer_slot_ != 0;
    if (multi() && kind != proto::RelKind::EnemyZone && kind != proto::RelKind::Loading &&
        kind != proto::RelKind::Plugin && kind != proto::RelKind::EnemySpawn &&
        kind != proto::RelKind::EnemyRemove && kind != proto::RelKind::EnemyState) return false;""")
    code = once(code, "        plugin_api::on_message(msg.bytes);", """        if (multi()) mesh::world.receive(peer_slot_, msg.bytes, GetTickCount64());
        else plugin_api::on_message(msg.bytes);""")
    code = once(code, "        suppress_on_answer(*msg);", """        suppress_on_answer(*msg);
    } else if (dedicated()) {
        hub.bind(peer_slot_, session_);
        hub.guests[peer_slot_].request = *msg;
        hub.dirty = true;""")
    # A hidden host never sends Spawn. The guest-to-guest responder is
    # still a player and must send their character, irrespective of role.
    code = once(code, "    } else if (last_remote_states_ && now_ms - last_remote_ms_ < 2000) {",
                "    } else if ((!multi() || peer_slot_ != 0) && last_remote_states_ && now_ms - last_remote_ms_ < 2000) {")
    path.write_text(code, "utf-8")


def transform_main(mod):
    path = mod / "mod.cpp"
    code = path.read_text("utf-8")
    code = once(code, "namespace cdmp {\nnamespace {", r'''#include "common/mesh.h"
namespace {
bool dedicated_room() {
    wchar_t option[4]{};
    return GetEnvironmentVariableW(L"CRIMSON_MESH",option,4) == 1 && option[0] == L'3';
}
}
extern "C" __declspec(dllexport) int cdmp_world_exchange(unsigned peer, unsigned long long* generation,
                                                        const void* tx, void* rx, unsigned size) noexcept {
    if (!dedicated_room()) return -1;
    if (peer >= cdmp::mesh::Count) { if (generation) *generation=0; return 0; }
    return cdmp::mesh::world.exchange(peer, generation, tx, rx, size, GetTickCount64());
}

namespace cdmp {
namespace {''')
    code = once(code, "void run_network(const Config& cfg, LocalSource& local) {", """#include "mesh_loop.inl"

void run_network(const Config& cfg, LocalSource& local) {""")
    code = once(code, "        auto rt = std::make_unique<net::RelayTransport>();", r'''        // A supervised game is pre-staged with an isolated profile. Do not take
        // a UDP player seat at the title or during first-run configuration.
        if (!host && GetEnvironmentVariableW(L"CRIMSON_JOIN_MODE", nullptr, 0)) {
            wchar_t approved[2]{};
            while (!stop_requested()) {
                if (GetEnvironmentVariableW(L"CRIMSON_JOIN_APPROVED", approved, 2)==1 &&
                    approved[0]==L'1') break;
                Sleep(50);
            }
            if (stop_requested()) { net::cleanup(); return; }
        }
        auto rt = std::make_unique<net::RelayTransport>();''')
    code = once(code, "        // One guest place: this mod shows one other player (more is phase 2).",
                r'''        if (dedicated_room()) {
            net::RelayTransport::Options options{};
            options.mesh = true;
            options.max_guests = mesh::Seats;
            wchar_t seats[4]{};
            if (host && GetEnvironmentVariableW(L"CRIMSON_SEATS", seats, 4) == 1 &&
                seats[0] >= L'2' && seats[0] <= L'8') options.max_guests = uint8_t(seats[0] - L'0');
            if (rt->open(*relay_ep, code, host, options)) run_party(cfg, local, *rt, host);
            else log::error("Could not open the dedicated player transport");
            rt.reset();
            net::cleanup();
            return;
        }
        // Legacy single-partner room.''')
    path.write_text(code, "utf-8")


def apply(root):
    root = Path(root).resolve(strict=True)
    mod = root / "src/mod"
    net = mod / "net"
    for name, dest in (("mesh.h", root / "src/common"), ("mesh_loop.inl", mod), ("host_world.inl", net)):
        shutil.copyfile(HERE / name, dest / name)
    relay8.apply(root)
    puppets.apply(root)
    import combat
    combat.apply(root)
    transform_main(mod)
    transform_link(net)


if __name__ == "__main__":
    apply(sys.argv[1])
