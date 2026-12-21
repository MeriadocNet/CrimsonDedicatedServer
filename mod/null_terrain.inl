// A locally computed D3D12 collision tile contains four packed CPU planes.
// Rebuild the physics geometry in the current world. Never persist pointers.
namespace terrain {
constexpr u32 samples=65*65;
struct Tile {
    char magic[8];
    int x,z;
    u32 side;
    float step;
    u32 units;
    float height[samples];
    unsigned char material[samples];
    unsigned char region[4*samples],surface[4*samples];
    unsigned char digest[32];
};
constexpr size_t payload=28+13*samples;
static_assert(offsetof(Tile,digest)==payload);
static Tile tile;

static unsigned readTile(addr cell) {
    wchar_t dir[MAX_PATH]{},path[MAX_PATH]{};
    const auto len=GetEnvironmentVariableW(L"CRIMSON_NULL_TERRAIN",dir,MAX_PATH);
    const auto x=at<int>(cell+0x20),z=at<int>(cell+0x24);
    if (!len || len>=MAX_PATH || _snwprintf_s(path,MAX_PATH,_TRUNCATE,L"%s\\%d_%d.phys",dir,x,z)<0) return 1;
    auto file=CreateFileW(path,GENERIC_READ,FILE_SHARE_READ,nullptr,OPEN_EXISTING,FILE_ATTRIBUTE_NORMAL,nullptr);
    if (file==INVALID_HANDLE_VALUE) return 2;
    LARGE_INTEGER size{};
    DWORD used{};
    const bool loaded=GetFileSizeEx(file,&size) && size.QuadPart==payload+32 &&
        ReadFile(file,&tile,payload+32,&used,nullptr) && used==payload+32;
    CloseHandle(file);
    if (!loaded || std::memcmp(tile.magic,"CDphys01",8) || tile.x!=x || tile.z!=z ||
        tile.side!=65 || tile.units!=64 || tile.step!=0.5f) return 3;
    unsigned char digest[32];
    if (BCryptHash(BCRYPT_SHA256_ALG_HANDLE,nullptr,0,reinterpret_cast<PUCHAR>(&tile),
                   payload,digest,32)!=0 || std::memcmp(tile.digest,digest,32)) return 4;
    for (float h:tile.height) if (!std::isfinite(h)) return 5;
    return 0;
}

struct Argument { addr unused[2]; addr value; u32 type; };
struct Arguments { u32 unused,count; addr reserved; Argument** items; };

static bool install(addr root,addr tm,addr collision,addr cell) {
    using Type=void(*)(u32*,addr,u32,u32);
    using Init=void(*)();
    using Alloc=addr(*)(size_t,size_t);
    using Build=addr(*)(addr,addr,float*,unsigned char*,unsigned char*,unsigned char*,addr,float,float,addr);
    using Finish=void(*)(addr,addr,Arguments*,unsigned char,unsigned char*);
    static u32 input{},output{};
    const auto type=reinterpret_cast<Type>(image+0x1595F80);
    if (!input) type(&input,image+0x62486C0,1,0x2FFFF);
    if (!output) type(&output,image+0x6248708,1,0x2FFFF);
    if (!input || !output || input==output) return false;
    reinterpret_cast<Init>(image+0x164B5C0)();
    const auto tls=at<addr>(__readgsqword(0x58));
    const auto alloc=reinterpret_cast<Alloc>(image+(at<unsigned char>(tls+0x20e)?0x4D2F214:0x4D2F14C));
    const auto storage=alloc(0x40,16);
    if (!storage) return false;
    const auto result=reinterpret_cast<Build>(image+0x3EE8300)(storage,tm,tile.height,tile.material,
        tile.region,tile.surface,cell+0x20,64.0f,tile.step,at<addr>(root+0x2b8));
    if (!result) return false;
    const auto geometry=at<unsigned char>(image+0x70904F8) ? 0x20 : 0x18;
    Argument request{{},cell,input},reply{{},result,output};
    Argument* items[]={&request,&reply};
    Arguments args{0,2,0,items};
    unsigned char status{};
    if (at<addr>(result+geometry) && at<u32>(cell)==1)
        reinterpret_cast<Finish>(image+0x39C72C0)(collision,0,&args,1,&status);
    if (reply.value) {
        using Destroy=void(*)(addr,unsigned);
        reinterpret_cast<Destroy>(at<addr>(at<addr>(reply.value)))(reply.value,1);
        return false;
    }
    return status==2 && at<addr>(cell+0x10)==result && at<u32>(cell)==5;
}

static void update(addr root,addr tm,addr collision) {
    static unsigned sent{},failed{};
    if (failed || !at<addr>(root+0x2b8) || at<u32>(collision+0x100)!=1 ||
        at<u32>(image+0x6FC1D98)!=65 || at<float>(image+0x6FC1D9C)!=0.5f ||
        at<u32>(image+0x6FC1DA0)!=64) return;
    const auto layer=at<addr>(at<addr>(collision+0xf8));
    if (!layer || at<u32>(layer+4)!=25) return;
    const auto cell=at<addr>(layer+0x18);
    if (!cell || at<u32>(cell)!=1 || at<unsigned char>(cell+4)==3) return;
    failed=readTile(cell);
    if (failed) { note("terrain_cache_missing",failed,sent); return; }
    if (at<addr>(layer+0x18)!=cell || at<u32>(cell)!=1 ||
        at<int>(cell+0x20)!=tile.x || at<int>(cell+0x24)!=tile.z) return;
    if (!install(root,tm,collision,cell)) {
        failed=6;
        note("terrain_geometry_failed",failed,sent);
        return;
    }
    note("terrain_geometry_installed",++sent);
    if (sent==50) InterlockedExchange(&null_video::terrainReady,1);
}
}
