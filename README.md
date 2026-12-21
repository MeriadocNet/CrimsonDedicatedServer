# CrimsonDedicatedServer

[中文](#中文) · [English](#english) · [Download / 下载](https://github.com/MeriadocNet/CrimsonDedicatedServer/releases) · [CrimsonMultiPlayer](https://github.com/MeriadocNet/CrimsonMultiPlayer)

**[v0.2.2-4090 预发布 / Prerelease · 更新与迁移说明 / Release and migration notes](CHANGELOG.md)**

## 中文

本次 0.2.2 修复版沿用 NewWorld 完整包文件名，请核对发布页 SHA-256。旧增量包只更新大厅。停服保存功能需要完整新版，请在独立目录部署并保留原有数据。

《红色沙漠》Windows x64 **1.0.0.4090** 非官方实验性联机主机。需要本机完整正版游戏、有效许可、已登录的 Steam 桌面会话及首次联网。SteamCMD 单独运行不能代替 SteamAPI。发行包不含游戏、账号、密钥或任何存档。

升级前请同时更新客户端，保留现有证书和玩家数据。管理员命令见[更新说明](CHANGELOG.md)。

### 有 DLC 和无 DLC 怎么启动

全新部署请下载 [CrimsonDedicatedServer-0.2.2-4090-NewWorld.zip][kit]。这个完整包支持两种启动方式。解压到游戏目录之外的本地 NTFS 可写目录，备份存档，退出游戏，保持有许可的 Steam 账号在线。请按**世界存档的依赖**选择入口。

| 世界类型 | 首次建服 | 以后启动 | 首次导入的碰撞数据 |
| --- | --- | --- | --- |
| 无 DLC，存档仅需游戏本体 | `Launch.cmd` | `Start.cmd` | `Terrain`，出生区域中心区块 `(-330, -136)` |
| 有 DLC，存档依赖 `dlc_01` | `Start-NewWorld.cmd` | `Start-NewWorld.cmd` | `Terrain-NewWorld`，出生区域中心区块 `(-257, -102)` |

#### 无 DLC，启动本体世界

1. 选用只依赖本体的 4090 自由探索存档。已安装 DLC 的服主也可以选这条路径。
2. 首次双击 **Launch.cmd**，按下方步骤导入存档。以后用 **Start.cmd** 载入已有世界。仅有本体的玩家也能使用这份模板。

#### 有 DLC，启动新世界

1. 在主机的 Steam 中安装并启用持有许可的 `dlc_01`，确认游戏版本仍为 4090，游戏目录中已有 `dlc\dlc_01`。加入这个世界的玩家也需要相应许可和资源。
2. 可先双击 **Check-DLC.cmd**，选择游戏根目录。它逐一核验 120 个 DLC 文件的 SHA-256，完成后退出，不会启动游戏或服务器。
3. 首次和以后均双击 **Start-NewWorld.cmd**。它检查 DLC 文件大小和元数据摘要，关联 Steam 已安装的资源，再进入建服或启动流程。若检查失败，请先核对安装目录、DLC 和游戏版本。改用本体入口无法消除存档对 DLC 的依赖。

### 配置世界、模板与网络

1. **准备专用存档。** 完成序章、离开强制剧情和任务演出，进入自由探索后正常保存并退出。目标场景为 `2164391937`。**不要使用开篇场景 `2164391936` 的存档**，否则客户端可能一直提示“场景不同”。无需通关主线。
2. **核对地形。** 表中坐标为区块编号。每组 50 块，原点区域和对应出生区域各 25 块。即使场景相同，其他位置也可能缺少碰撞数据。超出范围的存档需要匹配的地形缓存。初次导入后切换启动脚本不会更换已有世界的缓存。
3. **首次导入。** 按对应入口的提示确认游戏根目录、监听地址和端口。拖入一个存档槽目录，例如 `%LOCALAPPDATA%\Pearl Abyss\CD\save\数字账号\slot102`，内含同一次保存的 `save.save` 和 `lobby.save`。输入 `YES` 后，工具将存档复制到隔离目录并生成 `ServerData\Starter\4090\slot102.cds`，原档不变。**新玩家会收到模板中的角色、装备和任务进度，只选允许分享的档。** 按提示在主机上配置 SteamCMD。
4. **自建服模板校验。** 仅通过可信渠道分发部署根目录生成的 `<服务器证书的 64 位十六进制摘要>.sha256`。文件内容为模板的 SHA-256。玩家将其原名放入 `%LOCALAPPDATA%\CrimsonCoop\TrustedStarters`。默认服直接使用匹配安装器内置的模板摘要，详见[客户端说明][player]。不要分发 `ServerData`、`private`、登录文件或玩家档。
5. **开放加入。** 默认端口为 **TCP 和 UDP 31337**。按需配置防火墙和端口映射。`0.0.0.0` 仅作监听地址。开放加入后，能访问端口的玩家均可申请席位。用 `Configure-Network.cmd` 调整设置，打开 `World-Watch.cmd`，确认地形已绑定且世界就绪后再邀请玩家。
6. **停服与迁移。** 等玩家正常退出并回传个人进度后，运行 `Stop.cmd`。专用 Null 主机进入世界后，停服会关闭联机监听并请求游戏自动保存。核验新存档、备份和地形后，启动器立即结束本次主机游戏进程。如保存失败，保留启动窗口，排查错误后重试 `Stop.cmd`。更换世界或切换存档依赖前，先备份完整部署目录，在新目录重新配置。已有角色单独保存。旧服升级请按[迁移说明](CHANGELOG.md)执行，避免将完整包直接覆盖到运行目录。

### 已实现和限制

- Null 后端、CPU 计时、私有桌面读档、地形碰撞缓存、分阶段彩色日志、世界监控及离线导入导出。
- 2 至 16 个访客席位，隐藏主机单独占位。大厅、玩家状态与位置转发、延迟、断线处理、按玩家保存和回传角色进度。
- 主机保存世界，访客各自加载角色。任务、物理和所有 NPC 的完全一致性尚未验证。16 人为配置上限，未完成满员长时验证。显卡、Steam 认证和游戏更新会影响兼容性。

### 编译环境

Windows x64、Git、VS 2022 桌面 C++ 工作负载、Windows SDK、CMake 3.28+、.NET 10 SDK、PowerShell 7.3+、Python 3.14。下方命令从仓库根目录执行。发行打包还需准备固定版本的上游依赖、游戏、运行时和通过哈希校验的二进制。详见 [BUILD.md](BUILD.md)。编译 Null 模块前，请先按构建说明准备 SafetyHook、Zydis 和 Zycore 源码。

## English

This 0.2.2 fix retains the NewWorld filename. Check the SHA-256 on the release page. The legacy update ZIP covers only the lobby. For save-before-shutdown, deploy the full kit in a separate directory and preserve the existing data.

Unofficial experimental Windows x64 host for **Crimson Desert 1.0.0.4090**. Provide a complete licensed game, an online Steam desktop session and initial network access. SteamCMD alone cannot initialize the game's SteamAPI. No game, credentials, private keys or saves are distributed.

### Launching with or without DLC

For a new deployment, download [CrimsonDedicatedServer-0.2.2-4090-NewWorld.zip][kit]. This full kit supports both startup paths. Extract it to a writable local NTFS folder outside the game. Back up your saves, close the game and keep Steam signed in with a licensed account. **Choose the launcher according to the world save's requirements.**

| World | First setup | Later starts | Collision data used at setup |
| --- | --- | --- | --- |
| Base game only | `Launch.cmd` | `Start.cmd` | `Terrain`, spawn area centered on tile `(-330, -136)` |
| Requires `dlc_01` | `Start-NewWorld.cmd` | `Start-NewWorld.cmd` | `Terrain-NewWorld`, spawn area centered on tile `(-257, -102)` |

#### Without DLC · Base-game world

1. Choose a build 4090 free-roam save that requires only the base game. Hosts with DLC installed can also use this option.
2. Double-click **Launch.cmd** for the first import and follow the setup steps below. Use **Start.cmd** on subsequent launches. Players with only the base game can use this template.

#### With DLC · New world

1. Use Steam to install and enable a licensed copy of `dlc_01` on the host. Confirm the game is still on build 4090 and `dlc\dlc_01` exists under the game folder. Guests need the corresponding license and files too.
2. Optionally run **Check-DLC.cmd** and select the game folder. It verifies the SHA-256 of all 120 DLC files and exits without starting the game or server.
3. Double-click **Start-NewWorld.cmd** for both setup and later starts. It checks file sizes and metadata hashes and links the installed Steam resources. If it stops, check the game path, DLC installation and build. A DLC-dependent save still requires DLC when launched from a different script.

### World, starter template and network setup

1. **Prepare a dedicated save.** Save and exit normally in free roam after the prologue, outside scripted sequences. Target scene `2164391937`. **Avoid opening scene `2164391936`** to prevent a persistent scene mismatch. Completing the campaign is optional.
2. **Check terrain coverage.** The coordinates above are tile indices. Each set covers 25 tiles around the origin and 25 around its sampled spawn. Other locations can need different collision data even in the same scene. A different launcher will not replace an existing world's cache.
3. **Import a slot.** Confirm the game folder, bind address and port when prompted. Drop one slot folder, such as `%LOCALAPPDATA%\Pearl Abyss\CD\save\ACCOUNT\slot102`, containing `save.save` and `lobby.save` from the same save. Type `YES` to copy it to the isolated profile and create `ServerData\Starter\4090\slot102.cds`. The original stays intact. **New guests receive the character, equipment and quest progress. Only use a save you can share.** Configure SteamCMD on the host when prompted.
4. **Verify a self-hosted template.** Share only the generated `<64-hex-server-certificate-hash>.sha256` from the host root through a trusted channel. It contains the starter template's SHA-256. Guests keep the filename and put it in `%LOCALAPPDATA%\CrimsonCoop\TrustedStarters`. The default server uses the checksum embedded in its matching installer. See the [client guide][player]. Keep `ServerData`, `private`, login files and player saves private.
5. **Allow joins.** Configure firewall rules and port forwarding for **TCP and UDP 31337** as needed. Use `0.0.0.0` for binding only. With open join enabled, anyone who can reach the port may request a seat. Adjust settings with `Configure-Network.cmd`. Wait for `World-Watch.cmd` to show terrain binding and world readiness before inviting players.
6. **Stop or migrate.** Wait for players to exit and finish uploading their characters, then run `Stop.cmd`. Once the dedicated Null host has entered the world, stopping closes the listener and requests an in-game autosave. After verifying the fresh save, backup and terrain cache, the launcher immediately ends its own host game process. If saving fails, keep the launcher open, check the error and retry `Stop.cmd`. To change worlds or DLC requirements, back up the entire deployment and provision a fresh folder. Existing characters are stored separately. For upgrades, follow the [migration notes](CHANGELOG.md) and avoid extracting a full kit over an existing server.

### Features and limits

Null rendering, CPU timing, private desktop loading, collision cache, colored startup stages, world monitoring and offline transfer. The host maintains the world and stores separate player progress. Lobby, position/state forwarding, latency and disconnect handling support up to 16 guest seats plus the hidden host. Guests load their own characters. Full quest, physics and NPC parity and sustained 16-player operation remain unverified. Game updates and Steam authentication may affect startup.

### Build

Windows x64, Git, VS 2022 Desktop C++, Windows SDK, CMake 3.28+, .NET 10 SDK, PowerShell 7.3+ and Python 3.14. Run from the repository root. Packaging requires additional pinned inputs listed in [BUILD.md](BUILD.md). Prepare the pinned SafetyHook, Zydis and Zycore sources before building the Null renderer.

~~~powershell
dotnet build coop/Server -c Release
cmake -S mod -B .work/title-release -G "Visual Studio 17 2022" -A x64
cmake --build .work/title-release --config Release
cmake -S coop/Native -B .work/coop-build -G "Visual Studio 17 2022" -A x64
cmake --build .work/coop-build --config Release
~~~

### 许可与致谢 / License and credits

项目代码使用 GPL-3.0-only，第三方组件保留原许可。游戏及相关资产权利归原权利人所有。本项目与游戏开发商和发行商无隶属关系。

Project code is GPL-3.0-only. Third-party materials retain their own terms. Game rights remain with their respective owners. Unofficial and unaffiliated.

[CDMP upstream](https://github.com/itschaoticdev/cdmp/tree/2371474f65b2571739c75b9e3cb29c81d6bd273e) · [Original co-op project](https://github.com/blizz3010/CrimsonDesertCoop) · [Credits](coop/GameKit/CREDITS.md) · [Third-party notices](coop/GameKit/THIRD-PARTY-NOTICES.txt) · [LICENSE](LICENSE)

[kit]: https://github.com/MeriadocNet/CrimsonDedicatedServer/releases/download/v0.2.2-4090/CrimsonDedicatedServer-0.2.2-4090-NewWorld.zip
[player]: https://github.com/MeriadocNet/CrimsonMultiPlayer#readme
