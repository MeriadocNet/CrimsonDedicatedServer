// Separate console test target. No ASI, game files, process discovery or network.
#ifndef COOP_NATIVE_TESTS
#error Compile this file only in the CoopNativeTests target.
#endif

#include "Camera.h"
#include "CampStock.h"
#include "Telemetry.h"
#include <Windows.h>
#include <cmath>
#include <cstdio>
#include <cstdlib>
#include <cstring>
#include <limits>

namespace {
using namespace coop;

void Check(bool ok, int line) {
    if (!ok) {
        std::fprintf(stderr, "Native test failed at line %d\n", line);
        std::exit(EXIT_FAILURE);
    }
}
#define CHECK(expr) Check((expr), __LINE__)

uintptr_t image{};
constexpr size_t imageSize = 0x7100000;
constexpr uintptr_t netSlot = 0x70AAAA8, cameraSlot = 0x6FC1B70, origin = 0x7096030;
constexpr uintptr_t net = 0x1000, session = 0x2000, user = 0x3000, actor = 0x4000;
constexpr uintptr_t components = 0x5000, pose = 0x6000, field = 0x7000, status = 0x8000;
constexpr uintptr_t table = 0x9000, entries = 0xA000, renderer = 0xB000, block = 0xC000;

struct Vec { float x, y, z; };
struct Quat { float x, y, z, w; };
struct Sector { int16_t x, z; };

template <typename T>
void Set(uintptr_t rva, const T& value) {
    CHECK(rva < imageSize - sizeof(value));
    std::memcpy(reinterpret_cast<void*>(image + rva), &value, sizeof(value));
}

void BindActor() {
    CHECK(!ReadSample().inWorld);
    Set(netSlot, image + net);
    Set(net + 0x18, image + session);
    Set(session, image + 0x5D1A4E8);
    CHECK(!ReadSample().inWorld);
    Set(session + 0x90, image + user);
    Set(user, image + 0x60E2930);
    Set(user + 0x1F8, image + session);
    Set(user + 0xD0, image + actor);
    Set(user + 0x60, 123);
    Set(actor + 0xA0, image + user);
    Set(actor + 0x68, image + components);
    Set(components + 0x1A0, image + pose);
    Set(pose + 8, image + actor);
    Set(pose + 0x518, image + pose);
    Set(pose + 0x528, image + field);
    Set(pose + 0x520, 42);
    Set(field, image + 0x60E5EE8);
    Set(field + 0x4A, uint8_t{1});
    Set(field + 0x168, 123);
    Set(field + 0x2E8, 42);
    Set(field + 0x2F0, image + field);
    const Sample s = ReadSample();
    CHECK(s.inWorld && !s.paused && !s.hasPosition && !s.hasVitals && s.scene == 42);
    Set(field + 0x164, uint8_t{1});
    CHECK(ReadSample().paused);
    Set(field + 0x164, uint8_t{0});
    Set(field + 0x2E8, 1);
    CHECK(!ReadSample().inWorld);
    Set(field + 0x2E8, 42);
    Set(pose + 0x570, uint8_t{1});
    CHECK(!ReadSample().inWorld);
    Set(pose + 0x570, uint8_t{0});
    Set(field + 0x168, 124);
    CHECK(!ReadSample().inWorld);
    Set(field + 0x168, 123);
    Set(user + 0xD0, image + 0x11000); // Reserved but not committed.
    CHECK(!ReadSample().inWorld);
    Set(user + 0xD0, image + actor);
}

void TestHealth() {
    Set(components + 0x20, image + status);
    Set(status + 8, image + actor);
    Set(status + 0x18, image + table);
    Set(table, image + status);
    Set(table + 0x58, image + entries);
    Set(table + 0x60, 2);
    Set(entries, 25);
    Set(entries + 0x98, 150150LL);
    Set(entries + 0xA8, 300000LL);
    Sample s = ReadSample();
    CHECK(s.hasVitals && s.hp == 150.15f && s.maxHp == 300.f);
    Set(entries + 0x98, 500000LL);
    CHECK(!ReadSample().hasVitals);
    Set(entries + 0x98, 0LL);
    s = ReadSample();
    CHECK(s.hasVitals && s.hp == 0.f);
    Set(table + 0x60, 65);
    CHECK(!ReadSample().hasVitals);
    Set(table + 0x60, 2);
}

void TestTransforms() {
    Set(pose + 0xA4, Quat{0, 0, 0, 1});
    Set(pose + 0xB4, Vec{10, 20, 30});
    Set(pose + 0xC0, Sector{-8, 6});
    Set(pose + 0xD0, Vec{1, 1, 1});
    Set(pose + 0xDC, Quat{0, 0, 0, 1});
    Sample s = ReadSample();
    CHECK(s.hasPosition && s.x == -7990 && s.y == 20 && s.z == 6030 && s.yaw == 0);
    Set(pose + 0xC0, Sector{0, 0});
    Set(pose + 0xB4, Vec{0, 1000, 0});
    CHECK(!ReadSample().inWorld);
    Set(pose + 0xB4, Vec{0, 0, 10});
    Set(pose + 0xDC, Quat{0, 0.7071068f, 0, 0.7071068f});
    Set(pose + 0xEC, Vec{10, 20, 30});
    Set(pose + 0xF8, Sector{1, -5});
    s = ReadSample();
    CHECK(s.hasPosition && std::fabs(s.x - 1020) < 0.001f && s.y == 20 &&
          std::fabs(s.z + 4970) < 0.001f && std::fabs(s.yaw - 1.5707963f) < 0.001f);
    Set(pose + 0xB4, std::numeric_limits<float>::quiet_NaN());
    CHECK(!ReadSample().hasPosition);
    Set(pose + 0xB4, 0.f);
}

void TestCamera() {
    Camera camera{};
    CHECK(!ReadCamera(camera));
    Set(cameraSlot, image + renderer);
    Set(renderer, image + 0x62DF598);
    Set(renderer + 0x430, image + block);
    Set(block + 0x4E0, 0.9f);
    Set(block + 0x4F4, 1.5f);
    Set(origin, Vec{1000, 0, -5000});
    Set(block + 0x80, Vec{20, 23, 26});
    Set(block + 0x90, Vec{0, 0, 1});
    const float identity[16] = {1,0,0,0, 0,1,0,0, 0,0,1,0, 0,0,0,1};
    Set(block + 0x3E0, identity);
    CHECK(ReadCamera(camera));
    CHECK(camera.pos[0] == 1020 && camera.pos[1] == 23 && camera.pos[2] == -4974);
    CHECK(camera.right[0] == 1 && camera.up[1] == 1 && camera.forward[2] == 1 &&
          camera.p00 == 0.9f && camera.p11 == 1.5f);
    Set(block + 0x80, Vec{1020, 23, -4974});
    CHECK(ReadCamera(camera) && camera.pos[0] == 1020);
    Set(block + 0x90, Vec{1, 0, 0});
    CHECK(!ReadCamera(camera) && camera.p00 == 0);
    const float east[16] = {0,0,1,0, 0,1,0,0, -1,0,0,0, 0,0,0,1};
    Set(block + 0x3E0, east);
    CHECK(ReadCamera(camera) && camera.right[2] == -1 && camera.forward[0] == 1);
    Set(block + 0x4F4, std::numeric_limits<float>::infinity());
    CHECK(!ReadCamera(camera));
    Set(block + 0x4F4, 1.5f);
    CHECK(!ReadCamera(camera, Sample{}));
    for (int i = 0; i < 1000; ++i) CHECK(ReadCamera(camera, ReadSample()));
}
}

uintptr_t coop::detail::ImageBase() noexcept { return image; }

void VerifyBuild(unsigned build) {
    coop::SetGameBuild(build);
    image = reinterpret_cast<uintptr_t>(VirtualAlloc(nullptr, imageSize, MEM_RESERVE, PAGE_READWRITE));
    CHECK(image != 0);
    auto commit = [](uintptr_t offset, size_t size) {
        CHECK(VirtualAlloc(reinterpret_cast<void*>(image + offset), size, MEM_COMMIT, PAGE_READWRITE));
    };
    commit(0, 0xD000);
    commit(cameraSlot, 8);
    commit(origin, sizeof(Vec));
    commit(netSlot, 8);
    BindActor();
    TestHealth();
    TestTransforms();
    TestCamera();
    const auto s = coop::ReadSample();
    CHECK(s.inWorld && s.hasPosition);
    coop::SetGameBuild(4091);
    Camera cam;
    CHECK(!coop::ReadSample().inWorld && !coop::ReadCamera(cam, s));
    CHECK(VirtualFree(reinterpret_cast<void*>(image), 0, MEM_RELEASE));
    std::printf("Build %u synthetic tests passed (layout, poses, vitals and projection inputs).\n", build);
}

int main() {
    coop::CampBalances balances;
    coop::CampFrame f{10,{1},0,{300550,2929,1010,10,22441}};
    CHECK(balances.receive(f,10,1));
    CHECK(balances.read(10,2).stock[2]==1010);
    CHECK(!balances.read(11,2).epoch);
    f.stock[2]+=6;
    CHECK(!balances.receive(f,10,3));
    ++f.revision;
    f.donated[2]=6;
    CHECK(balances.receive(f,10,4));
    CHECK(balances.read(10,5).donated[2]==6);
    f.donated[2]=7;
    CHECK(!balances.receive(f,10,5));
    CHECK(balances.read(10,5).stock[2]==1016);
    CHECK(!balances.read(10,1504).epoch);
    CHECK(balances.receive({},10,1505));
    CHECK(!balances.read(10,1506).epoch);
    CHECK(!coop::detail::LayoutEnabled());
    VerifyBuild(4084);
    VerifyBuild(4090);
}
