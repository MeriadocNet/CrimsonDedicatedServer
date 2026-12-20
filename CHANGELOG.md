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
