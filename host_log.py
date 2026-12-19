"""Line-oriented, local-time host diagnostics. Keep machine-readable output separate."""
from datetime import datetime
import sys

try:
    from tools.host_console import write_line
except ImportError:  # The standalone player archive has no host console.
    write_line = None


class RuntimeFailure(RuntimeError):
    """A service that was already running failed, rather than failing startup."""


def _write(level, message):
    stamp = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    stream = sys.stderr if level in ("ERROR", "CRITICAL") else sys.stdout
    for line in str(message).splitlines() or [""]:
        text = f"[{stamp}] [{level}] [HOST] {line}"
        if write_line is not None:
            write_line(stream, level, text)
        else:
            print(text, file=stream, flush=True)


def info(message):
    _write("INFO", message)


def warning(message):
    _write("WARNING", message)


def error(message):
    _write("ERROR", message)


def critical(message):
    _write("CRITICAL", message)


class WorldWait:
    """Warn once per continuous no_user period in modes expecting a loaded world."""
    def __init__(self):
        self.since = None
        self.warned = False

    def observe(self, field, now):
        if field != "no_user":
            self.since = None
            self.warned = False
        elif self.since is None:
            self.since = now
        elif not self.warned and now - self.since >= 30:
            warning(f"no_user for {now - self.since:.0f}s. The local game has not bound a world. "
                    "Check the project save and the game title screen.")
            self.warned = True
