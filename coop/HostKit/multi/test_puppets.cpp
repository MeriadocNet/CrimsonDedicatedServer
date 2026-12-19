// SPDX-License-Identifier: GPL-3.0-only
// Synthetic queue/slot fixture, no game modules.
#define NOMINMAX
#define WIN32_LEAN_AND_MEAN
#include <windows.h>
#include <algorithm>
#include <array>
#include <atomic>
#include <cassert>
#include <cmath>
#include <cstdio>
#include <deque>
#include <map>
#include <mutex>
#include <set>
#include <thread>
#include "common/character_no.h"
#include "common/inject_clock.h"
#include "common/jump_confirm.h"
#include "common/keys.h"
#include "common/mesh.h"
#include "mod/net/remote_puppet.h"
#include "mod/game/offsets.h"

namespace cdmp::game {
std::optional<uint64_t> client_game_clock_ms() { return {}; }
}
namespace cdmp::net {
namespace log {
template<typename... Args> void info(Args&&...) {}
template<typename... Args> void warn(Args&&...) {}
}
bool capture_game_clock_trusted() { return false; }
bool movement_ts(const std::vector<uint8_t>&, size_t&, InjectClock::Buffer&) { return false; }
constexpr uint64_t kClientRenderDelayMs = 200;
uint64_t steady_ms() { return 5000; }
unsigned delivered = 999;
#include "slot_test.inl"

using namespace cdmp::net;

static void identity_and_pins() {
    std::set<uint64_t> pins, characters;
    std::set<uint32_t> actors;
    for (unsigned i = 0; i < 9; ++i) {
        puppet_select_slot(i);
        const auto& k = puppet_keys();
        assert(k.kPuppetPlayer == 0xA010F001 + 16 * i);
        for (uint32_t key : {k.kPuppetPlayer, k.kPuppetUser, k.kPuppetBody, k.kPuppetHorse, k.kPuppetHorseParty}) {
            assert(is_puppet_key(key) && any_puppet_key(key) && actors.insert(key).second);
            assert(any_puppet_user(key) == (key == k.kPuppetUser));
        }
        assert(!is_puppet_key(puppet_key_table[(i+1)%9].kPuppetPlayer));
        Bytes user(128, 0);
        namespace no = cdmp::character_no;
        for (size_t at : {no::kFirstAt, no::kFirstAt + no::kGap})
            std::memcpy(user.data() + at, &no::kClassic, 8);
        Bytes body{1};
        body.insert(body.end(), user.begin(), user.end());
        assert(set_character_no(user, body));
        const auto id = no::rd64(user, no::kFirstAt);
        assert(characters.insert(id).second && id == no::kPuppet + i);
        assert(id == no::rd64(body, 1 + no::kFirstAt + no::kGap));
        puppet_map_pin(1, cdmp::proto::Vec3{});
        puppet_ping_pin(1, cdmp::proto::Vec3{});
        for (const auto& p : g_queue) {
            assert(p.peer == i);
            if (p.avatar) assert(pins.insert(no::rd64(p.packet, 11)).second);
        }
        assert(pins.size() == 2 * i + 2);
        g_queue.clear();
        puppet_disconnect_slot();
        assert(g_queue.size() == 2);
        g_queue.clear();
    }
    puppet_select_slot(99);
    puppet_map_pin(1, cdmp::proto::Vec3{});
    assert(g_queue.empty());
}

static void lifetime_and_delivery() {
    for (unsigned i = 0; i < 9; ++i) {
        puppet_select_slot(i);
        puppet_peer().g_spawned = true;
        puppet_peer().session.g_pre_action = {uint8_t(i)};
        puppet_peer().session.g_last_move = {uint8_t(i)};
        puppet_request_reload();
        enqueue_at({uint8_t(i)}, 5000 - i, true);
    }
    puppet_select_slot(4);
    enqueue_at({42}, 6000, false); // old delayed gear
    enqueue_world_at({43}, 5000, true);
    puppet_peer().session.g_horse_spawned = true;
    puppet_disconnect_slot();
    puppet_disconnect_slot();
    assert(!puppet_take_reload_request() && !puppet_spawned());
    assert(puppet_peer().session.g_pre_action.empty() && puppet_peer().session.g_last_move.empty());
    for (unsigned i = 0; i < 9; ++i) {
        if (i == 4) continue;
        puppet_select_slot(i);
        assert(puppet_take_reload_request() && puppet_spawned());
        assert(puppet_peer().session.g_last_move == Bytes{uint8_t(i)});
    }
    puppet_select_slot(7);
    Bytes out;
    for (int i = 8; i >= 0; --i) {
        if (i == 4) continue;
        assert(puppet_take_injection(out) && delivered == unsigned(i));
        assert(out == Bytes{uint8_t(i)} && puppet_slot == 7);
    }
    assert(puppet_take_injection(out) && delivered == 4 && out == Bytes{43});
    const auto& k = puppet_key_table[4];
    for (uint32_t key : {k.kPuppetHorse, k.kPuppetBody, k.kPuppetPlayer}) {
        assert(puppet_take_injection(out) && delivered == 4 && out.size() == 15);
        uint32_t removed;
        std::memcpy(&removed, out.data() + 11, 4);
        assert(removed == key);
    }
    assert(g_queue.empty() && !puppet_take_injection(out));
    puppet_select_slot(4);
    puppet_peer().g_spawned = true;
    enqueue_at({80}, 5000, true);
    puppet_select_slot(5);
    enqueue_at({50}, 5000, true);
    puppet_forget();
    assert(g_queue.size() == 1 && puppet_take_injection(out) && out == Bytes{80});
    assert(puppet_slot == 5);
    std::thread second([] {
        assert(puppet_slot == 0);
        puppet_select_slot(8);
        puppet_request_reload();
    });
    second.join();
    assert(puppet_slot == 5 && !puppet_take_reload_request());
    puppet_select_slot(8);
    assert(puppet_take_reload_request());
}

namespace cdmp::net {
std::mutex g_mutex;
constexpr uint32_t kPuppetPlayer = 0xA010F001;
constexpr size_t kGuestHitSize = 17;
bool g_enabled = true;
uint64_t tick = 1000;
uint64_t now_ms() { return tick; }
std::vector<unsigned> seen;
void apply_hit(const proto::GameEvent& e) {
    assert(e.payload[0] == mesh::current_peer);
    assert(puppet_current_slot() == mesh::actor_slot(0, mesh::current_peer));
    seen.push_back(mesh::current_peer);
}
#include "routing_test.inl"
}

static void recipient_isolation() {
    using namespace cdmp;
    assert(!target_guest(0) && !target_guest(0xA010F011) && !target_guest(0xA010F00F));
    for (unsigned i = 1; i <= 8; ++i) {
        unsigned pick = target_guest(kPuppetPlayer + (i == 1 ? 0 : 16*i));
        assert(pick == i);
        g_player_hits[pick].push_back({proto::EventKind::PlayerHit, {uint8_t(i)}});
        mesh::current_peer = i;
        puppet_select_slot(mesh::actor_slot(0, i));
        puppet_peer().g_spawned = i != 8;
        proto::GameEvent ev{proto::EventKind::GuestHit, Bytes(17, uint8_t(i))};
        guest_hits_on_event(ev, i == 1 ? 100 : 0);
        assert(hits_take_events().empty());
        assert(hits_take_for(i == 1 ? 2 : 1).empty());
    }
    for (unsigned invalid : {0, 9, 7}) {
        mesh::current_peer = invalid;
        guest_hits_on_event({proto::EventKind::GuestHit, Bytes(17, uint8_t(invalid))}, 0);
    }
    assert(g_delayed.size() == 8);
    hits_reset_for(3);
    mesh::current_peer = mesh::None;
    puppet_select_slot(0);
    drain();
    assert(mesh::current_peer == mesh::None && puppet_current_slot() == 0);
    assert((seen == std::vector<unsigned>{2, 4, 5, 6, 7}));
    tick += 100;
    drain();
    assert(seen.size() == 6 && seen.back() == 1);
    assert(hits_take_for(0).empty() && hits_take_for(9).empty());
    for (unsigned i = 1; i <= 8; ++i) {
        auto out = i == 1 ? hits_take_events() : hits_take_for(i);
        if (i == 3) assert(out.empty());
        else assert(out.size() == 1 && out[0].payload[0] == i);
        assert(hits_take_for(i).empty());
    }
}

int main() {
    identity_and_pins();
    lifetime_and_delivery();
    recipient_isolation();
    std::puts("synthetic only: 9 CDMP slots, cleanup, reuse, TLS, delivery and 8 hit routes OK");
}
