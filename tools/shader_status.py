"""Read the most recent project-client 4090 Null shader receipts, offline.

python -B tools/shader_status.py
0 = consistent startup receipts, 1 = insufficient evidence, 2 = errors.
This checks neither completion of a cold compile nor guest admission.
"""
import json
import math
from pathlib import Path
import re
import stat
import time


RUNTIME = Path(__file__).resolve().parents[1] / "ServerData" / "Runtime"
RUN_FILE = re.compile(r"[0-9]{8}-[0-9]{6}-[0-9a-f]{8}\.jsonl")
EVENT = re.compile(rb"([0-9]{1,20}) ms +([a-z_]{1,64}) +([0-9]{1,10}) +([0-9]{1,10})\r?\n")
REQUIRED = {
    "null_requested", "device_verified", "shader_workers", "shader_workers_released", "shader_roots_loaded",
    "shader_readers", "shader_reader_null", "shader_interface_null", "shader_read_false",
    "null_pso_warmup", "pipeline_target",
}
ERRORS = {"null_pso_unavailable", "metadata_unavailable", "pipeline_unavailable", "unknown_device",
          "sampler_unavailable", "unavailable_during_initialization"}
OPTIONAL = {"shader_root_request", "shader_resource_request", "inspect_only", "shader_loader_view",
            "worker_restored", "cache_restored"}
TRACKED = REQUIRED | ERRORS | OPTIONAL
LIMIT = 256 * 1024


def _check(path, folder=False):
    info = path.lstat()
    if (getattr(info, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT or
            not (stat.S_ISDIR(info.st_mode) if folder else stat.S_ISREG(info.st_mode) and info.st_nlink == 1)):
        raise ValueError


def _project(row):
    return (row.get("mode") == "headless" and row.get("requested_renderer") == "null"
            and row.get("build") == "1.0.0.4090" and row.get("project_client") is True)


def _latest(directory):
    for entry in (directory.parent, directory):
        _check(entry, folder=True)
    paths = [p for p in directory.iterdir() if RUN_FILE.fullmatch(p.name)]
    for path in sorted(paths, key=lambda p: (p.name[:15], p.lstat().st_mtime_ns), reverse=True):
        _check(path)
        with path.open("rb") as stream:
            first = stream.readline(LIMIT)
            if not first.endswith(b"\n"):
                return None  # Never substitute an older result during startup.
            meta = json.loads(first)
            if not _project(meta):
                continue
            run = meta["run"]
            if not re.fullmatch("[0-9a-f]{32}", run) or not path.stem.endswith("-" + run[:8]):
                raise ValueError
            # A long-lived server can have a very large history. The last
            # complete row and the first row must belong to the same launch.
            length = stream.seek(0, 2)
            stream.seek(max(0, length - 2 * LIMIT))
            tail = stream.read(2 * LIMIT)
            lines = tail.split(b"\n")
            if len(lines) < 2 or len(lines[-2]) >= LIMIT:
                raise ValueError
            row = json.loads(lines[-2])
            if row["run"] != run or not _project(row):
                raise ValueError
            return path.with_suffix(".render.log"), row
    return None


def _receipts(path):
    events = {}
    try:
        _check(path)
    except FileNotFoundError:
        return events
    with path.open("rb") as trace:
        while line := trace.readline(256):
            if not line.endswith(b"\n") and len(line) < 256:
                break  # An in-progress WriteFile is not a receipt.
            match = EVENT.fullmatch(line)
            if not match:
                raise ValueError
            name = match[2].decode("ascii")
            if name not in TRACKED:
                continue
            if name in events:
                raise ValueError
            events[name] = int(match[3]), int(match[4])
    return events


def _progress(row, now):
    phase = row["phase"]
    elapsed, stamp = row["elapsed_s"], row["time"]
    if not all(type(x) in (int, float) and math.isfinite(x) and x >= 0 for x in (elapsed, stamp)):
        raise ValueError
    stages = {"monitoring": "监测中" if 0 <= now - stamp < 6 else "心跳已过期",
              "closing": "关闭中", "blocked": "启动被阻止", "close_timeout": "关闭超时", "exited": "已退出"}
    sample = row.get("last_sample", {}) if phase == "exited" else row
    field = {"no_user": "等待主机读档", "no_actor": "等待角色", "transition": "场景加载中",
             "field_bound": "角色已绑定"}.get(sample.get("field"), "场景未确认")
    return f"4090 · 请求 Null · {row['run'][:8]}    {stages[phase]}    已记录 {elapsed:.1f} 秒    {field}"


def _summarize(events):
    out = []
    missing = REQUIRED - events.keys()
    failed = bool((ERRORS | {"inspect_only"}) & events.keys())
    for key, expected in (("null_requested", (0, 0)), ("device_verified", (1, 1)), ("shader_workers", (128, 128)),
                          ("pipeline_target", (1, 1)), ("shader_loader_view", (1, 1)),
                          ("worker_restored", (1, 1)), ("cache_restored", (1, 1))):
        if key in events and events[key] != expected:
            failed = True
    if "shader_loader_view" in events:
        missing.update({"worker_restored", "cache_restored"} - events.keys())
    device = "Null 已确认" if events.get("device_verified") == (1, 1) else "未确认"
    target = "Null 已确认" if events.get("pipeline_target") == (1, 1) else "未确认"
    out.append(f"图形设备    {device}    管线目标    {target}")
    workers = events.get("shader_workers")
    released = events.get("shader_workers_released")
    if workers:
        state = "已释放" if released else "尚无释放记录"
        out.append(f"CPU 着色器加载器    已发布 {workers[0]}/{workers[1]}，{state}")
    else:
        out.append("CPU 着色器加载器    尚无发布记录")
    if not released:
        if "shader_root_request" in events:
            out.append("已观察到根签名请求。")
        if "shader_resource_request" in events:
            out.append("已观察到资源读取器请求。")
    warmup = events.get("null_pso_warmup")
    if "null_pso_unavailable" in events or warmup and warmup not in ((1, 0), (0, 0)):
        out.append("GPU PSO 预热    未能确认关闭")
        failed = True
    elif warmup:
        out.append("GPU PSO 预热    " + ("已跳过" if warmup[0] else "原已关闭"))
    else:
        out.append("GPU PSO 预热    未记录")
    roots = events.get("shader_roots_loaded")
    readers = events.get("shader_readers")
    if roots:
        out.append(f"根签名    已加载 {roots[0]}/{roots[1]}")
        failed |= roots[0] != roots[1] or not roots[0]
    if released:
        out.append(f"资源读取器请求    {released[1]} 次")
        for name, count in zip(("shader_root_request", "shader_resource_request"), released):
            first = events.get(name)
            if count and not first:
                missing.add(name)
            if first and (not count or first[0] != 1 or not 1 <= first[1] <= 128):
                failed = True
        failed |= bool(roots and roots[1] != released[0] or readers and readers[1] != released[1])
    # Each method has its own denominator. A compiler-interface call does
    # not prove readResource ran, and neither proves a new shader was built.
    for name, label, expected in (
        ("shader_reader_null", "资源读取器为空", released[1] if released else None),
        ("shader_interface_null", "编译接口为空", readers[0] if readers else None),
        ("shader_read_false", "readResource 返回失败", None),
    ):
        if name not in events:
            out.append(f"{label}    无记录")
            continue
        errors, calls = events[name]
        value = f"{errors}/{calls}" if calls or errors else "0/0（未调用）"
        out.append(f"{label}    {value}")
        failed |= errors != 0 or expected is not None and expected != calls
    if failed:
        return 2, out + ["发现读取失败、后端错误或计数矛盾，请检查本次启动。"]
    if missing:
        return 1, out + ["启动记录不完整，暂无法判定 CPU 着色器加载结果。"]
    return 0, out + ["Null 启动阶段的 CPU 计数一致，未记录读取错误。"]


def report(directory=RUNTIME, now=None):
    try:
        latest = _latest(directory)
        if latest is None:
            return 1, ["尚无完整的 4090 项目客户端 Null 启动记录。"]
        path, row = latest
        now = time.time() if now is None else now
        progress = _progress(row, now)
        code, lines = _summarize(_receipts(path))
        if row["phase"] == "monitoring" and not 0 <= now - row["time"] < 6:
            code = max(code, 1)
        if row["phase"] in ("blocked", "close_timeout") or row["phase"] == "exited" and row.get("exit_code") != 0:
            code = 2
            lines.append("本次运行受阻或异常结束，原因需另行确认。")
        return code, [progress, *lines]
    except FileNotFoundError:
        return 1, ["尚无可读取的启动记录。"]
    except (OSError, ValueError, TypeError, AttributeError, KeyError, OverflowError, RecursionError):
        return 2, ["诊断文件不可读取、格式异常或记录冲突。未采信本次结果。"]


def main():
    code, lines = report()
    for line in lines:
        print(line)
    print("这些记录无法区分缓存命中与全量冷编译，也无法证明世界已接纳玩家。")
    return code


if __name__ == "__main__":
    raise SystemExit(main())
