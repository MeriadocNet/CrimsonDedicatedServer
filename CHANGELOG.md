## v0.2.2-4090 · 保存后停服 / Save before shutdown

**下载** [NewWorld 完整包](https://github.com/MeriadocNet/CrimsonDedicatedServer/releases/download/v0.2.2-4090/CrimsonDedicatedServer-0.2.2-4090-NewWorld.zip)。文件名沿用 0.2.2，请用本次发布页的 SHA-256 核对。旧版 `Update.zip` 只更新大厅。升级前停服并备份完整部署，在独立目录配置新版，保留原世界、玩家数据与证书。

- 先让玩家正常退出并完成角色回传。4090 专用 Null 主机进入世界后，运行 `Stop.cmd` 会关闭联机监听，请求游戏自动保存世界。确认同一槽的新 `save.save` 和 `lobby.save` 均已写完，核验备份和地形后，启动器立即结束本次游戏进程。
- 如果无法确认保存，启动器保留游戏进程。保留启动窗口，查看日志并重试 `Stop.cmd`。联机监听可能已关闭。尚未进入世界或正在使用诊断模式时，仍按原方式请求正常退出。
- 已通过 Windows 本机和 VPS 离线模拟测试。真实游戏停服待验证。发行包不含游戏、DLC 或存档。

### English

Download the [full NewWorld kit](https://github.com/MeriadocNet/CrimsonDedicatedServer/releases/download/v0.2.2-4090/CrimsonDedicatedServer-0.2.2-4090-NewWorld.zip). The filename is unchanged. Check the SHA-256 on this release. The legacy update ZIP covers only the lobby. Stop the old host, back up the entire deployment and set up the new kit in a separate directory. Preserve the original world, player data and certificates.

- Let players exit and finish uploading their characters. Once the dedicated 4090 Null host has loaded the world, `Stop.cmd` closes the listener and requests a world autosave. After verifying both fresh files in one slot, the backup and the terrain cache, the launcher immediately ends its own game process.
- If the save cannot be confirmed, keep the launcher open, check the logs and retry `Stop.cmd`. The game stays open and the listener may already be closed. Diagnostic and pre-world launches retain the normal shutdown path.
- Offline simulations passed on local Windows and a VPS. A live in-game shutdown test is pending. No retail game, DLC or saves are included.

## v0.2.2-4090 · 新世界与 Null 兼容性更新 / NewWorld and Null rendering

**新服**　下载 `CrimsonDedicatedServer-0.2.2-4090-NewWorld.zip`，解压到独立目录。它同时支持以下两种启动方式。详细的存档和地形要求见 [README](README.md)。

- **仅本体**　用不依赖 DLC 的自由探索存档，首次运行 `Launch.cmd`，以后运行 `Start.cmd`。
- **需要 dlc_01**　主机及玩家通过 Steam 安装已获许可的 DLC。可先运行 `Check-DLC.cmd` 完整检查 120 个文件。首次及后续均用 `Start-NewWorld.cmd`。首发的旧 ZIP 缺少这些入口。
- **修复**　Null 主机初始化标题媒体时不再查询不存在的硬件适配器。角色网格缺少替代缓冲区时使用原始网格。两批地形就绪后，隐藏主机避免界面暂停冻结世界。联机组件与渲染器不再争用同一计时接口。
- **升级**　旧增量包只更新大厅。请停服备份，在新目录配置新世界。不要把完整包覆盖到现有部署。两套地形各覆盖 50 块，具体范围见 README。包中不含游戏、DLC 或存档。

### English

Extract `CrimsonDedicatedServer-0.2.2-4090-NewWorld.zip` into a fresh folder. See the [README](README.md) for the required saves and terrain coverage.

- **Base game**　Use a free-roam save with no DLC dependency. Run `Launch.cmd` once, then `Start.cmd`.
- **dlc_01**　Hosts and players need the licensed Steam DLC. Optionally run `Check-DLC.cmd` for all 120 checksums. Use `Start-NewWorld.cmd` for setup and subsequent starts. These commands are in the NewWorld ZIP.
- **Fixes**　Null rendering declines hardware media initialization without a graphics adapter. Streamed models can fall back to their original geometry. After both terrain batches load, the dedicated host keeps the world running through menu pauses. Only one component manages the host's menu timing.
- **Migration**　The original update patch only upgrades the lobby. Stop and back up an existing server before preparing a separate deployment. Each terrain set contains 50 tiles for specific locations. Supply your own game, DLC where required, and save.

## v0.2.2-4090 · 翁卡联机支持 / Oongka support

**Windows x64 · 游戏 1.0.0.4090 · 预发布**

服务端现在能区分克里夫、德米安和翁卡，向同房间玩家转发已确认的角色状态，并在切换时记录英文日志。新客户端会先确认大厅是否支持翁卡，避免向旧服发送无法识别的角色编号。建议两端同时升级。

- **全新部署**　下载 `CrimsonDedicatedServer-0.2.2-4090.zip`，解压到独立目录，按 README 运行 `Launch.cmd`。含运行组件和 50 块碰撞数据。请自行准备正版游戏和已离开序章的 4090 存档。不要使用开篇场景 2164391936 的存档。
- **升级已有服务器**　使用 `CrimsonDedicatedServer-0.2.2-4090-Update.zip`，支持 0.2.0、已启用 R9 的 0.2.1 和 0.2.1 翁卡测试版。正常停服并备份。已开启 R9 的服保持其文件状态。把整个 `Update-0.2.2-4090` 目录解压到 `Start.cmd` 旁，运行 `0-Check.cmd`、`1-Enable.cmd`，再运行检查确认显示 `0.2.2 active`。校验失败时停止操作。用原来的 `Start.cmd` 启动。停服后可用 `2-Restore.cmd` 回退。保留 Original 备份。
- **数据保留**　升级只替换大厅程序及其校验记录，保留世界、角色、营地规则和账本。新服默认关闭营地捐赠。仅限可信测试服在没有旧营地数据且已停服时，将 `camp-rules.example.json` 复制为部署目录下的 `ServerData/Camp/rules.json`。示例适用场景 2164391937，余额从零开始，接受客户端报告的增量。

**验证范围**　已完成本机 16 客户端联调、角色状态与旧协议兼容测试。实际多人游戏中的伙伴模型显示仍待验证。发行包不含游戏、账号或存档。

### English

**Windows x64 · Crimson Desert 1.0.0.4090 · Prerelease**

The lobby distinguishes Kliff, Damiane and Oongka, distributes confirmed character states and logs changes. Updated clients check for Oongka support before reporting the new role to older hosts. Update both sides for the full roster.

- **Fresh install**　Extract `CrimsonDedicatedServer-0.2.2-4090.zip` into a separate directory and follow the README to run `Launch.cmd`. The kit includes runtime components and 50 collision tiles. Supply your licensed game and a 4090 save beyond the prologue. Avoid opening scene 2164391936.
- **Existing server**　Use `CrimsonDedicatedServer-0.2.2-4090-Update.zip` with 0.2.0, active 0.2.1 R9 or the 0.2.1 Oongka test build. Shut down and back up the deployment. Leave R9 enabled if present. Extract the whole `Update-0.2.2-4090` folder beside `Start.cmd`. Run Check, Enable and Check again. Stop on any mismatch. After `0.2.2 active` appears, use the usual `Start.cmd`. Keep Original. To roll back, shut down and run Restore in the same folder.
- **Data**　Only the lobby executable and its manifest entry change. Existing saves, characters, camp rules and ledgers stay intact. Camp donations are off by default on new hosts. Trusted test hosts without prior camp data may copy `camp-rules.example.json` to `ServerData/Camp/rules.json` while stopped. This example trusts client-reported donations, uses scene 2164391937 and starts at zero.

Offline checks covered 16 loopback clients, character updates and compatibility. Live multiplayer model rendering is pending. No game files, accounts or saves are included.

## v0.2.1-4090 · 待测试 / Pending testing

**仅供已有 v0.2.0-4090 的私人测试服和配套客户端升级。** 两端都需更新。游戏在本地扣除物品，服务端按资源点累加食物、木材和矿石，向客户端下发余额和累计捐赠量。背包和个人仓库保持独立。测试配置接受已登录客户端报告的增量，单次上限 10000，无法独立核实扣除。仅邀请可信玩家。

1. 备份并正常停服，退出游戏，等待上传完成。将服务端包中的 `CampSync-R9-Server` 放在 `Start.cmd` 同级，将客户端包中的 `CampSync-R9-Client` 放在 `bin64` 同级。保留目录名。
2. 两端依次运行 `0-Check.cmd` 和 `1-Enable.cmd`。公开示例使用场景 2164391937，首次创建的独立测试账本从零开始。已有规则受保护。启动服务端，再通过 Steam 加入同一世界。测试时不要重新挂载 DMM。
3. 两人分别捐一件高级木材。检查双方 `bin64/CampSync-R9-*.log` 中资源 13 是否依次增加 6 和 12 点（累计）。如无日志，请先暂停捐赠。已做离线测试，双机实测待完成。尚未接入游戏原生资源栏刷新，无额外覆盖层。
4. 恢复前再次正常退出并停服，两端运行 `2-Restore.cmd`。保留账本和备份，已消耗的物品不会通过恢复程序返还。

**Private test upgrade for existing v0.2.0-4090 installations.** Update both sides. The game consumes items locally. The host adds food, timber and ore points and distributes balances and cumulative contributions. Inventories and personal storage stay separate. Only invite trusted players. The host accepts client reports up to 10,000 points per donation without independent debit verification.

1. Back up, shut down the host, exit the game and wait for uploads. Extract `CampSync-R9-Server` beside `Start.cmd` and `CampSync-R9-Client` beside `bin64`. Keep both folder names.
2. Run `0-Check.cmd` then `1-Enable.cmd` on each side. The example uses scene 2164391937 and a separate ledger starting at zero. Existing rules are protected. Start the host and join through Steam. Avoid remounting DMM during testing.
3. Have each player donate one high-grade timber in turn. Check resource 13 in both `bin64/CampSync-R9-*.log` files for cumulative increases of 6 then 12. Stop if logs are missing. Offline checks passed. Two-machine verification and native HUD refresh are pending. No custom overlay is used.
4. After a clean shutdown on both sides, run `2-Restore.cmd` on each. The ledger and backups remain. Restoring binaries does not refund consumed items.

## v0.2.0-4090 · Windows x64

**升级前请备份。服务端和所有客户端需同时升级。** 仅适配游戏 1.0.0.4090。

### 服主更新说明

- 访客席位从 8 个扩展到 16 个，隐藏主机另占一席。旧配置会保留原上限，需要时使用 *Configure-Network.cmd* 调整。游戏端口默认 TCP 和 UDP 31337。
- 专用服增加用户名和密码认证，保留原电脑的角色绑定。服务端控制台支持 `admin add NAME`、`admin remove NAME`、`ban NAME`、`unban NAME`。用玩家名替换 NAME。
- 更新握手并发限制、玩家进出和事件日志，新增角色、凝神及 Boss 战斗状态的协议处理。已做模拟测试，未验证满员长期运行及完整多阶段 Boss 实战。
- 新装请解压 **CrimsonDedicatedServer-4090.zip**，运行 **Launch.cmd**。含运行时和 50 个碰撞区块。请另备正版游戏和已离开序章的自由探索存档，勿使用场景 2164391936。
- 旧服先正常停服，完整备份部署目录，尤其是 `ServerData`、`Client/Coop/Server/private` 和 `server.json`。保留原证书、玩家档与配置。不要用空目录初始化覆盖旧服。

### Host notes

Upgrade the server and every client together. Back up the entire stopped deployment first, including ServerData, the private server directory and server.json. Retain the original identity, players and settings.

- Configure 2–16 guests plus the hidden host. Existing limits remain unchanged until reconfigured. Default port 31337 uses TCP and UDP.
- Dedicated account passwords supplement the existing device binding. The four console commands above manage admin status and bans.
- Updated handshake limits, join/leave logs and event handling for character, focus and boss state. Full-room endurance and multi-phase boss fights remain unverified.
- For a fresh deployment, extract the ZIP and run **Launch.cmd**. Runtimes and 50 collision tiles are included. Supply the licensed game and a shareable free-roam save past the prologue. Avoid scene 2164391936.
