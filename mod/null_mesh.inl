// Project 4090, Null device only. The engine normally transfers the two
// compute-wait lists to its command-completion delegate. Hand off the same
// payloads without a command buffer. Only the scheduler runs the mesh jobs.
namespace null_mesh {
static addr device{};
static bool stopped{},inCallback{};
constexpr u32 kLimit=32;
constexpr addr kCut=0x60FE528, kShrink=0x60FE570;
static u32 delivered{}, released{}, totalCuts{}, totalShrinks{};
static u32 totalFallback{}, totalSections{};

struct List {
    addr* items;
    u32 count,capacity;
};
struct Completion {
    addr reserved[3];
    List entries;
};
static_assert(sizeof(List)==16 && sizeof(Completion)==0x28);

static bool dependency(addr value,addr sched,addr type) {
    if (!value || !writableData(value) || at<unsigned char>(value+0x14)!=1 ||
        at<unsigned char>(value+0x15)!=0 || at<u32>(value+0x10)<2) return false;
    const auto weak=at<addr>(value+0x20);
    if (!weak || at<addr>(value+0x30)) return false;
    const auto task=at<addr>(weak+8);
    if (!task || at<addr>(task)!=image+(type==kCut ? 0x60FE608 : 0x60FE5D0) ||
        at<addr>(task+8)!=weak || at<addr>(task+0x18)!=value ||
        at<unsigned char>(task+0x38)!=2 || at<addr>(weak+8)!=task) return false;
    const auto link=at<addr>(value+0x18);
    if (!link || at<addr>(link)!=sched || at<u32>(link+0x18)!=at<u32>(image+0x703B368) ||
        at<u32>(link+0x10)==~0u) return false;
    const auto handle=at<addr>(link+8);
    if (!handle || handle==image+0x6EBBFF8) return false;
    const auto node=at<addr>(handle);
    return node && at<addr>(node+0x148)==handle &&
        at<u32>(node+0x188)==at<u32>(link+0x10) && at<u32>(node+0x170)==2 &&
        at<unsigned char>(node+0x1A0)==0 && at<unsigned char>(node+0x1A1)==0x40 &&
        at<u32>(node+0xC8)==0;
}

// The Null cut producer returns before creating the replacement primitive
// buffers. Keep the engine's original index data for those sections. A
// non-null layout is never replaced or suppressed.
static bool useOriginalMeshes(addr payload,u32& fallback,u32& total) {
    const auto sections=at<addr>(payload+0x38);
    const auto count=at<u32>(payload+0x40);
    if (count>4096 || count>at<u32>(payload+0x44) || (count && !sections)) return false;
    for (u32 i=0;i<count;++i) {
        const auto entry=at<addr>(sections+i*0x30+0x28);
        if (!entry || !writableData(entry+0x50) || at<addr>(entry)!=image+0x60FE558 ||
            !at<u32>(entry+0x10) || at<unsigned char>(entry+0x14)!=1 || at<unsigned char>(entry+0x15) ||
            at<unsigned char>(entry+0x50)>1) return false;
    }
    for (u32 i=0;i<count;++i) {
        const auto entry=at<addr>(sections+i*0x30+0x28);
        if (!at<addr>(entry+0x58) &&
            _InterlockedCompareExchange8(reinterpret_cast<volatile char*>(entry+0x50),0,1)==1)
            ++fallback;
    }
    total+=count;
    return true;
}

struct Batch {
    addr items[kLimit*2]{};
    u32 cuts{},shrinks{},original{},sections{};
    unsigned error{};
    u32 size() const { return cuts+shrinks; }
};

static bool sameDevice(addr manager) {
    const auto hub=at<addr>(image+0x70AAAE8);
    if (!hub || !manager || at<addr>(hub+0x20)!=device ||
        at<addr>(image+kDevice)!=device || at<addr>(device)!=reinterpret_cast<addr>(drawInterface.methods) ||
        at<unsigned char>(device+0x58)!=1 || at<unsigned char>(device+0x10)!=1 ||
        at<unsigned char>(image+kGraphicsAPI)!=1 || at<unsigned char>(image+0x7003CE8) ||
        at<addr>(image+0x6FC1B80)!=manager) return false;
    const auto reg=at<addr>(hub);
    return reg && at<addr>(reg)==image+0x60FB138 && at<addr>(reg+0x40010)==device &&
        at<addr>(reg+0x40078)==manager && !at<unsigned char>(reg+0x40304) &&
        !at<unsigned char>(reg+0x40372);
}

// Transfer a bounded prefix. Queue identity, each reference and each empty
// compute dependency are checked while holding the producer's own guard.
// A cut and a shrink can belong to different characters or arrive separately.
static void take(List& list,addr type,addr scheduler,Batch& batch) {
    if (!list.count) return;
    const auto length=list.count;
    if (length>list.capacity || length>65536 || !list.items ||
        !writableData(reinterpret_cast<addr>(list.items)) ||
        !writableData(reinterpret_cast<addr>(list.items+length)-1)) {
        batch.error=2;
        return;
    }
    const u32 start=batch.size();
    u32 taken=0;
    for (;taken<length && taken<kLimit;++taken) {
        const auto entry=list.items[taken];
        if (!entry || at<addr>(entry)!=image+type) { batch.error=3; break; }
        if (!dependency(entry,scheduler,type)) { batch.error=4; break; }
        if (type==kCut && !useOriginalMeshes(entry,batch.original,batch.sections)) {
            batch.error=8;
            break;
        }
        batch.items[start+taken]=entry;
    }
    if (!taken) return;
    const auto remaining=length-taken;
    std::memmove(list.items,list.items+taken,remaining*sizeof(addr));
    std::memset(list.items+remaining,0,taken*sizeof(addr));
    list.count=remaining;
    (type==kCut ? batch.cuts : batch.shrinks)=taken;
}

static void collect(addr manager,Batch& batch) {
    __try {
        if (!sameDevice(manager)) { batch.error=1; return; }
        const auto scheduler=at<addr>(at<addr>(image+0x70AAAE8)+0x30);
        if (!scheduler || at<addr>(manager+0x40)!=scheduler) { batch.error=1; return; }
        take(*reinterpret_cast<List*>(manager+0x88),kShrink,scheduler,batch);
        take(*reinterpret_cast<List*>(manager+0x78),kCut,scheduler,batch);
    } __except(EXCEPTION_EXECUTE_HANDLER) { batch.error=5; }
}

static unsigned handoff() {
    const auto mgr=at<addr>(image+0x6FC1B80);
    if (!sameDevice(mgr) || !writableData(mgr+0x94)) return 6;
    if (!at<u32>(mgr+0x80) && !at<u32>(mgr+0x90)) return 0;
    const auto guard=mgr+0x48;
    const auto methods=at<addr>(guard);
    if (methods!=image+0x5D0E568) return 7;
    using Lock=void(*)(addr);
    using Notify=void(*)(Completion*,addr);
    using Drop=void(*)(addr*);
    Batch batch{};
    reinterpret_cast<Lock>(at<addr>(methods+8))(guard);
    collect(mgr,batch);
    reinterpret_cast<Lock>(at<addr>(methods+0x10))(guard);
    if (!batch.size()) return batch.error;
    Completion completion{{},{batch.items,batch.size(),kLimit*2}};
    totalFallback+=batch.original;
    totalSections+=batch.sections;
    totalCuts+=batch.cuts;
    totalShrinks+=batch.shrinks;
    note("mesh_original_sections",totalFallback,totalSections);
    note("mesh_wait_collected",totalCuts,totalShrinks);
    reinterpret_cast<Notify>(image+0x31F9D70)(&completion,0);
    delivered+=batch.size();
    note("mesh_wait_notified",delivered,totalCuts+totalShrinks);
    for (u32 i=0;i<batch.size();++i) {
        reinterpret_cast<Drop>(image+0x3ED840)(&batch.items[i]);
        ++released;
    }
    note("mesh_wait_released",released,delivered);
    return batch.error;
}

#include "null_terrain.inl"
static void sceneStreaming() {
    static u32 pulses{};
    const auto ui=at<addr>(image+0x70AA608);
    if (!ui) return;
    const auto load=at<addr>(ui+0x80);
    if (!load || at<addr>(load)!=image+0x6ED23D8) return;
    const auto phase=at<unsigned char>(load+0x254);
    if ((!pulses && phase!=12) || !phase || phase>25) return;
    const auto root=at<addr>(image+0x6FC1D90);
    if (!root || at<addr>(at<addr>(root)+0x230)!=image+0x403EAA0 ||
        at<addr>(at<addr>(root)+0x238)!=image+0x403EAB0 || !at<addr>(root+0x160)) return;
    const auto tm=at<addr>(root+0xfc0);
    const auto collision=at<addr>(root+0xfd0);
    if (!collision || !tm || at<addr>(collision+8)!=root || at<addr>(tm+0x38)!=root ||
        at<u32>(tm+0x64c8)!=40 || !at<addr>(tm+0x64c0) || at<unsigned char>(tm+0x1a261)) return;
    if (!pulses) note("terrain_begin",at<unsigned char>(image+0x7067598),at<u32>(image+0x7067d18));
    using Update=void(*)(addr);
    reinterpret_cast<Update>(image+0x39F8750)(tm);
    if (++pulses==1 || !(pulses%240)) note("terrain_stream",pulses,at<u32>(tm+0x1a210));
    if (!at<unsigned char>(tm+0x58) && !at<unsigned char>(tm+0x59))
        terrain::update(root,tm,collision);
}

void CALLBACK update(HWND window,UINT,UINT_PTR id,DWORD) {
    static unsigned lastFailure{};
    if (stopped || inCallback) return;
    if (at<addr>(image+kDevice)!=device || at<unsigned char>(image+0x6FC1971)!=1) {
        stopped=true;
        KillTimer(window,id);
        note("mesh_tick_end",released,delivered);
        return;
    }
    inCallback=true;
    const auto why=handoff();
    if (!why && delivered) sceneStreaming();
    if (why!=lastFailure) {
        note(why ? "mesh_wait_blocked" : "mesh_wait_resumed",why,delivered);
        lastFailure=why;
    }
    inCallback=false;
}

void start(HWND window,addr expected) {
    wchar_t option[2]{};
    if (GetEnvironmentVariableW(L"CRIMSON_NULL_MESH_TICK",option,2)!=1 || option[0]!=L'1') return;
    device=expected;
    note("mesh_tick_timer",SetTimer(window,reinterpret_cast<UINT_PTR>(&device),50,update)!=0);
}
}
