// SPDX-License-Identifier: GPL-3.0-only
// One world producer. Each subscribed guest has its own ordered send queue.
namespace {
struct WorldMessage {
    proto::RelKind kind;
    std::vector<uint8_t> bytes;
};
using WorldItem = std::shared_ptr<const WorldMessage>;
uint32_t enemy_key(const std::vector<uint8_t>& bytes, size_t pos) {
    uint32_t key{};
    if (pos + 4 <= bytes.size()) std::memcpy(&key, bytes.data() + pos, 4);
    return key;
}
struct Recipient {
    ClientSession* session = nullptr;
    uint32_t epoch = 0;
    std::optional<proto::EnemyZoneMsg> request;
    std::deque<WorldItem> queue;
    size_t pending = 0;
    bool refresh = false;
    void push(const WorldItem& item) {
        if (refresh) return;
        if (queue.size() >= 2048 || pending + item->bytes.size() > (8u << 20)) {
            // A slow participant must not stall the other seven or retain an
            // unbounded world history. Re-negotiate the session on overflow.
            refresh = true;
            return;
        }
        pending += item->bytes.size();
        queue.push_back(item);
    }
};
struct WorldHub {
    std::array<Recipient,mesh::Count> guests;
    std::map<uint32_t,WorldItem> spawns;
    size_t cached = 0;
    bool dirty = false, running = false;

    void detach(unsigned i) {
        hits_reset_for(i);
        dirty |= guests[i].request.has_value();
        guests[i] = {};
    }
    void bind(unsigned i, ClientSession& s) {
        auto& r = guests[i];
        if (r.session && (!mesh::connected(s) || r.epoch != s.epoch())) detach(i);
        if (!r.session && mesh::connected(s)) {
            hits_reset_for(i);
            r.session = &s;
            r.epoch = s.epoch();
            for (const auto& [key, item] : spawns) r.push(item);
        }
    }
    void publish(proto::RelKind kind, std::vector<uint8_t> bytes) {
        auto entry = std::make_shared<WorldMessage>(WorldMessage{kind, std::move(bytes)});
        if (kind == proto::RelKind::EnemySpawn) {
            const auto key = enemy_key(entry->bytes, 0);
            if (auto it = spawns.find(key); it != spawns.end()) {
                cached -= it->second->bytes.size();
                spawns.erase(it);
            }
            if (key && spawns.size() < 512 && cached + entry->bytes.size() <= (8u<<20)) {
                cached += entry->bytes.size();
                spawns.emplace(key, entry);
            }
        } else if (kind == proto::RelKind::EnemyRemove) {
            for (size_t pos=0; pos+4<=entry->bytes.size(); pos+=4) {
                if (auto it=spawns.find(enemy_key(entry->bytes,pos)); it!=spawns.end()) {
                    cached -= it->second->bytes.size();
                    spawns.erase(it);
                }
            }
        }
        for (auto& r : guests) if (r.session) r.push(entry);
    }
    void zone() {
        using Zone = proto::EnemyZoneMsg;
        std::optional<Zone> reply;
        if (dirty) {
            Zone shared{};
            for (auto& r : guests) if (r.session && r.request && r.request->on() && !r.request->dry_run()) {
                // Only the intersection of requested radii is promised.
                shared.radius_m = shared.on() ? std::min(shared.radius_m, r.request->radius_m)
                                              : r.request->radius_m;
                shared.flags |= Zone::kOn;
                if (r.request->caution()) shared.flags |= Zone::kCaution;
            }
            reply = enemy_on_zone_request(shared);
            dirty = false;
        } else reply = enemy_zone_update();
        if (!reply) return;
        for (auto& r : guests) if (r.session && r.request) {
            auto answer = *reply;
            answer.seq = r.request->seq;
            if (!r.request->on() || r.request->dry_run()) answer.flags = Zone::kAnswer;
            r.push(std::make_shared<WorldMessage>(WorldMessage{
                proto::RelKind::EnemyZone, proto::encode_enemy_zone(answer)}));
        }
    }
    void send(const proto::GameEvent& ev, uint32_t now) {
        for (auto& r : guests) if (r.session) r.session->send_event(ev, now);
    }
};
WorldHub hub;
}

void host_world_tick(uint32_t now, bool in_world) {
    const bool live = g_ready && std::any_of(hub.guests.begin(),hub.guests.end(),
                                            [](const auto& r){return r.session != nullptr;});
    enemy_set_linked(live);
    if (!live) {
        if (hub.running) { enemy_reset_partner(); hub = {}; }
        return;
    }
    hub.running = true;
    hub.zone();
    enemy_tick();
    loot_tick();
    for (size_t n=0; n<128; ++n) {
        auto msg = enemy_take_outgoing();
        if (!msg) break;
        hub.publish(msg->first, std::move(msg->second));
    }
    for (const auto& ev : enemy_host_tick()) hub.send(ev,now);
    // Apply incoming, delayed guest hits exactly once per world tick.
    guest_hits_take_events();
    if (in_world) if (auto ev = time_sync_tick(now)) hub.send(*ev,now);
    for (unsigned i=1; i<mesh::Count; ++i) {
        auto& r = hub.guests[i];
        auto hits = hits_take_for(i);
        if (!r.session) continue;
        for (auto& ev : hits) r.session->send_event(std::move(ev), now);
        if (r.refresh) { r.session->disconnect(now); hub.detach(i); continue; }
        // Bound each guest's burst without discarding or reordering events.
        for (unsigned sent=0; sent<16 && !r.queue.empty() && r.session->reliable_pending()<kMaxReliableBacklog; ++sent) {
            const auto& item = *r.queue.front();
            if (!r.session->send_reliable(item.kind, item.bytes, now)) break;
            r.pending -= item.bytes.size();
            r.queue.pop_front();
        }
    }
}
