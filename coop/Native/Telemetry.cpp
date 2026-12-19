#include "Telemetry.h"

#include <Windows.h>
#include <DirectXMath.h>
#include <atomic>
#include <cmath>
#include <cstring>
#include <initializer_list>

namespace coop {
namespace {
std::atomic_bool layoutEnabled{false};
}

void SetGameBuild(unsigned build) noexcept {
    // The 4090 hotfix retained all of these 4084 data slots and field offsets.
    layoutEnabled.store(build == 4084 || build == 4090, std::memory_order_release);
}

bool detail::LayoutEnabled() noexcept {
    return layoutEnabled.load(std::memory_order_acquire);
}

#ifndef COOP_NATIVE_TESTS
uintptr_t detail::ImageBase() noexcept {
    return reinterpret_cast<uintptr_t>(GetModuleHandleW(nullptr));
}
#endif

bool detail::ReadLocal(uintptr_t object, size_t offset, void* dest, size_t length) noexcept {
    constexpr uintptr_t limit = 1ULL << 47;
    if (object < 0x10000 || object >= limit || offset >= limit - object ||
        length > limit - object - offset) return false;
    const auto address = object + offset;
    const auto src = reinterpret_cast<const void*>(address);
    MEMORY_BASIC_INFORMATION page{};
    if (!VirtualQuery(src, &page, sizeof(page)) || page.State != MEM_COMMIT ||
        (page.Protect & (PAGE_NOACCESS | PAGE_GUARD)) ||
        length > page.RegionSize - (address - reinterpret_cast<uintptr_t>(page.BaseAddress)))
        return false;
    SIZE_T count{};
    return ReadProcessMemory(GetCurrentProcess(), src, dest, length, &count) && count == length;
}

namespace {
using detail::Read;

// Match the same session, actor and loaded field as world.py. Rebuild the
// complete binding after reading the dynamic data, so a transition invalidates it.
struct Binding {
    uintptr_t net{}, session{}, user{}, actor{}, components{}, transform{}, field{}, level{};
    uint32_t owner{}, scene{};
    uint8_t paused{};
    bool operator==(const Binding&) const = default;
};

bool Bind(uintptr_t base, Binding& b) noexcept {
    uintptr_t tag{}, back{};
    uint32_t key{};
    uint8_t flag{};
    return Read(base, 0x70AAAA8, b.net) && Read(b.net, 0x10A, flag) && flag == 0 &&
           Read(b.net, 0x18, b.session) && Read(b.session, 0, tag) && tag == base + 0x5D1A4E8 &&
           Read(b.session, 0x90, b.user) && Read(b.user, 0, tag) && tag == base + 0x60E2930 &&
           Read(b.user, 0x1F8, back) && back == b.session &&
           Read(b.user, 0xD0, b.actor) && Read(b.actor, 0xA0, back) && back == b.user &&
           Read(b.actor, 0x68, b.components) && Read(b.components, 0x1A0, b.transform) &&
           Read(b.transform, 8, back) && back == b.actor &&
           Read(b.transform, 0x518, back) && back == b.transform &&
           Read(b.transform, 0x528, b.field) && Read(b.field, 0, tag) && tag == base + 0x60E5EE8 &&
           Read(b.field, 0x4A, flag) && flag == 1 &&
           Read(b.user, 0x60, b.owner) && Read(b.field, 0x168, key) && key == b.owner &&
           Read(b.transform, 0x570, flag) && flag == 0 &&
           Read(b.field, 0x2E8, b.scene) && Read(b.transform, 0x520, key) && key == b.scene &&
           Read(b.field, 0x2F0, b.level) && b.level != 0 &&
           Read(b.field, 0x164, b.paused) && b.paused <= 1;
}

struct Point {
    float x, y, z;
    int16_t sectorX, sectorZ;
    DirectX::XMVECTOR Metres() const noexcept {
        return DirectX::XMVectorSet(x + sectorX * 1000.f, y, z + sectorZ * 1000.f, 0);
    }
};

struct Pose {
    DirectX::XMFLOAT4 rotation;
    Point position;
    uint32_t reserved[3];
    DirectX::XMFLOAT3 parentScale;
    DirectX::XMFLOAT4 parentRotation;
    Point parentPosition;
};
static_assert(offsetof(Pose, parentScale) == 0xD0 - 0xA4 && sizeof(Pose) == 0xFC - 0xA4);

bool UnitQuaternion(const DirectX::XMFLOAT4& q) noexcept {
    const float norm = q.x*q.x + q.y*q.y + q.z*q.z + q.w*q.w;
    return norm > 0.98f && norm < 1.02f;
}

// The 4084/4090 transform getter at RVA 0x623A80 composes a sector-local
// position with its parent's scale, rotation and sector position. The
// heading getter at 0x1A53220 combines both rotations in this order.
bool DecodePose(const Pose& p, Sample& out) noexcept {
    using namespace DirectX;
    if (!UnitQuaternion(p.rotation) || !UnitQuaternion(p.parentRotation)) return false;
    for (float s : {p.parentScale.x, p.parentScale.y, p.parentScale.z})
        if (!(s > 0 && s < 1000)) return false;
    const auto parent = XMQuaternionNormalize(XMLoadFloat4(&p.parentRotation));
    const auto local = XMQuaternionNormalize(XMLoadFloat4(&p.rotation));
    const auto scaled = XMVectorMultiply(p.position.Metres(), XMLoadFloat3(&p.parentScale));
    XMFLOAT3 pos, forward;
    XMStoreFloat3(&pos, XMVectorAdd(XMVector3Rotate(scaled, parent), p.parentPosition.Metres()));
    XMStoreFloat3(&forward, XMVector3Rotate(XMVectorSet(0, 0, 1, 0), XMQuaternionMultiply(local, parent)));
    for (float v : {pos.x, pos.y, pos.z})
        if (!std::isfinite(v) || std::fabs(v) > 100000.f) return false;
    if (pos.x == 0 && pos.y == 0 && pos.z == 0) return false;
    out.x = pos.x;
    out.y = pos.y;
    out.z = pos.z;
    out.yaw = std::atan2(forward.x, forward.z);
    return true;
}

// The stat getter (0x1A0F550) indexes a 0x90-byte table at container+0x58.
// Never infer HP from a plausible number alone. Require owner and ID agreement.
void ReadVitals(const Binding& b, Sample& out) noexcept {
    uintptr_t status{}, owner{}, container{}, entries{};
    uint32_t count{};
    if (!Read(b.components, 0x20, status) || !Read(status, 8, owner) || owner != b.actor ||
        !Read(status, 0x18, container) || !Read(container, 0, owner) || owner != status ||
        !Read(container, 0x58, entries) || !Read(container, 0x60, count) ||
        count == 0 || count > 64) return;
    struct Stat { uint64_t id; int64_t current, regen, maximum; };
    for (uint32_t i = 0; i < count; ++i) {
        Stat stat{};
        if (!Read(entries, i * 0x90, stat)) return;
        if (stat.id != 0) continue;
        if (stat.maximum <= 0 || stat.maximum > 1000000000 || stat.current < 0 ||
            stat.current > stat.maximum ||
            !Read(container, 0x58, owner) || owner != entries ||
            !Read(status, 0x18, owner) || owner != container ||
            !Read(b.components, 0x20, owner) || owner != status) return;
        out.hp = static_cast<float>(stat.current) / 1000.f;
        out.maxHp = static_cast<float>(stat.maximum) / 1000.f;
        out.hasVitals = true;
        return;
    }
}

Sample Collect(uintptr_t base) noexcept {
    Binding before, after;
    if (!Bind(base, before)) return {};
    Sample sample;
    sample.inWorld = true;
    sample.scene = before.scene;
    sample.paused = before.paused != 0;
    Pose pose{}, again{};
    if (Read(before.transform, 0xA4, pose) && Read(before.transform, 0xA4, again) &&
        std::memcmp(&pose, &again, sizeof(pose)) == 0 && DecodePose(pose, sample)) {
        // Exclude the temporary parking point used while the level loads.
        if (std::fabs(sample.x) < 5 && std::fabs(sample.z) < 5 &&
            std::fabs(sample.y - 1000.f) < 5) return {};
        sample.hasPosition = true;
    }
    ReadVitals(before, sample);
    return Bind(base, after) && before == after ? sample : Sample{};
}
}

Sample ReadSample() noexcept {
    if (!detail::LayoutEnabled()) return {};
    return Collect(detail::ImageBase());
}
}
