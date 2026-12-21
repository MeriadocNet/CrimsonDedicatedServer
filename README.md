# CrimsonDedicatedServer

[中文](#中文) · [English](#english) · [Download / 下载](https://github.com/MeriadocNet/CrimsonDedicatedServer/releases) · [CrimsonMultiPlayer](https://github.com/MeriadocNet/CrimsonMultiPlayer)

**[v0.2.2-4090 预发布 / Prerelease · 更新与迁移说明 / Release and migration notes](CHANGELOG.md)**

## 中文

服务端支持翁卡角色状态和切换日志。已有 0.2.0 或 0.2.1 的服请按更新说明使用增量包，保留现有世界和玩家角色。

《红色沙漠》Windows x64 **1.0.0.4090** 非官方实验性联机主机。需要本机完整正版游戏、有效许可、已登录的 Steam 桌面会话及首次联网。SteamCMD 单独运行不能代替 SteamAPI。发行包不含游戏、账号、密钥或任何存档。

升级前请同时更新客户端，保留现有证书和玩家数据。管理员命令见[更新说明](CHANGELOG.md)。

### 启动与默认存档

1. 从 Releases 下载 CrimsonDedicatedServer-0.2.2-4090.zip，解压到游戏目录之外的本地 NTFS 可写目录。停止其他游戏实例，登录持有许可的 Steam 账号。首次配置前备份个人档。
2. 准备**专用、可分享**的 4090 存档。完成序章，离开任务演出和强制剧情，进入自由探索后正常保存并退出。测试目标场景为 2164391937。**不要用开篇场景 2164391936 的档**，否则客户端可能一直显示“场景不同”。不要求主线全通。内置 50 块碰撞数据只覆盖采样区域，同场景也可能超出覆盖范围。请核对 World-Watch.cmd 的碰撞绑定和世界就绪状态。
3. 双击 **Launch.cmd**，首次选择完整游戏目录、监听地址及端口。按提示拖入一个含 save.save 和 lobby.save 的槽位目录，例如 %LOCALAPPDATA%\Pearl Abyss\CD\save\数字账号\slot102。两个文件必须来自同一次保存。确认 YES 后会复制到服务端隔离目录，并生成 ServerData\Starter\4090\slot102.cds。原目录不改动。新玩家将得到这份档中的角色、装备、任务等数据，务必使用允许分发的档。
4. 按提示在本机配置 SteamCMD。后续双击 Launch.cmd 会保留现有世界。只将根目录生成的 **64 位十六进制文件名.sha256** 通过可信渠道给玩家，文件是公开模板摘要。不要分享 ServerData、private、登录文件或玩家档。自建服首次加入的校验方法见客户端 README。换档请先停服、备份整个目录，在新目录重新配置。已有角色不会自动重置。
5. 默认端口 **TCP 和 UDP 31337**。按需配置防火墙及端口映射。0.0.0.0 仅作监听地址。开放加入允许能到达端口的玩家申请席位。用 Configure-Network.cmd 修改，World-Watch.cmd 观察，Stop.cmd 停服。看到监听成功仍须等待世界加载。

### 已实现和限制

- Null 后端、CPU 计时、私有桌面读档、地形碰撞缓存、分阶段彩色日志、世界监控及离线导入导出。
- 2 至 16 个访客席位，隐藏主机单独占位。大厅、玩家状态与位置转发、延迟、断线处理、按玩家保存和回传角色进度。
- 主机保存世界，访客各自加载角色。任务、物理和所有 NPC 的完全一致性尚未验证。16 人为配置上限，未完成满员长时验证。显卡、Steam 认证和游戏更新会影响兼容性。

### 编译环境

Windows x64、Git、VS 2022 桌面 C++ 工作负载、Windows SDK、CMake 3.24+、.NET 10 SDK、PowerShell 7.3+、Python 3.14。下方命令从仓库根目录执行。发行打包还需准备固定版本的上游依赖、游戏、运行时和通过哈希校验的二进制。详见 [BUILD.md](BUILD.md)。

## English

The lobby now supports Oongka and logs character changes. Existing 0.2.0 and 0.2.1 hosts should use the update archive to preserve their data.

Unofficial experimental Windows x64 host for **Crimson Desert 1.0.0.4090**. Provide a complete licensed game, an online Steam desktop session and initial network access. SteamCMD alone cannot initialize the game's SteamAPI. No game, credentials, private keys or saves are distributed.

### Launch and default save

1. Extract the server release ZIP to a writable local NTFS directory outside the game. Back up saves, close the game and sign into Steam.
2. Use a dedicated, shareable **free-roam** 4090 save after the prologue, outside scripted sequences. The tested target is scene 2164391937. **Do not use opening scene 2164391936**. A completed campaign is optional. The 50 collision tiles cover sampled locations only. Check terrain binding and world readiness with World-Watch.cmd.
3. Double-click **Launch.cmd**. Choose the game folder and network settings. Drop a single slot directory containing a matching save.save and lobby.save pair into the prompt. The usual location is %LOCALAPPDATA%\Pearl Abyss\CD\save\ACCOUNT\slot102. Confirm YES to copy the slot into the isolated host profile and generate ServerData\Starter\4090\slot102.cds. Every new guest receives the template including inventory and quest progress. Only use a save you can share.
4. Configure SteamCMD locally when prompted. Subsequent launches preserve the world. Distribute only the generated 64-hex-name .sha256 file from the host root through a trusted channel. See the client README. Keep ServerData, private, player profiles and login files private. To replace the template, stop, back up and provision a fresh directory. Existing characters are preserved separately.
5. Allow **TCP and UDP 31337** as needed. 0.0.0.0 is a bind address only. Open join accepts seat requests from anyone who can reach the host. Configure-Network.cmd changes settings. Wait for world readiness before connecting. Stop.cmd requests shutdown.

### Features and limits

Null rendering, CPU timing, private desktop loading, collision cache, colored startup stages, world monitoring and offline transfer. The host maintains the world and stores separate player progress. Lobby, position/state forwarding, latency and disconnect handling support up to 16 guest seats plus the hidden host. Guests load their own characters. Full quest, physics and NPC parity and sustained 16-player operation remain unverified. Game updates and Steam authentication may affect startup.

### Build

Windows x64, Git, VS 2022 Desktop C++, Windows SDK, CMake 3.24+, .NET 10 SDK, PowerShell 7.3+ and Python 3.14. Run from the repository root. Packaging requires additional pinned inputs listed in [BUILD.md](BUILD.md).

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
