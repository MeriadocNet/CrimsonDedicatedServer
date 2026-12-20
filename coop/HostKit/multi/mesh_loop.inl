// SPDX-License-Identifier: GPL-3.0-only
// Included next to run_network(). All game sampling stays on the same thread.
struct PartyLink {
    static inline const Config* config = nullptr;
    static void select(unsigned me, unsigned peer) {
        mesh::current_peer = peer;
        net::puppet_select_slot(mesh::actor_slot(me,peer));
    }
    static void retire() { net::puppet_disconnect_slot(); }
    static void idle() {
        mesh::current_peer = mesh::None;
        net::puppet_select_slot(0);
    }
    net::CoopLink game;
    PartyLink(ClientSession& s, unsigned me, unsigned peer)
        : game(s, config->coop_delay_ms, config->coop_offset_m,
               config->coop_map_pin && me && peer, me, peer) {
        game.set_strict_roles(true);
        game.set_delay_floor(config->coop_delay_floor_ms);
        game.set_base_timeout(ClientSession::kTimeoutMs);
        game.set_quick_chat(false);
        game.set_partner_revive(false);
        game.set_save_backup(false);
        if (me == 0 && !config->ban_list.empty()) s.set_refuse_list(config->ban_list);
    }
};

void run_party(const Config& cfg, LocalSource& local, net::RelayTransport& relay, bool host) {
    if (!cfg.coop_enabled || !local.in_game()) {
        log::error("Dedicated sessions require a supported local game.");
        return;
    }
    PartyLink::config = &cfg;
    mesh::Party<PartyLink> room(cfg.player_name, kModBuild, [&](unsigned to, const auto& bytes) {
        relay.send(net::PeerAddr::relay_slot(static_cast<uint8_t>(to)), bytes);
    }, mesh::world);
    // The writer copies g_sink under its own lock and invokes it after
    // unlocking. It may still hold the callback after a peer has gone away.
    struct Captured { unsigned destination; proto::GameEvent event; };
    struct Events {
        std::mutex mutex;
        std::vector<Captured> captured;
    };
    auto events = std::make_shared<Events>();
    if (!host) net::capture_set_sink([events](const proto::GameEvent& e) {
        if (!mesh::avatar(e.kind) && e.kind != proto::EventKind::Damage) return;
        std::lock_guard lock(events->mutex);
        const bool important = e.kind == proto::EventKind::Relay || e.kind == proto::EventKind::Equip;
        // Replaying an action after a new peer's Spawn happens synchronously
        // on this network thread. Ordinary local captures go to all players.
        if (events->captured.size() < (important ? 4096u : 2048u))
            events->captured.push_back({mesh::current_peer, e});
    });
    std::vector<Captured> out;
    std::array<uint8_t, proto::kMaxPacketSize> buf{};
    const uint32_t interval = 1000u / std::max(1u, static_cast<unsigned>(cfg.send_rate_hz));
    uint32_t sampled = 0, report = 0;
    unsigned previous = mesh::None;
    uint32_t membership = 0;
    auto reconcile = [&] {
        const unsigned me = relay.slot();
        for (auto e : relay.take_slot_events()) if (!e.joined) room.left(e.slot);
        if (!relay.ready() || me >= mesh::Count || (me == 0) != host) {
            if (room.slot() != mesh::None) room.reset();
            membership = 0;
            return;
        }
        membership = relay.present_mask();
        room.reconcile(me, membership);
    };
    log::info("Dedicated player sessions enabled, host slot 0, up to sixteen guests");
    const bool supervised = !host && GetEnvironmentVariableW(L"CRIMSON_STEAM_MOD",nullptr,0);
    uint32_t checked_at=0;
    while (!stop_requested()) {
        if (supervised && now_ms()-checked_at >= 500) {
            checked_at=now_ms();
            if (GetEnvironmentVariableW(L"CRIMSON_LOBBY_CLOSED",nullptr,0)) break;
        }
        relay.poll(now_ms());
        reconcile();
        for (unsigned n=0; n<96; ++n) {
            net::PeerAddr from;
            auto bytes = relay.recv(from, buf, n ? 0 : 4);
            // recv may also have processed leave/join frames for the same slot.
            if (membership != relay.present_mask() || room.slot() != relay.slot() || !n) reconcile();
            if (!bytes) break;
            if (from.kind == net::PeerAddr::Kind::Relay)
                room.receive(from.value, {buf.data(), *bytes}, now_ms());
        }
        reconcile();
        const uint32_t now = now_ms();
        room.tick(now, GetTickCount64());
        const bool sample = now - sampled >= interval;
        std::optional<proto::PlayerState> state;
        if (sample) {
            sampled = now;
            state = local.sample(now);
        }
        std::optional<proto::Vec3> pos;
        proto::Quat rot{};
        if (local.snapshot()) {
            pos = local.snapshot()->position;
            rot = local.snapshot()->rotation;
        }
        out.clear();
        if (!host) {
            std::lock_guard lock(events->mutex);
            events->captured.swap(out);
        }
        unsigned connected = 0;
        room.each([&](unsigned i, ClientSession& s, PartyLink& peer) {
            if (mesh::connected(s)) {
                ++connected;
                if (state) s.send_local_state(*state, now);
                for (const auto& [to, ev] : out)
                    if ((to == mesh::None || to == i) && (!i || mesh::avatar(ev.kind))) peer.game.enqueue_capture(ev);
            }
            peer.game.update(pos, rot, now);
        });
        net::menu_pause_set_active(connected != 0);
        if (host) net::host_world_tick(now, pos.has_value());
        if (previous != connected || now - report >= 15000) {
            log::info("Dedicated room: {} active network sessions, local slot {}, world {}",
                      connected, room.slot(), pos.has_value());
            previous = connected;
            report = now;
        }
    }
    net::capture_set_sink({});
    room.shutdown(now_ms());
    if (host) net::host_world_tick(now_ms(), false);
    net::menu_pause_set_active(false);
    PartyLink::config = nullptr;
}
