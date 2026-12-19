// Offline 4090 CPU compiler check. Build from the project root in an x64 VS prompt
// cl /nologo /std:c++17 /EHsc /O2 /MT /W4 tools\shader_test.cpp /Fo.work\shader_test.obj /Fe.work\ShaderTest.exe
#define WIN32_LEAN_AND_MEAN
#define NOMINMAX
#include <windows.h>
#include <bcrypt.h>
#include <wrl/client.h>
#include <dxcapi.h>
#include <algorithm>
#include <cstdio>
#include <cstring>
#include <filesystem>
#include <stdexcept>
#include <string>
#include <vector>
#pragma comment(lib, "bcrypt.lib")

namespace fs = std::filesystem;
using Microsoft::WRL::ComPtr;

// Keep read handles open until the compiler is unloaded. Only the two
// unmodified SDK libraries from the stock 4090 manifest are accepted.
struct StockFile {
    HANDLE handle{INVALID_HANDLE_VALUE};
    StockFile() = default;
    StockFile(const StockFile&) = delete;
    StockFile& operator=(const StockFile&) = delete;
    ~StockFile() { if (handle != INVALID_HANDLE_VALUE) CloseHandle(handle); }
    void verify(const fs::path& path, const std::string& expected) {
        handle = CreateFileW(path.c_str(), GENERIC_READ, FILE_SHARE_READ, nullptr, OPEN_EXISTING,
                             FILE_FLAG_OPEN_REPARSE_POINT | FILE_FLAG_SEQUENTIAL_SCAN, nullptr);
        BY_HANDLE_FILE_INFORMATION info{};
        if (handle == INVALID_HANDLE_VALUE || !GetFileInformationByHandle(handle, &info) ||
            info.dwFileAttributes & (FILE_ATTRIBUTE_REPARSE_POINT | FILE_ATTRIBUTE_DIRECTORY) ||
            info.nFileSizeHigh || !info.nFileSizeLow || info.nFileSizeLow > 64 * 1024 * 1024)
            throw std::runtime_error("Missing or invalid compiler file. Check the complete 4090 installation.");
        std::vector<UCHAR> data(info.nFileSizeLow);
        DWORD read = 0;
        UCHAR digest[32]{};
        if (!ReadFile(handle, data.data(), info.nFileSizeLow, &read, nullptr) || read != info.nFileSizeLow ||
            BCryptHash(BCRYPT_SHA256_ALG_HANDLE, nullptr, 0, data.data(), read, digest, sizeof digest) < 0)
            throw std::runtime_error("Failed to verify compiler files.");
        constexpr char hex[] = "0123456789abcdef";
        std::string actual;
        for (auto value : digest) { actual += hex[value >> 4]; actual += hex[value & 15]; }
        if (actual != expected) throw std::runtime_error("Compiler file differs from stock 4090.");
    }
};

struct Module {
    HMODULE lib;
    explicit Module(const fs::path& path) :
        lib(LoadLibraryExW(path.c_str(), nullptr, LOAD_LIBRARY_SEARCH_SYSTEM32)) {
        if (!lib) throw std::runtime_error("Could not load DXC and DXIL dependencies.");
    }
    ~Module() { FreeLibrary(lib); }
};

int main() try {
    const auto folder = fs::current_path() / L"Client" / L"bin64";
    const auto compilerPath = folder / L"dxcompiler.dll";
    const auto validatorPath = folder / L"dxil.dll";
    StockFile compilerFile, validatorFile;
    compilerFile.verify(compilerPath, "5888d3e590f5bfd8743484e7f31313996734adec5741506271a5c6368cbe8ba9");
    validatorFile.verify(validatorPath, "1f61b171315ecffabdf56d4216e77d56533e3113f8fe29c5ad34a45c52c91efa");
    Module validator(validatorPath), dxc(compilerPath);
    auto create = reinterpret_cast<DxcCreateInstanceProc>(GetProcAddress(dxc.lib, "DxcCreateInstance"));
    ComPtr<IDxcCompiler3> compiler;
    if (!create || FAILED(create(CLSID_DxcCompiler, IID_PPV_ARGS(&compiler))) || !compiler)
        throw std::runtime_error("IDxcCompiler3 is not available.");
    constexpr char hlsl[] =
        "RWStructuredBuffer<uint> values : register(u0);\n"
        "[numthreads(8,1,1)] void main(uint3 id : SV_DispatchThreadID) {"
        "  values[id.x] = id.x * 3u + 1u; }\n";
    DxcBuffer source{hlsl, sizeof(hlsl)-1, DXC_CP_UTF8};
    LPCWSTR args[]{L"-E", L"main", L"-T", L"cs_6_0", L"-O3", L"-WX"};
    ComPtr<IDxcResult> result;
    HRESULT status = E_FAIL;
    if (FAILED(compiler->Compile(&source, args, _countof(args), nullptr, IID_PPV_ARGS(&result))) ||
        !result || FAILED(result->GetStatus(&status)) || FAILED(status))
        throw std::runtime_error("HLSL compilation or DXIL validation failed.");
    ComPtr<IDxcBlob> blob;
    if (FAILED(result->GetResult(&blob)) || !blob || blob->GetBufferSize() < 32)
        throw std::runtime_error("No compiler output.");
    const auto first = static_cast<const char*>(blob->GetBufferPointer());
    const auto last = first + blob->GetBufferSize();
    constexpr char marker[] = "DXIL";
    if (std::memcmp(first, "DXBC", 4) || std::search(first, last, marker, marker+4) == last)
        throw std::runtime_error("Missing DXIL container.");
    if (GetModuleHandleW(L"d3d12.dll") || GetModuleHandleW(L"d3d11.dll") || GetModuleHandleW(L"dxgi.dll"))
        throw std::runtime_error("A graphics runtime is present in this process. CPU-only check inconclusive.");
    std::printf("PASS 4090 CPU HLSL -> DXIL, cs_6_0, %zu bytes. No D3D11, D3D12 or DXGI module loaded.\n"
                "One independent test shader only. Game startup and cold-cache compilation remain untested.\n",
                blob->GetBufferSize());
    return 0;
} catch (const std::exception& e) {
    std::fprintf(stderr, "ERROR %s\n", e.what());
    return 2;
}
