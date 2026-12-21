"""Only manages the child it launches. No attachment to an existing game."""
import ctypes as c
from ctypes import wintypes as w
from pathlib import Path
import subprocess
import time
import uuid
import re

from isolation import EXE, MOD_EXE


def bind(lib, name, result, *params):
    api = getattr(lib, name)
    api.restype, api.argtypes = result, params
    return api


u = c.WinDLL("user32", use_last_error=True)
k = c.WinDLL("kernel32", use_last_error=True)
P, H, S, D, B = c.c_void_p, w.HANDLE, w.LPCWSTR, w.DWORD, w.BOOL
handle_close = bind(k, "CloseHandle", B, H)
create_desktop = bind(u, "CreateDesktopW", H, S, P, P, D, D, P)
desktop_close = bind(u, "CloseDesktop", B, H)
window_pid = bind(u, "GetWindowThreadProcessId", D, H, P)
window_class = bind(u, "GetClassNameW", c.c_int, H, w.LPWSTR, c.c_int)
window_visible = bind(u, "IsWindowVisible", B, H)
is_minimized = bind(u, "IsIconic", B, H)
client_rect = bind(u, "GetClientRect", B, H, c.POINTER(w.RECT))
window_hung = bind(u, "IsHungAppWindow", B, H) if hasattr(u, "IsHungAppWindow") else None
show_window = bind(u, "ShowWindowAsync", B, H, c.c_int)
window_message = bind(u, "PostMessageW", B, H, D, w.WPARAM, w.LPARAM)
window_property = bind(u, "SetPropW", B, H, S, H)
WINDOW_CALLBACK = c.WINFUNCTYPE(B, H, w.LPARAM)
enum_windows = bind(u, "EnumDesktopWindows", B, H, WINDOW_CALLBACK, w.LPARAM)
wait_for = bind(k, "WaitForSingleObject", D, H, D)
create_event = bind(k, "CreateEventW", H, P, B, B, S)
set_event = bind(k, "SetEvent", B, H)
reset_event = bind(k, "ResetEvent", B, H)
process_exit_code = bind(k, "GetExitCodeProcess", B, H, P)
process_id = bind(k, "GetProcessId", D, H)
process_image = bind(k, "QueryFullProcessImageNameW", B, H, D, w.LPWSTR, c.POINTER(D))
terminate_process = bind(k, "TerminateProcess", B, H, D)
create_process = bind(k, "CreateProcessW", B, S, w.LPWSTR, P, P, B, D, P, S, P, P)
read_memory = bind(k, "ReadProcessMemory", B, H, P, P, c.c_size_t, P)
modules = bind(k, "K32EnumProcessModules", B, H, P, D, P)
snapshot = bind(k, "CreateToolhelp32Snapshot", H, D, D)
open_thread = bind(k, "OpenThread", H, D, B, D)
thread_cycles = bind(k, "QueryThreadCycleTime", B, H, P)
thread_pid = bind(k, "GetProcessIdOfThread", D, H)


class Startup(c.Structure):
    _fields_ = [("cb", D), ("reserved", S), ("desktop", S), ("title", S),
                ("dimensions", D * 7), ("flags", D), ("show", w.WORD),
                ("cbReserved2", w.WORD), ("lpReserved2", P), ("stdio", H * 3)]


class ProcessInfo(c.Structure):
    _fields_ = [("process", H), ("thread", H), ("pid", D), ("tid", D)]


class ProcessEntry(c.Structure):
    _fields_ = [("size", D), ("usage", D), ("pid", D), ("heap", P),
                ("mod", D), ("threads", D), ("parent", D), ("priority", w.LONG),
                ("flags", D), ("exe", w.WCHAR * 260)]


class ThreadEntry(c.Structure):
    _fields_ = [("size", D), ("usage", D), ("tid", D), ("pid", D),
                ("priority", w.LONG), ("delta", w.LONG), ("flags", D)]


def entries(threads):
    kind, entry, name = ((4, ThreadEntry(), "Thread32") if threads else
                         (2, ProcessEntry(), "Process32"))
    suffix = "" if threads else "W"
    first = bind(k, name + "First" + suffix, B, H, P)
    next_entry = bind(k, name + "Next" + suffix, B, H, P)
    snap = snapshot(kind, 0)
    if snap == P(-1).value:
        raise c.WinError(c.get_last_error())
    try:
        entry.size = c.sizeof(entry)
        valid = first(snap, c.byref(entry))
        if not valid:
            raise c.WinError(c.get_last_error())
        while valid:
            yield entry
            valid = next_entry(snap, c.byref(entry))
    finally:
        handle_close(snap)


def check_processes(*, require_steam=True):
    names = {e.exe.casefold() for e in entries(False)}
    if EXE.name.casefold() in names:
        raise RuntimeError("A game process already exists. It will not be monitored or changed.")
    if require_steam and "steam.exe" not in names:
        raise RuntimeError("Start Steam and sign in with a licensed copy first.")


class Game:
    def __init__(self, env, interactive=False, trial=False, *, title_trial=False):
        check_processes()
        exe = MOD_EXE if trial else EXE
        self.desktop, self.handle, self.base = None, None, None
        self._save_events = {}
        self._stop_child = self._stop_ack = self.stop_run = None
        start, info = Startup(), ProcessInfo()
        self.null_title = (not interactive and not trial and env.get("CRIMSON_NULL_TITLE_TICK") == "1"
                           and env.get("CRIMSON_NULL_PROJECT_EXE") == str(EXE)
                           and env.get("CRIMSON_RENDER") == "null")
        start.cb = c.sizeof(start)
        if not interactive:
            name = "CrimsonHost-" + uuid.uuid4().hex
            self.desktop = create_desktop(name, None, None, 0, 0x10000000, None)
            if not self.desktop:
                raise c.WinError(c.get_last_error())
            start.desktop = name
        run = env.get("CRIMSON_WORLD_RUN", "")
        if (self.null_title and self.desktop and not title_trial
                and env.get("CRIMSON_MESH") == "3" and env.get("CRIMSON_HIDE_HOST") == "1"
                and env.get("CRIMSON_WORLD_ROLE") == "host" and re.fullmatch("[0-9a-f]{32}", run)):
            try:
                for kind in ("Save", "Sent"):
                    c.set_last_error(0)
                    event = create_event(None, False, False, "Local\\CrimsonHost4090-" + kind + "-" + run)
                    err = c.get_last_error()
                    if not event:
                        raise c.WinError(err)
                    self._save_events[kind] = event
                    if err == 183:  # ERROR_ALREADY_EXISTS
                        raise RuntimeError("Save event for this world already exists.")
                self.stop_run = run
            except BaseException:
                self.close()
                raise
        cmd = c.create_unicode_buffer(subprocess.list2cmdline([str(exe), "PlatformServiceType=Steam"]))
        block = c.create_unicode_buffer("".join(
            f"{key}={env[key]}\0" for key in sorted(env, key=str.upper)) + "\0")
        # CREATE_UNICODE_ENVIRONMENT. Neither inherit handles nor switch the input desktop.
        if not create_process(str(exe), cmd, None, None, False, 0x400, block,
                              str(exe.parent), c.byref(start), c.byref(info)):
            error = c.WinError(c.get_last_error())
            self.close()
            raise error
        self.handle, self.pid = info.process, info.pid
        if self.stop_run:
            self._stop_child = (self.handle, self.pid, exe, self.desktop, self.stop_run)
        # Only the original CreateProcessW handle is eligible. Never reopen by PID.
        self._trial_child = ((self.handle, self.pid, exe, self.desktop)
                             if title_trial and self.null_title and self.desktop else None)
        self._trial_close = None
        handle_close(info.thread)

    def close(self):
        for event in getattr(self, "_save_events", {}).values():
            handle_close(event)
        self._save_events = {}
        self._stop_child = self._stop_ack = self.stop_run = None
        if self.handle:
            handle_close(self.handle)
            self.handle = None
        if self.desktop:
            desktop_close(self.desktop)
            self.desktop = None

    def poll(self, milliseconds=0):
        result = wait_for(self.handle, milliseconds)
        if result == 258:
            return None
        code = D()
        if result != 0 or not process_exit_code(self.handle, c.byref(code)):
            raise c.WinError(c.get_last_error())
        return code.value

    def windows(self):
        result = []

        @WINDOW_CALLBACK
        def collect(hwnd, _):
            pid = D()
            window_pid(hwnd, c.byref(pid))
            if pid.value == self.pid and window_visible(hwnd):
                name = c.create_unicode_buffer(256)
                window_class(hwnd, name, len(name))
                result.append((hwnd, name.value))
            return True

        enum_windows(self.desktop, collect, 0)
        return result

    def gui_metrics(self):
        """Read the single child window without sending messages or requesting focus."""
        previous = getattr(self, "_gui_previous", None)
        self._gui_previous = None
        targets = [hwnd for hwnd, cls in self.windows() if cls == "WindowsLauncherClassName"]
        if len(targets) != 1:
            return None
        hwnd, = targets
        pid = D()
        tid = window_pid(hwnd, c.byref(pid))
        if not tid or pid.value != self.pid:
            return None
        cycles = self.cycles(tid)
        rect = w.RECT()
        sized = client_rect(hwnd, c.byref(rect))
        minimized = bool(is_minimized(hwnd))
        # A Windows heuristic, independent of whether the game's menu has loaded.
        hung = bool(window_hung(hwnd)) if window_hung is not None else None
        if window_pid(hwnd, c.byref(pid)) != tid or pid.value != self.pid:
            return None
        delta = None
        if cycles is not None:
            if previous and previous[:2] == (hwnd, tid) and cycles >= previous[2]:
                delta = cycles - previous[2]
            self._gui_previous = hwnd, tid, cycles
        return dict(gui_cycle_delta=delta, window_minimized=minimized, window_hung=hung,
                    window_width=rect.right - rect.left if sized else None,
                    window_height=rect.bottom - rect.top if sized else None)

    def request_close(self):
        posted = False
        if self.poll() is None:
            for hwnd, cls in self.windows():
                if cls in ("WindowsLauncherClassName", "#32770") or (
                        self.desktop and cls == "DenuvoWindowClass"):
                    if getattr(self, "_trial_child", None):
                        pid = D()
                        window_pid(hwnd, c.byref(pid))
                        if pid.value != self.pid:
                            continue
                    if window_message(hwnd, 0x10, 0, 0) and cls == "WindowsLauncherClassName":  # WM_CLOSE
                        posted = True
                        if getattr(self, "_trial_child", None) and self._trial_close is None:
                            self._trial_close = time.monotonic()
        return posted

    def _owned_world(self, run):
        # Never look up or re-open a game using a PID read from disk.
        if (not self.null_title or not self.project_null or not self.handle or not self.desktop
                or not run or self.stop_run != run or self._trial_child is not None
                or self._stop_child != (self.handle, self.pid, EXE, self.desktop, run)
                or self.poll() is not None or process_id(self.handle) != self.pid):
            return False
        image = c.create_unicode_buffer(32768)
        size = D(len(image))
        return (bool(process_image(self.handle, 0, image, c.byref(size))) and Path(image.value) == EXE
                and self.presentation() == "private_desktop" and self.poll() is None)

    def request_world_save(self, run):
        self._stop_ack = None
        if not self._owned_world(run):
            raise RuntimeError("Not the supervised Null world.")
        if not reset_event(self._save_events["Sent"]) or not set_event(self._save_events["Save"]):
            raise c.WinError(c.get_last_error())

    def world_save_sent(self, run):
        if self.stop_run != run or not self._stop_child:
            return False
        value = wait_for(self._save_events["Sent"], 0)
        if value == 258:
            return False
        if value != 0:
            raise c.WinError(c.get_last_error())
        self._stop_ack = self._stop_child
        return True

    def cancel_world_save(self):
        self._stop_ack = None
        if self._save_events:
            reset_event(self._save_events["Save"])

    def finish_saved_world(self, run):
        """Invoked only under the verified on-disk checkpoint's write guards."""
        if not self._stop_ack or self._stop_ack != self._stop_child or not self._owned_world(run):
            raise RuntimeError("Refusing to end an unverified game process.")
        self._stop_ack = None
        if not terminate_process(self.handle, 0):
            raise c.WinError(c.get_last_error())
        return self.poll(5000) == 0

    def end_stalled_title(self):
        """Last resort for the launcher's explicitly monitored title-only trial."""
        if (not getattr(self, "_trial_child", None) or not self.null_title or not self.project_null
                or not self.handle or not self.desktop or self._trial_close is None
                or time.monotonic() - self._trial_close < 60
                or self._trial_child != (self.handle, self.pid, EXE, self.desktop)
                or self.poll() is not None or process_id(self.handle) != self.pid):
            return False
        image = c.create_unicode_buffer(32768)
        size = D(len(image))
        if (not process_image(self.handle, 0, image, c.byref(size)) or Path(image.value) != EXE
                or self.presentation() != "private_desktop" or self.poll() is not None):
            return False
        return bool(terminate_process(self.handle, 1))

    def continue_world(self):
        """Request Continue on the private child window only."""
        if not self.desktop or self.poll() is not None:
            return False
        windows = self.windows()
        if any(cls == "DenuvoWindowClass" for _, cls in windows):
            return False
        targets = [w for w, cls in windows if cls == "WindowsLauncherClassName"]
        if len(targets) != 1:
            return False
        hwnd, = targets
        pid = D()
        window_pid(hwnd, c.byref(pid))
        if pid.value != self.pid:
            return False
        if getattr(self, "null_title", False):
            return bool(window_property(hwnd, "Crimson.Null.Title.Continue", 1))
        # E, scan code 0x12. Never focus a window or send global keyboard input.
        if not window_message(hwnd, 0x100, 0x45, 0x00120001):
            return False
        # Separate the transitions by several frames. Do not target any other
        # window if the game closed or recreated its window during that time.
        if self.poll(180) is not None:
            return False
        windows = self.windows()
        if (any(cls == "DenuvoWindowClass" for _, cls in windows)
                or [w for w, cls in windows if cls == "WindowsLauncherClassName"] != [hwnd]):
            return False
        owner = D()
        window_pid(hwnd, c.byref(owner))
        return bool(owner.value == self.pid and window_message(hwnd, 0x101, 0x45, 0xC0120001))

    def presentation(self, minimize=None):
        windows = self.windows()
        # The same window class handles errors and prompts. Its class alone
        # cannot distinguish the cause or establish an activation requirement.
        if any(cls == "DenuvoWindowClass" for _, cls in windows):
            return "startup_dialog" if self.desktop else "official_dialog"
        for hwnd, cls in windows:
            if cls == "WindowsLauncherClassName":
                if minimize is not None and not self.desktop:
                    show_window(hwnd, 6 if minimize else 9)  # SW_MINIMIZE / SW_RESTORE
                if self.desktop:
                    return "private_desktop"
                return "minimized" if is_minimized(hwnd) else "window"
        return "starting"

    def image_base(self):
        if not self.base:
            result, needed = H(), D()
            if not modules(self.handle, c.byref(result), c.sizeof(result), c.byref(needed)) or not result.value:
                raise c.WinError(c.get_last_error())
            self.base = result.value
        return self.base

    def read(self, address, size):
        if not (0x10000 <= address < 2**47 and 0 < size <= 0x9000):
            raise OSError("Invalid read range")
        buf, used = c.create_string_buffer(size), c.c_size_t()
        if not read_memory(self.handle, address, buf, size, c.byref(used)) or used.value != size:
            raise c.WinError(c.get_last_error())
        return buf.raw

    def tids(self):
        return {t.tid for t in entries(True) if t.pid == self.pid}

    def cycles(self, tid):
        thread = open_thread(0x0800, False, tid)
        if thread:
            try:
                val = c.c_ulonglong()
                if thread_pid(thread) == self.pid and thread_cycles(thread, c.byref(val)):
                    return val.value
            finally:
                handle_close(thread)
        return None
