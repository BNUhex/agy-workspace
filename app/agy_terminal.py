"""GTK 4 terminal for a local Antigravity CLI session (Fedora, VTE 3.91)."""

import os
from pathlib import Path
import select
import sqlite3
import signal
import tempfile
import threading
import time

import gi

gi.require_version("Gtk", "4.0")
gi.require_version("Gdk", "4.0")
gi.require_version("Vte", "3.91")
from gi.repository import Gdk, Gio, GLib, Pango, Vte
from agy_accounts import AccountStore, LOCAL, desktop_command
from agy_live_quota import ADDRESS_ENV, NativeQuotaListener
from agy_links import TerminalLinks
from agy_history import owned_conversation_id
from statusline import read_handoff_snapshot


BACKGROUND = "#f8f9fc"
FOREGROUND = "#29344c"
ANSI_PALETTE = (
    "#29344c", "#a83045", "#276847", "#865a13",
    "#225bb8", "#7445a2", "#086a77", "#dae0eb",
    "#576581", "#b42e4c", "#257044", "#895b08",
    "#315db4", "#87468f", "#08767b", "#ffffff",
)


def _color(hex_value):
    color = Gdk.RGBA()
    color.parse(hex_value)
    return color


def _stop_terminal_session(leader, leader_fd):
    """Signal this terminal's pinned processes before GTK releases the PTY."""
    targets = {leader_fd}
    leader_status = select.poll()
    leader_status.register(leader_fd, select.POLLIN)
    try:
        private_session = os.getsid(leader) == leader != os.getsid(0)
    except ProcessLookupError:
        private_session = False
    if private_session:
        with os.scandir("/proc") as entries:
            for entry in entries:
                if not entry.name.isdecimal():
                    continue
                pid = int(entry.name)
                fd = None
                try:
                    if pid == leader or os.getsid(pid) != leader:
                        continue
                    fd = os.pidfd_open(pid)
                    if os.getsid(pid) != leader:
                        continue
                    if leader_status.poll(0):
                        break
                    targets.add(fd)
                    fd = None
                except (ProcessLookupError, PermissionError):
                    pass
                finally:
                    if fd is not None:
                        os.close(fd)
    for fd in targets:
        try:
            signal.pidfd_send_signal(fd, signal.SIGHUP)
            signal.pidfd_send_signal(fd, signal.SIGCONT)
        except (ProcessLookupError, PermissionError):
            pass
    # A non-daemon worker lets the final window close immediately while the
    # interpreter stays alive long enough for agy to save its session.
    threading.Thread(target=_wait_for_exit, args=(targets,), daemon=False).start()


def _wait_for_exit(waiting):
    poller = select.poll()
    try:
        for fd in waiting:
            poller.register(fd, select.POLLIN)
        deadline = time.monotonic() + 3.0
        while waiting and time.monotonic() < deadline:
            for fd, _ in poller.poll(max(1, int((deadline - time.monotonic()) * 1000))):
                poller.unregister(fd)
                waiting.remove(fd)
                os.close(fd)
        for fd in waiting:
            try:
                signal.pidfd_send_signal(fd, signal.SIGKILL)
            except (ProcessLookupError, PermissionError):
                pass
    finally:
        for fd in waiting:
            os.close(fd)


class AgyTerminal(Vte.Terminal):
    def __init__(self, cwd, args=(), *, account_id=LOCAL, on_exit=None, on_title=None, on_error=None, on_quota=None):
        super().__init__()
        self.cwd = os.path.abspath(os.path.expanduser(os.fspath(cwd)))
        self.account_id = account_id
        self.args = tuple(os.fspath(arg) for arg in args)
        self._on_exit = on_exit
        self._on_title = on_title
        self._on_error = on_error
        self._on_quota = on_quota
        self._quota_listener = None
        self.last_quota = None
        self._pid = None
        self._pid_fd = None
        self._started = False
        self._closed = False
        self._conversation_file = None
        self._last_conversation_id = None
        self._last_identity_known = False
        self._marker_finished = False
        self._expects_resume = any(arg.split("=", 1)[0] in ("--conversation", "--resume", "-r", "--continue", "-c")
                                   for arg in self.args)
        self._possible_draft = False
        self._feeding_child = False
        self._submit_ns = 0
        self._submit_id = None
        self._submit_output_tokens = None
        self._cancel = Gio.Cancellable()
        self.zoom_level = 0

        self.set_hexpand(True)
        self.set_vexpand(True)
        self.set_font(Pango.FontDescription.from_string(
            "JetBrains Mono, Noto Sans Mono CJK SC, monospace 11.5"
        ))
        self.set_cell_height_scale(1.10)
        self.set_colors(_color(FOREGROUND), _color(BACKGROUND),
                        [_color(value) for value in ANSI_PALETTE])
        self.set_color_cursor(_color("#225bb8"))
        self.set_color_cursor_foreground(_color("#ffffff"))
        self.set_color_highlight(_color("#cfdef9"))
        self.set_color_highlight_foreground(_color("#193450"))
        self.set_scrollback_lines(16000)
        self.set_scroll_on_keystroke(True)
        self.set_scroll_on_output(False)
        self.set_audible_bell(False)
        self.set_allow_hyperlink(True)
        self._links = TerminalLinks(self)
        self.connect("commit", self._committed)
        self.connect("paste-clipboard", lambda *_: self._mark_draft())
        self.connect("child-exited", self._child_exited)
        self.connect("termprop-changed::" + Vte.TERMPROP_XTERM_TITLE, self._title_changed)

    def _snapshot(self):
        if self._conversation_file is None:
            return None
        s = read_handoff_snapshot(self._conversation_file.fileno())
        if s and s["valid"]:
            stable = s["state"] not in ("initializing", "authenticating", "error")
            if s["id"] or stable and (s["seen_id"] or not self._expects_resume):
                self._last_conversation_id = s["id"] or None
                self._last_identity_known = True
        return s

    @property
    def conversation_id(self):
        self._snapshot()
        return self._last_conversation_id

    @property
    def handoff_state(self):
        s = self._snapshot()
        if not s:
            return self._marker_finished and self._last_identity_known, self._last_conversation_id, False
        if not s["valid"] or not self._last_identity_known:
            return False, self._last_conversation_id, False
        if s["state"] in ("initializing", "authenticating", "error"):
            return True, self._last_conversation_id, False
        cid = s["id"] or None
        idle = s["state"] == "idle" and not any((s["tasks"], s["subagents"], s["queued"], s["confirm"]))
        if self._submit_ns and idle and s["observed"] > self._submit_ns:
            # Fast turns can finish between two native idle status callbacks.
            # The cumulative native output-token counter then proves progress.
            output = s.get("output_tokens")
            output_advanced = (self._submit_output_tokens is not None and output is not None and
                               output > self._submit_output_tokens)
            if s["last_work"] >= self._submit_ns or cid != self._submit_id or output_advanced:
                self._submit_ns = 0
        return True, cid, idle and not self._possible_draft and not self._submit_ns

    @property
    def quota_turn(self):
        snapshot = self._snapshot()
        if snapshot and snapshot["valid"] and snapshot["state"] == "idle":
            return snapshot["id"], snapshot["last_work"], snapshot.get("output_tokens")
        return None

    @property
    def locked_chat_id(self):
        if self._pid is None:
            return None
        return owned_conversation_id(self._pid, self._shared_gemini)

    @property
    def pending_first_id(self):
        if self._closed or self._conversation_file is None:
            return False
        s = self._snapshot()
        if (s and s["id"]) or (self._expects_resume and not (s and s["seen_id"])):
            return False
        if s and s["state"] in ("working", "tool_use", "reviewing"):
            return True
        # A local slash command may never allocate an ID. Give the first
        # native turn a short grace period without delaying later menu opens.
        return bool(self._submit_ns and self._submit_id is None and
                    time.monotonic_ns() - self._submit_ns < 1_500_000_000)

    def _mark_draft(self):
        self._possible_draft = True

    def _input(self, value, *, programmatic=False):
        if not value:
            return
        # Do not retain the key, draft, clipboard, or command. Only a confirmed
        # native turn/ID transition can release the post-submit guard.
        submit = value in ("\r", b"\r")
        if programmatic and isinstance(value, (bytes, bytearray)):
            submit = value.endswith(b"\r")
        if submit:
            self._possible_draft = False
            s = self._snapshot()
            self._submit_id = self._last_conversation_id
            self._submit_output_tokens = s.get("output_tokens") if s and s["state"] == "idle" else None
            self._submit_ns = time.monotonic_ns()
        else:
            self._mark_draft()

    def _committed(self, _term, text, _length):
        # VTE also emits commit for focus reports when the account menu opens.
        if not self._feeding_child and text not in ("\x1b[I", "\x1b[O"):
            self._input(text)

    def feed_child(self, text):
        self._input(text, programmatic=True)
        self._feeding_child = True
        try:
            return super().feed_child(text)
        finally:
            self._feeding_child = False

    def _create_conversation_file(self):
        for folder in dict.fromkeys((os.environ.get("XDG_RUNTIME_DIR") or None, None)):
            try:
                self._conversation_file = tempfile.NamedTemporaryFile(
                    prefix="agy-handoff-", dir=folder)
                return self._conversation_file.name
            except OSError:
                continue
        return None

    def _finish_conversation_file(self):
        if self._conversation_file is not None:
            self._last_conversation_id = self.conversation_id
            try:
                self._conversation_file.close()
            except FileNotFoundError:
                pass
            finally:
                self._conversation_file = None
                self._marker_finished = True

    def start(self):
        if self._started or self._closed:
            return
        self._started = True
        if not Path(self.cwd).is_dir():
            self._report_error(f"工作目录不存在或无法访问：{self.cwd}")
            return
        try:
            store = AccountStore()
            self._shared_gemini = store.shared_gemini
            command, profile_env = desktop_command(store, self.account_id, self.args)
            conversation_file = self._create_conversation_file()
            env = [f"{key}={value}" for key, value in profile_env.items()]
            if self._on_quota:
                try:
                    self._quota_listener = NativeQuotaListener(self._quota_changed)
                    env.append(f"{ADDRESS_ENV}={self._quota_listener.address}")
                except (GLib.Error, OSError):
                    pass
            env.extend(["TERM=xterm-256color", "COLORTERM=truecolor", "AGY_STATUSLINE_PALETTE=light",
                        "AGY_WORKSPACE_CONVERSATION_FILE=",
                        f"AGY_WORKSPACE_HANDOFF_FILE={conversation_file or ''}"])
            self.spawn_async(
                Vte.PtyFlags.DEFAULT, self.cwd, command, env,
                GLib.SpawnFlags(0), None, None, -1, self._cancel,
                self._spawned, None,
            )
        except (GLib.Error, OSError, ValueError, sqlite3.Error) as exc:
            self._report_error(str(exc))

    def _quota_changed(self, observed, buckets):
        if self.last_quota and observed <= self.last_quota[0]:
            return
        self.last_quota = observed, buckets
        self._on_quota(self, observed, buckets)

    def _stop_quota_listener(self):
        if self._quota_listener:
            self._quota_listener.close()
            self._quota_listener = None

    def _report_error(self, message):
        self._stop_quota_listener()
        self._finish_conversation_file()
        if self._closed:
            return
        if self._on_error is not None:
            self._on_error(self, message)
        else:
            self.feed(("无法启动 agy。 " + message + "\r\n").encode())

    def _spawned(self, _terminal, pid, error, _data):
        if error is not None:
            self._report_error(error.message)
            return
        try:
            fd = os.pidfd_open(pid)
        except ProcessLookupError:
            return
        if self._closed:
            _stop_terminal_session(pid, fd)
        else:
            self._pid = pid
            self._pid_fd = fd

    def _child_exited(self, _terminal, status):
        self._stop_quota_listener()
        self._finish_conversation_file()
        if self._pid_fd is not None:
            os.close(self._pid_fd)
            self._pid_fd = None
        self._pid = None
        if not self._closed and self._on_exit is not None:
            self._on_exit(self, os.waitstatus_to_exitcode(status))

    def _title_changed(self, _terminal, name):
        if not self._closed and self._on_title is not None:
            title, _length = self.get_termprop_string(name)
            self._on_title(self, title or "")

    def close(self):
        if self._closed:
            return
        self._closed = True
        self._stop_quota_listener()
        self._finish_conversation_file()
        self._cancel.cancel()
        if self._pid_fd is not None:
            _stop_terminal_session(self._pid, self._pid_fd)
            self._pid = self._pid_fd = None

    def set_zoom_level(self, level):
        self.zoom_level = max(-4, min(6, int(level)))
        self.set_font_scale(1.12 ** self.zoom_level)

    def zoom_in(self):
        self.set_zoom_level(self.zoom_level + 1)

    def zoom_out(self):
        self.set_zoom_level(self.zoom_level - 1)

    def zoom_reset(self):
        self.set_zoom_level(0)

    def copy(self):
        self.copy_clipboard_format(Vte.Format.TEXT)

    def paste(self):
        self._mark_draft()
        self.paste_clipboard()

    def focus(self):
        return self.grab_focus()
