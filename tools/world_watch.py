"""Read-only 4090 world monitor. Uses only the embedded Python standard library."""
import argparse
from datetime import datetime
import ipaddress
import json
from pathlib import Path
import re
import stat
import sys
import time


def _number(x, default=None):
    return x if type(x) in (float, int) and -1e13 < x < 1e13 else default


def _count(x):
    return x if type(x) is int and 0 <= x < 2**32 else None


def _title_evidence(events, data):
    timer = (events or {}).get("null_title_timer")
    valid = bool(timer and timer[1:] in ((0, 0), (1, 0), (1, 1)))
    hung = data.get("window_hung")
    cycles = data.get("gui_cycle_delta")
    return dict(title_window=bool(timer[1]) if valid else None,
                title_timer=bool(timer[2]) if valid else None,
                title_begin=None if events is None else "null_title_begin" in events,
                title_tick=None if events is None else "null_title_tick" in events,
                window_hung=hung if type(hung) is bool else None,
                gui_active=cycles > 0 if type(cycles) is int and cycles >= 0 else None)


def _safe(path, root, directory=False):
    if not path.is_relative_to(root):
        raise ValueError
    current = path
    while current != root:
        item = current.lstat()
        if stat.S_ISLNK(item.st_mode) or getattr(item, "st_file_attributes", 0) & 1024:
            raise ValueError
        if current == path and not (stat.S_ISDIR if directory else stat.S_ISREG)(item.st_mode):
            raise ValueError
        current = current.parent


def _read(path, root, limit):
    _safe(path, root)
    with path.open("rb") as f:
        data = f.read(limit + 1)
    if len(data) > limit:
        raise ValueError
    return data


def _json(path, root):
    try:
        data = json.loads(_read(path, root, 262144))
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError, RecursionError):
        return {}


def _unique(folder, pattern, fmt, start, end):
    # Match the timestamp as well as the PID or run suffix. Never merge two sessions.
    valid = []
    for f in folder.glob(pattern):
        try:
            created = datetime.strptime(f.name, fmt).timestamp()
        except (ValueError, OSError, OverflowError):
            continue
        if start - 15 <= created <= end + 2:
            valid.append(f)
    return valid[0] if len(valid) == 1 else None


def _render(path, root):
    events = {}
    for line in _read(path, root, 2 << 20).splitlines():
        match = re.fullmatch(rb"(\d{1,15}) ms +([a-z_]+) +(\d{1,10}) +(\d{1,10})", line)
        if match:
            ms, name, a, b = match.groups()
            events[name.decode()] = (int(ms)/1000, int(a), int(b))
    return events


def _loads(path, root):
    data = _read(path, root, 8 << 20)
    text = data.decode("utf-16" if data.startswith((b"\xff\xfe", b"\xfe\xff")) else "utf-8-sig")
    if "\x00" in text:
        raise ValueError
    # Count only markers, never return account names, slot identifiers or log lines.
    rows = []
    selected = None
    for line in text.splitlines():
        for event in re.finditer(r"\[(Start|End) Load SaveSlot([0-9]{1,10})\]",line):
            is_end = event[1] == "End"
            if not is_end:
                selected = event[2]
            when = None
            try:
                when = int(datetime.strptime(line[:21], "(%Y-%m-%d %H:%M:%S)").timestamp())
            except (OSError, OverflowError, ValueError):
                pass
            rows.append((is_end, when))
    ends = sum(e for e, _ in rows)
    return len(rows)-ends, ends, "(12/12)" in text, rows, selected


def _timing(loads, click, origin):
    # The launcher writes whole seconds. Runtime and render timestamps also
    # have slightly different origins. Do not infer order within one second.
    result = {name: [0,0] if loads is not None else None
              for name in ("load_before","load_near","load_after","load_unknown")}
    if not loads:
        return result
    if len(loads) < 4:
        result["load_unknown"] = list(loads[:2])
        return result
    moment = int(origin + click[0]) if click else None
    for is_end, when in loads[3]:
        group = "load_unknown"
        if moment is not None and when is not None:
            delta = when - moment
            group = "load_before" if delta < -1 else "load_after" if delta > 1 else "load_near"
        result[group][int(is_end)] += 1
    return result


def _account_dirs(save, root):
    """Keep the names inside the check. Reject redirected or unstable trees."""
    _safe(save, root, True)
    result = {}
    for folder in save.iterdir():
        if not re.fullmatch("[0-9]{1,20}", folder.name):
            continue
        item = folder.lstat()
        if stat.S_ISREG(item.st_mode):
            continue
        _safe(folder, root, True)
        result[folder.name] = (item.st_ino, item.st_mtime_ns, not any(folder.iterdir()),
                               getattr(item, "st_birthtime", None))
    return result


def _compare_backup(root, prior, start, end, current, complete):
    version = prior.get("version")
    when = _number(prior.get("time"))
    if (prior.get("stage") != "before_start" or when is None or not start-120 < when <= start+1
            or not isinstance(version, str) or not re.fullmatch("[0-9a-f]{64}", version)):
        return {}
    backup = root/"ServerData/SaveBackups"/version
    try:
        original = _account_dirs(backup, root)
        if not original or original != _account_dirs(backup, root):
            return {}
    except (OSError, ValueError):
        return {}
    added = current.keys() - original.keys()
    created = [current[k][3] for k in added]
    return dict(added=len(added), missing=len(original.keys() - current.keys()),
                added_empty=sum(current[k][2] for k in added),
                added_during_run=(sum(start-1 <= t <= end+1 for t in created)
                                  if all(t is not None for t in created) else None),
                prior_complete=None if complete is None else len(complete & original.keys()))


def slot_report(root):
    """Check only directory entries and file sizes. Never read a save or Steam account."""
    root = Path(root).absolute()
    data = root/"ServerData"
    runtime = data/"Runtime"
    base = data/"Profile/AppData/Local/Pearl Abyss"
    game = _json(runtime/"status.json",root)
    pid, end = _count(game.get("game_pid")), _number(game.get("time"))
    result = dict(folders=None, matched=None, complete=None, empty=None, initial=None,
                  added=None, added_empty=None, missing=None, prior_complete=None, added_during_run=None)
    if not pid or not end:
        return result
    start = end - _number(game.get("elapsed_s"),0)
    prior = _json(runtime/"save-checkpoint.json",root)
    initial = _json(root/"kit.json",root).get("initial_world")
    if (prior.get("stage")=="before_start" and start-120 < _number(prior.get("time"),0) <= start+1
            and isinstance(initial,dict) and initial.get("version") and prior.get("version")):
        result["initial"] = prior["version"] == initial["version"]
    try:
        _safe(base/"log",root,True)
        app = _unique(base/"log", f"Launcher_*_{pid}.log", f"Launcher_%Y_%m_%d_%H_%M_%S_{pid}.log",start,end)
        selected = _loads(app,root)[4] if app else None
    except (OSError,ValueError):
        selected = None
    try:
        save = base/"CD/save"
        current = _account_dirs(save, root)
        matched, complete = 0, set()
        for account in current if selected is not None else ():
            folder = save/account/("slot"+selected)
            try:
                _safe(folder,root,True)
                matched += 1
                for name in ("lobby.save","save.save"):
                    _safe(folder/name,root)
                    if (folder/name).stat().st_size == 0:
                        break
                else:
                    complete.add(account)
            except FileNotFoundError:
                continue
        comparison = _compare_backup(root, prior, start, end, current, complete if selected else None)
        if (current != _account_dirs(save, root)
                or prior != _json(runtime/"save-checkpoint.json", root)):
            raise ValueError
        result.update(folders=len(current), empty=sum(info[2] for info in current.values()), **comparison)
        if selected is not None:
            result.update(matched=matched,complete=len(complete))
    except (ValueError,OSError):
        pass
    return result


class Evidence:
    """Cache only aggregate results. Read new history rows once while watching."""
    def __init__(self):
        self.session = None
        self.cached = {}
        self.offset = self.requests = self.posted = 0
        self.finished = False

    def read(self, name, path, root, parser):
        if path is None:
            return None
        try:
            st = path.stat()
            key = (path, st.st_ino, st.st_size, st.st_mtime_ns)
            if self.cached.get(name, (None,))[0] != key:
                self.cached[name] = (key, parser(path, root))
            return self.cached[name][1]
        except (ValueError, OSError):
            return None

    def history(self, path, root, run, pid):
        if path is None:
            return None, None
        if self.finished:
            return self.requests, self.posted
        try:
            _safe(path, root)
            if path.stat().st_size < self.offset:
                self.offset = self.requests = self.posted = 0
            with path.open("rb") as f:
                f.seek(self.offset)
                # The host posts at most three requests before its first transition.
                for _ in range(512):
                    if self.requests >= 3:
                        self.finished = True
                        break
                    line = f.readline(262145)
                    if not line.endswith(b"\n"):
                        break
                    row = json.loads(line)
                    if not isinstance(row, dict) or row.get("run") != run or row.get("game_pid") != pid:
                        return None, None
                    self.offset = f.tell()
                    if type(row.get("continue_posted")) is bool:
                        self.requests += 1
                        self.posted += int(row["continue_posted"])
                    if row.get("field") in ("field_bound", "transition"):
                        self.finished = True
                        break
            return self.requests, self.posted
        except (ValueError, OSError, RecursionError):
            return None, None

    def markers(self, root, run, pid, start, end):
        if self.session != (run, pid):
            self.__init__()
            self.session = (run, pid)
        runtime = root/"ServerData/Runtime"
        logs = root/"ServerData/Profile/AppData/Local/Pearl Abyss/log"
        def find(folder, wildcard, fmt):
            try:
                return _unique(folder, wildcard, fmt, start, end)
            except (ValueError, OSError):
                return None
        suffix = "-" + run[:8]
        trace = find(runtime, "*"+suffix+".render.log", "%Y%m%d-%H%M%S"+suffix+".render.log")
        history = find(runtime, "*"+suffix+".jsonl", "%Y%m%d-%H%M%S"+suffix+".jsonl")
        app = find(logs, f"Launcher_*_{pid}.log", f"Launcher_%Y_%m_%d_%H_%M_%S_{pid}.log")
        events = self.read("render", trace, root, _render)
        loads = self.read("loads", app, root, _loads)
        counts = self.history(history, root, run, pid)
        return events, loads, counts


def _live(net, now):
    try:
        stamp = datetime.fromisoformat(net["Utc"])
        return (stamp.tzinfo is not None and abs(now - stamp.timestamp()) < 6
                and net.get("State") in ("active", "lobby", "waiting"))
    except (KeyError, ValueError, TypeError, OverflowError, OSError):
        return False


def snapshot(root, now=None, evidence=None):
    root = Path(root).absolute()
    now = time.time() if now is None else now
    game = _json(root/"ServerData/Runtime/status.json", root)
    net = _json(root/"Client/Coop/Server/status.json", root)
    run, phase = game.get("run"), game.get("phase")
    pid = _count(game.get("game_pid"))
    elapsed = _number(game.get("elapsed_s"), 0)
    at = _number(game.get("time"), 0)
    valid = bool(pid and isinstance(run, str) and re.fullmatch("[a-f0-9]{32}", run) and at > elapsed >= 0)
    active = valid and phase == "monitoring" and abs(now - at) < 6
    data = game.get("last_sample") if phase == "exited" else game
    data = data if isinstance(data, dict) else game
    source = data.get("coop", game.get("coop"))
    service_pid = source.get("Pid") if isinstance(source, dict) else None
    live = _live(net, now)
    same = active and live and net.get("WorldRun") == run and (
        service_pid is None or service_pid == net.get("Pid"))
    try:
        ip = ipaddress.IPv4Address(str(net.get("BindAddress")))
        remote = (live and 0 < (_count(net.get("Port")) or 0) <= 65535 and
                  (ip.is_unspecified or (1 <= ip.packed[0] <= 223 and not ip.is_loopback and not ip.is_link_local)))
    except ValueError:
        remote = False
    field = data.get("field")
    if field not in ("no_server","no_session","no_user","no_actor","no_field","transition","field_bound"):
        field = "unknown"
    slots = _count(data.get("slots"))
    verified = bool(same and net.get("HostPid") == pid and game.get("build") == "1.0.0.4090"
                    and game.get("mode") == "headless" and game.get("requested_renderer") == "null"
                    and data.get("graphics") == "Null" and field == "field_bound" and slots
                    and data.get("loopback_verified") is True and data.get("null_world_verified") is True
                    and game.get("project_save_locked") is True and data.get("field_paused") is False
                    and net.get("HostReady") is True and net.get("HostRunning") is True
                    and net.get("HideHost") is True and net.get("PlayerSaves") is True)
    invite = verified and net.get("CanInvite") is True
    online = _count(net.get("Online")) if same else None
    capacity = _count(net.get("Capacity")) if same else None
    markers = (evidence or Evidence()).markers(root,run,pid,at-elapsed,at) if valid else (None,None,(None,None))
    events, loads, (requests, posted) = markers
    starts, ends, complete = loads[:3] if loads else (None, None, None)
    trace = events or {}
    click = trace.get("null_title_continue")
    timing = _timing(loads,click,at-elapsed)
    before_only = bool(starts and timing["load_before"][0] == starts)
    released = trace.get("mesh_wait_released")
    timer = trace.get("mesh_tick_timer")
    mesh = _count(data.get("mesh_queue_depth"))
    tiles = _count(data.get("terrain_tile_count"))
    bound = _count(data.get("terrain_bound_count"))
    if phase in ("blocked","closing","close_timeout","exited"):
        stage = phase
    elif not valid:
        stage = "offline"
    elif not active:
        stage = "stale"
    elif invite:
        stage = "ready"
    elif verified and capacity and online is not None and online >= capacity:
        stage = "full"
    elif field == "field_bound" and (bound == 25 or data.get("null_world_verified")):
        stage = "verifying"
    elif tiles or bound or "terrain_begin" in trace:
        stage = "terrain"
    elif mesh or released or "mesh_wait_collected" in trace:
        stage = "mesh"
    elif field in ("field_bound", "transition", "no_field") or (starts and click and not before_only):
        stage = "loading"
    elif click:
        stage = "continue_called"
    elif requests:
        stage = "continue_posted"
    elif field == "no_actor":
        stage = "title"
    else:
        stage = "starting"
    stalled = bool(active and field == "no_actor" and
                   (elapsed - click[0] >= 45 if click else elapsed >= 90))
    return dict(stage=stage, elapsed_s=round(elapsed,1), game_pid=pid, slots=slots,
                listener_live=live, same_session=bool(same), can_invite=invite, open_join=live and net.get("OpenJoin") is True,
                remote_bind=remote, online=online, capacity=capacity, field=field,
                null_renderer=data.get("graphics")=="Null", loopback=data.get("loopback_verified") is True,
                continue_requests=requests, posted=posted, continue_called=None if events is None else bool(click),
                title_error=any(k in trace for k in ("null_title_timeout","null_title_timer_error","null_title_button_missing")),
                data_loaded=complete, load_starts=starts, load_ends=ends,
                mesh_timer=bool(timer[1]) if timer else None, mesh_queue=mesh,
                mesh_released=released[1] if released else None, terrain_tiles=tiles, terrain_bound=bound,
                stalled=stalled, paused=data.get("field_paused") is True, **timing, **_title_evidence(events,data))


# The host terminal is English. The separate operator utility also explains
# each stage in Chinese. Neither forwards untrusted log messages.
LABELS = {
    "offline": ("等待主机启动", "Waiting for the game process."),
    "starting": ("初始化游戏", "Initializing the game."),
    "null": ("Null 后端已初始化，等待本地用户", "Null renderer initialized. Waiting for the local user."),
    "title": ("已建立本地用户，等待主菜单就绪", "Local user detected. Waiting for the title menu."),
    "continue_posted": ("已请求继续，等待菜单响应", "Continue requested. Waiting for the title menu."),
    "continue_called": ("已调用继续，等待游戏开始读档", "Continue invoked. Waiting for save loading."),
    "loading": ("正在载入存档和场景", "Loading the server save and scene."),
    "mesh": ("正在处理角色网格任务", "Processing character meshes."),
    "terrain": ("正在加载地形与碰撞数据", "Loading terrain and collision data."),
    "verifying": ("已进入场景，正在核验世界时钟和主机角色", "Verifying world simulation and host position."),
    "ready": ("世界已就绪，可以邀请玩家", "World ready. Player invitations enabled."),
    "full": ("世界运行中，玩家席位已满", "World running. All seats are occupied."),
    "blocked": ("启动被官方窗口阻止，请查看提示", "An official startup dialog requires attention."),
    "exited": ("游戏已退出", "Game exited."),
    "closing": ("正在关闭游戏", "Closing the game."),
    "close_timeout": ("正常关闭超时，请确认游戏进程状态", "Shutdown timed out. Check the game process."),
    "stale": ("主机监控记录已过期", "Game status is stale."),
    "paused": ("场景已暂停", "World paused."),
    "checking": ("等待场景和玩家准入恢复", "Waiting for the world to accept players again."),
}


def step(s):
    if s["stage"] == "starting" and s["null_renderer"]:
        return "null"
    if s["stage"] == "verifying" and s["paused"]:
        return "paused"
    return s["stage"]


def hint(s, english=False):
    msg = None
    if (s.get("field") == "no_user" and s.get("null_renderer") and s["stage"] == "starting"
            and s["elapsed_s"] >= 30 and not s.get("continue_called")):
        if s.get("title_window") is False:
            msg = ("定时器安装时未找到主窗口。", "Title timer setup could not find the window.")
        elif s.get("title_timer") is False:
            msg = ("已找到主窗口，主菜单定时器未注册成功。", "Title timer registration failed.")
        elif s.get("window_hung") is True:
            msg = ("游戏窗口无响应，尚未建立本地用户。请保留启动窗口。",
                   "Game window unresponsive before local user creation. Keep the host console open.")
        elif s.get("title_timer") and s.get("title_begin") is False and s["elapsed_s"] >= 60:
            msg = ("主菜单定时器已注册，尚未记录主菜单更新开始。",
                   "Title timer registered. No menu update start recorded.")
    elif s["stalled"]:
        if not s["continue_called"]:
            msg = ("未确认主菜单执行继续，请检查菜单回执和首次启动提示。",
                   "No Continue receipt. Check title initialization and first-run prompts.")
        elif s["load_starts"] is None:
            msg = ("找不到本次游戏的读档日志，无法确认读档是否开始。",
                   "No matching game log. Save loading could not be confirmed.")
        elif not s["load_starts"]:
            msg = ("已调用继续，未见读档开始。请核对当前账号能否识别服务端存档及首次启动提示。",
                   "Continue invoked but no load marker. Check save visibility and first-run prompts.")
        elif s.get("load_before") and s["load_before"][0] == s["load_starts"]:
            msg = ("读档标记都早于继续，未确认后续世界读档。", "All save reads started before Continue.")
        elif s.get("load_near") and s["load_near"][0] == s["load_starts"] and s["load_starts"] > s["load_ends"]:
            msg = ("只在调用继续前后约一秒看到读档开始，无法确定先后，未见对应结束。",
                   "Save read near Continue. Order uncertain. No matching end yet.")
        elif s["load_starts"] > s["load_ends"]:
            msg = ("已开始读档，尚未记录对应的读档结束。", "A save load has not reported completion.")
        else:
            msg = ("已有读档结束记录，仍在等待角色进入世界。", "Save load ended. Still waiting for the host actor.")
    elif s["stage"] == "ready" and not s["open_join"]:
        msg = ("公开加入已关闭。","OpenJoin is disabled.")
    elif s["stage"] == "ready" and not s["remote_bind"]:
        msg = ("当前监听地址不支持远程接入。","No remote listener binding.")
    return msg[int(english)] if msg else None


def describe(s):
    def show(value):
        if value is None:
            return "未知"
        if type(value) is bool:
            return "是" if value else "否"
        return str(value)
    def pair(a,b):
        return show(s[a])+"/"+show(s[b])
    if s["stage"] == "offline":
        return "尚未读到有效的本次启动记录。请确认脚本与 Start.cmd 位于同一文件夹。"
    parts = [LABELS[step(s)][0], f"游戏 PID {show(s['game_pid'])}", f"场景 {s['field']}",
             f"存档槽 {show(s['slots'])}", f"继续请求/已投递 {pair('continue_requests','posted')}",
             f"已调用继续 {show(s['continue_called'])}", f"读档开始/结束 {pair('load_starts','load_ends')}",
             f"网格任务已回收 {show(s['mesh_released'])}", f"已绑定碰撞 {show(s['terrain_bound'])}/25",
             f"监听 {show(s['listener_live'])}", f"远程绑定 {show(s['remote_bind'])}",
             f"开放加入 {show(s['open_join'])}", f"可邀请 {show(s['can_invite'])}"]
    if s.get("continue_called") and s.get("load_starts"):
        windows = ["%d/%d" % tuple(s[k]) for k in ("load_before","load_near","load_after","load_unknown")]
        parts.append("继续前、附近、后、时间未知 " + " · ".join(windows))
    if s["stage"] == "exited":
        parts[0] += "（以下为上次运行记录）"
    if message := hint(s):
        parts.append(message)
    return "  |  ".join(parts)


def _recorded_game(root, game):
    """Check just the recorded project PID, image and creation time. No memory access."""
    if sys.platform != "win32" or game.get("project_client") is not True:
        return None
    pid = _count(game.get("game_pid"))
    elapsed, at = _number(game.get("elapsed_s")), _number(game.get("time"))
    if not pid or elapsed is None or at is None or not at > elapsed >= 0:
        return None
    expected = root/"Client/bin64/CrimsonDesert.exe"
    try:
        _safe(expected, root)
    except (OSError, ValueError):
        return None
    return _process_matches(pid, expected, at-elapsed)


def _process_matches(pid, expected, start):
    try:
        import ctypes as c
        from ctypes import wintypes as w
        dll = c.WinDLL("kernel32", use_last_error=True)
        dll.OpenProcess.argtypes = [w.DWORD, w.BOOL, w.DWORD]
        dll.OpenProcess.restype = w.HANDLE
        dll.CloseHandle.argtypes = [w.HANDLE]
        dll.QueryFullProcessImageNameW.argtypes = [w.HANDLE, w.DWORD, w.LPWSTR, c.POINTER(w.DWORD)]
        dll.GetProcessTimes.argtypes = [w.HANDLE] + [c.POINTER(w.FILETIME)] * 4
        dll.GetExitCodeProcess.argtypes = [w.HANDLE, c.POINTER(w.DWORD)]
        handle = dll.OpenProcess(0x1000, False, pid)  # PROCESS_QUERY_LIMITED_INFORMATION
        if not handle:
            return False if c.get_last_error() == 87 else None
        try:
            path = c.create_unicode_buffer(32768)
            size = w.DWORD(len(path))
            if not dll.QueryFullProcessImageNameW(handle, 0, path, c.byref(size)):
                return None
            if Path(path.value) != expected:
                return False
            birth, exit_time, kernel, user = (w.FILETIME() for _ in range(4))
            if not dll.GetProcessTimes(handle, c.byref(birth), c.byref(exit_time), c.byref(kernel), c.byref(user)):
                return None
            code = w.DWORD()
            if not dll.GetExitCodeProcess(handle, c.byref(code)):
                return None
            if code.value != 259:  # STILL_ACTIVE
                return False
            created = ((birth.dwHighDateTime << 32) | birth.dwLowDateTime) / 1e7 - 11644473600
            return True if -15 <= created - start <= 2 else None
        finally:
            dll.CloseHandle(handle)
    except (OSError, ValueError, AttributeError, ImportError):
        return None


def check_save(root, machine=False, ssh=None):
    """Report only aggregate results. Do not leak the account or slot name."""
    root = Path(root).absolute()
    status = root/"ServerData/Runtime/status.json"
    before = _json(status, root)
    state = snapshot(root)
    check = slot_report(root)
    check["recorded_game_running"] = _recorded_game(root, before)
    at = _number(before.get("time"))
    check["heartbeat_age_s"] = round(time.time()-at) if at else None
    after = _json(status, root)
    if (before.get("run") != after.get("run")
            or not before.get("game_pid") == state["game_pid"] == after.get("game_pid")):
        print('{"error":"run_changed"}' if machine else "游戏进程已改变，请重新检查。")
        return 1
    if machine:
        report = dict(state, save_check=check)
        if ssh is not None:
            report["sshd"] = ssh
        print(json.dumps(report, ensure_ascii=False))
        return 0
    def show(value):
        if value is None:
            return "未知"
        if type(value) is bool:
            return "是" if value else "否"
        return str(value)
    print("4090 主机读档检查（只读）")
    print(f"游戏 PID {show(state['game_pid'])}    {LABELS[step(state)][0]}    {state['field']}")
    print(f"本次游戏进程仍在运行 {show(check['recorded_game_running'])}    上次状态距今（秒） {show(check['heartbeat_age_s'])}")
    print(f"启动前存档与部署包初始世界一致    {show(check['initial'])}")
    print(f"数字目录数 {show(check['folders'])}    空目录数 {show(check['empty'])}")
    print(f"对比启动前备份    新增 {show(check['added'])}    新增且为空 {show(check['added_empty'])}    缺失 {show(check['missing'])}")
    print(f"创建时间在监控期内的新增目录 {show(check['added_during_run'])}    原目录中请求槽位双文件非空 {show(check['prior_complete'])}")
    print(f"请求的槽位目录数 {show(check['matched'])}    其中存档双文件非空 {show(check['complete'])}")
    print(f"已执行继续 {show(state['continue_called'])}    网格计时器已启动 {show(state['mesh_timer'])}")
    print(f"已找到主窗口 {show(state['title_window'])}    主菜单定时器已注册 {show(state['title_timer'])}")
    print(f"主菜单开始更新 {show(state['title_begin'])}    完成首次更新 {show(state['title_tick'])}")
    print(f"采样时窗口无响应 {show(state['window_hung'])}    窗口线程 CPU 周期增加 {show(state['gui_active'])}")
    for label,key in (("继续前","load_before"), ("继续前后约一秒，先后未定","load_near"),
                      ("继续后","load_after"), ("时间未知","load_unknown")):
        counts = state[key]
        print(label + "    " + ("未取得记录" if counts is None else "读档开始 %d    结束 %d" % tuple(counts)))
    if msg := hint(state):
        print(msg)
    if check["matched"] == 0:
        print("没有找到同编号的槽位。请核实当前账号能否在游戏内识别服务端存档。")
    elif check["matched"] and not check["complete"]:
        print("所请求槽位缺少文件或有空文件。请先保留现有存档和备份。")
    elif check["complete"]:
        print("找到对应文件。文件存在不能证明游戏已成功打开它们。")
    if check["folders"] and check["folders"] > 1:
        print("有多个数字目录。当前部署工具要求单一目录，重启前请勿删除、改名或覆盖存档。")
    return 0


class Changes:
    """Print a milestone once. A second scene must not replay the startup sequence."""
    order = ("starting","null","title","continue_posted","continue_called","loading","mesh","terrain","verifying")

    def __init__(self):
        self.pid = self.last = self.warning = None
        self.high = -1
        self.entered = False

    def update(self, state):
        if state["game_pid"] != self.pid:
            self.__init__()
            self.pid = state["game_pid"]
        stage = step(state)
        if self.entered and stage in self.order:
            stage = "checking"
        elif stage in self.order:
            index = self.order.index(stage)
            if index < self.high:
                stage = self.order[self.high]
            self.high = max(self.high, index)
        elif stage == "paused":
            self.high = self.order.index("verifying")
        if stage in ("ready","full"):
            self.entered = True
        warning = hint(state,english=True)
        info = LABELS[stage][1] if stage != self.last else None
        warn = warning if warning != self.warning else None
        self.last, self.warning = stage, warning
        return info, warn


class HostProgress:
    """The game supervisor owns the log. Diagnostics may never interrupt it."""
    def __init__(self, root, banner=None):
        self.root, self.evidence, self.changes = root, Evidence(), Changes()
        self.banner = banner
        self.reported = set()
        self.failed = False

    def close(self):
        if self.banner is not None:
            self.banner.close()

    def _details(self, status, info):
        def once(key, condition, message):
            if condition and key not in self.reported:
                self.reported.add(key)
                info(message)
        slots = status["slots"]
        once("slots", slots is not None, f"Detected {slots} complete save slots in the server profile.")
        once("loop", status["loopback"], "Local game loopback verified.")
        once("data", status["data_loaded"], "Game resource loading completed (12/12).")
        if self.changes.last == "continue_called":
            self.reported.add("click")
        once("click", status["continue_called"], "The title menu handled the Continue action.")
        once("mesh_timer", status["mesh_timer"], "Character mesh scheduler started.")
        once("read", status["load_starts"], "Game confirmed the first save read.")
        once("end", status["load_ends"], "Game reported the end of a save read. Checking scene progress.")
        once("mesh", status["mesh_released"], "First mesh batch notified and released.")
        once("collision", status["terrain_bound"] == 25, "Collision bindings verified for 25/25 terrain tiles.")
        once("ready", status["can_invite"], f"Guest capacity: {status['capacity'] or 'unknown'}. "
             f"OpenJoin={status['open_join']} RemoteBind={status['remote_bind']}.")

    def poll(self, info, warning):
        try:
            status = snapshot(self.root, evidence=self.evidence)
            if status["stage"] in ("offline","stale"):
                return
            current, problem = self.changes.update(status)
            if self.banner is not None:
                stage = self.changes.last
                sequence = self.changes.order + ("ready",)
                prefix = f"{sequence.index(stage)+1:02}/{len(sequence)}  " if stage in sequence else ""
                title = "Waiting for host actor. See warning below." if status["stalled"] else LABELS[stage][1]
                self.banner.update(prefix + title, loading=stage not in ("ready","full","exited","closing"),
                                   warning=status["stalled"])
            if current:
                info(current)
            if self.banner is not None:
                self._details(status, info)
            if problem:
                warning(problem + " Run World-Watch.cmd for details.")
        except Exception:
            if not self.failed:
                warning("World progress unavailable. Live game monitoring continues.")
                self.failed = True


def sshd_status():
    """Report only the local Windows OpenSSH daemon, without connecting or making changes."""
    import os
    import subprocess
    unknown = {"service":"unknown","binary":None,"ports":None}
    if os.name != "nt":
        return unknown
    cmd = r"""
$ErrorActionPreference = 'Stop'
$s = Get-CimInstance -ClassName Win32_Service -Filter "Name='sshd'"
$state = if ($null -eq $s) { 'unregistered' } else { $s.State }
$binary = (Test-Path -LiteralPath (Join-Path $env:SystemRoot 'System32\OpenSSH\sshd.exe')) -or
          ($null -ne (Get-Command sshd.exe -CommandType Application -ErrorAction SilentlyContinue))
$ids = @(Get-Process -Name sshd -ErrorAction SilentlyContinue | ForEach-Object { $_.Id })
if ($s.ProcessId -gt 0) { $ids += $s.ProcessId }
$ports = @()
if ($ids.Count -gt 0) {
    try {
        $ports = @(Get-NetTCPConnection -OwningProcess $ids -State Listen |
                   Select-Object -ExpandProperty LocalPort | Sort-Object -Unique)
    } catch { $ports = $null }
}
@{ service=$state; binary=$binary; ports=$ports } | ConvertTo-Json -Compress
"""
    try:
        shell = Path(os.environ["SystemRoot"])/"System32/WindowsPowerShell/v1.0/powershell.exe"
        result = subprocess.run([str(shell),"-NoProfile","-NonInteractive","-Command",cmd],
                                capture_output=True,timeout=12,check=True)
        reply = json.loads(result.stdout)
        state = reply.get("service")
        if state not in ("Running","Stopped","Paused","Start Pending","Stop Pending","unregistered"):
            state = "unknown"
        ports = reply.get("ports")
        if not isinstance(ports,list) or not all(type(p) is int and 0<p<=65535 for p in ports):
            ports = None
        return dict(service=state, binary=reply.get("binary") is True, ports=ports)
    except (OSError,ValueError,KeyError,AttributeError,subprocess.SubprocessError):
        return unknown


def main(argv=None):
    default = Path(__file__).resolve().parent
    if default.name == "tools":
        default = default.parent
    cli = argparse.ArgumentParser(description="Read-only 4090 world progress monitor")
    cli.add_argument("--root", type=Path, default=default)
    cli.add_argument("--once", action="store_true", help="Show one snapshot and exit")
    cli.add_argument("--json", action="store_true", help="Output machine-readable snapshots")
    cli.add_argument("--check-save", action="store_true", help="Check requested slot presence without reading saves")
    cli.add_argument("--sshd-status", action="store_true", help="Read local OpenSSH service state and listening ports")
    cli.add_argument("--interval", type=int, default=2, choices=range(1,61), metavar="SECONDS")
    args = cli.parse_args(argv)
    ssh = sshd_status() if args.sshd_status else None
    if args.sshd_status and args.json and not args.check_save:
        print(json.dumps(ssh))
        return 0
    if args.sshd_status and not args.json:
        tool = {True:"找到", False:"未找到", None:"未知"}[ssh["binary"]]
        ports = "无法确认" if ssh["ports"] is None else ", ".join(map(str,ssh["ports"])) or "未检测到"
        print(f"Windows OpenSSH 服务 {ssh['service']}    sshd.exe {tool}    本机监听端口 {ports}")
        if not args.check_save:
            return 0
    if args.check_save:
        result = check_save(args.root, args.json, ssh)
        if not args.once and not args.json and sys.stdin is not None:
            try:
                if sys.stdin.isatty():
                    input("按回车关闭此窗口。")
            except (EOFError, KeyboardInterrupt, OSError, ValueError):
                pass
        return result
    if not args.json and not args.once:
        print("世界加载监听  |  仅读取当前运行记录，变化时更新。Ctrl+C 仅退出监听。",flush=True)
    cache, previous = Evidence(), None
    try:
        while True:
            s = snapshot(args.root, evidence=cache)
            key = {k:v for k,v in s.items() if k not in ("elapsed_s","mesh_queue")}
            if previous != key:
                text = json.dumps(s, ensure_ascii=False) if args.json else time.strftime("[%H:%M:%S] ") + describe(s)
                print(text, flush=True)
                previous = key
            if args.once:
                return 0
            time.sleep(args.interval)
    except KeyboardInterrupt:
        return 0


if __name__ == "__main__":
    raise SystemExit(main())
