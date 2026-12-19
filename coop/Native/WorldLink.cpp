#define COOP_WORLDLINK_IMPL
#include "WorldLink.h"

#include <cmath>
#include <cstring>
#include <algorithm>

namespace coop::link {
namespace {
bool Fresh(uint64_t now, uint64_t at) noexcept {
    return now >= at && now - at < Lifetime;
}

bool Valid(const Sample& sample) noexcept {
    if (!sample.inWorld && (sample.scene || sample.paused || sample.hasPosition || sample.hasVitals))
        return false;
    const bool pose = sample.hasPosition ?
        std::abs(sample.x) <= 100000 && std::abs(sample.y) <= 100000 &&
        std::abs(sample.z) <= 100000 && std::abs(sample.yaw) <= 3.143f :
        sample.x == 0 && sample.y == 0 && sample.z == 0 && sample.yaw == 0;
    return pose && (sample.hasVitals ?
        sample.maxHp > 0 && sample.maxHp <= 1000000 && sample.hp >= 0 && sample.hp <= sample.maxHp :
        sample.hp == 0 && sample.maxHp == 0);
}

Sample Decode(const Frame& f) noexcept {
    return {bool(f.flags & 1), bool(f.flags & 2), bool(f.flags & 4), bool(f.flags & 8),
            f.scene, f.x, f.y, f.z, f.yaw, f.hp, f.maxHp};
}
}

void Session::Reset() noexcept {
    if (++epoch_ == 0) ++epoch_;
    sequence_ = peerEpoch_ = peerSequence_ = lastEcho_ = 0;
    minimumEcho_ = 1;
    sent_ = {};
    received_ = hiddenPeer_ = false;
    local_ = peer_ = {};
    ping_ = -1;
}

void Session::Update(bool connected, bool changed, Sample local) noexcept {
    if (!connected || !Valid(local)) local = {};
    if (connected_ != connected || changed || sending_.inWorld != local.inWorld ||
        sending_.scene != local.scene) {
        if (connected_) interrupted_ = !connected;
        if (connected) interrupted_ = false;
        Reset();
    }
    connected_ = connected;
    sending_ = local;
}

Frame Session::Prepare() const noexcept {
    const auto& p = sending_;
    Frame f;
    f.epoch = epoch_;
    f.sequence = sequence_ + 1;
    f.echoEpoch = peerEpoch_;
    f.echo = peerSequence_;
    f.role = role_;
    f.flags = static_cast<uint8_t>((p.inWorld ? 1 : 0) | (p.paused ? 2 : 0) |
                                   (p.hasPosition ? 4 : 0) | (p.hasVitals ? 8 : 0));
    f.scene = p.scene;
    // Dedicated hosts disclose only scene, pause and whether a real pose
    // was available. Never publish the server character's transform or HP.
    if (hideHost_) {
        f.flags = static_cast<uint8_t>((f.flags & 3) | (p.hasPosition ? 16 : 0));
        return f;
    }
    f.x = p.x; f.y = p.y; f.z = p.z; f.yaw = p.yaw;
    f.hp = p.hp; f.maxHp = p.maxHp;
    return f;
}

void Session::Sent(const Frame& frame, uint64_t now) noexcept {
    if (!connected_ || frame.epoch != epoch_ || frame.sequence != sequence_ + 1) return;
    sequence_ = frame.sequence;
    sent_[sequence_ % sent_.size()] = {sequence_, now};
    local_ = hideHost_ ? sending_ : Decode(frame);
}

void Session::Receive(const void* bytes, size_t size, uint64_t now) noexcept {
    if (!connected_ || !bytes || size != sizeof(Frame)) return;
    Frame f;
    std::memcpy(&f, bytes, sizeof(f));
    // Reject an echo addressed to our previous connection before accepting
    // *any* peer metadata. The replacement process may start at a lower epoch.
    const bool hidden = (f.flags & 16) != 0;
    if (f.magic != Frame{}.magic || f.build != 4090 || f.reserved || f.flags > 31 ||
        (hidden && (f.role != 1 || (f.flags & 13) != 1)) ||
        f.role != 3 - role_ || !f.epoch || !f.sequence || bool(f.echoEpoch) != bool(f.echo) ||
        (f.echoEpoch && f.echoEpoch != epoch_) || f.echo > sequence_ ||
        (f.epoch < peerEpoch_ && Fresh(now, receivedAt_)) ||
        (f.epoch == peerEpoch_ && f.sequence <= peerSequence_)) return;
    const Sample peer = Decode(f);
    if (!Valid(peer)) return;

    if (f.epoch != peerEpoch_) {
        // A replacement binding must echo a frame newer than the old peer.
        if (peerEpoch_) minimumEcho_ = sequence_ + 1;
        lastEcho_ = 0;
        received_ = false;
        peer_ = {};
        peerEpoch_ = f.epoch;
    }
    peerSequence_ = f.sequence;
    received_ = true;
    hiddenPeer_ = hidden;
    peer_ = peer;
    receivedAt_ = now;
    if (f.echo < minimumEcho_ || f.echo <= lastEcho_) return;
    const Stamp& stamp = sent_[f.echo % sent_.size()];
    if (stamp.sequence != f.echo || !Fresh(now, stamp.time)) return;
    lastEcho_ = f.echo;
    echoedAt_ = now;
    ping_ = static_cast<int32_t>(now - stamp.time);
}

WorldLinkState Session::State(uint64_t now) const noexcept {
    WorldLinkState result;
    result.status = interrupted_ ? 7 : 1;
    if (!connected_) return result;
    result.epoch = epoch_;
    if (sequence_ && !Fresh(now, sent_[sequence_ % sent_.size()].time)) {
        result.status = 7;
        return result;
    }
    result.local = local_;
    if (!received_) {
        if (!sending_.inWorld) result.status = 2;
        return result;
    }
    if (!Fresh(now, receivedAt_)) {
        result.status = 7;
        return result;
    }
    result.peer = peer_;
    result.peerEpoch = peerEpoch_;
    if (lastEcho_ && Fresh(now, echoedAt_)) result.ping = ping_;
    if (!local_.inWorld || !peer_.inWorld) result.status = 2;
    else if (local_.paused || peer_.paused) result.status = 3;
    else if (local_.scene != peer_.scene) result.status = 4;
    else if (!local_.hasPosition || (!hiddenPeer_ && !peer_.hasPosition)) result.status = 2;
    else result.status = result.ping >= 0 ? 6 : 5;
    if (result.status == 6)
        result.confirmedUntil = Lifetime + std::min({receivedAt_, echoedAt_, sent_[sequence_ % sent_.size()].time});
    return result;
}

MultiLink::MultiLink(bool host, uint64_t seed, bool hideHost) noexcept : host_(host) {
    // Separate echo spaces even if all eight links come up in the same tick.
    for (size_t i = 0; i < slots_.size(); ++i)
        slots_[i].session = Session(host, seed + 0x9e3779b97f4a7c15ULL * (i + 1), hideHost);
}

bool MultiLink::Step(Exchange exchange, Sample local, uint64_t now, WorldLinks& result) noexcept {
    result = {};
    for (unsigned i = 0; i < (host_ ? slots_.size() : 1u); ++i) {
        auto& [session, generation] = slots_[i];
        session.Update(generation != 0, false, local);
        const auto tx = session.Prepare();
        Frame rx{};
        const auto previous = generation;
        const int flags = exchange(host_ ? i + 1 : 0, &generation, previous ? &tx : nullptr, &rx, sizeof(tx));
        if (flags < 0) {
            for (auto& slot : slots_) {
                slot.generation = 0;
                slot.session.Update(false, false, {});
            }
            result = {};
            return false; // upstream two-player transport
        }
        if (generation != previous) {
            session.Update(generation != 0, true, local);
        } else if (generation) {
            // The mailbox contains a frame from before this exchange.
            if (flags & 2) session.Receive(&rx, sizeof(rx), now);
            if (flags & 1) session.Sent(tx, now);
        }
        result.slots[i] = session.State(now);
    }
    result.multiple = true;
    return true;
}
}

#ifndef COOP_WORLDLINK_TESTS
#include "cdmp_plugin.h"
#include <bcrypt.h>
#include <atomic>

namespace coop {
namespace {
constexpr char Channel[] = "CrimsonCoop.World.1";
constexpr DWORD Interval = 50;
std::atomic_bool started{};
std::atomic<uint64_t> change{};
SRWLOCK guard = SRWLOCK_INIT;
link::Session session(false, 0);
uint64_t observed{};
WorldLinks published{};
uint64_t publishedAt{};

// CDMP calls these on its network thread. Never wait for our worker or
// access the game here. If a sample collides with a short update, drop it.
void Event(int event, void*) noexcept {
    if (event >= CDMP_EVENT_CONNECTED && event <= CDMP_EVENT_WORLD_LEFT)
        change.fetch_add(1, std::memory_order_release);
}

void Message(const char*, const unsigned char* bytes, unsigned int size, void*) noexcept {
    if (!TryAcquireSRWLockExclusive(&guard)) return;
    if (observed == change.load(std::memory_order_acquire))
        session.Receive(bytes, size, GetTickCount64());
    ReleaseSRWLockExclusive(&guard);
}

DWORD WINAPI RunLink(void* role) {
    const bool host = role != nullptr;
    uint64_t seed{};
    if (!BCRYPT_SUCCESS(BCryptGenRandom(nullptr, reinterpret_cast<PUCHAR>(&seed),
                                       sizeof(seed), BCRYPT_USE_SYSTEM_PREFERRED_RNG))) return 1;
    AcquireSRWLockExclusive(&guard);
    wchar_t hidden[2]{};
    const bool dedicated = host && GetEnvironmentVariableW(L"CRIMSON_HIDE_HOST", hidden, 2) == 1
                           && hidden[0] == L'1';
    session = link::Session(host, seed, dedicated);
    ReleaseSRWLockExclusive(&guard);
    cdmp_api api{};
    link::Exchange exchange{};
    for (;;) {
        const auto mod = GetModuleHandleW(L"cdmp.asi");
        if (mod) *(FARPROC*)&exchange = GetProcAddress(mod,"cdmp_world_exchange");
        if (exchange || (cdmp_load(&api) && api.api_version() == CDMP_PLUGIN_API_VERSION)) break;
        Sleep(500);
    }
    link::MultiLink links(host, seed, dedicated);
    bool legacyReady = false;
    for (;;) {
        if (exchange) {
            WorldLinks batch;
            const auto local = ReadSample();
            const auto now = GetTickCount64();
            const bool active = links.Step(exchange, local, now, batch);
            AcquireSRWLockExclusive(&guard);
            if (active && !published.multiple) session.Update(false, false, {});
            published = batch;
            publishedAt = now;
            ReleaseSRWLockExclusive(&guard);
            if (active) { Sleep(Interval); continue; }
        }
        if (!legacyReady) {
            if (cdmp_load(&api) && api.api_version() == CDMP_PLUGIN_API_VERSION &&
                api.register_channel(Channel, Message, nullptr) == CDMP_OK) {
                legacyReady = api.add_event_listener(Event, nullptr) == CDMP_OK;
                if (!legacyReady) api.unregister_channel(Channel);
            }
            if (!legacyReady) { Sleep(500); continue; }
        }
        const uint64_t version = change.load(std::memory_order_acquire);
        const bool connected = api.is_connected() && bool(api.is_host()) == host;
        const Sample local = connected && api.in_world() ? ReadSample() : Sample{};
        AcquireSRWLockExclusive(&guard);
        session.Update(connected, observed != version, local);
        observed = version;
        const auto frame = session.Prepare();
        ReleaseSRWLockExclusive(&guard);
        if (connected && version == change.load(std::memory_order_acquire)) {
            const auto now = GetTickCount64();
            const int result = api.send(Channel, &frame, sizeof(frame));
            AcquireSRWLockExclusive(&guard);
            if (result == CDMP_OK) session.Sent(frame, now);
            else if (result == CDMP_ERR_NOT_CONNECTED) session.Update(false, false, {});
            ReleaseSRWLockExclusive(&guard);
        }
        Sleep(Interval);
    }
}
}

void StartWorldLink(bool host) noexcept {
    if (started.exchange(true)) return;
    HANDLE thread = CreateThread(nullptr, 0, RunLink, host ? &session : nullptr, 0, nullptr);
    if (thread) CloseHandle(thread);
    else started = false;
}

WorldLinks ReadWorldLinks() noexcept {
    if (!started) return {};
    AcquireSRWLockShared(&guard);
    const auto now = GetTickCount64();
    auto state = published;
    if (!state.multiple)
        state.slots[0] = observed == change.load(std::memory_order_acquire) ?
            session.State(now) : WorldLinkState{7};
    else for (auto& slot : state.slots)
        if (now - publishedAt >= 500 || (slot.status == 6 && now >= slot.confirmedUntil))
            slot = WorldLinkState{7};
    ReleaseSRWLockShared(&guard);
    return state;
}

WorldLinkState ReadWorldLink() noexcept { return ReadWorldLinks().slots[0]; }
}
#endif
