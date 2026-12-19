// 4090 only. Steam owns the process. The bundled menu is our named-pipe
// client. No shell commands, authentication variables or caller-chosen paths.
namespace steam_boot {
static fs::path guestModule;
static bool localTrial{};
static fs::path activeSlots;
static JoinMode activeMode{};
constexpr wchar_t GuestDigest[]=L"fe2311d9770875c6415158f415ae487ca246170e8afd1b1e64da279424eafc03";

std::wstring env(const wchar_t* key) {
    wchar_t value[1024]{};
    DWORD size=GetEnvironmentVariableW(key,value,1024);
    if (size>=1024) throw std::length_error("environment");
    return value;
}

bool plain(const fs::path& path,bool dir) {
    auto flags=GetFileAttributesW(path.c_str());
    return flags!=INVALID_FILE_ATTRIBUTES && !(flags&FILE_ATTRIBUTE_REPARSE_POINT) &&
        bool(flags&FILE_ATTRIBUTE_DIRECTORY)==dir;
}

bool directory(fs::path path) {
    if (!path.is_absolute() || path.native().starts_with(L"\\\\")) return false;
    while (path!=path.root_path()) {
        if (!plain(path,true) || path.filename()==L".." || path.filename()==L".") return false;
        path=path.parent_path();
    }
    return true;
}

bool noLauncherLog(const fs::path& local) {
    auto log=local/L"Pearl Abyss"/L"log"/(L"Launcher_*_"+std::to_wstring(GetCurrentProcessId())+L".log");
    WIN32_FIND_DATAW info{};
    HANDLE first=FindFirstFileW(log.c_str(),&info);
    if (first!=INVALID_HANDLE_VALUE) { FindClose(first); return false; }
    const DWORD error=GetLastError();
    return error==ERROR_FILE_NOT_FOUND || error==ERROR_PATH_NOT_FOUND;
}

bool hasGameWindow() {
    bool found=false;
    EnumWindows([](HWND w,LPARAM out)->BOOL {
        DWORD pid{}; wchar_t cls[64]{};
        if (GetWindowThreadProcessId(w,&pid) && pid==GetCurrentProcessId() &&
            GetClassNameW(w,cls,64) && !wcscmp(cls,L"WindowsLauncherClassName")) {
            *reinterpret_cast<bool*>(out)=true;
            return FALSE;
        }
        return TRUE;
    },reinterpret_cast<LPARAM>(&found));
    return found;
}

struct Changes {
    static constexpr const wchar_t* names[]={L"USERPROFILE",L"LOCALAPPDATA",L"APPDATA",
        L"CRIMSON_PLAYER_ADDRESS",L"CRIMSON_PLAYER_NAME",L"CRIMSON_PLAYER_ENDPOINT",L"CRIMSON_SERVER_PIN",
        L"CRIMSON_JOIN_MODE",L"CRIMSON_MESH",L"CRIMSON_STEAM_MOD",L"CRIMSON_WORLD_ROLE"};
    std::array<std::wstring,std::size(names)> previous;
    size_t first{},count{};
    bool committed{};
    bool set(const std::array<std::wstring,std::size(names)>& values,bool useOriginal=false) {
        first=count=useOriginal?3:0;
        for (;count<values.size();++count) {
            previous[count]=env(names[count]);
            if (!SetEnvironmentVariableW(names[count],values[count].empty()?nullptr:values[count].c_str())) return false;
        }
        return true;
    }
    ~Changes() {
        if (!committed) while (count>first) {
            --count;
            SetEnvironmentVariableW(names[count],previous[count].empty()?nullptr:previous[count].c_str());
        }
    }
};

using Fields=std::array<std::wstring,9>;
bool parse(const std::wstring& text,Fields& fields) {
    size_t begin=0;
    for (size_t i=0;i<fields.size();++i) {
        const auto end=text.find(L'\n',begin);
        if ((end==text.npos)!=(i+1==fields.size())) return false;
        fields[i]=text.substr(begin,end-begin);
        if (fields[i].empty() || fields[i].find_first_of(L"\r\n\0",0,3)!=text.npos) return false;
        begin=end+1;
    }
    auto hex=[](const std::wstring& v,size_t n) {
        return v.size()==n && v.find_first_not_of(L"0123456789abcdefABCDEF")==v.npos;
    };
    return (fields[0]==L"CD1" || fields[0]==L"CD2") && fields[1].size()<=259 &&
        fields[1].find_first_not_of(L"ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789-.:")==text.npos &&
        fields[2].size()<=20 && fields[3].size()<=21 &&
        fields[3].find_first_not_of(L"0123456789.:")==text.npos && hex(fields[4],64) &&
        (fields[5]==L"new" || fields[5]==L"continue") && (fields[6]==L"3" || fields[6]==L"0") &&
        hex(fields[7],16) && hex(fields[8],16);
}

bool blankReady(const fs::path& original,const fs::path& trial) {
    const auto save=original/L"Pearl Abyss"/L"CD"/L"save";
    const auto held=trial/L"Slots"/L"Original";
    if (!directory(held) || !directory(save)) return false;
    bool found=false;
    for (const auto& item:fs::directory_iterator(save)) {
        if (plain(item.path(),false)) continue;
        auto label=item.path().filename().wstring();
        if (found || !plain(item.path(),true) || label.empty() ||
            label.find_first_not_of(L"0123456789")!=label.npos) return false;
        found=true;
        for (const auto& child:fs::directory_iterator(item.path()))
            if (child.path().filename()!=L"steam_autocloud.vdf" || !plain(child.path(),false)) return false;
    }
    size_t slots=0;
    for (const auto& entry:fs::directory_iterator(held)) {
        if (!directory(entry.path()) || !plain(entry.path()/L"lobby.save",false) ||
            !plain(entry.path()/L"save.save",false)) return false;
        ++slots;
    }
    return found && slots==6;
}

// CD2 is scoped to this process and the run validated by the panel. Keep
// ordinary CD1 and the supervised blank trial independent of this receipt.
fs::path slotFlag(const fs::path& session,bool active) {
    return session/((active?L"active-":L"ready-")+std::to_wstring(GetCurrentProcessId())+L".flag");
}
bool slotPermit(const fs::path& path) {
    Handle marker{CreateFileW(path.c_str(),GENERIC_READ,FILE_SHARE_READ,nullptr,OPEN_EXISTING,
                              FILE_FLAG_OPEN_REPARSE_POINT,nullptr)};
    BY_HANDLE_FILE_INFORMATION info{};
    FILETIME created{},exit{},kernel{},user{};
    DWORD read{};
    char token[6]{};
    return marker.value!=INVALID_HANDLE_VALUE && GetFileType(marker.value)==FILE_TYPE_DISK &&
        GetFileInformationByHandle(marker.value,&info) && info.nNumberOfLinks==1 &&
        !(info.dwFileAttributes&(FILE_ATTRIBUTE_DIRECTORY|FILE_ATTRIBUTE_REPARSE_POINT)) &&
        GetProcessTimes(GetCurrentProcess(),&created,&exit,&kernel,&user) &&
        CompareFileTime(&info.ftLastWriteTime,&created)>=0 &&
        ReadFile(marker.value,token,sizeof(token),&read,nullptr) && read==5 && !std::memcmp(token,"ready",5);
}

bool singleFile(const fs::path& path) {
    return plain(path,false) && fs::hard_link_count(path)==1;
}

bool accountFolder(const fs::path& save,fs::path& account,bool desktopRoot=false,const fs::path& backup={}) {
    if (!directory(save)) return false;
    size_t candidates=0;
    for (const auto& item:fs::directory_iterator(save)) {
        const auto name=item.path().filename().wstring();
        if ((name==L"initialize_input.save" || name==L"user_engine_option_save.xml") && singleFile(item.path()))
            continue;
        if (desktopRoot && name.find_first_not_of(L"0123456789")!=name.npos &&
            (singleFile(item.path()) || plain(item.path(),true))) continue;
        if (name.empty() || name.size()>20 ||
            name.find_first_not_of(L"0123456789")!=name.npos || !plain(item.path(),true)) return false;
        if (++candidates>1 && !desktopRoot) return false;
        account=item.path();
    }
    if (candidates>1) {
        DWORD id{}, bytes=sizeof(id);
        if (RegGetValueW(HKEY_CURRENT_USER,LR"(Software\Valve\Steam\ActiveProcess)",L"ActiveUser",
                         RRF_RT_REG_DWORD,nullptr,&id,&bytes)!=ERROR_SUCCESS || !id) return false;
        account=save/std::to_wstring(id);
        fs::path pinned;
        if (!plain(account,true) || !accountFolder(backup,pinned) || pinned.filename()!=account.filename()) return false;

    }
    return true;
}

bool completeSlots(const fs::path& folder,bool allowCloud,size_t& count,const fs::path& mirror={}) {
    std::array<uint64_t,128> indices{};
    if (!directory(folder)) return false;
    for (const auto& item:fs::directory_iterator(folder)) {
        const auto name=item.path().filename().wstring();
        if (allowCloud && name==L"steam_autocloud.vdf" && singleFile(item.path())) continue;
        if (count>=indices.size() || name.size()<5 || name.size()>14 ||
            _wcsnicmp(name.c_str(),L"slot",4) || name.find_first_not_of(L"0123456789",4)!=name.npos ||
            !plain(item.path(),true)) return false;
        const auto index=std::stoull(name.substr(4));
        if (std::find(indices.begin(),indices.begin()+count,index)!=indices.begin()+count) return false;
        indices[count++]=index;
        for (const auto& child:fs::directory_iterator(item.path())) {
            const auto leaf=child.path().filename();
            if (leaf!=L"save.save" && leaf!=L"lobby.save") return false;
        }
        for (const auto leaf:{L"save.save",L"lobby.save"}) {
            const auto file=item.path()/leaf;
            if (!singleFile(file) || !fs::file_size(file)) return false;
            if (mirror.empty()) continue; // The protected personal copies are never uploaded.
            const auto other=mirror/name/leaf;
            if (!plain(mirror/name,true) || !singleFile(other) || fs::file_size(file)>16*1024*1024 ||
                fs::file_size(file)!=fs::file_size(other)) return false;
            const auto hash=FileDigest(file);
            if (hash.empty() || FileDigest(other)!=hash) return false;
        }
    }
    return true;
}

bool slotProfile(const fs::path& session,JoinMode mode,bool active) {
    const auto mod=session.parent_path().parent_path();
    const auto home=mod.parent_path().parent_path();
    const auto profile=mod/L"ServerData"/L"Players"/session.filename()/L"Profile"/L"AppData"/L"Local";
    const fs::path saves=L"Pearl Abyss/CD/save";
    fs::path desktop,prepared;
    size_t held{},visible{},expected{};
    if (env(L"LOCALAPPDATA")!=home.native() || !directory(session) || !slotPermit(slotFlag(session,active)) ||
        !completeSlots(session/L"Slots"/L"Original",false,held) ||
        !accountFolder(home/saves,desktop,true,session/L"Backup"/L"Steam") || desktop.empty() ||
        !accountFolder(profile/saves,prepared)) return false;
    if (!prepared.empty() && (desktop.filename()!=prepared.filename() ||
        !completeSlots(prepared,true,expected))) return false;
    if (mode==JoinMode::New ? expected!=0 : mode!=JoinMode::Continue || !expected) return false;
    return completeSlots(desktop,true,visible,prepared) && visible==expected;
}

bool checkActiveSlots(JoinMode mode) {
    return !activeSlots.empty() && mode==activeMode && slotProfile(activeSlots,mode,true);
}

bool activate(const std::wstring& message,const fs::path& original) {
    Fields f;
    if (!parse(message,f) || hasGameWindow() || !noLauncherLog(original)) return false;
    const auto data=original/L"CrimsonCoop"/L"Mod"/L"ServerData";
    const auto profile=data/L"Players"/f[7]/L"Profile";
    const auto local=profile/L"AppData"/L"Local";
    const auto room=data/L"Rooms"/f[8];
    const auto guest=room/L"cdmp.asi";
    const auto trial=data.parent_path()/L"BlankTrial";
    const auto pid=std::to_wstring(GetCurrentProcessId());
    const auto permit=trial/(L"ready-"+pid+L".flag");
    const auto session=data.parent_path()/L"SteamSlots"/f[7];
    const bool staged=f[0]==L"CD2", blank=plain(permit,false);
    const bool useOriginal=staged || blank;
    const auto mode=f[5]==L"new"?JoinMode::New:JoinMode::Continue;
    if (blank && (staged || mode!=JoinMode::New || !blankReady(original,trial))) return false;
    if (staged && !slotProfile(session,mode,false)) return false;
    if (!directory(local/L"Pearl Abyss"/L"CD"/L"save") || !directory(room) ||
        !plain(guest,false) || FileDigest(guest)!=GuestDigest || !plain(room/L"cdmp.ini",false) ||
        !noLauncherLog(local) || !noLauncherLog(original)) return false;
    Changes changes;
    if (!changes.set({profile.wstring(),local.wstring(),(profile/L"AppData"/L"Roaming").wstring(),
        f[1],f[2],f[3],f[4],f[5],f[6]==L"3"?L"3":L"",L"1",L"guest"},useOriginal)) return false;
    wchar_t shell[MAX_PATH]{};
    if (FAILED(SHGetFolderPathW(nullptr,CSIDL_LOCAL_APPDATA,nullptr,SHGFP_TYPE_CURRENT,shell)) ||
        _wcsicmp(shell,(useOriginal?original:local).c_str()) || hasGameWindow() || !noLauncherLog(original)) return false;
    if (staged) {
        if (!MoveFileW(slotFlag(session,false).c_str(),slotFlag(session,true).c_str())) return false;
        activeSlots=session;
        activeMode=mode;
        SetSteamSlotCheck(checkActiveSlots);
    } else if (blank) {
        const auto active=trial/(L"active-"+pid+L"-"+f[7]+L".flag");
        if (!MoveFileW(permit.c_str(),active.c_str())) return false;
        SetBlankSlotTrial();
        localTrial=true;
    }
    guestModule=guest;
    changes.committed=true;
    return true;
}

BYTE activationAck() { return !activeSlots.empty()?3:localTrial?2:1; }

bool startGuest() {
    const auto room=guestModule.parent_path();
    return directory(room) && plain(room/L"cdmp.ini",false) && !fs::exists(room/L"cdmp.user.ini") &&
        plain(guestModule,false) && FileDigest(guestModule)==GuestDigest && !GetModuleHandleW(L"cdmp.asi") &&
        LoadLibraryExW(guestModule.c_str(),nullptr,LOAD_LIBRARY_SEARCH_SYSTEM32)!=nullptr;
}

void selectMode() {
    if (!env(L"CRIMSON_WORLD_ROLE").empty() || !env(L"CRIMSON_JOIN_APPROVED").empty() ||
        !env(L"CRIMSON_PLAYER_ADDRESS").empty() || !env(L"CRIMSON_STEAM_MOD").empty()) return;
    wchar_t path[1024]{};
    DWORD size=GetModuleFileNameW(nullptr,path,1024);
    if (!size || size>=1024) return;
    const fs::path exe(path);
    const auto bin=exe.parent_path();
    const auto panel=bin/L"CrimsonCoop"/L"CoopPanel.exe";
    if (_wcsicmp(exe.filename().c_str(),L"CrimsonDesert.exe") ||
        !plain(panel,false) || !plain(panel.parent_path()/L"installed.json",false) ||
        !directory(panel.parent_path()) || fs::exists(bin/L"cdmp.asi") || fs::exists(bin/L"cdmp.ini") ||
        fs::exists(bin/L"cdmp.user.ini") || Build(exe)!=4090) return;
    const fs::path original=env(L"LOCALAPPDATA");
    if (!directory(original) || !noLauncherLog(original) || hasGameWindow()) return;
    std::array<BYTE,16> bytes;
    if (!BCRYPT_SUCCESS(BCryptGenRandom(nullptr,bytes.data(),16,BCRYPT_USE_SYSTEM_PREFERRED_RNG))) return;
    const auto id=Hex(bytes);
    const auto name=LR"(\\.\pipe\CrimsonMode-)" + id;
    PSECURITY_DESCRIPTOR sd{};
    if (!ConvertStringSecurityDescriptorToSecurityDescriptorW(
        L"D:P(A;;GA;;;OW)",SDDL_REVISION_1,&sd,nullptr)) return;
    SECURITY_ATTRIBUTES sa{sizeof(sa),sd,FALSE};
    Handle pipe{CreateNamedPipeW(name.c_str(),PIPE_ACCESS_DUPLEX|FILE_FLAG_FIRST_PIPE_INSTANCE,
        PIPE_TYPE_BYTE|PIPE_NOWAIT|PIPE_REJECT_REMOTE_CLIENTS,1,4096,4096,2000,&sa)};
    LocalFree(sd);
    if (pipe.value==INVALID_HANDLE_VALUE) return;
    auto cmd=L"\""+panel.wstring()+L"\" --steam-boot "+id;
    STARTUPINFOW si{}; si.cb=sizeof(si);
    PROCESS_INFORMATION proc{};
    if (!CreateProcessW(panel.c_str(),cmd.data(),nullptr,nullptr,FALSE,0,nullptr,
            panel.parent_path().c_str(),&si,&proc)) return;
    Handle child{proc.hProcess}, thread{proc.hThread};
    const auto start=GetTickCount64();
    while (!ConnectNamedPipe(pipe.value,nullptr)) {
        const auto error=GetLastError();
        if (error==ERROR_PIPE_CONNECTED) break;
        if (error!=ERROR_PIPE_LISTENING || GetTickCount64()-start>15000 ||
            WaitForSingleObject(child.value,20)!=WAIT_TIMEOUT) return;
    }
    ULONG pid{};
    if (!GetNamedPipeClientProcessId(pipe.value,&pid) || pid!=proc.dwProcessId) return;
    DWORD length{};
    if (!Receive(pipe.value,&length,4,start+150000) || !length || length%2 || length>1536) return;
    std::wstring input(length/2,L'\0');
    if (!Receive(pipe.value,input.data(),length,GetTickCount64()+2000)) return;
    BYTE result=activate(input,original)?activationAck():0;
    DWORD wrote{};
    if (WriteFile(pipe.value,&result,1,&wrote,nullptr) && wrote==1) {
        // Allow the peer to consume the response before closing our handle.
        BYTE confirm{};
        Receive(pipe.value,&confirm,1,GetTickCount64()+1000);
    }
}
} // namespace steam_boot
