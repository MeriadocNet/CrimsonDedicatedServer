# SPDX-License-Identifier: GPL-3.0-only
"""Build-time CDMP 0.5.115 transformation shared by both endpoints and CoopRelay.

Pass the root of a fresh CDMP source copy. No game installation is involved.
Only relay{,_transport}.{h,cpp} change. RoomCipher and its key schedule stay upstream.
"""
import hashlib
from pathlib import Path


_EXPECTED = {
    "relay.h": "808edaece5712ba9aa73a56627f9effcbc343f79bed749a1a506bd2a35d4ff8b",
    "relay.cpp": "6c713f2f234e35f719db79f332fae9e3db27e6c2c471346746e400118837addf",
    "relay_transport.h": "fc829c0d739d28ac0fe8af0e38f1d4218389ebe3a49ad0513e9a8e5f9dc75c94",
    "relay_transport.cpp": "4652b1f4875d888eccd27f1926b01e9ffa1339c68a72f4db0d80e5ff4bfc4045",
}


def _header(s):
    s = s.replace("Two frame versions", "Legacy frame versions")
    s = s.replace("kMaxGuests = 3;", """kMaxGuests = 16;
inline constexpr uint8_t kLegacyGuests = 3;
// Private v4 is selected explicitly. Each endpoint answers a challenge
// before claiming a slot. Only confirmed endpoints may send or receive.
inline constexpr uint8_t kVersionMesh = 4;
inline constexpr uint32_t kGuestMask = 0x1fffe;""")
    s = s.replace("Forward = 0x83,", "Forward = 0x83,\n    Challenge = 0x84, // v4: echo this u64 in the next padded Join")
    s = s.replace("uint8_t mask", "uint32_t mask").replace("mask() & 0xFE", "mask() & kGuestMask")
    s = s.replace("size_t kMaxWaiters = 4;", "size_t kMaxWaiters = kMaxGuests;")
    s = s.replace("    struct Room {", """    // Each occupied v4 sender has sixteen independent peer streams.
    // Count egress copies and retain credit across seat reuse. The per-room
    // ceiling is seventeen times this rate, even for host broadcasts.
    struct MeshBudget {
        static constexpr uint64_t rate = 6400;
        static constexpr uint64_t burst = 2048 * 1000; // milli-packets
        uint64_t credit = burst;
        uint32_t last_ms = 0;
        bool take(uint32_t now, unsigned copies) {
            const auto available = credit + (now - last_ms) * rate;
            credit = available < burst ? available : burst;
            last_ms = now;
            const uint64_t cost = copies * 1000u;
            if (credit < cost) return false;
            credit -= cost;
            return true;
        }
    };
    struct Room {
        std::array<MeshBudget, kSlots> budgets{};""")
    return s


def _core(s):
    s = s.replace("bytes[3] != kVersionRooms)", "bytes[3] != kVersionRooms && bytes[3] != kVersionMesh)")
    s = s.replace("uint8_t RelayCore::Room::mask() const {\n    uint8_t m",
                  "uint32_t RelayCore::Room::mask() const {\n    uint32_t m")
    s = s.replace("m |= static_cast<uint8_t>", "m |= static_cast<uint32_t>")
    s = s.replace("    if (!allow(from, now_ms)) {", """    // The original 400/s bucket still covers all legacy, control, unknown
    // and unverified senders. A mesh DATA packet needs a live, verified
    // source and host plus an endpoint-bound proof before using a seat budget.
    const bool mesh = frame->version == kVersionMesh;
    const auto room = rooms_.find(key_of(frame->room));
    const int source = mesh && room != rooms_.end() ? slot_of(room->second, from) : -1;
    const bool confirmed = source >= 0 && frame->body.size() >= 8 &&
        get_u64(frame->body.data()) == token_for(from, frame->room);
    if (confirmed && frame->type == Type::Data && frame->body.size() >= 11 + RoomCipher::kOverhead) {
        auto& active = room->second;
        auto live = [&](int i) {
            const auto& seat = active.slots[i];
            return seat.used && seat.verified && seat.version == kVersionMesh &&
                   now_ms - seat.last_ms < kSlotTimeoutMs;
        };
        const auto target = frame->body[8];
        if (live(source) && live(kHostSlot)) {
            unsigned copies = 0;
            if (target == kAllGuests && source == kHostSlot) {
                for (int i = 1; i < kSlots; ++i) if (live(i)) ++copies;
            } else if (target < kSlots && target != source && live(target)) {
                copies = 1;
            }
            if (copies) {
                if (!active.budgets[source].take(now_ms, copies)) {
                    ++stats_.rate_limited;
                    return;
                }
                frame->body = frame->body.subspan(8);
                data(from, *frame, now_ms, out);
                return;
            }
        }
    }
    if (!allow(from, now_ms)) {""")
    s = s.replace("    switch (frame->type) {", """    // A legacy frame cannot change membership or route inside a v4 room.
    if (room != rooms_.end() &&
        (room->second.slots[kHostSlot].version == kVersionMesh) != mesh) {
        ++stats_.dropped;
        return;
    }
    if (frame->type == Type::Leave && (room == rooms_.end() || slot_of(room->second, from) < 0)) {
        ++stats_.dropped;
        return;
    }
    if (mesh && frame->type != Type::Join) {
        if (!confirmed) {
            ++stats_.dropped;
            return;
        }
        frame->body = frame->body.subspan(8);
    }
    switch (frame->type) {""")
    s = s.replace("if (req.version == kVersionRooms) {\n                req.max_guests",
                  "if (req.version != kVersion) {\n                req.max_guests")
    s = s.replace("frame->body[1], 1, kMaxGuests", "frame->body[1], 1, mesh ? kMaxGuests : kLegacyGuests")
    s = s.replace("            join(from, frame->room", """            if (mesh && req.token != token_for(from, frame->room)) {
                uint8_t proof[8];
                put_u64(proof, token_for(from, frame->room));
                out.push_back({from, encode(Type::Challenge, frame->room, proof, kVersionMesh)});
                return;
            }
            join(from, frame->room""")
    s = s.replace("if (frame->version == kVersionRooms)", "if (frame->version != kVersion)")
    s = s.replace("uint8_t body[13];", "uint8_t body[15]{};")
    s = s.replace("body[2] = room ? room->mask() : 0;", "body[2] = room ? static_cast<uint8_t>(room->mask()) : 0;")
    s = s.replace("    // Older clients read", """    if (version == kVersionMesh) {
        body[13] = room ? static_cast<uint8_t>(room->mask() >> 8) : 0;
        body[14] = room ? static_cast<uint8_t>(room->mask() >> 16) : 0;
        return encode(Type::JoinAck, id, body, kVersionMesh);
    }
    // Older clients read""")
    s = s.replace("const uint8_t bit = static_cast<uint8_t>", "const uint32_t bit = static_cast<uint32_t>")
    s = s.replace("const uint8_t mask = present ? (room.mask() | bit) : (room.mask() & ~bit);",
                  "const uint32_t mask = static_cast<uint32_t>(present ? (room.mask() | bit) : (room.mask() & ~bit));")
    s = s.replace("if (s.version == kVersionRooms) {\n            const uint8_t body[3]", """if (s.version == kVersionMesh) {
            const uint8_t body[5] = {static_cast<uint8_t>(slot), static_cast<uint8_t>(present),
                                     static_cast<uint8_t>(mask), static_cast<uint8_t>(mask >> 8), static_cast<uint8_t>(mask >> 16)};
            out.push_back({s.ep, encode(Type::Peer, room.id, body, kVersionMesh)});
        } else if (s.version == kVersionRooms) {
            const uint8_t body[3]""")
    s = s.replace("static_cast<uint8_t>(present), mask};", "static_cast<uint8_t>(present), static_cast<uint8_t>(mask)};")
    s = s.replace("req.version == kVersionRooms &&", "req.version != kVersion &&")
    s = s.replace("req.version == kVersionRooms ?", "req.version != kVersion ?")
    s = s.replace("        const bool holds_host =", """        const auto& existing = rooms_.at(r->second);
        if ((existing.slots[kHostSlot].version == kVersionMesh) != (req.version == kVersionMesh) ||
            (req.version == kVersionMesh && (slot_of(existing, from) == kHostSlot) != want_host)) {
            ++stats_.dropped;
            return;
        }
        const bool holds_host =""")
    # Never silently change the host binding for a live mesh room.
    s = s.replace("const bool rebind = h.used", "const bool rebind = req.version != kVersionMesh && h.used")
    s = s.replace("if (h.used && now_ms - h.last_ms < kSlotTimeoutMs && !rebind)",
                  "if (h.used && (req.version == kVersionMesh || (now_ms - h.last_ms < kSlotTimeoutMs && !rebind)))")
    # A shared public IPv4 does not identify the incumbent v4 guest. Reserve
    # every live seat until a leave, kick, or the full 15-second timeout.
    s = s.replace("(s.ep.ip == from.ip && now_ms - s.last_ms >= kRebindMs)",
                  "(req.version != kVersionMesh && s.ep.ip == from.ip && now_ms - s.last_ms >= kRebindMs)")
    s = s.replace("    room.slots[self].last_ms = now_ms;", """    const bool mesh = f.version == kVersionMesh;
    const auto& host = room.slots[kHostSlot];
    if (mesh && (!host.used || !host.verified || !room.slots[self].verified ||
                 now_ms - host.last_ms >= kSlotTimeoutMs ||
                 now_ms - room.slots[self].last_ms >= kSlotTimeoutMs ||
                 f.body.size() < 3 + RoomCipher::kOverhead)) {
        ++stats_.dropped;
        return;
    }
    room.slots[self].last_ms = now_ms;""")
    s = s.replace("if (f.version == kVersionRooms)", "if (f.version != kVersion)")
    s = s.replace("    } else if (target == kHostSlot &&", """    } else if (mesh && target < kSlots && target != self && room.slots[target].used) {
        to[n++] = target;
    } else if (target == kHostSlot &&""")
    s = s.replace("if (s.version == kVersionRooms) {\n            if (sealed", """if (mesh && (!s.verified || now_ms - s.last_ms >= kSlotTimeoutMs)) {
            ++stats_.dropped;
            continue;
        }
        if (s.version != kVersion) {
            if (sealed""")
    s = s.replace("encode(Type::Forward, room.id, body, kVersionRooms)", "encode(Type::Forward, room.id, body, s.version)")
    s = s.replace("    s = Slot{};\n    notify(room, slot, false, out);", """    const bool close_mesh = slot == kHostSlot && s.version == kVersionMesh;
    s = Slot{};
    notify(room, slot, false, out);
    if (close_mesh) {
        for (auto& peer : room.slots) {
            if (peer.used) room_of_.erase(key_of(peer.ep));
            peer = Slot{};
        }
    }""")
    return s


def _transport_header(s):
    s = s.replace("        uint8_t version = 0;", """        uint8_t version = 0;
        bool mesh = false;  // private v4, one host and 1..16 guests, no downgrade""")
    s = s.replace("uint8_t present_mask()", "uint32_t present_mask()")
    s = s.replace("uint8_t mask", "uint32_t mask")
    return s


def _transport(s):
    s = s.replace("}  // namespace\n", """void append_token(std::vector<uint8_t>& out, uint64_t token) {
    for (int i = 0; i < 8; ++i) out.push_back(static_cast<uint8_t>(token >> (i * 8)));
}

}  // namespace
""")
    s = s.replace("    if (!sock_.open", """    leave();
    sock_.close();
    stopped_ = join_now_ = false;
    slot_ = relay::kNoSlot;
    token_ = last_join_ms_ = last_heard_ms_ = now_ms_ = join_attempts_ = refusals_ = other_guests_ = 0;
    last_status_ = relay::Status::Ok;
    events_.clear();
    if ((!opt.mesh && opt.version > relay::kVersionRooms) ||
        (opt.mesh && opt.version && opt.version != relay::kVersionMesh)) return false;
    if (!sock_.open""")
    s = s.replace("    opt_ = opt;", "    opt_ = opt;\n    if (opt.mesh) opt_.version = relay::kVersionMesh;")
    s = s.replace("opt.max_guests, 1, relay::kMaxGuests", "opt.max_guests, 1, opt.mesh ? relay::kMaxGuests : relay::kLegacyGuests")
    s = s.replace("    if (host) {", """    if (opt.mesh) {
        for (uint8_t i = 0; i < relay::kSlots; ++i) {
            if (!open_[i].init(secrets_, i == relay::kHostSlot ? RoomCipher::Direction::GuestToHost
                                                               : RoomCipher::Direction::HostToGuest)) return false;
        }
    } else if (host) {""")
    s = s.replace("mask_ & 0x0E", "mask_ & relay::kGuestMask")
    s = s.replace("    } else if (to.value != 0 || !peer_present()) {", """    } else if (opt_.mesh) {
        if (!peer_present() || to.value >= relay::kSlots || to.value == slot_ ||
            !(mask_ & (1u << to.value))) return false;
        target = static_cast<uint8_t>(to.value);
    } else if (to.value != 0 || !peer_present()) {""")
    s = s.replace("    const bool v2 = version_ == relay::kVersionRooms;", """    if (opt_.mesh) {
        if (data.size() > relay::kMaxPayload - RoomCipher::kOverhead - 11) return false;
        // Bind the relay-assigned source and selected destination inside the
        // authenticated payload. Only the relay's own source slot is trusted.
        std::array<uint8_t, relay::kMaxPayload> plain;
        plain[0] = slot_;
        plain[1] = target;
        std::copy(data.begin(), data.end(), plain.begin() + 2);
        scratch_.clear();
        append_token(scratch_, token_);
        scratch_.push_back(target);
        if (!cipher_.seal({plain.data(), data.size() + 2}, scratch_)) return false;
        return sock_.send_to(relay_, relay::encode(relay::Type::Data, secrets_.room_id, scratch_, version_));
    }
    const bool v2 = version_ == relay::kVersionRooms;""")
    s = s.replace("set_mask(uint8_t mask)", "set_mask(uint32_t mask)")
    s = s.replace("    mask &= (1u << relay::kSlots) - 1;", "    mask &= opt_.mesh ? 0x1ffffu : 0x0fu;")
    s = s.replace("const uint8_t changed", "const uint32_t changed")
    s = s.replace("        if (host_ && i != relay::kHostSlot)", """        if (opt_.mesh) {
            open_[i].init(secrets_, i == relay::kHostSlot ? RoomCipher::Direction::GuestToHost
                                                           : RoomCipher::Direction::HostToGuest);
        } else if (host_ && i != relay::kHostSlot)""")
    s = s.replace("    last_heard_ms_ = now_ms_;", """    if ((frame->version == relay::kVersionMesh) != opt_.mesh) return false;
    if (opt_.mesh && frame->type == relay::Type::Challenge) {
        if (frame->body.size() != 8) return false;
        uint64_t proof = 0;
        for (int i = 0; i < 8; ++i) proof |= uint64_t(frame->body[i]) << (8 * i);
        if (proof && proof != token_) {
            token_ = proof;
            join_now_ = true;
        }
        return false;
    }
    last_heard_ms_ = now_ms_;""")
    s = s.replace("const bool v2 = frame->version == relay::kVersionRooms;", "const bool v2 = frame->version != relay::kVersion;")
    s = s.replace("            version_ = relay::kVersionRooms;", """            if (opt_.mesh) {
                if (frame->body.size() != 15 || frame->body[14] > 1 ||
                    !token_ || a->token != token_ || stopped_) return false;
                a->mask |= static_cast<uint32_t>((frame->body[13] << 8) | (frame->body[14] << 16));
                if (a->status == relay::Status::Ok &&
                    (a->slot >= relay::kSlots || (a->slot == 0) != host_ ||
                     a->max_guests < 1 || a->max_guests > relay::kMaxGuests ||
                     !(a->mask & 1) || !(a->mask & (1u << a->slot)))) return false;
                if (slot_ != a->slot) set_mask(0);
            }
            version_ = frame->version;""")
    s = s.replace("            if (auto p = relay::parse_peer_v2(frame->body))", """            if (opt_.mesh) {
                if (frame->body.size() != 5 || frame->body[4] > 1 || frame->body[0] >= relay::kSlots)
                    return false;
                const auto mask = static_cast<uint32_t>(frame->body[2] | (frame->body[3] << 8) | (frame->body[4] << 16));
                if (!(mask & 1u) || !(mask & (1u << slot_))) {
                    set_mask(0);
                    slot_ = relay::kNoSlot;
                    joined_ = false;
                    return false;
                }
                set_mask(mask);
                return false;
            }
            if (auto p = relay::parse_peer_v2(frame->body))""")
    s = s.replace("            std::optional<size_t> len;", """            if (opt_.mesh) {
                if (!joined_ || !peer_present() || from_slot >= relay::kSlots || from_slot == slot_ ||
                    !(mask_ & (1u << from_slot))) return false;
                std::array<uint8_t, relay::kMaxPayload> plain;
                const auto length = open_[from_slot].open(sealed, plain);
                if (!length || *length < 2 || *length - 2 > buf.size() || plain[0] != from_slot ||
                    (plain[1] != slot_ && !(from_slot == 0 && plain[1] == relay::kAllGuests))) return false;
                n = *length - 2;
                std::copy_n(plain.begin() + 2, n, buf.begin());
                return true;
            }
            std::optional<size_t> len;""")
    s = s.replace("from = host_ ? PeerAddr::relay_slot", "from = (host_ || opt_.mesh) ? PeerAddr::relay_slot")
    s = s.replace("    sock_.send_to(relay_, v == relay::kVersionRooms", """    if (opt_.mesh) {
        auto frame = relay::encode_join_v2(secrets_.room_id, role, opt_.max_guests, token_);
        frame[3] = relay::kVersionMesh;
        sock_.send_to(relay_, frame);
        return;
    }
    sock_.send_to(relay_, v == relay::kVersionRooms""")
    s = s.replace("        joined_ = false;\n        set_mask(0);", """        joined_ = false;
        set_mask(0);
        slot_ = relay::kNoSlot;""")
    s = s.replace("    if (!host_ || !joined_ || version_", """    if (opt_.mesh) {
        if (!host_ || !joined_ || !slot || slot >= relay::kSlots || !(mask_ & (1u << slot))) return false;
        std::vector<uint8_t> body;
        append_token(body, token_);
        minutes = std::min(minutes, relay::kMaxBanMinutes);
        body.push_back(slot);
        body.push_back(static_cast<uint8_t>(minutes));
        body.push_back(static_cast<uint8_t>(minutes >> 8));
        return sock_.send_to(relay_, relay::encode(relay::Type::Kick, secrets_.room_id, body, version_));
    }
    if (!host_ || !joined_ || version_""")
    s = s.replace("    if (joined_) sock_.send_to(relay_, relay::encode(relay::Type::Leave, secrets_.room_id, {}, version_));",
                  """    if (joined_) {
        std::vector<uint8_t> body;
        if (opt_.mesh) append_token(body, token_);
        sock_.send_to(relay_, relay::encode(relay::Type::Leave, secrets_.room_id, body, version_));
    }
    slot_ = relay::kNoSlot;
    events_.clear();""")
    s = s.replace(' + " room " + format_room_code(code_)', '')
    return s


def apply(root: Path):
    common = Path(root) / "src" / "common"
    output = {}
    for name, patch in zip(_EXPECTED, (_header, _core, _transport_header, _transport), strict=True):
        path = common / name
        data = path.read_text(encoding="utf-8-sig")
        if hashlib.sha256(data.encode()).hexdigest() != _EXPECTED[name]:
            raise ValueError(f"Expected an unmodified CDMP 0.5.115 {name}")
        output[path] = "// CrimsonCoop 2026-12-18, private nine-slot relay. GPL-3.0-only.\n" + patch(data)
    for path, text in output.items():
        path.write_text(text, encoding="utf-8", newline="\n")


if __name__ == "__main__":
    import sys
    apply(Path(sys.argv[1]))
