// 4090 title UI normally drains movie events from its frame callback.
// With no rendering pass the first genuine event stays pending. Pump only
// this view on the game's own window thread while it is at the title.
#include "null_mesh.inl"
namespace null_title {
constexpr addr kPanel=0x5CC6E98, kUpdate=0x12AEB60, kMovie=0x5C343A8;
static addr expectedDevice{};
enum Dispatch : LONG { off, waiting, registering, armed, done };
static LONG dispatch{}, callbacks{}, updates{}, waitReason{}, bootPulses{}, firstView{};
static ULONGLONG published{};
static HWND ownerWindow{};
static bool inUpdate{};

static LONG value(LONG& field) { return InterlockedCompareExchange(&field,0,0); }
static bool ownWindow(HWND window) {
    DWORD pid{};
    return window && GetWindowThreadProcessId(window,&pid)==GetCurrentThreadId() &&
        pid==GetCurrentProcessId();
}

addr titleView() {
    __try {
        const auto ui = at<addr>(image+0x70AA608);
        if (!ui || !writableData(ui)) return 0;
        const auto events = at<addr>(ui+0xb0);
        if (!events || !writableData(events)) return 0;
        const auto list = at<addr>(events+0x8f0)+0x40;
        const addr entries = at<addr>(list);
        const u32 size = at<u32>(list+8), capacity = at<u32>(list+12);
        if (!size || size>capacity || capacity>128 || !writableData(entries)) return 0;
        for (u32 i=0; i<size; ++i) {
            const auto entry = entries+i*32;
            if (at<addr>(entry+8)!=image+0x12B4AC0) continue;
            const auto view = at<addr>(entry);
            if (!writableData(view) || at<addr>(view)!=image+kPanel ||
                at<addr>(image+kPanel+0x120)!=image+kUpdate ||
                at<u32>(view+0x218)!=5 || at<u32>(view+0x21c)<5) return 0;
            const auto clips = at<addr>(view+0x210);
            if (!writableData(clips)) return 0;
            for (u32 j=0;j<5;++j) {
                const auto clip=at<addr>(clips+j*8);
                if (!writableData(clip) || at<addr>(clip)!=image+kMovie) return 0;
            }
            if (at<addr>(entry)==view && at<addr>(list)==entries &&
                at<addr>(view+0x210)==clips) return view;
            return 0;
        }
    } __except(EXCEPTION_EXECUTE_HANDLER) {}
    return 0;
}

void CALLBACK tick(HWND window,UINT,UINT_PTR id,DWORD) {
    if (value(dispatch)!=armed || inUpdate || window!=ownerWindow || !ownWindow(window) ||
        id!=reinterpret_cast<UINT_PTR>(&expectedDevice)) return;
    if (InterlockedIncrement(&callbacks)==1) note("null_title_callback",1,1);
    const auto age=GetTickCount64()-published;
    static addr panel{};
    static ULONGLONG pendingSince{};
    static LARGE_INTEGER frequency{}, previous{};
    static unsigned ticks{};
    static bool requested{}, buttonMissing{};
    const auto view=titleView();
    auto finish=[&](const char* why) {
        InterlockedExchange(&dispatch,done);
        KillTimer(window,id);
        note(why,ticks);
    };
    if (!ticks && age>60000) { finish("null_title_timeout"); return; }
    if (!view && !ticks) {
        pendingSince=0;
        InterlockedExchange(&waitReason,1);
        return;
    }
    if (!view || (ticks && view!=panel) || at<addr>(image+kDevice)!=expectedDevice ||
        at<unsigned char>(image+kGraphicsAPI)!=1 || at<unsigned char>(image+0x708C1C8)!=0 ||
        at<unsigned char>(image+0x7003CE8)!=0 || age>120000) {
        finish("null_title_end");
        return;
    }
    const auto bits=at<u32>(view+0x29c);
    if (bits&0x100) {
        finish("null_title_end");
        if (requested) null_mesh::start(window,expectedDevice);
        return;
    }
    const auto clip=at<addr>(at<addr>(view+0x210));
    const auto pending=at<unsigned char>(clip+0xc8);
    if (!ticks) {
        if (!InterlockedExchange(&firstView,1)) note("null_title_view",bits,pending);
        if (bits!=12 || pending!=8 || at<unsigned char>(image+0x6FC1971)) {
            InterlockedExchange(&waitReason,2);
            pendingSince=0;
            return;
        }
        if (!pendingSince || panel!=view) {
            InterlockedExchange(&waitReason,3);
            pendingSince=GetTickCount64();
            panel=view;
            if (!QueryPerformanceFrequency(&frequency) || frequency.QuadPart<=0 ||
                !QueryPerformanceCounter(&previous)) finish("null_title_timer_error");
            return;
        }
        // Require the same native view and pending event across multiple
        // dispatches. Never hold a ready event for an arbitrary three seconds.
        if (GetTickCount64()-pendingSince<80) {
            QueryPerformanceCounter(&previous);
            return;
        }
        note("null_title_begin",bits,pending);
    }
    LARGE_INTEGER now{};
    if (!previous.QuadPart || !QueryPerformanceCounter(&now) || now.QuadPart<=previous.QuadPart) {
        finish("null_title_timer_error");
        return;
    }
    const auto dt=static_cast<float>(static_cast<double>(now.QuadPart-previous.QuadPart)/frequency.QuadPart);
    previous=now;
    using Update=void (*)(addr,float);
    inUpdate=true;
    InterlockedExchange(&waitReason,4);
    reinterpret_cast<Update>(image+kUpdate)(view,dt<0.1f ? dt : 0.1f);
    inUpdate=false;
    InterlockedIncrement(&updates);
    InterlockedExchange(&waitReason,5);
    if (++ticks==1) note("null_title_tick",1);
    // The supervisor checks the saved slots, loopback, local user and
    // advancing game clock before requesting the existing single-player save.
    if (!requested && (bits==0x7f || bits==0x5f) && at<unsigned char>(image+0x6FC1971)==1 &&
        titleView()==view && at<u32>(view+0x29c)==bits && IsWindowEnabled(window) &&
        at<addr>(image+kPanel+0x398)==image+0x12B0590 &&
        GetPropW(window,L"Crimson.Null.Title.Continue")==reinterpret_cast<HANDLE>(1)) {
        // selector-start-singleplay. Never select new-singleplay (+0x1e8),
        // the slot picker (+0x1e0), or the introductory panel (+0x170).
        const auto button=at<addr>(view+0x1d8);
        if (!button || !writableData(button) || button==at<addr>(view+0x1e8) ||
            button==at<addr>(view+0x1d0) || button==at<addr>(view+0x1e0) ||
            button==at<addr>(view+0x170) ||
            at<unsigned char>(view+0x292)!=1) {
            if (!buttonMissing) note("null_title_button_missing",bits);
            buttonMissing=true;
            return;
        }
        if (RemovePropW(window,L"Crimson.Null.Title.Continue")!=reinterpret_cast<HANDLE>(1)) return;
        requested=true;
        inUpdate=true;
        InterlockedExchange(&waitReason,6);
        note("null_title_continue",bits,1);
        using Click=void (*)(addr,addr,addr,bool);
        reinterpret_cast<Click>(image+0x12B0590)(view,0,button,false);
        inUpdate=false;
        InterlockedExchange(&waitReason,7);
    }
}

struct Candidates { HWND first{}; unsigned count{}; };
BOOL CALLBACK findWindow(HWND window,LPARAM result) {
    wchar_t name[64]{};
    if (ownWindow(window) &&
        GetClassNameW(window,name,64) && !wcscmp(name,L"WindowsLauncherClassName")) {
        auto& found=*reinterpret_cast<Candidates*>(result);
        ++found.count;
        found.first=window;
    }
    return TRUE;
}

// Called only by the project's existing renderer callbacks or the bootstrap
// thread's own timer. A worker cannot register or run a timer on another
// thread's window. Never call into the game while constructing a buffer.
void attachOnOwner() {
    if (value(dispatch)!=waiting) return;
    static thread_local ULONGLONG retry{};
    const auto now=GetTickCount64();
    if (now<retry || now-published>60000) return;
    retry=now+10;
    Candidates found;
    EnumThreadWindows(GetCurrentThreadId(),findWindow,reinterpret_cast<LPARAM>(&found));
    if (found.count!=1 || !ownWindow(found.first) ||
        InterlockedCompareExchange(&dispatch,registering,waiting)!=waiting) return;
    ownerWindow=found.first;
    const auto id=reinterpret_cast<UINT_PTR>(&expectedDevice);
    const bool ok=SetTimer(ownerWindow,id,16,tick)!=0;
    note("null_title_timer",1,ok);
    InterlockedExchange(&dispatch,ok?armed:waiting);
}

static bool enabled() {
    wchar_t flag[2]{};
    return GetEnvironmentVariableW(L"CRIMSON_NULL_TITLE_TICK",flag,2)==1 && flag[0]==L'1' &&
        GetEnvironmentVariableW(L"CRIMSON_NULL_PROJECT_EXE",nullptr,0);
}

static ULONGLONG bootStart{};
static void CALLBACK bootstrapTick(HWND,UINT,UINT_PTR id,DWORD) {
    InterlockedIncrement(&bootPulses);
    attachOnOwner();
    if (value(dispatch)>=armed || GetTickCount64()-bootStart>180000) KillTimer(nullptr,id);
}

void bootstrap() {
    if (!enabled()) return;
    bootStart=GetTickCount64();
    SetTimer(nullptr,0,32,bootstrapTick);
}

void start(addr device) {
    if (!enabled() || value(dispatch)!=off) return;
    expectedDevice=device;
    published=GetTickCount64();
    InterlockedExchange(&dispatch,waiting);
    attachOnOwner();
}

void report() {
    const auto state=value(dispatch);
    if (state==off || state==done) return;
    note("null_title_dispatch",state,value(bootPulses));
    note("null_title_progress",value(callbacks),value(updates));
    note("null_title_wait",value(waitReason),state==armed && IsWindow(ownerWindow));
    // Snapshot only the validated menu flags. No game calls from this worker.
    if (!value(updates)) {
        __try {
            const auto view=titleView();
            if (view) {
                const auto clip=at<addr>(at<addr>(view+0x210));
                note("null_title_observed",at<u32>(view+0x29c),at<unsigned char>(clip+0xc8));
            } else note("null_title_absent");
        } __except(EXCEPTION_EXECUTE_HANDLER) {
            note("null_title_unstable");
        }
    }
    if (state==waiting && GetTickCount64()-published>60000 &&
        InterlockedCompareExchange(&dispatch,done,waiting)==waiting)
        note("null_title_timeout",0,1);
}
}
