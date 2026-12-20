#include "TitleJoin.h"
#include "Telemetry.h"
#include <shlobj.h>
#include <algorithm>
#include <array>
#include <filesystem>
#include <mutex>
#include <string>

namespace coop {
namespace {
using detail::Read;
namespace fs = std::filesystem;
using Address = uintptr_t;
std::mutex gate;
EntryFlow flow;
bool blankSlotTrial{};
SteamSlotCheck steamSlotCheck{};
HWND scheduled{};
HANDLE requestingPanel{};
UINT_PTR TimerId() { return reinterpret_cast<UINT_PTR>(&scheduled); }

std::wstring Env(const wchar_t* key) {
    wchar_t value[MAX_PATH]{};
    DWORD n=GetEnvironmentVariableW(key,value,MAX_PATH);
    return n && n<MAX_PATH ? value : L"";
}
bool Digits(const std::wstring& s) {
    return !s.empty() && s.size()<=20 && s.find_first_not_of(L"0123456789")==s.npos;
}
bool Plain(const fs::path& p,bool directory) {
    const auto attr=GetFileAttributesW(p.c_str());
    return attr!=INVALID_FILE_ATTRIBUTES && !(attr & FILE_ATTRIBUTE_REPARSE_POINT) &&
           bool(attr & FILE_ATTRIBUTE_DIRECTORY)==directory;
}
// A Steam-started game must itself have written this PID's fresh launcher
// log under the approved root. Process environment alone is insufficient.
bool NativeProfileActive() {
    if (Env(L"CRIMSON_STEAM_MOD")!=L"1") return true;
    auto folder=fs::path(Env(L"LOCALAPPDATA"))/L"Pearl Abyss"/L"log";
    if (!Plain(folder,true)) return false;
    FILETIME created{},exit{},kernel{},user{};
    if (!GetProcessTimes(GetCurrentProcess(),&created,&exit,&kernel,&user)) return false;
    auto pattern=folder/(L"Launcher_*_"+std::to_wstring(GetCurrentProcessId())+L".log");
    WIN32_FIND_DATAW data{};
    auto search=FindFirstFileW(pattern.c_str(),&data);
    if (search==INVALID_HANDLE_VALUE) return false;
    bool found=false;
    do {
        if (!(data.dwFileAttributes&(FILE_ATTRIBUTE_REPARSE_POINT|FILE_ATTRIBUTE_DIRECTORY)) &&
            CompareFileTime(&data.ftLastWriteTime,&created)>=0) found=true;
    } while (!found && FindNextFileW(search,&data));
    FindClose(search);
    return found;
}
// Repeat the shell, tree and slot checks inside the actual game process.
// A missing or incomplete server download must never turn into a new game.
bool Profile(JoinMode mode) {
    const fs::path local=Env(L"LOCALAPPDATA"), profile=Env(L"USERPROFILE");
    const auto session=profile.parent_path(), players=session.parent_path();
    const auto key=session.filename().wstring();
    wchar_t actual[MAX_PATH]{};
    const bool original=blankSlotTrial || steamSlotCheck;
    if (blankSlotTrial && mode!=JoinMode::New) return false;
    if (steamSlotCheck && !steamSlotCheck(mode)) return false;
    if (!original && (!profile.is_absolute() || profile.filename()!=L"Profile" || key.size()!=16 ||
        key.find_first_not_of(L"0123456789abcdef")!=key.npos ||
        players.filename()!=L"Players" || players.parent_path().filename()!=L"ServerData" ||
        local!=profile/L"AppData"/L"Local")) return false;
    if (FAILED(SHGetFolderPathW(nullptr,CSIDL_LOCAL_APPDATA,nullptr,SHGFP_TYPE_CURRENT,actual)) ||
        _wcsicmp(local.c_str(),actual)) return false;
    const auto folder=local/L"Pearl Abyss"/L"CD"/L"save";
    for (auto path=folder; path!=path.root_path(); path=path.parent_path())
        if (!Plain(path,true) || path.filename()==L".." || path.filename()==L".") return false;
    // slotProfile already verified the selected account and hashed every active pair.
    if (steamSlotCheck) return true;
    bool account=false, complete=false;
    for (const auto& entry:fs::directory_iterator(folder)) {
        auto name=entry.path().filename().wstring();
        if (!Digits(name)) {
            if (!Plain(entry.path(),false)) return false;
            continue;
        }
        if (account || !Plain(entry.path(),true)) return false;
        account=true;
        for (const auto& slot:fs::directory_iterator(entry.path())) {
            auto label=slot.path().filename().wstring();
            if (original && label==L"steam_autocloud.vdf" && Plain(slot.path(),false)) continue;
            if (mode==JoinMode::New || !Plain(slot.path(),true) ||
                _wcsnicmp(label.c_str(),L"slot",4) || !Digits(label.substr(4))) return false;
            for (const auto file:{L"save.save",L"lobby.save"}) {
                const auto path=slot.path()/file;
                if (!Plain(path,false) || fs::hard_link_count(path)!=1 || !fs::file_size(path)) return false;
            }
            complete=true;
        }
    }
    return (!original || account) && (mode==JoinMode::Continue ? complete : !complete);
}

bool ActiveWindow(HWND window) {
    DWORD pid{};
    wchar_t cls[64]{};
    return window && window==GetForegroundWindow() && IsWindowVisible(window) &&
        IsWindowEnabled(window) && !IsIconic(window) &&
        GetWindowThreadProcessId(window,&pid) && pid==GetCurrentProcessId() &&
        GetClassNameW(window,cls,64) && !wcscmp(cls,L"WindowsLauncherClassName");
}

// Pinned 4090 Continue branch. Check both the title call site and the
// native result-returning action before exposing it to the one-shot flow.
Address ContinueTarget(Address base) noexcept {
    constexpr Address call=0x12B066F, fn=0x7ACD60;
    constexpr std::array<unsigned char,16> expected{
        0x48,0x89,0x4c,0x24,0x08,0x55,0x53,0x56,0x57,0x41,0x56,0x48,0x8d,0x6c,0x24,0xc9};
    std::array<unsigned char,16> actual{};
    uint8_t opcode{};
    int32_t relative{};
    if (!Read(base,call,opcode) || opcode!=0xe8 || !Read(base,call+1,relative) ||
        static_cast<int64_t>(call+5)+relative!=fn ||
        !Read(base,fn,actual) || actual!=expected) return 0;
    return base+fn;
}

// D3D12 already
// pumps its own movie events, so no frame tick, synthetic key or input loop.
MenuSelection Title(JoinMode mode) {
    const auto base=detail::ImageBase();
    Address ui{},events{},list{},entries{},tag{},net{},session{},user{},back{},actor{};
    uint32_t count{},capacity{};
    uint8_t flag{};
    if (!detail::LayoutEnabled() ||
        !Read(base,0x70AAAA8,net) || !Read(net,0x10a,flag) || flag ||
        !Read(net,0x18,session) || !Read(session,0,tag) || tag!=base+0x5D1A4E8 ||
        !Read(session,0x90,user) || !Read(user,0,tag) || tag!=base+0x60E2930 ||
        !Read(user,0x1f8,back) || back!=session || !Read(user,0xd0,actor) || actor ||
        !Read(base,0x708C1C8,flag) || flag || !Read(base,0x7003CE8,flag) || flag ||
        !Read(base,0x6FC1971,flag) || flag!=1 ||
        !Read(base,0x70AA608,ui) || !Read(ui,0xb0,events) || !Read(events,0x8f0,list) ||
        !Read(list,0x40,entries) || !Read(list,0x48,count) || !Read(list,0x4c,capacity) ||
        !count || count>capacity || capacity>128) return {};
    MenuSelection selected{};
    for (uint32_t i=0;i<count;++i) {
        if (!Read(entries,i*32+8,tag)) return {};
        if (tag!=base+0x12B4AC0) continue;
        Address view{},clips{},clip{};
        uint32_t size{},reserved{},bits{};
        if (selected.view || !Read(entries,i*32,view) ||
            !Read(view,0,tag) || tag!=base+0x5CC6E98 ||
            !Read(tag,0x120,back) || back!=base+0x12AEB60 ||
            !Read(tag,0x398,back) || back!=base+0x12B0590 ||
            !Read(view,0x29c,bits) || (bits!=0x5f && bits!=0x7f)) return {};
        if (mode==JoinMode::Continue) {
            const auto action=ContinueTarget(base);
            if (!action || !Read(view,0x292,flag) || flag!=1) return {};
            selected={view,action};
            continue;
        }
        if (mode!=JoinMode::New || !Read(view,0x218,size) || size!=5 || !Read(view,0x21c,reserved) || reserved<5 ||
            !Read(view,0x210,clips)) return {};
        for (unsigned n=0;n<5;++n)
            if (!Read(clips,n*8,clip) || !Read(clip,0,tag) || tag!=base+0x5C343A8) return {};
        Address button{},other{};
        constexpr unsigned offset=0x1e8;
        if (!Read(view,offset,button) || !Read(button,0,tag)) return {};
        for (const unsigned candidate:{0x170u,0x1d0u,0x1d8u,0x1e0u,0x1e8u})
            if (offset!=candidate && (!Read(view,candidate,other) || button==other)) return {};
        selected={view,button};
    }
    return selected;
}

void CancelTimer() {
    if (scheduled) KillTimer(scheduled,TimerId());
    scheduled=nullptr;
    flow.resetFocus();
}
bool Pending() {
    if (!flow.waiting(GetTickCount64())) return false;
    if (requestingPanel && WaitForSingleObject(requestingPanel,0)==WAIT_TIMEOUT) return true;
    flow.disconnect();
    return false;
}
void CALLBACK SelectOnWindowThread(HWND window,UINT,UINT_PTR id,DWORD) noexcept {
    std::unique_lock lock(gate);
    if (window!=scheduled || id!=TimerId()) return;
    if (!Pending() || GetWindowThreadProcessId(window,nullptr)!=GetCurrentThreadId() || !ActiveWindow(window)) {
        CancelTimer();
        return;
    }
    const auto selection=Title(flow.mode);
    if (!flow.observe(GetTickCount64(),selection)) {
        if (flow.phase!=Entry::Waiting) CancelTimer();
        return;
    }
    try {
        if (!Profile(flow.mode) || !NativeProfileActive()) { flow.phase=Entry::Failed; CancelTimer(); return; }
    } catch (...) { flow.phase=Entry::Failed; CancelTimer(); return; }
    if (!Pending() || !ActiveWindow(window)) { CancelTimer(); return; }
    const auto confirmed=Title(flow.mode);
    if (!ActiveWindow(window) || confirmed!=selection || !flow.claim(GetTickCount64(),confirmed)) {
        CancelTimer();
        return;
    }
    CancelTimer();
    const auto mode=flow.mode;
    lock.unlock();
    bool accepted=false;
    if (mode==JoinMode::Continue) {
        // No button selector, input simulation, or title click dispatcher.
        accepted=InvokeContinue(reinterpret_cast<ContinueAction>(selection.target),selection.view);
    } else if (mode==JoinMode::New) {
        using NewGame=void (*)(Address,Address,Address,bool);
        reinterpret_cast<NewGame>(detail::ImageBase()+0x12B0590)(selection.view,0,selection.target,false);
        accepted=true;
    }
    lock.lock();
    if (flow.phase==Entry::Requested && flow.selected==selection) {
        flow.returned=true;
        if (!accepted) flow.manual();
    }
}
}

void SetBlankSlotTrial() noexcept { blankSlotTrial=true; }
void SetSteamSlotCheck(SteamSlotCheck check) noexcept { steamSlotCheck=check; }

void PrepareEntry(unsigned build) noexcept {
    if (build!=4090) return;
    try {
        if (Env(L"CRIMSON_WORLD_ROLE")!=L"guest") return;
        const auto option=Env(L"CRIMSON_JOIN_MODE");
        const auto mode=option==L"new" ? JoinMode::New : option==L"continue" ? JoinMode::Continue : JoinMode::Off;
        if (mode==JoinMode::Off) return;
        if (!Profile(mode)) { flow.phase=Entry::Failed; return; }
        flow.configure(mode);
    } catch (...) { flow.phase=Entry::Failed; }
}

bool EntryMenuReady(HWND game) noexcept {
    std::lock_guard lock(gate);
    try {
        if (flow.phase!=Entry::Ready || !ActiveWindow(game) || !Title(flow.mode).view || !NativeProfileActive())
            return false;
        flow.menu(GetTickCount64());
        return true;
    } catch (...) { return false; }
}

void DisconnectEntry() noexcept {
    std::lock_guard lock(gate);
    flow.disconnect();
    CancelTimer();
    requestingPanel=nullptr;
}

uint8_t UpdateEntry(HWND game,bool inWorld,bool positioned,bool request,HANDLE panel) noexcept {
    std::lock_guard lock(gate);
    const auto now=GetTickCount64();
    flow.update(now,inWorld,positioned);
    if (request && flow.request(now)) requestingPanel=panel;
    if (!flow.released && (flow.phase==Entry::Waiting || flow.phase==Entry::Playing)) {
        try { flow.released=NativeProfileActive() && SetEnvironmentVariableW(L"CRIMSON_JOIN_APPROVED",L"1")!=FALSE; }
        catch (...) { flow.released=false; }
        if (!flow.released) flow.phase=Entry::Failed;
    }
    if (scheduled && (scheduled!=game || !ActiveWindow(game))) CancelTimer();
    if (!Pending()) {
        CancelTimer();
        if (flow.phase==Entry::Requested && flow.returned && now>=flow.deadline && ActiveWindow(game))
            flow.checkRequested(now,Title(flow.mode));
    } else if (ActiveWindow(game)) {
        // WM_TIMER may be delayed by a busy game thread. Detection on the
        // worker still shortens the wait, but only the window thread selects.
        if (!flow.menuKnown && Title(flow.mode).view) flow.menu(GetTickCount64());
        if (!scheduled) {
            if (SetTimer(game,TimerId(),100,SelectOnWindowThread)) scheduled=game;
            else flow.manual();
        }
    }
    return static_cast<uint8_t>(flow.phase);
}
}
