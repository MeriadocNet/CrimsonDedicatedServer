// Graphics-only experiment for the project's two verified 4090 copies.
// Null keeps the CPU update clock independent of presentation.
// Ultimate ASI Loader calls InitializeASI once at startup. Never switch APIs.
#include <windows.h>
#include <bcrypt.h>
#include <cmath>
#include <intrin.h>
#include <cstdint>
#include <cstdio>
#include <cwchar>
#include <cstring>
#include <initializer_list>
#include <new>
#include <safetyhook.hpp>

namespace {
using u32 = std::uint32_t;
using addr = std::uintptr_t;
constexpr addr kOptions = 0x723C4B8;     // startup bool option collection
constexpr addr kDevice = 0x6FC35B8;      // GraphicsDevice*
constexpr addr kGraphicsAPI = 0x6ED1FC9;
constexpr addr kShaderTarget = 0x6ED1FA0;
constexpr addr kNullOptionName = 0x5D02E20;
constexpr char kName[] = "@@@NO_SVC_COMMAND_81";  // select the engine's Null backend
addr image{};
HANDLE trace = INVALID_HANDLE_VALUE;
ULONGLONG begin{};

template<class T>
T at(addr location) {
    return *reinterpret_cast<volatile T*>(location);
}

void note(const char* phase, unsigned a=0, unsigned b=0) {
    if (trace == INVALID_HANDLE_VALUE) return;
    char line[192];
    const int n = sprintf_s(line, "%llu ms  %s  %u  %u\r\n",
                            GetTickCount64() - begin, phase, a, b);
    if (n > 0) {
        DWORD bytes{};
        WriteFile(trace, line, static_cast<DWORD>(n), &bytes, nullptr);
        FlushFileBuffers(trace);
    }
}

bool supported() {
    wchar_t host[MAX_PATH]{};
    const auto n = GetModuleFileNameW(nullptr, host, MAX_PATH);
    constexpr wchar_t suffix[] = L"\\ServerData\\ModClient\\bin64\\CrimsonDesert.exe";
    if (!n || n >= MAX_PATH) return false;
    if (n < wcslen(suffix) || _wcsicmp(host+n-wcslen(suffix), suffix)) {
        constexpr wchar_t client[] = L"\\Client\\bin64\\CrimsonDesert.exe";
        wchar_t expected[MAX_PATH]{};
        if (n < wcslen(client) || _wcsicmp(host+n-wcslen(client),client) ||
            GetEnvironmentVariableW(L"CRIMSON_NULL_PROJECT_EXE",expected,MAX_PATH)!=n ||
            _wcsicmp(host,expected)) return false;
    }
    image = reinterpret_cast<addr>(GetModuleHandleW(nullptr));
    auto header = reinterpret_cast<const IMAGE_NT_HEADERS64*>(
        image + reinterpret_cast<const IMAGE_DOS_HEADER*>(image)->e_lfanew);
    return header->Signature == IMAGE_NT_SIGNATURE &&
           header->FileHeader.TimeDateStamp == 0x6B2386B5 &&
           header->OptionalHeader.SizeOfImage == 0x13C1F000 &&
           !memcmp(reinterpret_cast<const void*>(image+kNullOptionName), kName, sizeof kName);
}

// Lookup by the actual option name, never by a guessed index. The table
// grows while the game registers its defaults. Reject an incomplete table.
addr findNullOption(u32& count) {
    const addr table = image + kOptions;
    const addr items = at<addr>(table+0x18);
    count = at<u32>(table+4);
    if (!items || count < 4 || count > 512) return 0;
    addr match = 0;
    for (u32 i = 0; i < count; ++i) {
        const addr item = at<addr>(items+8*i);
        if (!item) return 0;
        const addr key = at<addr>(item+8);
        if (!key) return 0;
        const auto str = reinterpret_cast<const char*>(at<addr>(key));
        if (str && !_strnicmp(str, kName, sizeof kName)) {
            if (match) return 0;
            match = item+0x10;
        }
    }
    if (at<addr>(table+0x18) != items || at<u32>(table+4) != count) return 0;
    return match;
}

bool writableData(addr field) {
    MEMORY_BASIC_INFORMATION page{};
    return VirtualQuery(reinterpret_cast<void*>(field), &page, sizeof page) == sizeof page &&
           page.State == MEM_COMMIT && page.Type == MEM_PRIVATE && page.Protect == PAGE_READWRITE;
}

bool writableSetting(addr field) {
    MEMORY_BASIC_INFORMATION page{};
    return VirtualQuery(reinterpret_cast<void*>(field), &page, sizeof page)==sizeof page &&
           page.AllocationBase==reinterpret_cast<void*>(image) && page.Type==MEM_IMAGE &&
           page.State==MEM_COMMIT && (page.Protect==PAGE_READWRITE || page.Protect==PAGE_WRITECOPY);
}

namespace null_title {
void attachOnOwner();
void start(addr device);
}
#include "null_draw.inl"
#include "null_video.inl"
#include "null_upload.inl"

// The optional PC pipeline warmup queues GPU jobs from pso_to_precompile.xml.
// On Null, no GPU consumer will finish them. Choose the built-in no-warmup
// path before the first request. Leave all queue entries and completion
// checks entirely with the engine.
bool configureNullWarmup(addr device) {
    const auto option=image+0x708C190;
    const auto enabled=option+0x38;
    if (at<addr>(image+kDevice)!=device || at<addr>(device)!=image+0x62AADC8 ||
        at<unsigned char>(device+0x58)!=1 || at<unsigned char>(device+0x10)!=1 ||
        at<unsigned char>(image+kGraphicsAPI)!=1 || !writableSetting(enabled) ||
        at<addr>(option)!=image+0x5D0A128 || at<unsigned char>(enabled)>1 ||
        at<unsigned char>(enabled+1)!=1) return false;
    const auto prior=_InterlockedCompareExchange8(reinterpret_cast<volatile char*>(enabled),0,1);
    const auto current=at<unsigned char>(enabled);
    note("null_pso_warmup",prior,current);
    return current==0;
}

// Keep the platform's CPU asset format during metadata loading. Select
// Null as the pipeline target after the last shader worker has finished.
// Never change the device API, or touch a D3D12/Vulkan instance.
bool matchNullTarget(addr device) {
    if (at<unsigned char>(image+kGraphicsAPI) != 1 ||
        at<unsigned char>(image+kGraphicsAPI+1) != 1 ||
        at<addr>(image+kDevice) != device ||
        at<addr>(device) != reinterpret_cast<addr>(drawInterface.methods) ||
        at<unsigned char>(device+0x58) != 1) return false;
    const addr target = image+kShaderTarget;
    const u32 settings = at<u32>(target);
    const u32 pair = (settings>>8)&0xffff;
    if (pair == 0x0101) return true;
    if (pair != 0x0202 && pair != 0x0403) return false;
    if (!writableSetting(target)) return false;
    const u32 desired = (settings & 0xff0000ffu) | 0x00010100u;
    const auto previous = InterlockedCompareExchange(reinterpret_cast<volatile LONG*>(target),
                                                      static_cast<LONG>(desired), static_cast<LONG>(settings));
    return static_cast<u32>(previous) == settings;
}

// The shipping Null backend (4090) builds 12 bindless layouts, omitting
// sampler space 13. Common sampler startup still uses that space. Ask the
// Null manager to create one *additional* layout in its own allocator.
// No borrowed pointers are installed in it. Its usual destructor owns it.
bool completeNullSamplers(addr device) {
    constexpr unsigned slot = 13;
    constexpr unsigned capacity = 64;
    constexpr addr nullManager = 0x62AB7E0;
    constexpr addr nullLayout = 0x62AB818;
    constexpr addr samplerEntry = 0x6EF3158;
    if (at<u32>(image + samplerEntry) != 0x04005f0d ||
        at<u32>(image + 0x5B5B658 + 4*slot) != capacity) return false;

    const ULONGLONG start = GetTickCount64();
    while (GetTickCount64() - start < 1500) {
        if (at<addr>(image+kDevice) != device ||
            at<addr>(device) != image + 0x62AADC8 ||
            at<unsigned char>(device+0x58) != 1) return false;
        const auto manager = at<addr>(device+0x2b8);
        if (!manager || !at<addr>(manager+0x88)) { YieldProcessor(); continue; }
        if (at<addr>(manager) != image + nullManager ||
            at<addr>(manager+0x90) != device || at<u32>(manager+0x98) != 12 ||
            at<u32>(manager+0x10) < 2 || at<addr>(manager+0x80) ||
            !writableData(manager+0x80)) return false;
        for (const unsigned i : {0u, 1u, 2u, 3u, 4u, 5u, 6u, 7u, 9u, 10u, 12u, 14u}) {
            const addr layout = at<addr>(manager+0x18+i*8);
            if (!layout || at<addr>(layout) != image + nullLayout ||
                at<unsigned char>(layout+0x21) != i) return false;
        }

        // Mirror the single-range description consumed by the Null factory.
        // Input vector contents are non-owning. The compiled copy is released
        // after the factory deep-copies it into both frame heaps.
        struct Binding {
            unsigned char unused, kind, flags, reserved, view, table;
            unsigned short pad;
            u32 space, offset, first, last, startIndex, count, baseIndex, stride;
            unsigned char extra[0x58-0x28];
        } range{};
        static_assert(sizeof(range) == 0x58);
        range.kind = at<unsigned char>(image+samplerEntry+1);
        range.view = at<unsigned char>(image+samplerEntry+2);
        range.table = at<unsigned char>(image+samplerEntry+3);
        range.space = slot;
        range.last = capacity-1;
        range.count = capacity;
        range.stride = 1;
        struct Description {
            Binding* binding;
            u32 size, reserved, count, ranges, offsets[4], mask, ordinal, index;
        } desc{&range, 1, 1, capacity, 1, {}, 0x7ff, 12, 0xffffffff};
        static_assert(sizeof(desc) == 0x38);
        alignas(16) unsigned char compiled[0x40]{};
        using Compile = void* (*)(void*, const Description*);
        using Register = void (*)(addr, unsigned char, const void*);
        using Release = void (*)(void*);
        const auto compile = reinterpret_cast<Compile>(image + 0x3D28080);
        const auto add = reinterpret_cast<Register>(image + 0x3D311C0);
        const auto release = reinterpret_cast<Release>(image + 0x3D2A7C0);
        compile(compiled, &desc);
        if (at<u32>(reinterpret_cast<addr>(compiled)+0xc) == capacity &&
            at<addr>(image+kDevice) == device && at<addr>(device+0x2b8) == manager &&
            !at<addr>(manager+0x80) && at<u32>(manager+0x98) == 12)
            add(manager, slot, compiled);
        release(compiled+0x30);
        const auto added = at<addr>(manager+0x80);
        return added && at<addr>(added) == image+nullLayout &&
               at<unsigned char>(added+0x21) == slot && at<addr>(added+0x200) == added;
    }
    return false;
}

#include "null_worker.inl"

DWORD WINAPI graphicsStartup(void* arg) {
    const bool enable = arg != nullptr;
    wchar_t logPath[MAX_PATH]{};
    const DWORD n = GetEnvironmentVariableW(L"CRIMSON_RENDER_LOG", logPath, MAX_PATH);
    if (!n || n >= MAX_PATH) return 0;
    trace = CreateFileW(logPath, GENERIC_WRITE, FILE_SHARE_READ, nullptr, CREATE_NEW,
                        FILE_ATTRIBUTE_NORMAL, nullptr);
    if (trace == INVALID_HANDLE_VALUE) return 0;
    begin = GetTickCount64();
    note(enable ? "null_requested" : "inspect_only");
    addr previous = 0;
    u32 count = 0, previousCount = 0;
    bool checked = false, changed = false;
    for (unsigned i=0; GetTickCount64() - begin < 60000; ++i) {
        __try {
            const auto api = at<unsigned char>(image+kGraphicsAPI);
            const auto device = at<addr>(image+kDevice);
            if (device) {
                const auto deviceApi = at<unsigned char>(device+0x58);
                const auto table = at<addr>(device)-image;
                if ((deviceApi == 1 && table == 0x62AADC8) ||
                    (deviceApi == 2 && table == 0x63144F0) ||
                    (deviceApi == 3 && table == 0x6314D30)) {
                    const bool fill = changed && deviceApi == 1 && api == 1;
                    note("device_created", api, deviceApi);
                    note("device_verified", deviceApi, api == deviceApi);
                    note("shader_target", at<unsigned char>(image+kShaderTarget+1),
                         at<unsigned char>(image+kShaderTarget+2));
                    if (fill) {
                        wchar_t warmup[2]{};
                        if (GetEnvironmentVariableW(L"CRIMSON_NULL_NO_PSO_WARMUP",warmup,2)==1 &&
                            warmup[0]==L'1' && GetEnvironmentVariableW(L"CRIMSON_NULL_PROJECT_EXE",nullptr,0)>1 &&
                            !configureNullWarmup(device)) note("null_pso_unavailable");
                        wchar_t early[2]{};
                        if (GetEnvironmentVariableW(L"CRIMSON_NULL_EARLY_CPU",early,2)==1 && early[0]==L'1' &&
                            !selectCpuFrameTime(device,"null_clock_early"))
                            note("null_clock_early_unavailable");
                        const auto ready = completeNullSamplers(device);
                        note(ready ? "sampler_ready" : "sampler_unavailable", 13, 64);
                        if (ready) {
                            if (GetEnvironmentVariableW(L"CRIMSON_NULL_PROJECT_EXE",nullptr,0)>1)
                                note("null_video_adapter",null_video::prepare(device));
                            const bool ok = prepareNullWorkers(device);
                            note(ok ? "metadata_target" : "metadata_unavailable",
                                at<unsigned char>(image+kShaderTarget+1),
                                at<unsigned char>(image+kShaderTarget+2));
                            // Optional A/B test: only release the initial Null
                            // startup request that we submitted, once consumed.
                            // Neither the device nor its reported API changes.
                            wchar_t once[2]{};
                            if (ok && GetEnvironmentVariableW(L"CRIMSON_NULL_ONCE", once, 2)==1 &&
                                once[0]==L'1' && previous && previous==findNullOption(count) &&
                                writableData(previous) && at<addr>(image+kDevice)==device &&
                                at<unsigned char>(image+kGraphicsAPI)==1) {
                                const auto was = _InterlockedCompareExchange8(
                                    reinterpret_cast<volatile char*>(previous), 0, 1);
                                note("null_request_released", was, at<unsigned char>(previous));
                            }
                        }
                    }
                } else {
                    note("unknown_device", api, deviceApi);
                }
                break;
            }
            if (api) {
                if (!checked) note("device_selection_already_finished", api, count);
                checked = true;
            }
            if (!checked) {
                const auto selected = findNullOption(count);
                if (count != previousCount) note("options", count, selected != 0);
                if (selected && selected == previous && count == previousCount && writableData(selected)) {
                    note("null_option_found", count, at<unsigned char>(selected));
                    if (enable && !at<addr>(image+kDevice) && !at<unsigned char>(image+kGraphicsAPI)
                        && selected == findNullOption(count)) {
                        // The startup option is consumed before device creation.
                        const auto old = _InterlockedCompareExchange8(reinterpret_cast<volatile char*>(selected),1,0);
                        changed = old == 0;
                        note("null_option_previous_value", static_cast<unsigned char>(old));
                    }
                    checked = true;
                }
                previous = selected;
                previousCount = count;
            }
        } __except(EXCEPTION_EXECUTE_HANDLER) {
            note("unavailable_during_initialization", count);
            break;
        }
        if (changed && checked && GetTickCount64()-begin < 5000) {
            YieldProcessor();
        } else Sleep(checked ? 5 : 1);
    }
    note(enable ? "bootstrap_end" : "end");
    // Null workers may log first use and final destruction after startup.
    // In that case Windows closes this process-owned log handle on exit.
    if (!enable) CloseHandle(trace);
    if (enable && changed && realDevice) serviceNullUploads(realDevice);
    return 0;
}
}

extern "C" __declspec(dllexport) void InitializeASI() {
    static LONG once{};
    wchar_t mode[16]{};
    if (!supported() || InterlockedExchange(&once, 1)) return;
    const DWORD len = GetEnvironmentVariableW(L"CRIMSON_RENDER", mode, 16);
    if (!len || len >= 16) return;
    bool enable = !wcscmp(mode, L"null");
    if (!enable && wcscmp(mode, L"inspect")) return;
    if (enable) null_title::bootstrap();
    auto worker = CreateThread(nullptr, 0, graphicsStartup, enable ? &once : nullptr, 0, nullptr);
    if (worker) CloseHandle(worker);
}
