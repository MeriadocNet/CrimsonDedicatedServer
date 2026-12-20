#pragma once

#include <Windows.h>
#include <array>
#include <cstddef>
#include <cstdint>

namespace coop {
#pragma pack(push, 1)
struct HudRow {
    int32_t id{}, ping{-1};
    uint32_t flags{}, scene{};
    float hp{}, maxHp{};
    wchar_t name[21]{};
};

struct HudState {
    uint8_t count{}, selfIndex{0xff}, world{}, flags{};
    std::array<HudRow, 17> rows{};
};
#pragma pack(pop)
static_assert(sizeof(HudRow) == 66 && offsetof(HudState, rows) == 4 && sizeof(HudState) == 1126);

// Construct and destroy on the overlay worker, within Overlay's GDI+ lifetime.
class RosterHud final {
    HWND owner_{}, window_{};
    HDC dc_{};
    HBITMAP dib_{};
    HGDIOBJ previous_{};
    void* pixels_{};
    int width_{}, height_{};
    POINT position_{};
    HudState rendered_{};
    ULONGLONG last_{};
    bool visible_{};

    void Hide();
    void Close();
    void ReleaseBuffer();
    bool Resize(int width, int height);
public:
    RosterHud() = default;
    RosterHud(const RosterHud&) = delete;
    RosterHud& operator=(const RosterHud&) = delete;
    ~RosterHud();
    void Draw(HWND game, const HudState& state);
};
} // namespace coop
