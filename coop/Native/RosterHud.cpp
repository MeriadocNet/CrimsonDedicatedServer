#include "RosterHud.h"

#include <objidl.h>
#include <gdiplus.h>
#include <algorithm>
#include <cmath>
#include <cstring>
#include <cwchar>

namespace coop {
namespace {
using namespace Gdiplus;

constexpr float Width = 316, Header = 46, Row = 52, Footer = 42;
constexpr float Height(uint8_t count) { return Header + count * Row + Footer; }
constexpr uint32_t InField = 1, Paused = 2, Positioned = 4, Vitals = 8;
constexpr ARGB Gold = 0xffefca88, Jade = 0xff7ce0c4, Coral = 0xffff9286;
constexpr ARGB White = 0xfff5f4ed, Muted = 0xffb8c6d1;
constexpr const wchar_t* World[] = {
    L"世界未开启", L"世界载入中", L"等待双方入场", L"同步已暂停",
    L"场景不同", L"等待双向确认", L"角色状态已同步", L"同步中断"
};
// The game supplies these local menu states separately from network status.
// A lobby connection alone must never imply an actor has entered the scene.
constexpr const wchar_t* Entry[] = {
    L"", L"等待服务器世界就绪", L"正在确认主菜单按钮", L"已请求，请留意游戏提示", L"正在加载角色与场景",
    L"请手动选择新游戏", L"请手动选择继续", L"校验失败，请退出重启", L"已进场，等待同步"
};

struct Layout {
    int width, height, inset;
    float scale;
};

Layout Fit(int w, int h, UINT dpi, uint8_t count) {
    const float resolution = std::min(w / 1920.f, h / 1080.f);
    const float requested = std::clamp(.65f * resolution + .35f * (dpi / 96.f), .90f, 2.25f);
    const int inset = static_cast<int>(std::round(std::min(requested * 22.f, h * .035f)));
    const float scale = std::min({requested, .41f * w / Width, (h - 2 * inset) / Height(count)});
    return {static_cast<int>(std::ceil(Width * scale)), static_cast<int>(std::ceil(Height(count) * scale)), inset, scale};
}

class Painter {
    Graphics& g;
    Font title{L"Microsoft YaHei UI", 16, FontStyleBold, UnitPixel};
    Font name{L"Microsoft YaHei UI", 15, FontStyleBold, UnitPixel};
    Font detail{L"Microsoft YaHei UI", 12, FontStyleRegular, UnitPixel};
    Font label{L"Microsoft YaHei UI", 12, FontStyleBold, UnitPixel};
    StringFormat format;

    void Text(const wchar_t* text, const Font& font, ARGB color, RectF box,
              StringAlignment align = StringAlignmentNear) {
        SolidBrush brush(color);
        format.SetAlignment(align);
        g.DrawString(text, -1, &font, box, &format, &brush);
    }

    void Bar(ARGB color, float x, float y, float width, float height) {
        SolidBrush fill(color);
        g.FillRectangle(&fill, x, y, width, height);
    }

    void Backdrop(float bottom) {
        // Clipped corners and a narrow brass rule preserve a clear silhouette in bright scenes.
        PointF corners[]{{1,9},{9,1},{Width-9,1},{Width-1,9},{Width-1,bottom-9},
                         {Width-9,bottom-1},{9,bottom-1},{1,bottom-9}};
        LinearGradientBrush base(PointF{0,0}, PointF{Width,bottom}, Color(202,13,25,34), Color(172,7,14,22));
        Pen border(Color(106,206,187,150), 1);
        g.FillPolygon(&base, corners, 8);
        g.DrawPolygon(&border, corners, 8);
        Bar(0xe2f2cd8c, 15, 1, 48, 2);
        Bar(0x36efca88, 15, Header-.5f, Width-30, 1);
        Bar(0x36efca88, 15, bottom-Footer-.5f, Width-30, 1);
    }

    void Heading(uint8_t count) {
        Pen trim(Color(Gold), 1.2f);
        SolidBrush gold(Gold);
        g.DrawEllipse(&trim, 16.f, 15.f, 20.f, 20.f);
        PointF needle[]{{26,10},{32,31},{26,27},{20,31}};
        g.FillPolygon(&gold, needle, 4);
        g.DrawLine(&trim, 26.f, 31.f, 26.f, 39.f);
        Text(L"在线玩家", title, White, {45, 1, 85, Header-1});
        wchar_t value[16]{};
        swprintf_s(value, L"%u 人", static_cast<unsigned>(count));
        Text(value, label, Gold, {124, 2, 64, Header-2});
        Text(L"网络延迟", detail, Muted, {195, 1, 106, Header-1}, StringAlignmentFar);
    }

    void Network(float y, int ping) {
        wchar_t delay[24]{};
        if (ping < 0) wcscpy_s(delay, L"—");
        else swprintf_s(delay, L"%d ms", ping);
        auto color = ping < 0 ? Muted : ping < 80 ? Jade : ping < 180 ? Gold : Coral;
        Text(delay, detail, color, {ping > 9999 ? 167.f : 204.f, y+4, ping > 9999 ? 111.f : 74.f, 25},
             StringAlignmentFar);
        int strength = ping < 0 ? 0 : ping < 80 ? 3 : ping < 180 ? 2 : 1;
        for (int i = 0; i < 3; ++i) {
            float h = 4.f + 4.f * i;
            Bar(i < strength ? color : 0x536b8291, 284.f + 6.f*i, y+22-h, 3, h);
        }
    }

    void Life(float y, const HudRow& row) {
        bool valid = (row.flags & Vitals) && std::isfinite(row.hp) && std::isfinite(row.maxHp) &&
                     row.maxHp > 0 && row.hp >= 0 && row.hp <= row.maxHp;
        wchar_t value[16]{};
        if (valid) {
            const float ratio = row.hp / row.maxHp;
            auto color = ratio < .25f ? Coral : ratio < .5f ? Gold : Jade;
            Bar(0xb8435361, 174, y+36, 80, 5);
            if (ratio > 0) Bar(color, 174, y+36, std::max(1.f, ratio * 80), 5);
            for (int i=1;i<4;++i) Bar(0x78101d25,174.f+i*20.f,y+36,1,5);
            if (ratio > 0 && ratio < .01f) wcscpy_s(value, L"<1%");
            else swprintf_s(value, L"%.0f%%", std::round(100.f * ratio));
        } else {
            for (int i = 0; i < 8; ++i) Bar(0x6c61737e, 174.f+i*10.f, y+39, 6, 1);
            wcscpy_s(value, L"—");
        }
        Text(value, detail, valid ? White : Muted, {255, y+28, 47, 23}, StringAlignmentFar);
    }

    void Player(const HudRow& row, float y, bool self) {
        bool host = row.id == 0;
        const wchar_t* role = host ? (self ? L"主·我" : L"主机") : self ? L"自己" : L"队员";
        const ARGB color = host ? Gold : self ? Jade : Muted;
        if (self) {
            LinearGradientBrush band(PointF{1,y}, PointF{Width-1,y}, Color(47,76,210,174), Color(0,76,210,174));
            g.FillRectangle(&band, 2.f, y+1, Width-4, Row-2);
            Bar(Jade, 2, y+7, 2, Row-14);
        }
        Bar((color & 0xffffff) | 0x26000000, 16, y+7, 39, 20);
        Text(role, label, color, {15, y+6, 41, 21}, StringAlignmentCenter);
        // A full non-terminated wire name must not extend into the following row.
        wchar_t safe[21]{};
        std::memcpy(safe, row.name, 20 * sizeof(wchar_t));
        Text(safe[0] ? safe : L"未命名", name, White, {61, y+3, row.ping > 9999 ? 104.f : 141.f, 26});
        Network(y, row.ping);
        wchar_t field[48]{};
        if (!(row.flags & InField)) wcscpy_s(field, L"未进场");
        else {
            const wchar_t* status = row.flags & Paused ? L"暂停" : row.flags & Positioned ? L"" : L"定位中";
            const wchar_t* gap = !*status ? L"" : row.scene < 10000000 ? L"  ·  " : L" ";
            swprintf_s(field, L"%s%s场景 %u", status, gap, row.scene);
        }
        Text(field, detail, row.flags & Paused ? Gold : Muted, {14, y+28, 156, 23});
        Life(y, row);
    }

    void Sync(uint8_t world, unsigned entry, float y) {
        const bool entering = entry && entry < std::size(Entry) && world != 6;
        const ARGB color = entering ? (entry >= 5 && entry <= 7 ? Coral : Gold) :
            world == 6 ? Jade : world == 7 ? Coral : world == 0 ? Muted : Gold;
        SolidBrush halo((color & 0xffffff) | 0x33000000), dot(color);
        g.FillEllipse(&halo, 16.f, y+15, 13.f, 13.f);
        g.FillEllipse(&dot, 19.f, y+18, 7.f, 7.f);
        Text(entering ? Entry[entry] : World[world], label, color, {35, y, 190, Footer-2});
        Bar(0x3596b3c8, 232, y+11, 30, 21);
        Text(L"F8", label, White, {232, y+11, 30, 21}, StringAlignmentCenter);
        Text(L"面板", detail, Muted, {266, y, 36, Footer-2}, StringAlignmentFar);
    }
public:
    explicit Painter(Graphics& canvas) : g(canvas) {
        format.SetLineAlignment(StringAlignmentCenter);
        format.SetTrimming(StringTrimmingEllipsisCharacter);
        format.SetFormatFlags(StringFormatFlagsNoWrap);
    }

    void Paint(const HudState& state, float scale) {
        g.Clear(Color(0,0,0,0));
        g.SetPageUnit(UnitPixel);
        g.SetSmoothingMode(SmoothingModeAntiAlias);
        g.SetTextRenderingHint(TextRenderingHintAntiAliasGridFit);
        g.ScaleTransform(scale, scale);
        Backdrop(Height(state.count));
        Heading(state.count);
        for (int i = 0; i < state.count; ++i) {
            float y = Header + i * Row;
            if (i) Bar(0x2aa9bbcc, 16, y-.5f, Width-32, 1);
            Player(state.rows[i], y, state.selfIndex == i);
        }
        Sync(state.world, state.flags>>4, Header + state.count * Row);
    }
};
} // namespace

void RosterHud::Hide() {
    if (visible_ && window_ && GetWindow(window_, GW_OWNER) == owner_) ShowWindow(window_, SW_HIDE);
    visible_ = false;
}

void RosterHud::Close() {
    if (window_ && GetWindow(window_, GW_OWNER) == owner_) DestroyWindow(window_);
    window_ = owner_ = nullptr;
    visible_ = false;
}

RosterHud::~RosterHud() {
    Close();
    ReleaseBuffer();
}

void RosterHud::ReleaseBuffer() {
    if (dc_ && previous_) SelectObject(dc_, previous_);
    if (dib_) DeleteObject(dib_);
    if (dc_) DeleteDC(dc_);
    dc_ = nullptr;
    previous_ = nullptr;
    dib_ = nullptr;
    pixels_ = nullptr;
    width_ = height_ = 0;
}

bool RosterHud::Resize(int width, int height) {
    if (width == width_ && height == height_) return true;
    ReleaseBuffer();
    BITMAPINFO info{};
    auto& header = info.bmiHeader;
    header.biSize = sizeof(header);
    header.biWidth = width;
    header.biHeight = -height;
    header.biPlanes = 1;
    header.biBitCount = 32;
    header.biCompression = BI_RGB;
    dc_ = CreateCompatibleDC(nullptr);
    if (dc_) dib_ = CreateDIBSection(dc_, &info, DIB_RGB_COLORS, &pixels_, nullptr, 0);
    if (dib_) previous_ = SelectObject(dc_, dib_);
    if (!previous_ || !pixels_) {
        ReleaseBuffer();
        return false;
    }
    width_ = width;
    height_ = height;
    return true;
}

void RosterHud::Draw(HWND game, const HudState& state) {
    RECT client{};
    POINT at{};
    DWORD pid{};
    if (!(state.flags & 1) || !state.count || state.count > state.rows.size() || state.world >= std::size(World) ||
        !game || game != GetForegroundWindow() || !IsWindowVisible(game) || IsIconic(game) ||
        !GetWindowThreadProcessId(game, &pid) || pid != GetCurrentProcessId() || !GetClientRect(game, &client) ||
        client.right < 480 || client.bottom < 320 || !ClientToScreen(game, &at)) {
        Hide();
        return;
    }
    if (owner_ != game || !window_ || GetWindow(window_, GW_OWNER) != game) {
        Close();
        window_ = CreateWindowExW(WS_EX_LAYERED | WS_EX_NOACTIVATE | WS_EX_TRANSPARENT | WS_EX_TOOLWINDOW,
            L"STATIC", L"", WS_POPUP, 0, 0, 0, 0, game, nullptr, GetModuleHandleW(nullptr), nullptr);
        if (!window_) return;
        owner_ = game;
    }
    const auto layout = Fit(client.right, client.bottom, GetDpiForWindow(game), state.count);
    at.x += client.right - layout.inset - layout.width;
    at.y += (client.bottom - layout.height) / 2;
    const auto now = GetTickCount64();
    if (visible_ && width_ == layout.width && height_ == layout.height) {
        if (at.x != position_.x || at.y != position_.y) {
            if (SetWindowPos(window_, nullptr, at.x, at.y, 0, 0, SWP_NOZORDER | SWP_NOACTIVATE | SWP_NOSIZE))
                position_ = at;
        }
        // The game can present hundreds of frames between meaningful roster changes.
        if (now - last_ < 100 || std::memcmp(&state, &rendered_, 4 + state.count * sizeof(HudRow)) == 0)
            return;
    }
    if (!Resize(layout.width, layout.height)) { Hide(); return; }
    {
        Bitmap texture(width_, height_, width_ * 4, PixelFormat32bppPARGB, static_cast<BYTE*>(pixels_));
        Graphics graphics(&texture);
        if (graphics.GetLastStatus() != Ok) { Hide(); return; }
        Painter(graphics).Paint(state, layout.scale);
    }
    SIZE size{width_, height_};
    POINT source{};
    BLENDFUNCTION blend{AC_SRC_OVER, 0, 255, AC_SRC_ALPHA};
    if (GetForegroundWindow() != game ||
        !UpdateLayeredWindow(window_, nullptr, &at, &size, dc_, &source, 0, &blend, ULW_ALPHA)) {
        Hide();
        return;
    }
    if (!visible_) ShowWindow(window_, SW_SHOWNOACTIVATE);
    visible_ = true;
    rendered_ = state;
    position_ = at;
    last_ = now;
}
} // namespace coop
