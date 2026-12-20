// SPDX-License-Identifier: GPL-3.0-only
// One independent game session per remote relay slot. Slot 0 is never a guest.
#pragma once
#include "common/client_session.h"
#include <array>
#include <cstring>
#include <memory>
#include <mutex>
#include <utility>

namespace cdmp::mesh {
inline constexpr unsigned Seats = 16, Count = Seats + 1, None = 255;
inline thread_local unsigned current_peer = None;
inline constexpr uint32_t All = (1u << Count) - 1;
inline constexpr size_t WorldBytes = 72;

// WorldLink polls from its own worker. Keep at most one sample per direction
// and invalidate both on a change of connection, even for the same nickname.
class Mailboxes {
    using Bytes = std::array<uint8_t, WorldBytes>;
    struct Mail {
        uint64_t generation{};
        uint32_t epoch{};
        Bytes tx{}, rx{};
        bool outgoing{}, incoming{};
        uint64_t tx_at{}, rx_at{};
    };
    std::mutex mutex_;
    std::array<Mail, Count> slots_{};
    uint64_t next_{};
public:
    void bind(unsigned i, bool connected, uint32_t epoch) {
        std::lock_guard lock(mutex_);
        auto& m = slots_[i];
        if (!connected) { m = {}; return; }
        if (m.generation && m.epoch == epoch) return;
        m = {};
        m.generation = ++next_;
        m.epoch = epoch;
    }
    int exchange(unsigned i, uint64_t* generation, const void* tx, void* rx, unsigned size, uint64_t now) {
        if (!generation) return 0;
        if (i >= Count || size != WorldBytes) { *generation = 0; return 0; }
        std::lock_guard lock(mutex_);
        auto& m = slots_[i];
        if (!m.generation || *generation != m.generation) {
            *generation = m.generation;
            return 0;
        }
        int result = 0;
        if (tx && (!m.outgoing || now - m.tx_at > 250)) {
            std::memcpy(m.tx.data(), tx, WorldBytes);
            m.outgoing = true;
            m.tx_at = now;
            result |= 1;
        }
        if (rx && m.incoming) {
            if (now - m.rx_at <= 250) {
                std::memcpy(rx, m.rx.data(), WorldBytes);
                result |= 2;
            }
            m.incoming = false;
        }
        return result;
    }
    void receive(unsigned i, const std::vector<uint8_t>& bytes, uint64_t now) {
        if (i >= Count || bytes.size() != WorldBytes) return;
        std::lock_guard lock(mutex_);
        auto& m = slots_[i];
        if (!m.generation) return;
        std::memcpy(m.rx.data(), bytes.data(), WorldBytes);
        m.incoming = true;
        m.rx_at = now;
    }
    std::vector<uint8_t> pop(unsigned i, uint64_t now) {
        std::lock_guard lock(mutex_);
        auto& m = slots_[i];
        if (!std::exchange(m.outgoing, false) || now - m.tx_at > 250) return {};
        return {m.tx.begin(), m.tx.end()};
    }
};
inline Mailboxes world;

inline bool avatar(proto::EventKind kind) {
    using E = proto::EventKind;
    switch (kind) {
        case E::Move: case E::StartAction: case E::Rotate: case E::WallUp:
        case E::Equip: case E::Docking: case E::Relay: return true;
        default: return false;
    }
}
inline bool avatar(proto::RelKind kind) {
    using R = proto::RelKind;
    return kind == R::Spawn || kind == R::Despawn || kind == R::Equip ||
           kind == R::Relay || kind == R::Loading;
}
inline bool connected(const ClientSession& s) {
    return s.state() == ClientSession::State::Connected;
}
inline unsigned actor_slot(unsigned me, unsigned peer) {
    // Keep the original primary guest key on the server. The hidden host
    // does not take up a player slot in a guest's game.
    return !me && peer == 1 ? 0 : peer;
}

// Transport and session callbacks run on one network thread. Reject packets
// addressed to our own slot, stale slots and out-of-range slots before use.
template<class Link>
class Party {
    using Sender = std::function<void(unsigned, const std::vector<uint8_t>&)>;
    struct Peer {
        ClientSession session;
        Link link;
        Peer(unsigned me, unsigned i, const std::string& name, uint32_t build, Sender send)
            : session(name, build, [=](const auto& bytes){ send(i, bytes); }, {},
                      me < i ? ClientSession::Role::Responder : ClientSession::Role::Initiator),
              link(session, me, i) { session.set_require_same_build(true); }
    };
    std::array<std::unique_ptr<Peer>, Count> peers_{};
    unsigned me_ = None;
    std::string name_;
    uint32_t build_;
    Sender send_;
    Mailboxes& boxes_;
    void drop(unsigned i) {
        if (!peers_[i]) return;
        Link::select(me_, i);
        boxes_.bind(i, false, 0);
        peers_[i].reset();
        Link::retire();
    }
public:
    Party(std::string name, uint32_t build, Sender send, Mailboxes& boxes)
        : name_(std::move(name)), build_(build), send_(std::move(send)), boxes_(boxes) {}
    ~Party() { reset(); }
    void reset() {
        for (unsigned i=0; i<Count; ++i) drop(i);
        me_ = None;
        Link::idle();
    }
    unsigned slot() const { return me_; }
    void left(unsigned i) { if (i < Count) drop(i); }
    void reconcile(unsigned me, uint32_t mask) {
        if (me >= Count || !(mask & 1) || !(mask & (1u << me))) { reset(); return; }
        if (me != me_) { reset(); me_ = me; }
        for (unsigned i=0; i<Count; ++i) {
            if (i == me || !(mask & (1u << i)) || (me && i && !active(0))) { drop(i); continue; }
            if (peers_[i]) continue;
            Link::select(me_, i);
            peers_[i] = std::make_unique<Peer>(me_, i, name_, build_, send_);
        }
        Link::idle();
    }
    bool active(unsigned i) const {
        return i < Count && peers_[i] && connected(peers_[i]->session);
    }
    bool allowed(unsigned i) const {
        return i < Count && peers_[i] && (me_ == 0 || !i || active(0));
    }
    void receive(uint64_t i, std::span<const uint8_t> payload, uint32_t now) {
        if (i >= Count || !allowed(static_cast<unsigned>(i))) return;
        const auto slot = static_cast<unsigned>(i);
        Link::select(me_, slot);
        peers_[slot]->session.on_datagram(payload, now);
        Link::idle();
    }
    template<class Fn> void each(Fn visit) {
        for (unsigned i=0; i<Count; ++i) {
            if (!peers_[i]) continue;
            Link::select(me_, i);
            visit(i, peers_[i]->session, peers_[i]->link);
        }
        Link::idle();
    }
    void tick(uint32_t now, uint64_t wall) {
        each([&](unsigned i, ClientSession& session, Link&) {
            if (!allowed(i)) return;
            session.tick(now);
            if (me_ && i) return; // No player can confirm another player's host exchange.
            boxes_.bind(i, connected(session), session.epoch());
            if (!connected(session) || session.reliable_pending() >= 256) return;
            auto msg = boxes_.pop(i, wall);
            if (!msg.empty()) session.send_reliable(proto::RelKind::Plugin, msg, now);
        });
        if (me_ && !active(0)) {
            for (unsigned i=1; i<Count; ++i) drop(i);
            Link::idle();
        }
    }
    void shutdown(uint32_t now) {
        each([&](unsigned, ClientSession& session, Link&) { session.disconnect(now); });
        reset();
    }
};
} // namespace cdmp::mesh
