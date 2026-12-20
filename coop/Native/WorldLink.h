#pragma once

#include "Telemetry.h"
#include <array>

namespace coop {
struct WorldLinkState {
    // Off, waiting, loading, paused, different scene, one way, confirmed, lost.
    uint8_t status{};
    int32_t ping{-1};
    Sample peer{}, local{};
    uint64_t epoch{}, peerEpoch{}, confirmedUntil{};
};

struct WorldLinks {
    bool multiple{};
    std::array<WorldLinkState,16> slots{};
};

// Process-lifetime ASI. Call once after selecting a supported 4090 layout.
void StartWorldLink(bool host) noexcept;
WorldLinkState ReadWorldLink() noexcept;
WorldLinks ReadWorldLinks() noexcept;
}

#if defined(COOP_WORLDLINK_IMPL) || defined(COOP_WORLDLINK_TESTS)
namespace coop::link {
constexpr uint64_t Lifetime = 1500;

// Protocol v1, Windows x64 little endian. Explicit fields only, never raw
// Sample objects, host addresses, names or game packets.
struct Frame {
    uint64_t epoch{}, sequence{}, echoEpoch{}, echo{};
    uint32_t magic{0x314c5743}; // CWL1
    uint16_t build{4090};
    uint8_t role{}, flags{};
    uint32_t scene{};
    float x{}, y{}, z{}, yaw{}, hp{}, maxHp{};
    uint32_t reserved{};
};
static_assert(sizeof(Frame) == 72 && offsetof(Frame, scene) == 40 && offsetof(Frame, reserved) == 68);

class Session {
    struct Stamp { uint64_t sequence{}, time{}; };
    std::array<Stamp, 64> sent_{};
    uint64_t epoch_{}, sequence_{}, peerEpoch_{}, peerSequence_{}, receivedAt_{};
    uint64_t minimumEcho_{}, lastEcho_{}, echoedAt_{};
    int32_t ping_{-1};
    uint8_t role_{};
    bool connected_{}, interrupted_{}, received_{}, hideHost_{}, hiddenPeer_{};
    Sample sending_{}, local_{}, peer_{};
    void Reset() noexcept;
public:
    Session() noexcept = default;
    Session(bool host, uint64_t seed, bool hideHost=false) noexcept :
        epoch_(seed), role_(host ? 1 : 2), hideHost_(host && hideHost) {}
    void Update(bool connected, bool changed, Sample local) noexcept;
    Frame Prepare() const noexcept;
    void Sent(const Frame& frame, uint64_t now) noexcept;
    void Receive(const void* bytes, size_t size, uint64_t now) noexcept;
    WorldLinkState State(uint64_t now) const noexcept;
};

// Only the worker touches the sessions. The transport labels the originating
// slot, never the remote bytes. A replacement invalidates just that session.
using Exchange = int (*)(unsigned, uint64_t*, const void*, void*, unsigned);
class MultiLink {
    struct Slot { Session session; uint64_t generation{}; };
    std::array<Slot,16> slots_{};
    bool host_{};
public:
    MultiLink(bool host, uint64_t seed, bool hideHost) noexcept;
    bool Step(Exchange exchange, Sample local, uint64_t now, WorldLinks& result) noexcept;
};
}
#endif
