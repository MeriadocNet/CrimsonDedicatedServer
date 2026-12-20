// SPDX-License-Identifier: GPL-3.0-only
// Inserted in the existing unnamed namespace. Game threads default to zero.
constexpr unsigned kPuppetSlots = 17;
thread_local unsigned puppet_slot = 0;
struct RestorePuppetSlot {
    const unsigned previous = puppet_slot;
    ~RestorePuppetSlot() { puppet_slot = previous; }
};

struct PuppetKeys {
    const uint32_t delta;
// @KEYS@
};

// These remain in the mod's own key range, away from the self marker and
// enemy keys. Invalid selections use a private sink with no queue access.
constexpr auto puppet_key_table = [] {
    return std::array<PuppetKeys, kPuppetSlots + 1>{
        PuppetKeys{0x00}, PuppetKeys{0x10}, PuppetKeys{0x20}, PuppetKeys{0x30},
        PuppetKeys{0x40}, PuppetKeys{0x50}, PuppetKeys{0x60}, PuppetKeys{0x70},
        PuppetKeys{0x80}, PuppetKeys{0x90}, PuppetKeys{0xa0}, PuppetKeys{0xb0},
        PuppetKeys{0xc0}, PuppetKeys{0xd0}, PuppetKeys{0xe0}, PuppetKeys{0xf0},
        PuppetKeys{0x100}, PuppetKeys{0x110}
    };
}();
const PuppetKeys& puppet_keys() noexcept { return puppet_key_table[puppet_slot]; }

constexpr bool any_puppet_user(uint32_t key) noexcept {
    const uint32_t delta = key - puppet_key_table[0].kPuppetUser;
    return delta % 16 == 0 && delta / 16 < kPuppetSlots;
}
constexpr bool any_puppet_key(uint32_t key) noexcept {
    const uint32_t delta = (key & 0xfff0u) - 0xf000u;
    if (delta / 16 >= kPuppetSlots) return false;
    const auto& k = puppet_key_table[delta / 16];
    return key == k.kPuppetUser || key == k.kPuppetPlayer || key == k.kPuppetBody ||
           key == k.kPuppetHorse || key == k.kPuppetHorseParty;
}
static_assert(!any_puppet_key(proto::kSelfMarker) && !any_puppet_key(0xB01F0001));
static_assert(keys::is_mod_key(puppet_key_table[kPuppetSlots - 1].kPuppetHorseParty));

// @TYPES@
struct PuppetHistory {
    uint32_t map_owner = 0, ping_owner = 0;
    uint64_t follow_at = 0, logged_at = 0, last_jump_reload = 0;
    uint64_t checked_ms = 0, off_since = 0, last_reload = 0;
    uint64_t first_ms = 0, last_ms = 0, last_count = 0;
    bool present = false;
// @SESSION@
};
struct PuppetPeer {
    // Held on the session/writer threads only. Teardown reuses the normal
    // removal functions. Never reinitialize a live mutex or an atomic in place.
    std::recursive_mutex lifetime;
    PuppetHistory session;
// @FIELDS@
};
PuppetPeer puppet_peers[kPuppetSlots + 1];
PuppetPeer& puppet_peer() noexcept { return puppet_peers[puppet_slot]; }
std::atomic<bool> default_horse_enabled{false};
