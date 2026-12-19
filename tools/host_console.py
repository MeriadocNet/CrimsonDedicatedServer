"""Console decoration only. No escape codes in redirected host logs."""
import atexit
import ctypes
from ctypes import wintypes
import os
import sys


SGR = {"INFO": 97, "WARNING": 93, "ERROR": 91, "CRITICAL": 31}
NATIVE = {"INFO": 15, "WARNING": 14, "ERROR": 12, "CRITICAL": 4}
_restore = {}


def _mode(stream):
    if not stream.isatty() or "NO_COLOR" in os.environ:
        return None, None, False
    if os.name != "nt":
        return None, None, os.environ.get("TERM") != "dumb"
    import msvcrt
    try:
        handle = wintypes.HANDLE(msvcrt.get_osfhandle(stream.fileno()))
        k = ctypes.windll.kernel32
        mode = wintypes.DWORD()
        if not k.GetConsoleMode(handle, ctypes.byref(mode)):
            return None, None, False
        flags = mode.value | 5  # PROCESSED_OUTPUT and VIRTUAL_TERMINAL_PROCESSING
        if flags != mode.value:
            if not k.SetConsoleMode(handle, flags):
                return k, handle, False
            if handle.value not in _restore:
                _restore[handle.value] = mode.value
                atexit.register(k.SetConsoleMode, handle, mode.value)
        return k, handle, True
    except (AttributeError, OSError, ValueError):
        return None, None, False


def write_line(stream, level, text):
    k, handle, vt = _mode(stream)
    if vt:
        stream.write(f"\x1b[{SGR[level]}m{text}\x1b[39m\n")
    elif k:
        # CONSOLE_SCREEN_BUFFER_INFO.wAttributes follows two COORD pairs.
        buf = (wintypes.WORD * 11)()
        if k.GetConsoleScreenBufferInfo(handle, ctypes.byref(buf)):
            original = buf[4]
            k.SetConsoleTextAttribute(handle, (original & ~15) | NATIVE[level])
            try:
                stream.write(text + "\n")
                stream.flush()
            finally:
                k.SetConsoleTextAttribute(handle, original)
            return
        stream.write(text + "\n")
    else:
        stream.write(text + "\n")
    stream.flush()


class Banner:
    """Keep one row above the scrolling log during loading and restore normal margins on exit."""
    def __init__(self, stream=None):
        self.stream = stream or sys.stdout
        self.kernel, self.handle, self.vt = _mode(self.stream)
        if os.name == "nt" and not self.kernel and self.stream.isatty():
            self.kernel = ctypes.windll.kernel32
        self.previous = self.original = None
        self.pinned = False
        if self.kernel:
            title = ctypes.create_unicode_buffer(1024)
            self.kernel.GetConsoleTitleW(title, len(title))
            self.original = title.value

    def update(self, text, *, loading=True, warning=False):
        if not self.vt and not self.kernel:
            return
        try:
            size = os.get_terminal_size(self.stream.fileno())
            signature = text, size, loading, warning
            if self.previous == signature:
                return
            self.previous = signature
            if self.kernel:
                self.kernel.SetConsoleTitleW("Crimson 4090 | " + text)
            if not self.vt:
                return
            if not loading or size.lines < 5 or size.columns < 32:
                self._unpin()
                return
            line = ("  4090  |  " + text)[:size.columns-1]
            # Save the cursor, reserve the first row, redraw only on changes or resize.
            # The content is built exclusively from short internal ASCII labels.
            color = 93 if warning else 97
            self.stream.write(f"\x1b7\x1b[2;{size.lines}r\x1b[H\x1b[2K\x1b[{color};44m{line}\x1b[0m\x1b8")
            self.stream.flush()
            self.pinned = True
        except (OSError, ValueError, AttributeError):
            self.close()

    def _unpin(self):
        if self.pinned:
            self.pinned = False
            self.stream.write("\x1b7\x1b[r\x1b[H\x1b[2K\x1b8")
            self.stream.flush()

    def close(self):
        try:
            self._unpin()
        except (OSError, ValueError):
            pass
        if self.kernel and self.original is not None:
            self.kernel.SetConsoleTitleW(self.original)
            self.original = None
