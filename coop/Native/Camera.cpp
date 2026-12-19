#include "Camera.h"
#include "Telemetry.h"

#include <Windows.h>
#include <DirectXMath.h>
#include <cmath>
#include <cstring>

namespace coop {
namespace {
using namespace DirectX;
using detail::Read;

// 4084 constructor at 0x404023A, block allocation at 0x404090F and
// renderer publication at 0x40415E3. All three sites moved by +0x20
// in 4090, while the three data RVAs below and field offsets stayed put.
constexpr uintptr_t rendererSlot = 0x6FC1B70;
constexpr uintptr_t rendererType = 0x62DF598;
constexpr uintptr_t worldOrigin = 0x7096030;

struct ViewData {
    XMFLOAT3 position;
    float pad;
    XMFLOAT3 direction;
};

void Store(float (&out)[3], FXMVECTOR v) noexcept {
    out[0] = XMVectorGetX(v);
    out[1] = XMVectorGetY(v);
    out[2] = XMVectorGetZ(v);
}

float Dot(FXMVECTOR a, FXMVECTOR b) noexcept {
    return XMVectorGetX(XMVector3Dot(a, b));
}

bool IsAxis(FXMVECTOR v) noexcept {
    return std::fabs(Dot(v, v) - 1.f) < 0.05f;
}

// 4084 copies the view from renderer+0x48 (RVA 0x4049423) and separately
// emits +0x50/+0x60/+0x70 as forward (0x4048F4C). This fixes the layout
// to *columns*, even when a symmetric rotation makes both axes plausible.
bool Matches(const XMMATRIX& frame, FXMVECTOR look) noexcept {
    const auto& axes = frame.r;
    if (!IsAxis(axes[0]) || !IsAxis(axes[1]) || !IsAxis(axes[2]) ||
        std::fabs(Dot(axes[0], axes[1])) > 0.03f ||
        std::fabs(Dot(axes[0], axes[2])) > 0.03f ||
        std::fabs(Dot(axes[1], axes[2])) > 0.03f) return false;
    return Dot(XMVector3Normalize(axes[2]), look) > 0.999f;
}

bool Capture(uintptr_t base, Camera& out, const Sample& local) noexcept {
    out = {};
    if (!local.inWorld || !local.hasPosition) return false;
    uintptr_t renderer{}, type{}, block{}, check{};
    float projection[6]{};
    XMFLOAT3 origin{}, endOrigin{};
    XMFLOAT4X4 view{};
    ViewData data{};
    if (!Read(base, rendererSlot, renderer) || !Read(renderer, 0, type) || type != base + rendererType ||
        !Read(renderer, 0x430, block) ||
        !Read(base, worldOrigin, origin) || !Read(block, 0x80, data) ||
        !Read(block, 0x3E0, view) || !Read(block, 0x4E0, projection) ||
        !Read(base, worldOrigin, endOrigin) || std::memcmp(&origin, &endOrigin, sizeof(origin)) != 0 ||
        !Read(renderer, 0x430, check) || check != block ||
        !Read(base, rendererSlot, check) || check != renderer) return false;
    if (!(projection[0] > 0 && projection[0] < 100 &&
          projection[5] > 0 && projection[5] < 100)) return false;

    const auto raw = XMLoadFloat3(&data.direction);
    if (!IsAxis(raw)) return false;
    const auto look = XMVector3Normalize(raw);
    const auto frame = XMMatrixTranspose(XMLoadFloat4x4(&view));
    if (!Matches(frame, look)) return false;

    // Determine whether the renderer has already applied the chunk origin.
    // A camera nowhere near our bound actor may still belong to a cutscene.
    const auto actor = XMVectorSet(local.x, local.y, local.z, 0);
    const auto absolute = XMLoadFloat3(&data.position);
    const auto rebased = XMVectorAdd(absolute, XMLoadFloat3(&origin));
    const auto distanceSquared = [&](FXMVECTOR position) {
        const auto v = XMVectorSubtract(position, actor);
        return Dot(v, v);
    };
    const auto eye = distanceSquared(rebased) < distanceSquared(absolute) ? rebased : absolute;
    if (!(distanceSquared(eye) <= 250.f * 250.f)) return false;
    Store(out.pos, eye);
    Store(out.right, XMVector3Normalize(frame.r[0]));
    Store(out.up, XMVector3Normalize(frame.r[1]));
    Store(out.forward, look);
    out.p00 = projection[0];
    out.p11 = projection[5];
    return true;
}
}

bool ReadCamera(Camera& out, const Sample& local) noexcept {
    if (!detail::LayoutEnabled()) {
        out = {};
        return false;
    }
    return Capture(detail::ImageBase(), out, local);
}

bool ReadCamera(Camera& out) noexcept {
    return ReadCamera(out, ReadSample());
}
}
