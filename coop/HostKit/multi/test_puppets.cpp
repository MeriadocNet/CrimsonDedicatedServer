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
    for (unsigned i = 0; i < 17; ++i) {
        puppet_select_slot(i);
        const auto& k = puppet_keys();
        assert(k.kPuppetPlayer == 0xA010F001 + 16 * i);
        for (uint32_t key : {k.kPuppetPlayer, k.kPuppetUser, k.kPuppetBody, k.kPuppetHorse, k.kPuppetHorseParty}) {
            assert(is_puppet_key(key) && any_puppet_key(key) && actors.insert(key).second);
            assert(any_puppet_user(key) == (key == k.kPuppetUser));
        }
        assert(!is_puppet_key(puppet_key_table[(i+1)%17].kPuppetPlayer));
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
            if (p.avatar) {
                const auto id=no::rd64(p.packet,11);
                assert(pins.insert(id).second);
                const bool tracked=i && id==off::kCoopPinId+2*i;
                assert(p.packet[10]==unsigned(tracked));
                if(tracked) assert(!p.packet[31] && p.packet[32]<15);
            }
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

namespace tracker {
namespace proto=cdmp::proto;
struct Fixture {
    static constexpr uint32_t kRemoteSilenceMs=8000;
    struct Sample { proto::Vec3 pos; };
    struct Session {
        std::optional<Sample> value;
        const auto& remote_state() const {return value;}
    } session_;
    struct Loading {bool value=false; bool peer_loading() const {return value;}} peer_load_;
    unsigned peer_slot_=3;
    bool local_in_world_=true,hidden=false,loading=false;
    unsigned last_remote_states_=1,pin_wanted_ms_=100,pin_ms_=0,pin_owner_=0,owner=0xA0100001;
    proto::Vec3 pin_pos_{};
    std::optional<proto::Vec3> actor;
    bool player_pair()const{return peer_slot_!=0;}
    bool sniffer_world_loading()const{return loading;}
    bool puppet_marks_hidden()const{return hidden;}
    auto puppet_position()const{return actor;}
    unsigned capture_own_player_key()const{return owner;}
    void tick(unsigned now_ms,bool connected=true) {
        using namespace cdmp::net;
#include "tracker_test.inl"
    }
};
void test(){
    Fixture f;
    puppet_select_slot(f.peer_slot_);
    f.tick(100);
    assert(g_queue.empty());
    f.session_.value=Fixture::Sample{{12000,80,4000}};
    f.tick(110);
    assert(g_queue.size()==1 && g_queue.front().packet.size()==33);
    auto p=g_queue.front().packet;
    assert(p[10]==1 && p[31]==0 && p[32]==2);
    assert(cdmp::character_no::rd64(p,11)==off::kCoopPinId+6);
    assert(!std::memcmp(p.data()+19,&f.session_.value->pos,12));
    g_queue.clear();
    f.session_.value->pos.x+=5;
    f.tick(200);
    assert(g_queue.empty());
    f.tick(610);
    assert(g_queue.size()==2 && g_queue.front().packet[17]==1 && g_queue.back().packet[10]==1);
    g_queue.clear();
    f.actor=proto::Vec3{30,2,40};
    f.session_.value->pos={31,2,40};
    f.tick(640);
    assert(g_queue.size()==2 && f.pin_pos_.x==30);
    g_queue.clear();
    f.actor.reset(); f.session_.value->pos={5000,2,10000};
    f.tick(660);
    assert(g_queue.size()==2 && f.pin_pos_.z==10000);
    g_queue.clear();
    f.tick(8100);
    assert(!f.pin_owner_ && g_queue.size()==1 && g_queue.front().packet[17]==1);
    g_queue.clear(); f.pin_wanted_ms_=8200;
    f.session_.value->pos.x=NAN;
    f.tick(8201); assert(g_queue.empty());
    f.session_.value->pos.x=10;
    f.tick(8202); assert(g_queue.size()==1);
    f.tick(8203,false); assert(g_queue.size()==2 && !f.pin_owner_);
    g_queue.clear();
    f.peer_load_.value=true; f.tick(8204);
    assert(g_queue.empty());
    puppet_disconnect_slot();
    assert(g_queue.empty());
    puts("PASS native trace: 12km without actor, near alignment, teleport, unload, expiry, invalid coordinates, disconnect");
}
}
static void lifetime_and_delivery() {
    for (unsigned i = 0; i < 17; ++i) {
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
    for (unsigned i = 0; i < 17; ++i) {
        if (i == 4) continue;
        puppet_select_slot(i);
        assert(puppet_take_reload_request() && puppet_spawned());
        assert(puppet_peer().session.g_last_move == Bytes{uint8_t(i)});
    }
    puppet_select_slot(7);
    Bytes out;
    for (int i = 16; i >= 0; --i) {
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
    for (unsigned i = 1; i <= 16; ++i) {
        unsigned pick = target_guest(kPuppetPlayer + (i == 1 ? 0 : 16*i));
        assert(pick == i);
        g_player_hits[pick].push_back({proto::EventKind::PlayerHit, {uint8_t(i)}});
        mesh::current_peer = i;
        puppet_select_slot(mesh::actor_slot(0, i));
        puppet_peer().g_spawned = i != 16;
        proto::GameEvent ev{proto::EventKind::GuestHit, Bytes(17, uint8_t(i))};
        guest_hits_on_event(ev, i == 1 ? 100 : 0);
        assert(hits_take_events().empty());
        assert(hits_take_for(i == 1 ? 2 : 1).empty());
    }
    for (unsigned invalid : {0, 17, 7}) {
        mesh::current_peer = invalid;
        guest_hits_on_event({proto::EventKind::GuestHit, Bytes(17, uint8_t(invalid))}, 0);
    }
    assert(g_delayed.size() == 16);
    hits_reset_for(3);
    mesh::current_peer = mesh::None;
    puppet_select_slot(0);
    drain();
    assert(mesh::current_peer == mesh::None && puppet_current_slot() == 0);
    assert((seen == std::vector<unsigned>{2, 4, 5, 6, 7, 8, 9, 10, 11, 12, 13, 14, 15}));
    tick += 100;
    drain();
    assert(seen.size() == 14 && seen.back() == 1);
    assert(hits_take_for(0).empty() && hits_take_for(17).empty());
    for (unsigned i = 1; i <= 16; ++i) {
        auto out = i == 1 ? hits_take_events() : hits_take_for(i);
        if (i == 3) assert(out.empty());
        else assert(out.size() == 1 && out[0].payload[0] == i);
        assert(hits_take_for(i).empty());
    }
}

static void overdue_motion() {
    auto move=[](unsigned peer, uint64_t stamp, uint64_t due, bool avatar=true) {
        puppet_select_slot(peer);
        Bytes b(5+off::kMoveTs+8);
        b[0]=off::kOpMoveActorAck & 255;
        b[1]=off::kOpMoveActorAck >> 8;
        auto actor=puppet_keys().kPuppetPlayer;
        std::memcpy(b.data()+5,&actor,4);
        std::memcpy(b.data()+5+off::kMoveTs,&stamp,8);
        enqueue_at(std::move(b),due,true,avatar);
    };
    assert(g_queue.empty());
    move(1,1,4000);
    move(1,2,4100);
    move(2,3,4200);
    move(2,4,4300,false);
    move(2,5,4400);
    enqueue_at(Bytes{42},4450,false);
    move(2,6,4900);
    move(2,7,4950);
    Bytes out;
    for (uint64_t expected : {2,3,4,5,0,6,7}) {
        assert(puppet_take_injection(out));
        if (!expected) { assert(out==Bytes{42}); continue; }
        uint64_t stamp;
        std::memcpy(&stamp,out.data()+5+off::kMoveTs,8);
        assert(stamp==expected);
    }
    assert(g_queue.empty());
    puppet_select_slot(0);
}

#include "exploration.h"
static void exploration_policy() {
    using namespace cdmp::exploration;
    static_assert(ExitSave::allowed(L"3",L"guest",L"1","SaveAutoReq"));
    static_assert(!ExitSave::allowed(L"3",L"host",L"1","SaveAutoReq"));
    static_assert(!ExitSave::allowed(L"3",L"guest",L"","SaveAutoReq"));
    static_assert(!ExitSave::allowed(L"3",L"guest",L"1","OtherReq"));
    ExitSave save;
    assert(!save.claim(2,save.logout));
    assert(save.arm(2) && !save.arm(2));
    assert(!save.claim(1,save.logout) && !save.claim(2,{0xd1,7,0}));
    assert(save.claim(2,save.logout) && !save.arm(2) && !save.claim(2,save.logout));
    save.loading();
    assert(!save.claim(2,save.logout) && save.arm(2) && save.claim(2,save.logout));
    std::puts("PASS isolated guest exit save once per loaded session");
    static_assert(enabled(L"3",L"host") && enabled(L"3",L"guest"));
    static_assert(!enabled(L"3",L"solo") && !enabled(L"",L"guest"));
    struct Message { uint16_t op; unsigned kind; const char* name; };
    static constexpr Message table[] = {
#include "mod/net/troc_names.inc"
    };
    Policy policy;
    for(const auto& row:table) policy.add(row.op,row.kind,row.name);
    assert(policy.count==13);
    for (int op : {2446,2452,2453,2477,2482,2535,2745,2943,3009,3042,3081,3118,3135})
        assert(policy.blocked[op]);
    for (int op : {2374,2761,2858,2878,3012,3017,2945}) assert(!policy.blocked[op]);
    std::puts("PASS 13 named mission requests, loading, inventory, map events, solo mode");
}
namespace proto=cdmp::proto;
struct LookFixture {
    using Packet=std::vector<uint8_t>;
    bool player_pair() const { return true; }
    std::optional<cdmp::proto::SpawnInfo> last_spawn_;
    Packet peer_look_;
    bool look_pending_=false;
    void receive(Packet payload) {
        const auto kind=cdmp::proto::RelKind::Relay;
#include "look_test.inl"
    }
};
static void check_looks() {
    std::array<LookFixture,16> clients;
    uint32_t key=0xA0100001u;
    for(unsigned i=0;i<clients.size();++i) {
        auto& peer=clients[i];
        LookFixture::Packet msg(281,0);
        msg[0]=205; msg[1]=9;
        std::memcpy(msg.data()+2,&key,4);
        msg[12]=uint8_t(i);
        peer.receive(msg);
        assert(!peer.look_pending_);
        peer.last_spawn_.emplace().player_key=key;
        peer.last_spawn_->user.resize(39);
        peer.last_spawn_->user[35]=4;
        peer.receive(msg);
        assert(!peer.look_pending_);
        peer.last_spawn_->user[35]=1;
        peer.receive(msg);
        assert(peer.look_pending_);
        peer.look_pending_=false;
        peer.receive(msg);
        assert(!peer.look_pending_);
        msg[2]=6;
        peer.receive(msg);
        assert(!peer.look_pending_);
        msg.resize(280);
        peer.receive(msg);
        assert(!peer.look_pending_);
    }
    for(unsigned i=0;i<clients.size();++i) assert(clients[i].peer_look_.at(12)==i);
    puts("PASS 16 independent native look caches with identical source keys, duplicates and stale actors");
}
namespace avatar {
using Bytes=std::vector<uint8_t>;
namespace character_no=cdmp::character_no;
uint32_t u32_at(const Bytes& b,size_t i) {uint32_t x; std::memcpy(&x,b.data()+i,4); return x;}
#include "party_model.inl"
void verify(){
    PartySelection s;
    uint32_t key=0;
    s.owned=0xb0100003;
    s.select(4,99056); s.begin(104436);
    assert(!s.confirm(1,key) && s.confirm(2,key) && key==s.owned);
    s.select(1,133355); s.begin(138754);
    assert(s.confirm(1,key) && key==0);
    s.select(4,0); s.begin(10001); assert(!s.confirm(2,key));
    Bytes u(128); u[0]=9; u[11]=115; u[13]=1; u[35]=1;
    uint32_t actor=0xa0100001, owner=0x90100000;
    for(int i:{3,18,31}) std::memcpy(u.data()+i,&owner,4);
    std::memcpy(u.data()+14,&actor,4);
    for(int i:{23,67}) std::memcpy(u.data()+i,&character_no::kClassic,8);
    Bytes b{1}; b.insert(b.end(),u.begin(),u.end());
    auto orig=u;
    b[36]=4; assert(!party_model_copy(u,b,owner,actor) && u==orig);
    b[36]=1; assert(!party_model_copy(u,b,owner+1,actor));
    assert(party_model_copy(u,b,owner,actor));
    assert(u[35]==4 && b[36]==4 && orig[35]==1);
    puts("PASS R5 selector, ownership, mirrored model and switch back");
}
}
#include "switch_test.inl"
static void check_switch() {
    for(uint32_t actor:{0xA0100001u,0xA0100006u}) {
        PartySwitch s;
        s.status(actor,1201,true,1);
        assert(!s.role);
        s.request(actor,385089);
        for(int i=0;i<2;++i) s.status(actor,265,true,385105);
        for(int i=0;i<3;++i) s.status(actor,1201,false,385105);
        s.status(actor+1,250,true,385105);
        assert(!s.role);
        s.status(actor,250,true,385105);
        assert(s.role==2);
        s.request(actor,402197);
        s.status(actor,265,false,402211);
        s.status(actor,1201,true,402212);
        s.status(actor,250,false,402212);
        assert(s.role==1);
        s.request(actor,500000);
        s.status(actor,265,true,500010);
        s.status(actor,1201,false,500011);
        s.status(actor,250,true,500251);
        assert(!s.role);
    }
    puts("PASS 4090 two actor keys, both transitions, partial, delayed and unrelated events");
}
static void check_focus() {
    std::atomic<uint64_t> party_focus_until{0};
    auto action=[&](uint64_t tick,uint32_t key,uint32_t top,uint32_t bottom=0) {
        int payload=0;
        auto u32_at=[&](int,size_t at){return at==8 ? top : bottom;};
#include "focus_test.inl"
    };
    action(95827,1,0xA045F0F3,0xB3363BAF);
    assert(!party_focus_until.load());
    action(96198,1,0x30EC4419);
    action(96250,1,0x006ED9F6);
    assert(!party_focus_until.load());
    action(120882,1,0xA045F0F3,0xB3363BAF);
    for(auto t:{121382,121925,122468,123007,123549,124093}) {
        action(t,1,0x006ED9F6);
        assert(party_focus_until.load()==t+850);
    }
    action(124142,1,0x30EC4419);
    assert(!party_focus_until.load());
    action(127537,1,0xA045F0F3,0xB3363BAF);
    action(128036,2,0x006ED9F6);
    assert(!party_focus_until.load());
    puts("PASS 4090 focus tap, sustain, expiry, release and mismatched actor");
}
int main() {
    check_focus();
    check_switch();
    avatar::verify(); check_looks();
    exploration_policy();
    overdue_motion();
    identity_and_pins(); tracker::test();
    lifetime_and_delivery();
    recipient_isolation();
    std::puts("synthetic only: 17 CDMP slots, cleanup, reuse, TLS, delivery and 16 hit routes OK");
}
