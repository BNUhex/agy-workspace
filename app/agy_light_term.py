"""Run one interactive agy session with scoped VTE default colors."""
import contextlib
import os
from pathlib import Path
import re
import select
import signal
import sys
import termios
import time
import sqlite3

sys.path.insert(0, str(Path(__file__).resolve().parent))
from agy_accounts import prepare


LIGHT = {10: "#29344c", 11: "#f8f9fc", 12: "#225bb8"}
REPLY = re.compile(rb"\x1b\](10|11|12);(rgb:[0-9a-fA-F]{1,4}/[0-9a-fA-F]{1,4}/[0-9a-fA-F]{1,4})(?:\x07|\x1b\\)")
SETTINGS = '{"colorScheme":"light","altScreenMode":"always"}'


def sequence(code, value=None):
    payload = str(code) if value is None else f"{code};{value}"
    return b"\x1b]" + payload.encode("ascii") + b"\x1b\\"


def apply(fd, colors):
    os.write(fd, b"".join(sequence(key, value) for key, value in colors.items()))


def read_colors(fd):
    # Read the VTE reports before handing the foreground tty to the application.
    # Leave any already queued keystrokes untouched.
    if select.select([fd], [], [], 0)[0]:
        return {}
    old = termios.tcgetattr(fd)
    current = termios.tcgetattr(fd)
    current[3] &= ~(termios.ECHO | termios.ICANON)
    current[6][termios.VMIN] = 0
    current[6][termios.VTIME] = 0
    response = b""
    deadline = time.monotonic() + 0.25
    try:
        termios.tcsetattr(fd, termios.TCSANOW, current)
        if select.select([fd], [], [], 0)[0]:
            return {}
        apply(fd, dict.fromkeys(LIGHT, "?"))
        while len(REPLY.findall(response)) < len(LIGHT):
            timeout = deadline - time.monotonic()
            if timeout <= 0 or not select.select([fd], [], [], timeout)[0]:
                return {}
            # Keep bytes following the final response queued for the application.
            data = os.read(fd, 1)
            if not data:
                return {}
            response += data
            if len(response) > 256:
                return {}
    finally:
        termios.tcsetattr(fd, termios.TCSANOW, old)
    return {int(k): v.decode("ascii") for k, v in REPLY.findall(response)}


def foreground(fd):
    return os.tcgetpgrp(fd) == os.getpgrp()


def main(argv):
    argv = prepare(argv)
    try:
        fd = os.open("/dev/tty", os.O_RDWR | os.O_CLOEXEC | os.O_NOCTTY)
        colors = read_colors(fd) if foreground(fd) else {}
    except OSError:
        colors = {}
    if colors.keys() != LIGHT.keys():
        os.execv(argv[0], argv)

    # Resolve the underlying profile defaults once. Restore using reset OSCs
    # wherever possible, so future palette/profile changes continue to work.
    reset = b"".join(sequence(k + 100) for k in LIGHT)
    restore = b"".join(sequence(k, v) for k, v in colors.items())
    child = None

    def forward(sig, _frame):
        if child:
            with contextlib.suppress(ProcessLookupError):
                os.kill(child, sig)
        elif sig != signal.SIGTSTP:
            raise SystemExit(128 + sig)

    for sig in (signal.SIGTERM, signal.SIGHUP, signal.SIGQUIT, signal.SIGTSTP):
        signal.signal(sig, forward)
    try:
        os.write(fd, reset)
        defaults = read_colors(fd)
        if defaults.keys() == LIGHT.keys():
            changed = {k: v for k, v in colors.items() if defaults[k] != v}
            if colors[12] == colors[10] and defaults[12] == defaults[10]:
                changed.pop(12, None)
            restore = reset + b"".join(sequence(k, v) for k, v in changed.items())
        apply(fd, LIGHT)
        child = os.fork()
        if child == 0:
            try:
                for sig in (signal.SIGINT, signal.SIGTERM, signal.SIGHUP, signal.SIGQUIT, signal.SIGTSTP):
                    signal.signal(sig, signal.SIG_DFL)
                os.environ["AGY_STATUSLINE_PALETTE"] = "light"
                os.execv(argv[0], [argv[0], "--settings", SETTINGS, *argv[1:]])
            finally:
                os._exit(127)
        # The shell places this supervisor and agy in the same foreground job.
        # The child already receives Ctrl-C directly; do not deliver it twice.
        signal.signal(signal.SIGINT, signal.SIG_IGN)
        while True:
            _, status = os.waitpid(child, os.WUNTRACED)
            if not os.WIFSTOPPED(status):
                code = os.waitstatus_to_exitcode(status)
                return code if code >= 0 else 128 - code
            os.write(fd, restore)
            os.kill(os.getpid(), signal.SIGSTOP)
            if foreground(fd):
                apply(fd, LIGHT)
            with contextlib.suppress(ProcessLookupError):
                os.kill(child, signal.SIGCONT)
    finally:
        with contextlib.suppress(OSError):
            if foreground(fd):
                os.write(fd, restore)
            os.close(fd)


if __name__ == "__main__":
    try:
        sys.exit(main(sys.argv[1:]))
    except (ValueError, OSError, sqlite3.Error) as exc:
        print(f"agy：{exc}", file=sys.stderr)
        sys.exit(1)
    except KeyboardInterrupt:
        sys.exit(130)
