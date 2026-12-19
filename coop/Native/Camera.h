#pragma once

namespace coop {
struct Sample;
struct Camera {
    float pos[3]{}, right[3]{}, up[3]{}, forward[3]{}, p00{}, p11{};
};

// Position is already in world metres, in the same space as Sample.
bool ReadCamera(Camera& out) noexcept;
bool ReadCamera(Camera& out, const Sample& local) noexcept;
}
