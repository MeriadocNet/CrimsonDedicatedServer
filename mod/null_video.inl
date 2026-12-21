// 4090's title media can request a DXGI adapter on a Null graphics device.
// Report hardware acceleration as unavailable using the native failure result.
// The original media task owns completion and the software fallback.
namespace null_video {
constexpr addr kHardwareInit = 0x35EB5E0;
static SafetyHookInline* adapter{};
static SafetyHookInline* sectionAdapter{};
static SafetyHookInline* timeScaleAdapter{};
static addr owner{};
static LONG requests{}, lateSections{};
static LONG terrainReady{}, menuNoted{};

static bool active() {
    const auto device = at<addr>(image+kDevice);
    return device && device == owner && at<unsigned char>(image+kGraphicsAPI)==1 &&
        at<unsigned char>(device+0x58)==1 &&
        (at<addr>(device)==reinterpret_cast<addr>(drawInterface.methods) ||
         at<addr>(device)==image+kNullTable);
}

static bool initialise(addr media, addr config) {
    if (active() && media && at<addr>(media+0x30) && at<addr>(at<addr>(media+0x30)+0x10)==owner) {
        const auto count=InterlockedIncrement(&requests);
        if (count<=4) note("null_video_software",count,1);
        return false;
    }
    return adapter->original<decltype(&initialise)>()(media,config);
}

// See CDMP 0.5.115 menu_pause. An unattended host cannot dismiss menu
// pauses. Leave positive scales, loading, character input and timers alone.
static float menuScale(void* views) {
    const auto scale=timeScaleAdapter->original<decltype(&menuScale)>()(views);
    if (scale==0.0f && InterlockedCompareExchange(&terrainReady,0,0) && active()) {
        if (!InterlockedExchange(&menuNoted,1)) note("null_world_menu_pause",0,1);
        return 1.0f;
    }
    return scale;
}

// A streamed character can consume a section before its cut batch reaches
// the completion queue. Apply the same fallback as null_mesh at first use.
static addr section(addr mesh, u32 index) {
    if (mesh && active()) {
        const auto group=at<addr>(mesh+0x80);
        if (group && !at<unsigned char>(group+0x15)) {
            const auto entry=at<addr>(group+0x20);
            if (entry && at<addr>(entry)==image+0x60FE558 &&
                at<unsigned char>(entry+0x50)==1 && !at<addr>(entry+0x58) &&
                at<u32>(entry+0x10) && at<unsigned char>(entry+0x14)==1 &&
                !at<unsigned char>(entry+0x15) && writableData(entry+0x50) &&
                at<addr>(group+0x20)==entry && !at<addr>(entry+0x58) &&
                _InterlockedCompareExchange8(reinterpret_cast<volatile char*>(entry+0x50),0,1)==1) {
                const LONG count=InterlockedIncrement(&lateSections);
                if (count<=4 || count%1024==0) note("mesh_stream_original",count);
            }
        }
    }
    return sectionAdapter->original<decltype(&section)>()(mesh,index);
}

static bool prepare(addr device) {
    if (adapter || at<addr>(device)!=image+kNullTable || at<addr>(image+kDevice)!=device ||
        at<unsigned char>(image+kGraphicsAPI)!=1 || at<unsigned char>(device+0x58)!=1) return false;
    const auto target=image+kHardwareInit;
    // Validate the 4090 hardware query and its D3D12-device check before use.
    if (at<unsigned char>(target+0x39)!=0x48 ||
        at<u32>(target+0x3c)!=0x918 || at<u32>(target+0x4f)!=0x950 ||
        at<u32>(target+0x99)!=0x887A0002) return false;
    const auto consume=image+0x3262A70;
    if (at<u32>(consume+0x17)!=0xD8 || at<u32>(consume+0x5B)!=0x80 ||
        at<u32>(consume+0xA6)!=0xD8) return false;
    auto hook=safetyhook::create_inline(target, &initialise, SafetyHookInline::StartDisabled);
    auto sections=safetyhook::create_inline(consume, &section, SafetyHookInline::StartDisabled);
    if (!hook || !sections) return false;
    // Process lifetime, just like drawInterface. Avoid teardown in DllMain.
    owner=device;
    adapter=new SafetyHookInline(std::move(hook));
    sectionAdapter=new SafetyHookInline(std::move(sections));
    if (!adapter->enable() || !sectionAdapter->enable()) return false;
    // A different UI handler must never disable the two graphics adapters.
    const auto scale=image+0x3AA4FD0;
    if (at<u32>(scale)==0x245C8948 && at<u32>(scale+5)==0x246C8948) {
        auto timing=safetyhook::create_inline(scale,&menuScale,SafetyHookInline::StartDisabled);
        if (timing) {
            timeScaleAdapter=new SafetyHookInline(std::move(timing));
            if (timeScaleAdapter->enable()) {
                note("null_world_menu_adapter",1);
                return true;
            }
        }
    }
    note("null_world_menu_adapter",0);
    return true;
}
}
