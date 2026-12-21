# 构建说明 / Build notes

请先按 README 编译核心模块。以下为发行构建额外输入。干净检出不含正版客户端、工具缓存、账号或存档。Windows x64，使用 NTFS，在仓库根目录运行 PowerShell 7。保留源文件字节和原始换行，脚本会校验输入哈希。

Build the core targets in README first. The release pipeline additionally needs local inputs below. A checkout excludes the retail game, build caches, accounts and saves. Use PowerShell 7 on NTFS from the repository root. Keep original bytes and line endings for pinned inputs.

1. Git, Visual Studio 2022 C++ x64, Windows SDK, CMake 3.28+, .NET SDK 10 (runtime packs 10.0.16), Python 3.14 x64. Restore packages from NuGet.org.
2. Check out [CDMP 0.5.115](https://github.com/itschaoticdev/cdmp/tree/2371474f65b2571739c75b9e3cb29c81d6bd273e) under .work/cdmp-4090 with core.autocrlf=false. Populate .work/cdmp-public-build/_deps with upstream Git checkouts imgui-src, safetyhook-src, zydis-src and zydis-src/dependencies/zycore. See the exact commit pins in coop/HostKit/build.ps1. Use the upstream CMake configuration to populate its dependency cache.
3. Place Ultimate ASI Loader 9.7.4 x64 winmm.dll in coop/GameKit and ServerData/ModClient/bin64. Copy vendor/Loader-LICENSE.txt to ServerData/ModClient/Ultimate-ASI-Loader-LICENSE.txt. Use a separate licensed build 4090 under Client. Do not publish these directories.
4. Run the appropriate kit build below. Locally rebuilt binaries may differ from release hashes. Review changes, verify the ABI and regenerate receipts and matching pins before redistributing. Do not disable integrity checks.

### 服务端 / Host

服务依赖 .NET 10 和 BouncyCastle.Cryptography 2.7.0。发行包使用已验证的 Null 构建。发行脚本只读取游戏资源大小及摘要，不分发游戏资源包或存档。

Build the host kit and relay, then publish the service into a dedicated staging folder. Use the x64 Native Tools shell for cl. Stage the license files, verified renderer, overlay, world.sha256 receipt and relay outputs listed by tools/package_public.py. A matching release ZIP can supply unchanged notices. The packager downloads hash-pinned runtimes and reads game resource sizes. It excludes game archives and saves.

~~~powershell
pwsh -File coop/HostKit/build.ps1 -Target Host
python coop/Relay/build.py
dotnet publish coop/Server -c Release -r win-x64 --self-contained true -o Client/Coop/Server -p:PublishSingleFile=true -p:EnableCompressionInSingleFile=true -p:IncludeNativeLibrariesForSelfExtract=true
cl /EHsc /std:c++20 /Fe:.work/ShaderTest.exe tools/shader_test.cpp
Copy-Item .work/coop-build/Release/CrimsonCoop.asi Client/Coop/Server/CrimsonWorld.asi
(Get-FileHash Client/Coop/Server/CrimsonWorld.asi).Hash.ToLowerInvariant() | Set-Content -Encoding ascii coop/Native/world.sha256
Copy-Item coop/Relay/CoopRelay.exe,coop/Relay/CoopRelay-source.zip Client/Coop/Server
Copy-Item coop/Relay/BUILD.md Client/Coop/Server/CoopRelay-BUILD.md
python tools/package_public.py --verified-null
~~~

The service directory also requires NOTICES.txt, BouncyCastle-LICENSE.md, CDMP-THIRD-PARTY-NOTICES.txt and COPYING-CDMP.txt before packaging. The output is dist/Host/CrimsonDedicatedServer-4090.zip.

### Null 与 DLC / Null renderer and DLC

渲染器使用 CDMP 构建目录已有的 SafetyHook、Zydis 和 Zycore。请先完成上文第 2 步。用 CMake 3.28 或更高版本，按 README 中的命令将 Release 输出至 `.work/title-release`。打包会验证渲染器、两套独立的地形数据和完整性清单。清单只记录 DLC 文件名、大小和 SHA-256，不包括游戏数据。DLC 资源检查脚本使用发行包内置的 Python。

The renderer uses the same pinned dependency directories as CDMP. Complete step 2, then follow the README to build Release in `.work/title-release` with CMake 3.28 or later. The manifest in `tools/dlc-4090.json` contains names, sizes and SHA-256 hashes only. Supply both 50-tile directories. The private save slot and retail DLC files stay outside the package. The SafetyHook, Zydis and Zycore notices in `coop/GameKit/THIRD-PARTY-NOTICES.txt` also apply to the renderer.
