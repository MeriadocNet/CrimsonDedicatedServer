"""Generate source changes for the bundled CDMP revision in a private build tree."""
# SPDX-License-Identifier: GPL-3.0-only
from pathlib import Path
import shutil
import hashlib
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
    api = once(api, "    uint32_t announced_generation_ = 0;", """    std::vector<uint8_t> peer_look_;
    bool look_pending_=false;
    uint32_t announced_generation_ = 0;""")
    api = once(api, "    uint32_t pin_ms_ = 0;", """    uint32_t pin_ms_ = 0;
    uint32_t pin_visible_ms_ = 0;""")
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
    code = once(code, "    const auto work_from = std::chrono::steady_clock::now();",
        """    const auto work_from = std::chrono::steady_clock::now();
    auto zone_done = work_from, actors_done = work_from;
""")
    code = once(code, "    update_enemy_zone(connected && g_ready, local_pos, now_ms);",
                "    update_enemy_zone(connected && g_ready, local_pos, now_ms); zone_done=std::chrono::steady_clock::now();")
    code = once(code, "    loot_tick();", "    loot_tick(); actors_done=std::chrono::steady_clock::now();")
    code = once(code, "    // The enemy work's share of a loop", """    if (world_consumer()) {
            const auto end = std::chrono::steady_clock::now();
            static uint32_t last_spike = 0;
            if (now_ms-last_spike >= 2000 && end-work_from >= std::chrono::milliseconds(50)) {
                last_spike=now_ms;
                const auto ms=[](auto d){return std::chrono::duration_cast<std::chrono::milliseconds>(d).count();};
                log::warn("Slow world update: zone={}ms actors={}ms messages={}ms",ms(zone_done-work_from),
                          ms(actors_done-zone_done),ms(end-actors_done));
            }
        }
        // The enemy work's share of a loop""")
    code = once(code,"    enemy_tick();", "    if (world_consumer()) {\n    enemy_tick();")
    code = once(code, "    while (session_.reliable_pending() < kMaxReliableBacklog) {",
                "    for (unsigned sent=0; sent<16 && session_.reliable_pending()<kMaxReliableBacklog; ++sent) {")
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
    # Consume this frame's position count before applying the silence deadline.
    # Keep the regular pin path at its original call site.
    code = once(code, "    update_map_pin(connected, now_ms);",
                "    if (!player_pair()) update_map_pin(connected, now_ms);")
    code = once(code,"        last_remote_states_ = session_.stats().remote_states;", """        last_remote_states_ = session_.stats().remote_states;
        if (player_pair()) pin_wanted_ms_ = now_ms;""")
    code = once(code, "    if (puppet_spawned() && now_ms - last_remote_ms_ > kRemoteSilenceMs) {",
                """    if (player_pair()) update_map_pin(connected, now_ms);
    if (puppet_spawned() && now_ms - last_remote_ms_ > kRemoteSilenceMs) {""")
    code = once(code,"        last_remote_states_ = 0;", """        last_remote_states_ = 0;
        pin_owner_ = pin_ms_ = pin_wanted_ms_ = pin_visible_ms_ = 0;""")
    code = once(code,"    if (!map_pin_ || !g_ready) return;", """    if (!map_pin_ || !g_ready) return;
    if (player_pair()) {
        // Native tracking supplies the edge bearing and range. Keep the
        // near actor arrow anchored at the same position. Never require
        // a loaded puppet or a spawn to track a distant player.
        const auto& state=session_.remote_state();
        const bool visible=connected && local_in_world_ && last_remote_states_ &&
            now_ms-pin_wanted_ms_<kRemoteSilenceMs && !puppet_marks_hidden() &&
            !peer_load_.peer_loading() && !sniffer_world_loading();
        const auto owner=visible ? capture_own_player_key() : 0u;
        auto valid=[](const proto::Vec3& p) {
            return std::abs(p.x)<=100000 && std::abs(p.y)<=100000 && std::abs(p.z)<=100000 &&
                   (p.x!=0 || p.y!=0 || p.z!=0);
        };
        const bool ready=owner && state && valid(state->pos);
        // Missing actor reads are transient. Respect explicit hide, loading,
        // peer departure, a changed owner and the network deadline immediately.
        if (pin_owner_ && (!visible || (owner && owner!=pin_owner_) ||
                           (!ready && now_ms-pin_visible_ms_>=1200))) {
            puppet_map_pin(pin_owner_,std::nullopt);
            pin_owner_=0;
        }
        if (!ready) return;
        pin_visible_ms_=now_ms;
        auto target=state->pos;
        auto squared=[](const proto::Vec3& a,const proto::Vec3& b) {
            const float x=a.x-b.x,y=a.y-b.y,z=a.z-b.z;
            return x*x+y*y+z*z;
        };
        if (const auto actor=puppet_position(); actor && valid(*actor) &&
            squared(*actor,target)<=4.f) target=*actor;
        const auto age=now_ms-pin_ms_;
        const auto delta=squared(pin_pos_,target);
        // The native UI accepts a new position for the same tracking ID.
        // Reassert it after a HUD rebuild, which can replay the first position.
        // Never destroy a live icon to move or refresh it.
        if (pin_owner_ && age<1000 && (delta<0.25f || (delta<2500.f && age<500))) return;
        if (!pin_owner_) log::info("Native party tracker enabled for slot {}",peer_slot_);
        puppet_map_pin(owner,target,/*replace=*/false);
        pin_owner_=owner;
        pin_pos_=target;
        pin_ms_=now_ms;
        return;
    }""")
    code = once(code, "namespace cdmp::net {", "namespace cdmp::net {\nstd::vector<uint8_t> party_current_look(uint32_t);")
    code = once(code, "    last_spawn_.reset();", """    peer_look_.clear();
    look_pending_=false;
    last_spawn_.reset();""")
    code = once(code, "                last_spawn_sent_ = info->generation;", """                last_spawn_sent_ = info->generation;
                if (player_pair()) {
                    auto look=party_current_look(info->player_key);
                    if (!look.empty()) enqueue_capture({proto::EventKind::Relay,std::move(look)});
                }""")
    code = once(code, "        last_spawn_ = *info;", """        peer_look_.clear();
        look_pending_=false;
        last_spawn_ = *info;""")
    code = once(code, "            remote_generation_ = remote_spawn_->generation;", """            remote_generation_ = remote_spawn_->generation;
            look_pending_=!peer_look_.empty();""")
    code = once(code, "    // Vanished copy (loading screen, area change): load it again.", """    if (look_pending_ && !loading && local_pos && !remote_spawn_ && puppet_spawned() &&
        last_spawn_ && last_spawn_->generation==remote_generation_ && now_ms-spawned_at_ms_>=250 &&
        puppet_position()) {
        puppet_event(proto::GameEvent{proto::EventKind::Relay,peer_look_},0,delay_ms_);
        look_pending_=false;
    }
    // Vanished copy (loading screen, area change): load it again.""")
    code = once(code, "void CoopLink::deliver_ordered(proto::RelKind kind, std::vector<uint8_t> payload) {", """void CoopLink::deliver_ordered(proto::RelKind kind, std::vector<uint8_t> payload) {
    if (player_pair() && kind==proto::RelKind::Relay && payload.size()>=2 &&
        payload[0]==(2509u&255u) && payload[1]==(2509u>>8)) {
        if(payload.size()!=281 || !last_spawn_ || last_spawn_->user.size()<39 || last_spawn_->user[35]!=1) return;
        uint32_t source=0;
        std::memcpy(&source,payload.data()+2,4);
        if(source && source==last_spawn_->player_key && peer_look_!=payload) {
            peer_look_=std::move(payload);
            look_pending_=true;
        }
        return;
    }""")
    path.write_text(code, "utf-8")


def transform_main(mod):
    path = mod / "mod.cpp"
    code = path.read_text("utf-8")
    code = once(code,"        s.rot = last_->rotation;", "        s.rot = last_->rotation;\n        net::party_pose(s.pos,s.rot);")
    code = once(code, "namespace cdmp {\nnamespace {", r'''#include "common/mesh.h"
namespace cdmp::net { bool party_pose(proto::Vec3&,proto::Quat&); }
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
            if (host) {
                const auto size=GetEnvironmentVariableW(L"CRIMSON_SEATS",seats,4);
                unsigned limit=0;
                if (size==1 || size==2) for(unsigned i=0;i<size;++i) {
                    if (seats[i]<L'0'||seats[i]>L'9') { limit=0; break; }
                    limit=limit*10+seats[i]-L'0';
                }
                if (limit>=2 && limit<=mesh::Seats) options.max_guests=uint8_t(limit);
            }
            if (rt->open(*relay_ep, code, host, options)) run_party(cfg, local, *rt, host);
            else log::error("Could not open the dedicated player transport");
            rt.reset();
            net::cleanup();
            return;
        }
        // Legacy single-partner room.''')
    path.write_text(code, "utf-8")


def exploration(net):
    path = net / "troc_sniffer.cpp"
    code = path.read_text("utf-8")
    if hashlib.sha256(code.encode()).hexdigest() != "431a5c4d95951c3fd106f368dbb9c8f58328e71aa022412073b77cab79b7f0e0":
        raise ValueError("Unrecognized CDMP 4090 session dispatch")
    shutil.copyfile(HERE / "exploration.h", net / "exploration.h")
    code = '#include "exploration.h"\n' + code
    code = once(code, "    void write(const RecordHeader& h, const uint8_t* data) {", """    exploration::CampObserver camp_donation;
    void write(const RecordHeader& h, const uint8_t* data) {""")
    code = once(code, "        (c2s ? window_c2s : window_s2c)[op]++;", """        if (exit_save_enabled) {
            if(h.size!=h.copied || h.size<5 || h.size!=5u+payload_len) camp_donation={};
            else {
                if(auto d=camp_donation.observe(h.t_us,c2s,op,{data+5,payload_len})) {
                    if(!camp_events.push(GetTickCount64(),d))log::warn("Camp observation queue full");
                    else log::info("Camp: matching local receipts resource={} delta={} (pending server verification)",d.resource,d.amount);
                }
                if(camp_donation.loaded) {
                    const auto& a=camp_donation.stock.amounts;
                    log::info("Camp: local stock funds={} food={} timber={} stone={} weapons={} (read only)",a[0],a[1],a[2],a[3],a[4]);
                }
            }
        }
        (c2s ? window_c2s : window_s2c)[op]++;""")
    code = once(code, "uint8_t* g_ret_stub = nullptr;", "// Shared local dispatch return, declared above.")
    code = once(code, "void on_post_packet(safetyhook::Context& ctx) {", """uint8_t* g_ret_stub = nullptr;
exploration::Policy party_policy;
exploration::CampQueue camp_events;
exploration::ExitSave exit_save;
std::atomic<uint32_t> exit_session{0};
bool exit_save_enabled=false;
std::atomic<bool> reported_mission{false};
void on_post_packet(safetyhook::Context& ctx) {
    // Internal logout is only three bytes. Let the original call continue
    // without routing this short message through the normal 5-byte parser.
    uint16_t size{};
    if (exit_save_enabled && !t_posting &&
        guarded_copy(&size,reinterpret_cast<const void*>(ctx.rsp+0x28),sizeof size) && size==3) {
        std::array<uint8_t,3> head{};
        const auto session=static_cast<uint32_t>(ctx.r8);
        if (g_post_fn && !world_loading() &&
            guarded_copy(head.data(),reinterpret_cast<const void*>(ctx.r9),head.size()) &&
            exit_save.claim(session,head)) {
            auto args=g_post_args[exit_save.opcode].load();
            if (!args) args=g_post_args[off::kOpMoveActorReq].load();
            if (!args) args=g_post_args[kOpGameLoadingStartReq].load();
            auto packet=exit_save.request;
            t_posting=true;
            const bool ok=guarded_post(reinterpret_cast<void*>(ctx.rcx),session,packet.data(),
                static_cast<uint16_t>(packet.size()),static_cast<uint8_t>(args),static_cast<uint16_t>(args>>8));
            t_posting=false;
            if (ok) log::info("Exit save: SaveAutoReq dispatched before logout, disk write unconfirmed");
            else log::warn("Exit save: SaveAutoReq failed, continuing logout");
        }
        return;
    }
    if (party_policy.count && g_ret_stub && !t_posting) {
        uint16_t request{};
        if (guarded_copy(&request,reinterpret_cast<const void*>(ctx.r9),sizeof request) &&
            party_policy.blocked[request] && ctx.rdx) {
            // PostPacket has an int result out-parameter, unlike OnRecvPacket.
            *reinterpret_cast<int*>(ctx.rdx) = 0;
            ctx.rip = reinterpret_cast<uintptr_t>(g_ret_stub);
            if (!reported_mission.exchange(true)) log::info("Exploration: first mission request suppressed");
            return;
        }
    }""")
    # A stationary player may never emit MoveActorReq. Use the real local
    # loading session and arm only on a native completion acknowledgement.
    code = once(code, "    if (op == kOpGameLoadingStartReq) {", """    if (op == kOpGameLoadingStartReq) {
        exit_save.loading();
        exit_session.store(static_cast<uint32_t>(ctx.r8));""")
    code = once(code, "        g_loading_done_ms.store(GetTickCount64(), std::memory_order_release);",
                """        g_loading_done_ms.store(GetTickCount64(), std::memory_order_release);
        if (exit_save_enabled && exit_save.arm(exit_session.load()))
            log::info("Exit save: local world armed");""")
    code = once(code, "    QueryPerformanceFrequency(&g_qpc_freq);", r'''    wchar_t mode[4]{}, role[10]{}, steam[4]{};
    if (GetEnvironmentVariableW(L"CRIMSON_MESH",mode,4)==1 &&
        GetEnvironmentVariableW(L"CRIMSON_WORLD_ROLE",role,10)<10 &&
        exploration::enabled(mode,role)) {
        exit_save_enabled=g_injection_enabled && GetEnvironmentVariableW(L"CRIMSON_STEAM_MOD",steam,4)==1 &&
            exploration::ExitSave::allowed(mode,role,steam,name_for(exit_save.opcode));
        if (g_ret_stub && g_injection_enabled) {
            for (const auto& [key,info] : g_trocs)
                party_policy.add(static_cast<uint16_t>(key>>32),info.kind,info.name);
        }
        if (party_policy.count) log::info("Exploration: {} local quest/mission requests disabled",party_policy.count);
        else log::error("Exploration: no validated local quest filter available");
    }
    QueryPerformanceFrequency(&g_qpc_freq);''')
    code += '''
extern "C" __declspec(dllexport) uint64_t cdmp_take_camp_donation(unsigned linked) noexcept {
    return cdmp::net::camp_events.take(GetTickCount64(),linked!=0);
}
'''
    path.write_text(code, "utf-8")


def host_autosave(net):
    # build.ps1 labels the host before running prepare.py. Keep this feature
    # entirely out of the Steam client, observer and test builds.
    if not (net / "coop.cpp").read_text("utf-8").startswith("// CrimsonCoop Host changes,"):
        return
    path = net / "troc_sniffer.cpp"
    code = '#define CRIMSON_HOST_SAVE 1\n' + path.read_text("utf-8")
    code = once(code, "exploration::ExitSave exit_save;", """exploration::ExitSave exit_save;
exploration::HostSave host_save;""")
    code = once(code, "        exit_save.loading();", """        exit_save.loading();
        host_save.begin(static_cast<uint32_t>(ctx.r8));""")
    code = once(code, "        if (exit_save_enabled && exit_save.arm(exit_session.load()))", """        host_save.loaded();
        if (exit_save_enabled && exit_save.arm(exit_session.load()))""")
    code = once(code, "        if (g_ret_stub && g_injection_enabled) {", """        if (g_injection_enabled && name_for(exit_save.opcode)=="SaveAutoReq" &&
            name_for(kOpGameLoadingStartReq)=="GameLoadingStartReq" &&
            name_for(kOpLoadingCompleteAck)=="LoadingCompleteAck" && host_save.connect())
            log::info("Host save: local autosave channel ready");
        if (g_ret_stub && g_injection_enabled) {""")
    code = once(code, "    if (!g_post_fn || !TryAcquireSRWLockExclusive(&g_c2s_lock)) return;", """    // This is the same local dispatch used for Steam logout saves. The
    // original packet established a live session, channel and flags.
    if (g_post_fn && host_save.claim(static_cast<uint32_t>(ctx.r8),GetTickCount64())) {
        auto args=g_post_args[exit_save.opcode].load();
        if (!args) args=g_post_args[off::kOpMoveActorReq].load();
        if (!args) args=g_post_args[kOpGameLoadingStartReq].load();
        if (!args) args=packed;
        auto packet=exit_save.request;
        t_posting=true;
        const bool posted=guarded_post(reinterpret_cast<void*>(ctx.rcx),static_cast<uint32_t>(ctx.r8),
            packet.data(),static_cast<uint16_t>(packet.size()),static_cast<uint8_t>(args),
            static_cast<uint16_t>(args>>8));
        t_posting=false;
        if (posted && host_save.acknowledge())
            log::info("Host save: SaveAutoReq dispatched, waiting for disk confirmation");
        else log::warn("Host save: dispatch or notification failed");
    }
    if (!g_post_fn || !TryAcquireSRWLockExclusive(&g_c2s_lock)) return;""")
    code = once(code, "bool sniffer_world_loading() { return world_loading(); }", """bool sniffer_world_loading() { return world_loading(); }
void host_save_sample(bool actor) {
    host_save.sample(actor && !world_loading(),GetTickCount64());
}""")
    path.write_text(code, "utf-8")
    header = net / "troc_sniffer.h"
    header.write_text(once(header.read_text("utf-8"), "bool sniffer_world_loading();",
        "bool sniffer_world_loading();\nvoid host_save_sample(bool actor);"), "utf-8")
    loop = net.parent / "mesh_loop.inl"
    loop.write_text(once(loop.read_text("utf-8"), "            state = local.sample(now);",
        "            state = local.sample(now);\n            if (host) net::host_save_sample(state.has_value());"), "utf-8")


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
    exploration(net)
    host_autosave(net)
    # The upstream diagnostic queries every known actor on the networking thread
    # every 30 s. Keep zone decisions, skip only the optional rejection report.
    file = net / "enemy_relay.cpp"
    src = file.read_text("utf-8")
    src = once(src, "    zone_reject_log(z.radius, me, rules, now);", "    // Per-actor debug dump disabled.")
    start = src.index("    // The guest (no relay of ours): the same 30 s report")
    end = src.index("    load_waiting();", start)
    if src[start:end].count("zone_reject_log(") != 1:
        raise ValueError("Unexpected zone diagnostics")
    file.write_text(src[:start] + src[end:], "utf-8")
    transform_main(mod)
    transform_link(net)


if __name__ == "__main__":
    apply(sys.argv[1])
