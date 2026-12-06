"""Machine-wide conversation picker backed by the local agy CLI."""

from contextlib import closing
from dataclasses import dataclass
from datetime import datetime
import fcntl
import os
from pathlib import Path
import re
import shutil
import sqlite3

import gi
gi.require_version("Gtk", "4.0")
gi.require_version("Adw", "1")
from gi.repository import Adw, Gio, GLib, Gtk, Pango


@dataclass(frozen=True)
class Conversation:
    id: str
    title: str
    modified: str
    active: bool = False


IDENT = r"[0-9a-fA-F]{8}(?:-[0-9a-fA-F]{4}){3}-[0-9a-fA-F]{12}"
ROW = re.compile(
    rf"^({IDENT})\s+\d+(?:\.\d+)?\s*(?:[KMGTPE]i?)?B\s+"
    r"(\d{4}-\d{2}-\d{2} \d{2}:\d{2})\s+([A-Za-z-]+)(?:\s+(.*))?$"
)


def parse_history(output):
    lines = [line.strip() for line in output.splitlines() if line.strip()]
    if lines == ["No saved conversations found."]:
        return []
    count = re.fullmatch(r"Saved conversations: (\d+) \(total [^)]*\)", lines[0]) if lines else None
    if not count or len(lines) < 2 or lines[1].split() != ["ID", "SIZE", "MODIFIED", "STATUS", "TITLE"]:
        raise ValueError("无法识别 agy 的历史列表格式。")
    records = {}
    for line in lines[2:]:
        match = ROW.fullmatch(line)
        if not match:
            raise ValueError("agy 返回了无法识别的历史记录。")
        uuid, modified, status, title = match.groups()
        datetime.strptime(modified, "%Y-%m-%d %H:%M")
        title = "".join(c for c in (title or "") if c.isprintable())
        records[uuid.lower()] = Conversation(uuid.lower(), title, modified, status.lower() == "active")
    if len(records) != int(count[1]):
        raise ValueError("agy 返回的记录数与历史列表不一致。")
    return sorted(records.values(), key=lambda item: item.modified, reverse=True)


def conversation_in_use(gemini_dir, conversation_id):
    """Check the native exclusive flock. Idle sessions can leave the file on disk."""
    if not re.fullmatch(IDENT, conversation_id):
        raise ValueError("对话 ID 无效。")
    path = gemini_dir / "antigravity-cli" / "presence" / (conversation_id + ".lock")
    try:
        with path.open("rb") as lockfile:
            try:
                fcntl.flock(lockfile, fcntl.LOCK_SH | fcntl.LOCK_NB)
            except BlockingIOError:
                return True
    except FileNotFoundError:
        pass
    return False


def owned_conversation_id(leader_pid, shared_gemini):
    """Return this Linux PTY's uniquely locked, nonempty saved conversation."""
    if not leader_pid or leader_pid <= 0:
        return None
    leader = Path("/proc") / str(leader_pid)
    executables = {os.path.realpath(Path.home() / ".local/bin/agy")}
    on_path = shutil.which("agy")
    if on_path:
        executables.add(os.path.realpath(on_path))
    found = set()
    try:
        original = leader.stat()
        if original.st_uid != os.getuid() or os.getsid(leader_pid) != leader_pid:
            return None
        # /proc/<pid>/stat fields after comm are state, ppid, pgrp, sid, tty_nr.
        if leader.joinpath("stat").read_text().rsplit(")", 1)[1].split()[4] == "0":
            return None
        presence = (Path(shared_gemini) / "antigravity-cli/presence").resolve(strict=True)
        presence_prefix = str(presence) + os.sep
        queue = [leader_pid]
        seen = set()
        while queue:
            pid = queue.pop()
            if pid in seen:
                continue
            seen.add(pid)
            proc = Path("/proc") / str(pid)
            if proc.stat().st_uid != os.getuid() or os.getsid(pid) != leader_pid:
                continue
            exe = os.readlink(proc / "exe").removesuffix(" (deleted)")
            if exe not in executables:
                for task in (proc / "task").iterdir():
                    queue.extend(map(int, (task / "children").read_text().split()))
                continue
            # Stop the traversal at agy. Tool commands can launch nested CLIs
            # which have independent conversations.
            with os.scandir(proc / "fd") as descriptors:
                for entry in descriptors:
                    try:
                        target = os.readlink(entry.path)
                        if not target.startswith(presence_prefix):
                            continue
                        name = target[len(presence_prefix):]
                        if not re.fullmatch(IDENT + r"\.lock", name):
                            continue
                        info = (proc / "fdinfo" / entry.name).read_text()
                        inode = os.stat(target)
                        if not os.path.samestat(inode, entry.stat()):
                            continue
                        lock = (rf"^lock:\s*\d+:\s+FLOCK\s+ADVISORY\s+WRITE\s+{pid}"
                                rf"\s+[\da-fA-F:]+:{inode.st_ino}\s+0\s+EOF$")
                        if re.search(lock, info, re.MULTILINE):
                            found.add(name[:-5].lower())
                            if len(found) > 1:
                                return None
                    except FileNotFoundError:
                        continue
        if len(found) == 1 and os.path.samestat(original, leader.stat()):
            chat_id = found.pop()
            # /new may immediately acquire a new UUID before any turn exists.
            # Only consult summary metadata after the process proved ownership.
            database = (Path(shared_gemini) / "antigravity-cli/conversation_summaries.db").resolve()
            with closing(sqlite3.connect(database.as_uri() + "?mode=ro", uri=True, timeout=0)) as db:
                saved = db.execute(
                    "SELECT 1 FROM conversation_summaries WHERE conversation_id=? AND step_count>0",
                    (chat_id,),
                ).fetchone()
            if saved:
                return chat_id
    except (OSError, ValueError, IndexError, sqlite3.Error):
        pass
    return None


class HistoryDialog(Adw.Dialog):
    def __init__(self, account_name, on_open):
        super().__init__(title="历史对话", content_width=570, content_height=520)
        self.on_open = on_open
        self.records = {}
        self.loaded = False
        self.closed = False
        self.process = None
        self.cancel = Gio.Cancellable()

        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=10)
        box.add_css_class("history-pane")
        head = Gtk.Box(spacing=9)
        title = Gtk.Label(label="历史对话", xalign=0, hexpand=True)
        title.add_css_class("account-form-title")
        head.append(title)
        close = Gtk.Button.new_from_icon_name("window-close-symbolic")
        close.add_css_class("flat")
        close.set_tooltip_text("关闭历史对话")
        close.connect("clicked", lambda _: self.close())
        head.append(close)
        box.append(head)
        hint = Gtk.Label(label=f"使用「{account_name}」打开", xalign=0)
        hint.set_ellipsize(Pango.EllipsizeMode.END)
        hint.add_css_class("account-form-hint")
        box.append(hint)
        self.search = Gtk.SearchEntry(placeholder_text="搜索标题或对话 ID")
        self.search.update_property([Gtk.AccessibleProperty.LABEL], ["搜索标题或对话 ID"])
        box.append(self.search)

        self.stack = Gtk.Stack(vexpand=True)
        box.append(self.stack)
        waiting = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=9,
                          valign=Gtk.Align.CENTER, halign=Gtk.Align.CENTER)
        self.spinner = Gtk.Spinner()
        waiting.append(self.spinner)
        waiting.append(Gtk.Label(label="正在读取历史对话…"))
        self.stack.add_named(waiting, "loading")
        message = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=10,
                          valign=Gtk.Align.CENTER, halign=Gtk.Align.CENTER)
        self.message = Gtk.Label(wrap=True, justify=Gtk.Justification.CENTER)
        message.append(self.message)
        self.retry = Gtk.Button(label="重新读取", halign=Gtk.Align.CENTER)
        self.retry.connect("clicked", lambda _: self.load())
        message.append(self.retry)
        self.stack.add_named(message, "message")

        self.ids = Gtk.StringList()
        self.query = ""
        self.filter = Gtk.CustomFilter.new(self.matches)
        self.filtered = Gtk.FilterListModel.new(self.ids, self.filter)
        model = Gtk.SingleSelection.new(self.filtered)
        factory = Gtk.SignalListItemFactory()
        factory.connect("setup", self.setup_row)
        factory.connect("bind", self.bind_row)
        self.view = Gtk.ListView.new(model, factory)
        self.view.add_css_class("history-list")
        self.view.set_single_click_activate(True)
        self.view.connect("activate", self.activate_row)
        scroll = Gtk.ScrolledWindow()
        scroll.set_policy(Gtk.PolicyType.NEVER, Gtk.PolicyType.AUTOMATIC)
        scroll.set_child(self.view)
        self.stack.add_named(scroll, "list")
        self.search.connect("search-changed", self.search_changed)
        self.search.connect("activate", lambda _: self.activate_row(self.view, 0))
        self.connect("closed", self.on_closed)
        self.set_child(box)
        self.set_focus(self.search)
        self.load()

    @staticmethod
    def setup_row(_factory, item):
        row = Gtk.Box(spacing=12)
        row.add_css_class("history-row")
        name = Gtk.Label(xalign=0, hexpand=True, ellipsize=Pango.EllipsizeMode.END)
        row.append(name)
        date = Gtk.Label(xalign=1)
        date.add_css_class("history-date")
        row.append(date)
        item.set_child(row)

    def bind_row(self, _factory, item):
        row = item.get_child()
        record = self.records[item.get_item().get_string()]
        name = record.title or "未命名对话"
        row.get_first_child().set_label(name)
        row.get_last_child().set_label(("在用 · " if record.active else "") + record.modified)
        row.set_tooltip_text(f"{name}\n{record.id}")

    def matches(self, item):
        record = self.records[item.get_string()]
        return not self.query or self.query in record.title.casefold() or self.query in record.id

    def search_changed(self, entry):
        self.query = entry.get_text().strip().casefold()
        self.filter.changed(Gtk.FilterChange.DIFFERENT)
        if self.loaded:
            self.display_records()

    def display_records(self):
        if self.filtered.get_n_items():
            self.stack.set_visible_child_name("list")
        else:
            self.show_message("没有匹配的对话。" if self.records else "还没有保存的对话。")

    def show_message(self, text, retry=False):
        self.message.set_label(text)
        self.retry.set_visible(retry)
        self.stack.set_visible_child_name("message")

    def load(self):
        self.loaded = False
        self.stack.set_visible_child_name("loading")
        self.spinner.start()
        installed = Path.home() / ".local/bin/agy"
        executable = shutil.which("agy") or (str(installed) if os.access(installed, os.X_OK) else None)
        if not executable:
            self.spinner.stop()
            self.show_message("找不到 agy 可执行文件，请检查安装路径。", True)
            return
        try:
            self.process = Gio.Subprocess.new(
                [executable, "conversations", "list", "--sort", "age", "--limit", "0"],
                Gio.SubprocessFlags.STDOUT_PIPE | Gio.SubprocessFlags.STDERR_SILENCE)
        except GLib.Error:
            self.spinner.stop()
            self.show_message("无法启动 agy，请检查它的执行权限。", True)
            return
        self.process.communicate_utf8_async(None, self.cancel, self.received)

    def received(self, process, result):
        self.process = None
        if self.closed:
            return
        self.spinner.stop()
        try:
            _, output, _ = process.communicate_utf8_finish(result)
            if not process.get_successful():
                raise ValueError
            records = parse_history(output)
        except (GLib.Error, ValueError):
            self.show_message("读取失败。可在终端运行 agy conversations list 检查本机历史。", True)
            return
        self.records = {rec.id: rec for rec in records}
        self.ids.splice(0, self.ids.get_n_items(), list(self.records))
        self.loaded = True
        self.display_records()

    def activate_row(self, _view, position):
        item = self.filtered.get_item(position)
        if item is not None:
            self.close()
            self.on_open(self.records[item.get_string()])

    def on_closed(self, _dialog):
        self.closed = True
        self.cancel.cancel()
        if self.process is not None:
            self.process.force_exit()
