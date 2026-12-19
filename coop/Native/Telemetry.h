#pragma once

#include <cstddef>
#include <cstdint>

namespace coop {
struct Sample {
    bool inWorld = false, paused = false, hasPosition = false, hasVitals = false;
    uint32_t scene = 0;
    // World metres, Y up. Yaw is in radians from +Z towards +X.
    float x = 0, y = 0, z = 0, yaw = 0, hp = 0, maxHp = 0;
};

// Call only after the ASI has checked the executable's SHA-256. Unset or
// unknown builds cannot sample either the player or the camera.
void SetGameBuild(unsigned build) noexcept;
Sample ReadSample() noexcept;

namespace detail {
bool LayoutEnabled() noexcept;
uintptr_t ImageBase() noexcept;
// Reads only from the current process. A disappearing object is a missed frame.
bool ReadLocal(uintptr_t object, size_t offset, void* dest, size_t length) noexcept;
template <typename T>
bool Read(uintptr_t object, size_t offset, T& value) noexcept {
    return ReadLocal(object, offset, &value, sizeof(value));
}
}
}
