#pragma once
#include "Camera.h"
#include "Telemetry.h"
#include <Windows.h>
#include <array>

namespace coop {
#pragma pack(push,1)
struct Input {
    uint8_t version = 2, supported = 0, flags = 0, zero = 0;
    uint32_t scene = 0;
    float x{},y{},z{},yaw{},hp{},maxHp{};
    uint32_t keys{};
};
struct Peer {
    int id;
    uint32_t scene;
    float x,y,z,yaw,life;
    uint32_t paused;
    wchar_t name[21];
};
struct Point { uint32_t scene; float x,y,z; };
struct Frame {
    uint8_t version{},count{},marked{},reserved{};
    std::array<Peer,16> peers{};
};
#pragma pack(pop)
static_assert(sizeof(Input)==36 && sizeof(Peer)==74 && sizeof(Point)==16 && offsetof(Frame,peers)==4);

class Overlay {
    struct Tile {
        HWND window{};
        int owner{};
        float x{},y{},z{},phase{};
        ULONGLONG last{};
    };
    std::array<Tile,17> tiles{};
    ULONG_PTR token{};
    void Paint(Tile&,const Camera&,const Sample&,const Peer&,int,int,int,int);
public:
    Overlay();
    ~Overlay();
    void Draw(HWND game, const Sample&,const Frame&,const Point&);
};
}
