// SPDX-License-Identifier: GPL-3.0-only
namespace cdmp::net {
void puppet_select_slot(unsigned slot) noexcept {
    puppet_slot = slot < kPuppetSlots ? slot : kPuppetSlots;
}
unsigned puppet_current_slot() noexcept { return puppet_slot; }
bool puppet_is_copy_key(uint32_t key) noexcept { return any_puppet_key(key); }

void puppet_disconnect_slot() {
    if (puppet_slot >= kPuppetSlots) return;
    auto& peer = puppet_peer();
    std::lock_guard close(peer.lifetime);
    // Stop obsolete delayed loads, gear, pins and movement before enqueuing
    // terminal removals. Keep the previous occupant's pending removals in
    // order, even if its CoopLink destructor already called puppet_remove.
    AcquireSRWLockExclusive(&g_queue_lock);
    std::erase_if(g_queue, [](const Pending& item) {
        return item.peer == puppet_slot && item.avatar;
    });
    forget_puppet_clock();
    peer.g_told_ms = 0;
    peer.g_told_ts = 0;
    peer.g_told_x = NAN;
    peer.g_told_z = NAN;
    ReleaseSRWLockExclusive(&g_queue_lock);
    const bool retained_horse = peer.session.g_horse_kept && !puppet_spawned();
    peer.session.g_keep_horse = false;
    puppet_remove();
    if (retained_horse) puppet_remove_actor(puppet_keys().kPuppetHorse);
    if (peer.session.map_owner) puppet_map_pin(peer.session.map_owner, std::nullopt);
    if (peer.session.ping_owner) puppet_ping_pin(peer.session.ping_owner, std::nullopt);
    // Preserve the monotonically increasing equipment serial, which the
    // client caches per display character across removals.
    {
        std::lock_guard lower(peer.g_horse_lower_mutex);
        peer.session = PuppetHistory{};
    }
    peer.g_src_user_key = peer.g_src_player_key = peer.g_src_horse_key = 0;
    peer.g_sender_horse = 0;
    peer.g_horse_enabled = default_horse_enabled.load();
    peer.g_horse_give_up = false;
    peer.g_copy_hooked = peer.g_copy_pulling = false;
    peer.g_ride_following = peer.g_follow_exit = false;
    peer.g_gap_ref_stale = peer.g_reload_request = false;
    peer.g_equip_check_at = 0;
}
}  // namespace cdmp::net
