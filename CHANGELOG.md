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
