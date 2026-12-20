# SPDX-License-Identifier: GPL-3.0-only
"""Route existing CDMP 0.5.115 combat events by local character slot.

Requires mesh.h and the puppet slot adapter. Network code must call
hits_reset_for(guest) when a host link is retired and before slot reuse.
The peer tag never comes from a GameEvent or its payload.
"""
from hashlib import sha256
from pathlib import Path


_NOTICE = "// CrimsonCoop multiplayer routing, 2026-12-18. GPL-3.0-only. See LICENSE.\n"
_SHA = {
    "player_hits.h": "c89f163958f6023afb083713beb72dffeade7e5cd3ce77a1f65d9d85781894d3",
    "player_hits.cpp": "1e011cbb26e5ac4a6e5498c1fbea4b470713c45c9f9e2170c3199fe8aceb21c6",
    "guest_hits.cpp": "e893c4009172e57233995f1e05f6f78e98d56e97a540fe7c424654a495dc7d1d",
}


def _replace(code, before, after, count=1):
    if code.count(before) != count:
        raise ValueError(f"Unexpected CDMP combat anchor: {before[:72]}")
    return code.replace(before, after)


_HEADER = """std::vector<proto::GameEvent> hits_take_events();
// Host network thread only. Peer is a relay slot, never a wire actor key.
std::vector<proto::GameEvent> hits_take_for(unsigned guest);
void hits_reset_for(unsigned guest);"""

_PLAYER_QUEUES = """// The original primary actor represents guest 1, not guest 0.
unsigned target_guest(uint32_t key) noexcept {
    for (unsigned guest = 1; guest < mesh::Count; ++guest) {
        if (key == kPuppetPlayer + 16u * mesh::actor_slot(0, guest)) return guest;
    }
    return 0;
}
std::array<std::deque<proto::GameEvent>, mesh::Count> g_player_hits;
"""

_PLAYER_TAKE = """void reset_incoming_hits(unsigned guest);  // guest_hits.cpp

std::vector<proto::GameEvent> hits_take_for(unsigned guest) {
    if (guest == 0 || guest >= mesh::Count) return {};
    if (mesh::current_peer != mesh::None && mesh::current_peer != guest) return {};
    std::lock_guard lock(g_mutex);
    auto& pending = g_player_hits[guest];
    std::vector<proto::GameEvent> out(std::make_move_iterator(pending.begin()),
                                      std::make_move_iterator(pending.end()));
    pending.clear();
    return out;
}

std::vector<proto::GameEvent> hits_take_events() {
    if (mesh::current_peer != mesh::None) return {};
    return hits_take_for(1);
}

void hits_reset_for(unsigned guest) {
    if (!guest || guest >= mesh::Count) return;
    {
        std::lock_guard lock(g_mutex);
        g_player_hits[guest].clear();
    }
    reset_incoming_hits(guest);
}"""


def _players(code):
    code = _replace(code, "std::deque<proto::GameEvent> g_out;", _PLAYER_QUEUES)
    code = _replace(code, "else if (target == kPuppetPlayer && g_enabled) {\n            if (aggro_copy_dead())",
                    """else if (const unsigned guest = target_guest(target); guest && g_enabled) {
            // Never forward a weapon hit from the local player or another party actor.
            const uint32_t delta = attacker - kPuppetPlayer;
            if (attacker == own || (delta <= 16u*16u && delta%16u == 0)) continue;
            // The upstream dead flag tracks only the primary copy. Other
            // recipients require an actual actor with that exact key.
            if (guest != 1 && !game::find_actor(target)) continue;
            auto& g_out = g_player_hits[guest];
            if (guest == 1 && aggro_copy_dead())""")
    start = code.index("std::vector<proto::GameEvent> hits_take_events() {")
    end = code.index("\n}", start) + 2
    code = code[:start] + _PLAYER_TAKE + code[end:]
    call = "void hits_on_event(const proto::GameEvent& ev) {"
    return _replace(code, call, call + """
    // In a party only the host link can deliver a PlayerHit to this client.
    if (mesh::current_peer != mesh::None && mesh::current_peer != 0) return;""")


_SOURCES = """// Preserve the origin across the playout delay. The network loop can
// drain several peers together while a different link is selected.
struct HitSourceScope {
    const unsigned previous_peer = mesh::current_peer;
    const unsigned previous_slot = puppet_current_slot();
    explicit HitSourceScope(unsigned peer) {
        mesh::current_peer = peer;
        puppet_select_slot(peer == mesh::None ? 0 : mesh::actor_slot(0, peer));
    }
    ~HitSourceScope() {
        puppet_select_slot(previous_slot);
        mesh::current_peer = previous_peer;
    }
};
"""
_DRAIN = """    std::vector<DelayedHit> due;
    {
        std::lock_guard lock(g_mutex);
        const auto now = now_ms();
        for (auto it = g_delayed.begin(); it != g_delayed.end();) {
            if (it->due > now) { ++it; continue; }
            due.push_back(std::move(*it));
            it = g_delayed.erase(it);
        }
    }
    for (const auto& hit : due) {
        HitSourceScope selected(hit.peer);
        if (hit.peer != mesh::None && !puppet_spawned()) continue;
        apply_hit(hit.ev);
    }"""

_RESET = """void reset_incoming_hits(unsigned guest) {
    if (!guest || guest >= mesh::Count) return;
    std::lock_guard lock(g_mutex);
    std::erase_if(g_delayed, [&](const DelayedHit& hit){ return hit.peer == guest; });
    g_by_source[guest].last_hit.clear();
    g_by_source[guest].last_act.clear();
    std::erase_if(g_cheated, [&](const auto& entry){ return entry.second.peer == guest; });
}
"""


def _guests(code):
    # Keep the original aggregate rate cap. Only duplicate detection belongs
    # to the individual sender, since two players can hit the same enemy.
    start = code.index("std::map<uint32_t, uint64_t> g_last_hit;")
    end = code.index("std::deque<proto::GameEvent> g_out;", start)
    code = code[:start] + """struct HitHistory {
    std::map<uint32_t, uint64_t> last_hit, last_act;
};
std::array<HitHistory, mesh::Count> g_by_source;
uint64_t g_no_reaction = 0;
""" + code[end:]
    code = _replace(code, "    proto::GameEvent ev;\n};\nstd::deque<DelayedHit>",
                    "    proto::GameEvent ev;\n    unsigned peer;\n};\n" + _SOURCES + "std::deque<DelayedHit>")
    code = _replace(code, "    if (g_delayed.size() < 128) g_delayed.push_back({now_ms() + delay_ms, ev});",
                    """    const unsigned peer = mesh::current_peer;
    if (peer != mesh::None && (peer == 0 || peer >= mesh::Count ||
            puppet_current_slot() != mesh::actor_slot(0, peer))) return;
    if (ev.payload.size() != kGuestHitSize) return;
    if (g_delayed.size() < 128) g_delayed.push_back({now_ms() + delay_ms, ev, peer});""")
    start = code.index("    std::vector<proto::GameEvent> due;")
    end = code.index("\n    std::deque<GiveBack> give;", start)
    code = code[:start] + _DRAIN + code[end:]
    # Asynchronous feedback on the writer thread has no current session.
    # Bind the locally observed origin alongside the existing timestamp.
    code = _replace(code, "std::map<uint32_t, uint64_t> g_cheated;",
                    """struct RecentSource { uint64_t at; unsigned peer; uint32_t actor; };
std::map<uint32_t, RecentSource> g_cheated;""")
    code = _replace(code, "now_ms() - c->second > 1500", "now_ms() - c->second.at > 1500")
    code = _replace(code, "now_ms() - ch->second < 300", "now_ms() - ch->second.at < 300")
    code = _replace(code, "g_cheated.erase(c);\n    const bool ok = send_collision(key);",
                    "const auto actor = c->second.actor;\n    g_cheated.erase(c);\n    const bool ok = send_collision(key, actor);")
    code = _replace(code, "bool send_collision(uint32_t enemy) {", "bool send_collision(uint32_t enemy, uint32_t actor) {")
    code = _replace(code, "    auto from = game::actor_world_position(kPuppetPlayer);",
                    "    auto from = game::actor_world_position(actor);")
    start = code.index("void apply_hit(const proto::GameEvent& ev) {")
    end = code.index("\nvoid guest_hits_on_event(", start)
    apply = code[start:end].replace("kPuppetPlayer", "source_player")
    apply = _replace(apply, "    const uint8_t* e = ev.payload.data();", """    const unsigned peer = mesh::current_peer;
    if (peer != mesh::None && (peer == 0 || peer >= mesh::Count)) return;
    auto& origin = g_by_source[peer == mesh::None ? 0 : peer];
    auto& g_last_hit = origin.last_hit;
    auto& g_last_act = origin.last_act;
    const uint32_t source_player = kPuppetPlayer + 16u * puppet_current_slot();
    const uint8_t* e = ev.payload.data();""")
    apply = _replace(apply, "send_collision(enemy)", "send_collision(enemy, source_player)")
    apply = _replace(apply, "g_cheated[enemy] = now_ms();",
                     "g_cheated[enemy] = {now_ms(), peer, source_player};")
    apply = _replace(apply, "aggro_request_target_on_copy(enemy);",
                     "if (puppet_current_slot() == 0) aggro_request_target_on_copy(enemy);")
    return code[:start] + apply + "\n" + _RESET + code[end:]


def apply(root: Path):
    folder = Path(root) / "src/mod/net"
    files = {name: (folder / name).read_text(encoding="utf-8") for name in _SHA}
    for name, code in files.items():
        if sha256(code.encode()).hexdigest() != _SHA[name]:
            raise ValueError(f"Expected unmodified CDMP 2371474f {name}")
    files["player_hits.h"] = _replace(files["player_hits.h"],
                                      "std::vector<proto::GameEvent> hits_take_events();", _HEADER)
    for name, prepare in (("player_hits.cpp", _players), ("guest_hits.cpp", _guests)):
        files[name] = '#include "common/mesh.h"\n' + prepare(files[name])
    for name, code in files.items():
        (folder / name).write_bytes((_NOTICE + code).encode())
