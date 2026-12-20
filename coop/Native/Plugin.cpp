#include "Beacon.h"
#include "CampStock.h"
#include <cstdio>
#include <cstring>
#include <share.h>
#include "RosterHud.h"
#include "WorldLink.h"
#include "TitleJoin.h"
#include <bcrypt.h>
#include <sddl.h>
#include <shlobj.h>
#include <array>
#include <filesystem>
#include <string>
#include <cmath>
#include <algorithm>

namespace {
using namespace coop;
namespace fs = std::filesystem;
struct Handle {
    HANDLE value;
    ~Handle() { if (value && value != INVALID_HANDLE_VALUE) CloseHandle(value); }
};

template<size_t N>
std::wstring Hex(const std::array<BYTE,N>& data) {
    std::wstring result;
    for (unsigned v : data) {
        result += L"0123456789abcdef"[v>>4];
        result += L"0123456789abcdef"[v&15];
    }
    return result;
}

std::wstring FileDigest(const fs::path& path) {
    Handle exe{CreateFileW(path.c_str(),GENERIC_READ,FILE_SHARE_READ|FILE_SHARE_DELETE,
        nullptr,OPEN_EXISTING,FILE_FLAG_SEQUENTIAL_SCAN,nullptr)};
    if (exe.value==INVALID_HANDLE_VALUE) return {};
    BCRYPT_HASH_HANDLE hash{};
    if (!BCRYPT_SUCCESS(BCryptCreateHash(BCRYPT_SHA256_ALG_HANDLE,&hash,nullptr,0,nullptr,0,0))) return {};
    std::array<BYTE,65536> buffer;
    std::array<BYTE,32> digest{};
    DWORD n{};
    bool valid = true;
    do {
        valid = ReadFile(exe.value,buffer.data(),static_cast<DWORD>(buffer.size()),&n,nullptr)
             && (!n || BCRYPT_SUCCESS(BCryptHashData(hash,buffer.data(),n,0)));
    } while (valid && n);
    valid = valid && BCRYPT_SUCCESS(BCryptFinishHash(hash,digest.data(),32,0));
    BCryptDestroyHash(hash);
    return valid ? Hex(digest) : std::wstring{};
}

unsigned Build(const fs::path& path) {
    auto sum = FileDigest(path);
    if (sum==L"18fe42ad4e1f592e4610755868c6d3a02cf9bc74161e5731a6d34245adacfa23") return 4084;
    if (sum==L"0b51531ccd56e3699c6aee3101171ca3379a506ed5857308c35d35fb7859fe1e") return 4090;
    return 0;
}

HWND GameWindow() {
    auto hwnd = GetForegroundWindow();
    DWORD pid{};
    GetWindowThreadProcessId(hwnd,&pid);
    return pid == GetCurrentProcessId() && IsWindowVisible(hwnd) && !IsIconic(hwnd) ? hwnd : nullptr;
}

Input Pack(const Sample& sample,bool supported,uint32_t keys=0) {
    return {3,static_cast<uint8_t>(supported),
        static_cast<uint8_t>((sample.inWorld ? 1 : 0) | sample.paused<<1 |
            sample.hasPosition<<2 | sample.hasVitals<<3),0,sample.scene,
        sample.x,sample.y,sample.z,sample.yaw,sample.hp,sample.maxHp,keys};
}

#ifndef COOP_PIPE_TEST
// Only the supervised 4090 game and its own listener share this per-run feed.
// No remote input can write to the game. The listener consumes immutable samples.
struct GuestState {
    uint64_t epoch;
    int status, ping;
    Input peer;
    uint32_t remaining;
};
struct HostPage {
    LONG guard;
    DWORD pid;
    ULONGLONG tick;
    int status,ping;
    Input actor,guest;
    // Preserve the first 96 bytes for the original two-player transport.
    uint32_t format, reserved;
    std::array<GuestState,16> slots;
};
static_assert(sizeof(GuestState)==56 && sizeof(HostPage)==1000 &&
              offsetof(HostPage,actor)==24 && offsetof(HostPage,slots)==104);

void PublishHost() {
    wchar_t id[34]{};
    if (GetEnvironmentVariableW(L"CRIMSON_WORLD_RUN",id,34)!=32 ||
        wcsspn(id,L"0123456789abcdef")!=32) return;
    auto name = std::wstring(L"Local\\CrimsonCoopWorld-")+id;
    Handle mapping{OpenFileMappingW(FILE_MAP_WRITE,FALSE,name.c_str())};
    if (!mapping.value) return;
    auto page=static_cast<HostPage*>(MapViewOfFile(mapping.value,FILE_MAP_WRITE,0,0,sizeof(HostPage)));
    if (!page) return;
    for (;;) {
        const auto links=ReadWorldLinks();
        const auto link=links.multiple ? WorldLinkState{} : links.slots[0];
        const auto actor=link.local.inWorld ? link.local : ReadSample();
        InterlockedIncrement(&page->guard);
        page->pid=GetCurrentProcessId();
        page->tick=GetTickCount64();
        page->status=link.status;
        page->ping=link.ping;
        page->actor=Pack(actor,true);
        page->guest=Pack(link.peer,true);
        page->format=links.multiple ? 0x314d5743 : 0; // CWM1
        page->reserved=0;
        if (links.multiple) for (unsigned i=0; i<page->slots.size(); ++i) {
            const auto& slot=links.slots[i];
            const auto remaining=slot.confirmedUntil>page->tick ? slot.confirmedUntil-page->tick : 0;
            page->slots[i]={slot.peerEpoch,slot.status,slot.ping,Pack(slot.peer,true),
                            static_cast<uint32_t>(remaining)};
        }
        InterlockedIncrement(&page->guard);
        Sleep(50);
    }
}
#endif

// The child cannot cause an unbounded wait on the game's UI or rendering threads.
bool Receive(HANDLE pipe,void* dest,DWORD size,ULONGLONG deadline) {
    auto offset = static_cast<BYTE*>(dest);
    while (size) {
        DWORD count{};
        if (!ReadFile(pipe,offset,size,&count,nullptr)) {
            if (GetLastError()!=ERROR_NO_DATA || GetTickCount64()>=deadline) return false;
            Sleep(2);
            continue;
        }
        if (!count || GetTickCount64()>=deadline) return false;
        offset += count;
        size -= count;
    }
    return true;
}

#include "SteamBoot.inl"

CampBalances balances;
bool Sync(HANDLE pipe,const Input& data,Frame& result,Point& target,HudState& hud) {
    auto links=ReadWorldLinks();
    const auto& link=links.slots[0];
    uint64_t donation{};
    std::array<Input,2> request{data,Pack(link.peer,true,static_cast<uint32_t>(link.ping))};
    if (links.multiple) {
        request[0].version=4;
        if(const auto guest=GetModuleHandleW(L"cdmp.asi")) {
            using ReadDonation=uint64_t(*)(unsigned);
            ReadDonation take=nullptr;
            *(FARPROC*)&take=GetProcAddress(guest,"cdmp_take_camp_donation");
            if(take)donation=take((data.flags&1) && (link.status==6 || link.status==3) && link.epoch!=0);
            // Local pipe extension: one resource key and its observed change.
            if(donation)request[0].zero=1;
        }
        if((data.flags&1) && link.status==6) {
            if(link.epoch)request[0].zero|=6;
            using HeroRecord=unsigned(*)();
            if(const auto guest=GetModuleHandleW(L"cdmp.asi")) {
                using PartyPosition=bool(*)(float*);
                PartyPosition readPosition=nullptr;
                *(FARPROC*)&readPosition=GetProcAddress(guest,"cdmp_party_position");
                float xyz[3]{};
                if(readPosition && readPosition(xyz)) {
                    request[0].x=xyz[0]; request[0].y=xyz[1]; request[0].z=xyz[2];
                }
                HeroRecord readHero=nullptr;
                *(FARPROC*)&readHero=GetProcAddress(guest,"cdmp_party_hero_record");
                const unsigned encoded=readHero ? readHero() : 0u;
                const unsigned role=encoded>>8, slot=encoded&0xbfu;
                if(slot>=1 && slot<=32 && role<=2) {
                    request[0].version=role ? 6 : 5;
                    request[0].keys|=role<<2;
                    request[0].keys|=encoded<<24;
                }
            }
        }
    }
    request[0].keys|=static_cast<uint32_t>(link.status)<<8;
    DWORD written{};
    auto deadline=GetTickCount64()+3000;
    if (!WriteFile(pipe,request.data(),sizeof(request),&written,nullptr) || written!=sizeof(request) ||
        (links.multiple && (!WriteFile(pipe,&link.epoch,sizeof(link.epoch),&written,nullptr) ||
                            written!=sizeof(link.epoch))) ||
        (donation && (!WriteFile(pipe,&donation,sizeof(donation),&written,nullptr) || written!=sizeof(donation))) ||
        !Receive(pipe,&result,4,deadline) || result.version!=3 || result.count>result.peers.size() ||
        result.marked>1 || result.reserved>1 ||
        (result.reserved && ((data.keys>>16)&255)!=static_cast<unsigned>(Entry::Ready)) ||
        !Receive(pipe,result.peers.data(),result.count*sizeof(Peer),deadline)) return false;
    for (int i=0;i<result.count;++i) {
        const auto& p = result.peers[i];
        if (p.id<0 || p.name[20] || !(std::abs(p.x)<=100000 && std::abs(p.y)<=100000 &&
            std::abs(p.z)<=100000 && std::abs(p.yaw)<=3.15f && p.life>=-1 && p.life<=1)) return false;
    }
    if (result.marked && (!Receive(pipe,&target,sizeof(target),deadline) || !(std::abs(target.x)<=100000 &&
                              std::abs(target.y)<=100000 && std::abs(target.z)<=100000))) return false;
    if (!Receive(pipe,&hud,4,deadline) || hud.count>hud.rows.size() || hud.world>7 || (hud.flags>1 && !(hud.flags==3 && request[0].version>=5 && hud.world==6)) ||
        (hud.count && hud.selfIndex>=hud.count) ||
        !Receive(pipe,hud.rows.data(),hud.count*sizeof(HudRow),deadline)) return false;
    for (unsigned i=0;i<hud.count;++i) {
        const auto &row=hud.rows[i];
        if (row.name[20] || row.id<0 || row.flags>15 || row.ping < -1 || row.ping>60000 ||
            !(row.hp>=0 && row.hp<=row.maxHp && row.maxHp<=1000000)) return false;
    }
    CampFrame stock{};
    if((request[0].zero&2) && !Receive(pipe,&stock,sizeof(stock),deadline))return false;
    if(!balances.receive(stock,link.epoch,GetTickCount64()))return false;
#ifdef COOP_CAMP_TRACE
    static CampFrame previous{};
    if(stock.epoch && (stock.epoch!=previous.epoch || stock.world!=previous.world || stock.revision!=previous.revision)){
        static FILE* output=[]{
            wchar_t path[MAX_PATH]{};
            auto n=GetModuleFileNameW(nullptr,path,MAX_PATH);
            if(!n || n>=MAX_PATH || !wcsrchr(path,L'\\'))return static_cast<FILE*>(nullptr);
            wcsrchr(path,L'\\')[1]=0;
            auto file=std::wstring(path)+L"CampSync-R9-"+std::to_wstring(GetCurrentProcessId())+L"-"+
                std::to_wstring(GetTickCount64())+L".log";
            return _wfsopen(file.c_str(),L"wbx",_SH_DENYWR);
        }();
        if(output){
            std::fprintf(output,"revision=%lld",static_cast<long long>(stock.revision));
            for(unsigned i=0;i<5;i++)std::fprintf(output," %u=%u(+%lld)",11+i,stock.stock[i],static_cast<long long>(stock.donated[i]));
            std::fprintf(output,"\n");std::fflush(output);
        }
    }
    previous=stock;
#endif
    if(links.multiple) {
        if(const auto guest=GetModuleHandleW(L"cdmp.asi")) {
            using Slow=void(*)(unsigned);
            Slow setSlow=nullptr;
            *(FARPROC*)&setSlow=GetProcAddress(guest,"cdmp_party_slow");
            if(setSlow) setSlow(hud.flags==3 && !(request[0].keys & 0x40000000u) ? 1u : 0u);
        }
        hud.flags&=1;
    }
    // CDMP draws the real peer. A second projected figure would duplicate it.
    if (link.status!=0) result.count=0;
    return true;
}

bool OpenPanel(const fs::path& panel,unsigned build,HWND owner=nullptr,bool quiet=false) {
    std::array<BYTE,16> bytes;
    if (!BCRYPT_SUCCESS(BCryptGenRandom(nullptr,bytes.data(),16,BCRYPT_USE_SYSTEM_PREFERRED_RNG))) return false;
    const auto id = Hex(bytes);
    const auto path = LR"(\\.\pipe\CrimsonCoop-)" + id;
    PSECURITY_DESCRIPTOR desc{};
    if (!ConvertStringSecurityDescriptorToSecurityDescriptorW(
        L"D:P(A;;GA;;;OW)",SDDL_REVISION_1,&desc,nullptr)) return false;
    SECURITY_ATTRIBUTES attr{sizeof(SECURITY_ATTRIBUTES),desc,FALSE};
    Handle pipe{CreateNamedPipeW(path.c_str(),PIPE_ACCESS_DUPLEX|FILE_FLAG_FIRST_PIPE_INSTANCE,
        PIPE_TYPE_BYTE|PIPE_NOWAIT|PIPE_REJECT_REMOTE_CLIENTS,1,4096,4096,2000,&attr)};
    LocalFree(desc);
    if (pipe.value==INVALID_HANDLE_VALUE) return false;
    auto cmd = L"\"" + panel.wstring() + L"\" --game " + id;
    if (owner) cmd+=L" --surface "+std::to_wstring(reinterpret_cast<uintptr_t>(owner))+
                     (quiet ? L" quiet" : L" menu");
    STARTUPINFOW si{}; si.cb=sizeof(si);
    PROCESS_INFORMATION proc{};
    if (!CreateProcessW(panel.c_str(),cmd.data(),nullptr,nullptr,FALSE,0,nullptr,
        panel.parent_path().c_str(),&si,&proc)) return false;
    Handle child{proc.hProcess}, thread{proc.hThread};
    ULONG pid{};
    auto deadline=GetTickCount64()+20000;
    while (!ConnectNamedPipe(pipe.value,nullptr)) {
        auto status=GetLastError();
        if (status==ERROR_PIPE_CONNECTED) break;
        if (status!=ERROR_PIPE_LISTENING || GetTickCount64()>=deadline ||
            WaitForSingleObject(child.value,20)!=WAIT_TIMEOUT) return false;
    }
    if (!GetNamedPipeClientProcessId(pipe.value,&pid) || pid!=proc.dwProcessId) return false;
    Overlay overlay;
    RosterHud roster;
    // The timer borrows the panel process handle. Disarm it before that
    // handle closes on every exit path, including a broken pipe.
    struct PanelEntry {
        bool online=false;
        void revoke() {
            if(online && GetEnvironmentVariableW(L"CRIMSON_STEAM_MOD",nullptr,0))
                SetEnvironmentVariableW(L"CRIMSON_LOBBY_CLOSED",L"1");
        }
        ~PanelEntry() { revoke(); DisconnectEntry(); }
    } panelEntry;
    // The F8 press which created the panel must not immediately hide it.
    bool awaitRelease = true;
    uint32_t previous = 0;
    while (WaitForSingleObject(child.value,0)==WAIT_TIMEOUT) {
        MSG msg;
        while (PeekMessageW(&msg,nullptr,0,0,PM_REMOVE)) {
            TranslateMessage(&msg);
            DispatchMessageW(&msg);
        }
        HWND game = GameWindow();
        const auto sample = build ? ReadSample() : Sample{};
        const bool f8 = (GetAsyncKeyState(VK_F8)&0x8000) != 0;
        if (!f8) awaitRelease = false;
        else if (!game) awaitRelease = true;
        uint32_t keys = game ? (f8 && !awaitRelease ? 1:0) |
                               (GetAsyncKeyState(VK_F9)&0x8000 ? 2:0) : 0;
        Input data=Pack(sample,build!=0,keys & ~previous);
        data.keys|=static_cast<uint32_t>(UpdateEntry(game,sample.inWorld,sample.hasPosition,false))<<16;
        previous = keys;
        if (data.keys & 1) AllowSetForegroundWindow(proc.dwProcessId);
        Frame frame;
        Point mark{};
        HudState hud{};
        if (!Sync(pipe.value,data,frame,mark,hud)) return false;
        if(hud.flags) panelEntry.online=true;
        else if(panelEntry.online) { panelEntry.revoke(); panelEntry.online=false; }
        if (!hud.flags && ((data.keys>>16)&255)==static_cast<unsigned>(Entry::Waiting)) DisconnectEntry();
        const auto phase=UpdateEntry(game,sample.inWorld,sample.hasPosition,frame.reserved==1 && hud.flags,child.value);
        if (hud.flags && !sample.hasPosition) hud.flags|=static_cast<uint8_t>(phase<<4);
#ifdef COOP_PIPE_TEST
        return !frame.count && !frame.marked;
#endif
        overlay.Draw(game,sample,frame,mark);
        roster.Draw(game,hud);
        Sleep(game && sample.hasPosition && (frame.count || frame.marked) ? 16 : 32);
    }
    return false;
}

#ifndef COOP_PIPE_TEST
DWORD WINAPI Main(void*) {
    try {
        wchar_t path[32768]{};
        DWORD length = GetModuleFileNameW(nullptr,path,32768);
        if (!length || length>=32768) return 0;
        fs::path exe(path);
        if (_wcsicmp(exe.filename().c_str(),L"CrimsonDesert.exe")) return 0;
        wchar_t role[12]{};
        GetEnvironmentVariableW(L"CRIMSON_WORLD_ROLE",role,12);
        const bool host=wcscmp(role,L"host")==0;
        const bool guest=wcscmp(role,L"guest")==0;
        const bool automatic=GetEnvironmentVariableW(L"CRIMSON_PLAYER_ADDRESS",nullptr,0)>0 &&
                             GetEnvironmentVariableW(L"CRIMSON_PLAYER_NAME",nullptr,0)>0;
        SetThreadDpiAwarenessContext(DPI_AWARENESS_CONTEXT_PER_MONITOR_AWARE_V2);
        auto panel=exe.parent_path()/L"CrimsonCoop"/L"CoopPanel.exe";
        unsigned build=0;
        bool checked=false,opened=false;
        auto delayed=GetTickCount64()+12000;
        const auto prepare=[&] {
            if (checked) return;
            checked=true;
            build=Build(exe);
            SetGameBuild(build);
            if (guest) PrepareEntry(build);
            if (build==4090 && (guest || host)) StartWorldLink(host);
        };
        if (host) {
            prepare();
            if (build==4090) PublishHost();
            return 0;
        }
        const bool integrated=guest && !steam_boot::guestModule.empty();
        if (integrated && !steam_boot::startGuest()) {
            MessageBoxW(nullptr,L"联机组件加载失败。请退出本次游戏并重新校验 MOD。",L"CrimsonCoop",MB_ICONWARNING);
            return 1;
        }
        bool down=true;
        for (;;) {
            HWND game=GameWindow();
            bool key = (GetAsyncKeyState(VK_F8)&0x8000)!=0;
            bool pressed = game && key && !down;
            if (pressed || ((guest || automatic) && GetTickCount64()>=delayed)) prepare();
            if (pressed || (automatic && !opened && game && build &&
                    (ReadSample().hasPosition || (integrated && EntryMenuReady(game))))) {
                opened=true;
                OpenPanel(panel,build,game,!pressed);
                key=true;
            }
            down=key;
            Sleep(50);
        }
    } catch (...) { return 1; }
}
#endif
}
#ifdef COOP_PIPE_TEST
int wmain(int argc,wchar_t** argv) {
    const bool staged=argc==4 && !wcscmp(argv[1],L"--steam-slots-test");
    if (staged || (argc==2 && !wcscmp(argv[1],L"--profile-test"))) {
        const fs::path original=steam_boot::env(L"LOCALAPPDATA");
        if (original.filename()!=L"CrimsonBootFixture" &&
            original.parent_path().parent_path().filename()!=L"CrimsonBootFixture") return 3;
        const auto run=std::wstring(16,L'a');
        const auto mod=original/L"CrimsonCoop"/L"Mod";
        const auto trial=staged?mod/L"SteamSlots"/run:mod/L"BlankTrial";
        const bool originalTest=staged || fs::is_directory(trial);
        const auto lastUser=steam_boot::env(L"USERPROFILE");
        const auto roaming=steam_boot::env(L"APPDATA");
        const std::wstring token=staged?argv[3]:L"";
        if (originalTest && token!=L"missing") {
            const auto file=trial/(L"ready-"+std::to_wstring(GetCurrentProcessId())+L".flag");
            Handle flag{CreateFileW(file.c_str(),GENERIC_WRITE,0,nullptr,CREATE_NEW,FILE_ATTRIBUTE_NORMAL,nullptr)};
            if (flag.value==INVALID_HANDLE_VALUE) return 9;
            DWORD wrote{};
            if (staged && !WriteFile(flag.value,token==L"bad"?"wrong":"ready",5,&wrote,nullptr)) return 9;
        }
        const auto message=std::wstring(staged?L"CD2":L"CD1")+L"\ncrimson.meriadoc.net:31337\nUser0\n192.0.2.9:31337\n"+
            std::wstring(64,L'B')+L"\n"+(staged?argv[2]:L"new")+L"\n3\n"+run+L"\n"+std::wstring(16,L'b');
        steam_boot::Fields parsed;
        if (steam_boot::parse(message+L"\ninvalid",parsed) ||
            steam_boot::parse(message.substr(0,message.size()-1)+L".",parsed)) return 4;
        if (!steam_boot::activate(message,original)) return 5;
        const auto profile=original/L"CrimsonCoop"/L"Mod"/L"ServerData"/L"Players"/run/L"Profile";
        if (steam_boot::activationAck()!=(staged?3:originalTest?2:1) ||
            steam_boot::env(L"USERPROFILE")!=(originalTest?lastUser:profile.wstring()) ||
            (originalTest && (steam_boot::env(L"LOCALAPPDATA")!=original.native() ||
                              steam_boot::env(L"APPDATA")!=roaming)) ||
            steam_boot::env(L"CRIMSON_WORLD_ROLE")!=L"guest" ||
            steam_boot::env(L"CRIMSON_MESH")!=L"3" || GetModuleHandleW(L"cdmp.asi")) return 6;
        if (staged) {
            const auto active=steam_boot::slotFlag(trial,true);
            if (fs::exists(steam_boot::slotFlag(trial,false)) || !steam_boot::slotPermit(active)) return 6;
            if (token==L"withdraw" && !MoveFileW(active.c_str(),(trial/L"withdrawn.flag").c_str())) return 6;
        }
        PrepareEntry(4090);
        if (UpdateEntry(nullptr,false,false,false)!=1) return 7;
        // Without the actual game writing its log an entry must not be released.
        return UpdateEntry(nullptr,false,false,true)==7 && steam_boot::env(L"CRIMSON_JOIN_APPROVED").empty()?0:8;
    }
    if (argc!=3 || Build(argv[1])!=4090) return 1;
    if (!OpenPanel(argv[2],4090)) return 2;
    return 0;
}
#else
// Read-only source for the native camp adapter. Never expose player inventories.
extern "C" __declspec(dllexport) bool CrimsonReadCampStock(coop::CampFrame* out,unsigned size) {
    if(!out || (size!=sizeof(*out) && size!=offsetof(coop::CampFrame,donated)))return false;
    const auto link=coop::ReadWorldLink();
    const auto frame=balances.read(link.status==6 ? link.epoch : 0,GetTickCount64());
    std::memcpy(out,&frame,size);
    return frame.epoch!=0;
}
extern "C" __declspec(dllexport) void InitializeASI() {
    static LONG once{};
    if (InterlockedExchange(&once,1)) return;
    // Only this synchronous ASI entry point can opt in before the title reads
    // its save root. Never switch profiles from F8 or the later game thread.
    try { steam_boot::selectMode(); } catch (...) {}
    Handle worker{CreateThread(nullptr,0,Main,nullptr,0,nullptr)};
}
#endif

