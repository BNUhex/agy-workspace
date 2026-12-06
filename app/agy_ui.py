#!/usr/bin/python3 -I
"""A light, native desktop window for the installed Antigravity CLI."""

from pathlib import Path
import os
import sqlite3
import sys

# Isolated Python deliberately omits the launch directory from sys.path.
ASSETS = Path(__file__).resolve().parent
sys.path.insert(0, str(ASSETS))
import gi
gi.require_version("Gtk", "4.0")
gi.require_version("Adw", "1")
gi.require_version("Vte", "3.91")
from gi.repository import Adw, Gdk, Gio, GLib, Gtk, Pango, Vte
from agy_accounts import AccountStore
from agy_history import HistoryDialog, conversation_in_use
from agy_quota import QuotaPanel
from agy_terminal import AgyTerminal


def icon_button(icon, title, callback):
    button = Gtk.Button.new_from_icon_name(icon)
    button.add_css_class("flat")
    button.set_tooltip_text(title)
    button.update_property([Gtk.AccessibleProperty.LABEL], [title])
    button.connect("clicked", lambda _: callback())
    return button


def label(text, style=None):
    item = Gtk.Label(label=text, xalign=0)
    if style:
        item.add_css_class(style)
    item.set_ellipsize(Pango.EllipsizeMode.END)
    return item


def rowbox(spacing=0):
    return Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=spacing)


def column(spacing=0):
    return Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=spacing)


def shortpath(path):
    return "~" + str(path)[len(str(Path.home())):] if path.is_relative_to(Path.home()) else str(path)


def directory_name(path):
    return "主目录" if path == Path.home() else path.name or "/"


class Welcome(Gtk.Overlay):
    """A desktop welcome over the idle CLI banner. Input stays in the live VTE."""

    def __init__(self, term):
        super().__init__()
        self.term = term
        self.set_can_target(False)
        self.set_hexpand(True)
        self.set_halign(Gtk.Align.FILL)
        self.set_valign(Gtk.Align.FILL)
        self.add_css_class("welcome")
        self.set_visible(False)
        self.presentable = True

        field = Gtk.DrawingArea(hexpand=True, vexpand=True)
        field.set_draw_func(self.draw_field)
        self.set_child(field)
        center = column(7)
        center.set_halign(Gtk.Align.CENTER)
        center.set_valign(Gtk.Align.CENTER)
        logo = Gtk.Image.new_from_file(str(ASSETS / "workspace.svg"))
        logo.set_pixel_size(68)
        logo.add_css_class("welcome-mark")
        center.append(logo)
        title = Gtk.Label(label="开始新会话")
        title.add_css_class("welcome-title")
        center.append(title)
        hint = rowbox(5)
        hint.set_halign(Gtk.Align.CENTER)
        hint.add_css_class("welcome-hint")
        hint.append(label("输入任务，或按"))
        key = label("/")
        key.add_css_class("keycap")
        hint.append(key)
        hint.append(label("查看命令"))
        center.append(hint)
        self.add_overlay(center)

        self.refresh_source = 0
        self.contents_handler = term.connect("contents-changed", self.queue_refresh)
        self.map_handler = term.connect("map", self.queue_refresh)
        self.selection_handler = term.connect("selection-changed", self.queue_refresh)
        self.adjustment = term.get_vadjustment()
        self.scroll_handler = self.adjustment.connect("value-changed", self.queue_refresh)
        keys = Gtk.EventControllerKey.new()
        keys.set_propagation_phase(Gtk.PropagationPhase.CAPTURE)
        keys.connect("key-pressed", self.on_key)
        term.add_controller(keys)
        click = Gtk.GestureClick.new()
        click.set_button(0)
        click.set_propagation_phase(Gtk.PropagationPhase.CAPTURE)
        click.connect("pressed", lambda *_: self.dismiss_if_visible())
        term.add_controller(click)
        self.key_controller, self.click_controller = keys, click

    def dismiss_if_visible(self):
        if self.get_visible():
            self.dismiss()

    def on_key(self, *_):
        self.dismiss_if_visible()
        return False

    def dismiss(self):
        if self.presentable:
            self.presentable = False
            self.set_visible(False)
            if self.refresh_source:
                GLib.source_remove(self.refresh_source)
                self.refresh_source = 0
            self.term.disconnect(self.contents_handler)
            self.term.disconnect(self.map_handler)
            self.term.disconnect(self.selection_handler)
            self.adjustment.disconnect(self.scroll_handler)
            self.term.remove_controller(self.key_controller)
            self.term.remove_controller(self.click_controller)

    def queue_refresh(self, *_):
        if self.term.get_mapped() and not self.refresh_source:
            # Inspect the final frame once if scroll, selection and contents change together.
            self.refresh_source = GLib.idle_add(self.refresh, priority=GLib.PRIORITY_HIGH_IDLE)

    def refresh(self):
        self.refresh_source = 0
        term = self.term
        if not term.get_mapped():
            return
        bottom = self.adjustment.get_upper() - self.adjustment.get_page_size()
        if term.get_has_selection() or self.adjustment.get_value() < bottom - 0.5:
            self.set_visible(False)
            return
        raw = term.get_text_format(Vte.Format.TEXT)
        screen = (raw[0] if isinstance(raw, tuple) else raw) or ""
        if "Antigravity CLI" not in screen:
            self.set_visible(False)
            return
        lines = screen.splitlines()
        ready = (any("Antigravity CLI" in line for line in lines[:9]) and
                 any("就绪" in line or "? for shortcuts" in line for line in lines[-4:]))
        # Only cover the banner and blank rows. Trust, permission and other dialogs remain native.
        after_banner = next((i for i, line in enumerate(lines) if i >= 6 and line.strip()), None)
        if not ready or after_banner is None or any(s in screen for s in ("esc to dismiss", "Esc to dismiss", "Do you trust", "Sign in")):
            self.set_visible(False)
            return
        cell_height = term.get_char_height()
        height = min(after_banner * cell_height, term.get_height() - 4 * cell_height)
        if height < 180:
            self.set_visible(False)
            return
        self.set_margin_bottom(max(0, term.get_height() - height))
        self.set_visible(True)

    @staticmethod
    def draw_field(_area, cr, width, height):
        # Sparse tilted ellipses sit behind the mark and fade into the paper surface.
        import math
        cr.translate(width * 0.50, height * 0.48)
        cr.rotate(-0.22)
        factor = min(width / 760, height / 350, 1.14)
        cr.scale(factor, factor)
        for i, (x, y) in enumerate(((128, 73), (157, 91), (201, 117))):
            cr.save()
            cr.scale(x, y)
            cr.arc(0, 0, 1, 0, 2 * math.pi)
            cr.restore()
            cr.set_source_rgba(0.34, 0.48, 0.78, 0.11 - i * 0.022)
            cr.set_line_width(1)
            cr.stroke()
        for x, y, color in ((-138, -43, (0.45, 0.62, 0.86)), (146, 34, (0.56, 0.53, 0.85))):
            cr.set_source_rgba(*color, 0.65)
            cr.arc(x, y, 2.1, 0, 2 * math.pi)
            cr.fill()


class Session:
    def __init__(self, path, number, account, conversation_id=None, title=""):
        self.path = path
        self.number = number
        self.account = account
        self.conversation_id = conversation_id
        self.last_selected = 0
        self.ended = False
        self.title = title
        self.row = Gtk.ListBoxRow()
        self.row.add_css_class("session-row")
        self.row.set_tooltip_text(f"{account.name}\n{shortpath(path)}")
        line = rowbox(10)
        self.row.set_child(line)
        self.icon = Gtk.Image.new_from_icon_name("utilities-terminal-symbolic")
        line.append(self.icon)
        titles = column(1)
        titles.set_hexpand(True)
        line.append(titles)
        self.label = label(title or f"会话 {number}")
        titles.append(self.label)
        titles.append(label(account.name, "session-account"))
        self.view = column()
        self.view.set_vexpand(True)

    @property
    def chat_id(self):
        return self.resolve_chat_id()

    def resolve_chat_id(self, needs_owner_check=None):
        known, current_id, _idle = self.term.handoff_state
        fallback = current_id if known else current_id or self.conversation_id
        if not known or (not current_id and self.term.pending_first_id):
            if needs_owner_check is None or needs_owner_check(fallback):
                return self.term.locked_chat_id or fallback
        return fallback


class Workspace(Adw.ApplicationWindow):
    def __init__(self, app, path):
        super().__init__(application=app, title="Agy Workspace")
        self.set_default_size(1160, 760)
        self.set_size_request(480, 380)
        self.sessions = []
        self.store = AccountStore()
        self.selection_count = 0
        self.next_number = 0
        self.zoom = 0
        self.current = None
        self.destroying = False
        self.close_dialog = None
        self.account_dialog = None
        self.history_dialog = None
        self.handoff_timer = None

        self.split = Adw.OverlaySplitView()
        self.split.set_min_sidebar_width(212)
        self.split.set_max_sidebar_width(212)
        self.split.set_sidebar_width_fraction(0.20)
        self.set_content(self.split)
        sidebar = column()
        sidebar.add_css_class("rail")
        self.split.set_sidebar(sidebar)

        brand = rowbox(6)
        brand.add_css_class("brand")
        mark = Gtk.Image.new_from_file(str(ASSETS / "workspace.svg"))
        mark.set_pixel_size(35)
        brand.append(mark)
        brand.append(label("Workspace", "wordmark"))
        suffix = label("agy", "wordmark-cli")
        suffix.set_ellipsize(Pango.EllipsizeMode.NONE)
        brand.append(suffix)
        drag = Gtk.WindowHandle()
        drag.set_child(brand)
        sidebar.append(drag)

        nav = column(5)
        nav.add_css_class("nav")
        sidebar.append(nav)
        for title, symbol, callback, style in (
            ("新建会话", "list-add-symbolic", self.new_here, "new-session"),
            ("历史对话", "document-open-recent-symbolic", self.open_history, "open-folder"),
            ("打开文件夹", "folder-open-symbolic", self.open_directory, "open-folder"),
        ):
            btn = Gtk.Button()
            btn.add_css_class(style)
            content = rowbox(10)
            content.append(Gtk.Image.new_from_icon_name(symbol))
            content.append(label(title))
            btn.set_child(content)
            btn.connect("clicked", lambda _, fn=callback: fn())
            nav.append(btn)
        nav_heading = label("当前会话", "nav-heading")
        nav.append(nav_heading)
        self.list = Gtk.ListBox(selection_mode=Gtk.SelectionMode.SINGLE)
        self.list.add_css_class("session-list")
        self.list.connect("row-selected", self.selected)
        side_scroll = Gtk.ScrolledWindow()
        side_scroll.set_policy(Gtk.PolicyType.NEVER, Gtk.PolicyType.AUTOMATIC)
        side_scroll.set_child(self.list)
        side_scroll.set_vexpand(True)
        side_scroll.add_css_class("side-scroll")
        sidebar.append(side_scroll)
        art = Gtk.DrawingArea()
        art.set_content_height(138)
        art.set_can_target(False)
        art.set_draw_func(self.draw_orbits)
        sidebar.append(art)

        main = column()
        main.add_css_class("main-pane")
        self.split.set_content(main)
        top = rowbox(6)
        top.add_css_class("top")
        top.append(icon_button("sidebar-show-symbolic", "展开或收起侧栏", self.toggle_sidebar))
        self.crumb = label("", "crumb")
        self.crumb.set_hexpand(True)
        top.append(self.crumb)
        self.account_button = Gtk.MenuButton()
        self.account_button.add_css_class("account-switch")
        self.account_button.set_valign(Gtk.Align.CENTER)
        chip = rowbox(6)
        chip.append(Gtk.Image.new_from_icon_name("avatar-default-symbolic"))
        self.account_label = label("")
        self.account_label.set_max_width_chars(16)
        chip.append(self.account_label)
        arrow = Gtk.Image.new_from_icon_name("pan-down-symbolic")
        arrow.set_pixel_size(12)
        chip.append(arrow)
        self.account_button.set_child(chip)
        self.account_popover = Gtk.Popover()
        self.account_popover.add_css_class("account-menu")
        self.account_popover.connect("show", self.populate_accounts)
        self.account_button.set_popover(self.account_popover)
        top.append(self.account_button)
        controls = Gtk.WindowControls(side=Gtk.PackType.END)
        top.append(controls)
        drag = Gtk.WindowHandle()
        drag.set_child(top)
        main.append(drag)

        body = column()
        body.add_css_class("body-area")
        body.set_vexpand(True)
        main.append(body)
        self.heading = label("", "workspace-title")
        self.heading.set_selectable(False)
        body.append(self.heading)
        self.quota = QuotaPanel(self.store)
        body.append(self.quota)
        card = column()
        card.set_hexpand(True)
        card.set_vexpand(True)
        card.add_css_class("terminal-card")
        body.append(card)
        bar = rowbox(9)
        bar.add_css_class("card-head")
        term_icon = Gtk.Image.new_from_icon_name("utilities-terminal-symbolic")
        term_icon.add_css_class("term-glyph")
        bar.append(term_icon)
        bar.append(label("终端", "card-title"))
        space = Gtk.Box(hexpand=True)
        bar.append(space)
        self.status_mark = Gtk.Box()
        self.status_mark.add_css_class("status-dot")
        self.status_mark.set_valign(Gtk.Align.CENTER)
        bar.append(self.status_mark)
        self.status_label = label("运行中", "live-label")
        bar.append(self.status_label)
        bar.append(Gtk.Separator(orientation=Gtk.Orientation.VERTICAL))
        menu = Gio.Menu()
        for text, action in (("放大文字", "zoom-in"), ("缩小文字", "zoom-out"),
                             ("恢复字号", "zoom-reset"), ("复制选区", "copy"),
                             ("粘贴", "paste"), ("关闭会话", "close-session")):
            menu.append(text, "win." + action)
        more = Gtk.MenuButton(icon_name="view-more-horizontal-symbolic", menu_model=menu)
        more.set_tooltip_text("终端选项")
        more.add_css_class("flat")
        bar.append(more)
        card.append(bar)
        self.stack = Gtk.Stack()
        self.stack.set_hexpand(True)
        self.stack.set_vexpand(True)
        self.stack.add_css_class("terminal-pad")
        card.append(self.stack)

        self._action("new", self.new_here, ["<Control><Shift>t"])
        self._action("open", self.open_directory, ["<Control><Shift>o"])
        self._action("close-session", self.close_current, ["<Control><Shift>w"])
        for name, delta, keys in (("zoom-in", 1, ["<Control>plus", "<Control>equal"]),
                                  ("zoom-out", -1, ["<Control>minus"]),
                                  ("zoom-reset", 0, ["<Control>0"])):
            self._action(name, lambda d=delta: self.set_zoom(d), keys)
        self._action("copy", lambda: self.current.term.copy(), ["<Control><Shift>c"])
        self._action("paste", self.paste, ["<Control><Shift>v"])
        self.connect("close-request", self.on_close_request)
        bp = Adw.Breakpoint.new(Adw.BreakpointCondition.parse("max-width: 780sp"))
        bp.add_setter(self.split, "collapsed", True)
        self.add_breakpoint(bp)
        self.add_session(path, self.store.selected())

    def _action(self, name, fn, shortcuts):
        action = Gio.SimpleAction.new(name, None)
        action.connect("activate", lambda *unused: fn())
        self.add_action(action)
        self.get_application().set_accels_for_action("win." + name, shortcuts)

    @staticmethod
    def draw_orbits(area, cr, width, height):
        # A low-contrast contour motif at the edge of the navigation rail.
        cr.scale(width / 212, height / 138)
        cr.set_line_width(1.15)
        for i in range(11):
            cr.set_source_rgba(0.40 + i * 0.012, 0.48, 0.82, 0.11 + i * 0.006)
            cr.move_to(-28, 49 + i * 6)
            cr.curve_to(37, 3 + i * 2, 61, 151 + i * 5, 133, 105 + i * 5)
            cr.curve_to(164, 86 + i * 4, 196, 28 + i * 5, 230, 33 + i * 5)
            cr.stroke()

    def toggle_sidebar(self):
        self.split.set_show_sidebar(not self.split.get_show_sidebar())

    def populate_accounts(self, popover):
        body = column(3)
        body.add_css_class("account-menu-body")
        body.append(label("切换账号", "account-menu-heading"))
        scroll = Gtk.ScrolledWindow()
        scroll.set_policy(Gtk.PolicyType.NEVER, Gtk.PolicyType.AUTOMATIC)
        scroll.set_propagate_natural_height(True)
        scroll.set_max_content_height(250)
        choices = column(2)
        scroll.set_child(choices)
        body.append(scroll)
        error = label("", "account-error")
        error.set_wrap(True)
        error.set_ellipsize(Pango.EllipsizeMode.NONE)
        error.set_visible(False)
        body.append(error)
        popover.set_child(body)

        def choose(_button, account):
            popover.popdown()
            self.show_account(account)

        try:
            accounts = self.store.all()
        except (ValueError, OSError, sqlite3.Error) as exc:
            error.set_label(str(exc))
            error.set_visible(True)
            accounts = []
        for account in accounts:
            selected = account.id == self.current.account.id
            btn = Gtk.Button()
            btn.add_css_class("account-choice")
            line = rowbox(9)
            icon = Gtk.Image.new_from_icon_name("avatar-default-symbolic")
            line.append(icon)
            name = label(account.name)
            name.set_max_width_chars(20)
            name.set_hexpand(True)
            line.append(name)
            if selected:
                btn.add_css_class("current")
                line.append(Gtk.Image.new_from_icon_name("object-select-symbolic"))
            btn.set_child(line)
            btn.set_tooltip_text(account.name)
            accessible = f"{account.name}，当前账号" if selected else account.name
            btn.update_property([Gtk.AccessibleProperty.LABEL], [accessible])
            btn.connect("clicked", choose, account)
            choices.append(btn)
        body.append(Gtk.Separator())
        add = Gtk.Button()
        add.add_css_class("account-add")
        line = rowbox(9)
        line.append(Gtk.Image.new_from_icon_name("list-add-symbolic"))
        line.append(label("添加账号"))
        add.set_child(line)
        add.connect("clicked", lambda _: self.add_account_dialog())
        body.append(add)

    def account_error(self, exc):
        dialog = Adw.AlertDialog(heading="无法切换账号", body=str(exc))
        dialog.add_response("ok", "关闭")
        dialog.present(self)

    def select_default(self, account):
        try:
            self.store.select(account.id)
        except (ValueError, OSError, sqlite3.Error) as exc:
            self.account_error(exc)
            return False
        return True

    def show_account(self, account):
        if self.handoff_timer is not None or self.close_dialog is not None:
            return
        source = self.current
        if source.account.id == account.id:
            if self.select_default(account):
                source.term.focus()
            return
        chat_id = source.chat_id
        if not chat_id and source.term.pending_first_id:
            # A just-submitted first turn may not have published its UUID yet.
            # Wait for this terminal rather than guessing from directory history.
            deadline = GLib.get_monotonic_time() + 4_000_000
            self.status_label.set_label("正在等待对话保存")
            def check_first_turn():
                if self.destroying or source is not self.current or self.get_application() is None:
                    self.handoff_timer = None
                    return False
                if source.chat_id or not source.term.pending_first_id:
                    self.handoff_timer = None
                    self.refresh_header()
                    self.show_account(account)
                    return False
                if GLib.get_monotonic_time() < deadline:
                    return True
                self.handoff_timer = None
                self.refresh_header()
                self.confirm_close("当前对话还在保存", "等第一条消息保存后，就能用新账号继续。",
                                   lambda: self.show_account(account), "重试", destructive=False)
                return False
            self.handoff_timer = GLib.timeout_add(100, check_first_turn)
            return
        if chat_id:
            try:
                # Validate the target's profile paths before stopping its predecessor.
                self.store.launch(account.id)
            except (ValueError, OSError, sqlite3.Error) as exc:
                self.account_error(exc)
                return
            self.open_conversation(source.path, account, chat_id, source.title, switch_from=source)
            return
        if not self.select_default(account):
            return
        candidates = (s for s in self.sessions if s.path == source.path
                      and s.account.id == account.id and not s.ended and not s.chat_id)
        session = max(candidates, key=lambda s: s.last_selected, default=None)
        if session is None:
            self.add_session(source.path, account)
        else:
            self.list.select_row(session.row)
            session.term.focus()

    def add_account_dialog(self):
        self.account_popover.popdown()
        if self.account_dialog is not None:
            return
        dialog = Adw.Dialog(title="添加账号", content_width=360)
        self.account_dialog = dialog
        form = column(9)
        form.add_css_class("account-form")
        form.append(label("添加账号", "account-form-title"))
        form.append(label("账号昵称"))
        entry = Gtk.Entry(placeholder_text="例如：工作账号")
        entry.update_property([Gtk.AccessibleProperty.LABEL], ["账号昵称"])
        form.append(entry)
        hint = label("首次使用时，请在终端中登录。", "account-form-hint")
        form.append(hint)
        error = label("", "account-error")
        error.set_wrap(True)
        error.set_ellipsize(Pango.EllipsizeMode.NONE)
        error.set_visible(False)
        form.append(error)
        actions = rowbox(8)
        actions.set_halign(Gtk.Align.END)
        actions.add_css_class("account-form-actions")
        cancel = Gtk.Button(label="取消")
        cancel.connect("clicked", lambda _: dialog.close())
        actions.append(cancel)
        save = Gtk.Button(label="添加并切换")
        save.add_css_class("suggested-action")
        actions.append(save)
        form.append(actions)

        def submit(_widget):
            try:
                account = self.store.add(entry.get_text(), select=False)
            except (ValueError, OSError, sqlite3.Error) as exc:
                entry.add_css_class("error")
                error.set_label(str(exc))
                error.set_visible(True)
                entry.grab_focus()
                return
            dialog.close()
            self.show_account(account)

        def clear_error(_entry):
            entry.remove_css_class("error")
            error.set_visible(False)

        def closed(_dialog):
            self.account_dialog = None

        save.connect("clicked", submit)
        entry.connect("activate", submit)
        entry.connect("changed", clear_error)
        dialog.connect("closed", closed)
        dialog.set_child(form)
        dialog.set_focus(entry)
        dialog.present(self)

    def new_here(self):
        self.add_session(self.current.path, self.current.account)

    def open_history(self):
        if self.history_dialog is not None or self.handoff_timer is not None:
            return
        path, account = self.current.path, self.current.account
        def open_record(record):
            self.open_history_record(path, account, record)
        def closed(_dialog):
            self.history_dialog = None
        dialog = HistoryDialog(account.name, open_record)
        self.history_dialog = dialog
        dialog.connect("closed", closed)
        dialog.present(self)

    def open_history_record(self, path, account, record):
        self.open_conversation(path, account, record.id, record.title)

    def open_conversation(self, path, account, chat_id, title, *, switch_from=None):
        if self.handoff_timer is not None or self.close_dialog is not None or self.destroying:
            return

        def can_open():
            return switch_from is None or self.select_default(account)

        def discard_stopped_source():
            if switch_from is not None and switch_from.ended and switch_from in self.sessions:
                self.remove_session(switch_from)

        def locked():
            return conversation_in_use(self.store.shared_gemini, chat_id)

        occupied_hint = None

        def needs_owner_check(fallback):
            nonlocal occupied_hint
            # A tab launched with this ID may now own a different conversation.
            # Keep verifying it. Other unknown tabs can only match via a live lock.
            if fallback == chat_id:
                return True
            if occupied_hint is None:
                try:
                    occupied_hint = locked()
                except (OSError, ValueError):
                    occupied_hint = True
            return occupied_hint

        matches = []
        for window in self.get_application().get_windows():
            if not isinstance(window, Workspace):
                continue
            for session in window.sessions:
                if session.ended or session.resolve_chat_id(needs_owner_check) != chat_id:
                    continue
                if session.account.id == account.id:
                    if can_open():
                        window.present()
                        window.list.select_row(session.row)
                        session.term.focus()
                        discard_stopped_source()
                    return
                matches.append((window, session))

        def retry():
            self.open_conversation(path, account, chat_id, title, switch_from=switch_from)

        def busy(message):
            self.confirm_close("对话仍在使用", message, retry, "重新检查", destructive=False)

        # Recheck after inspecting the tabs. The hint was only valid for that scan.
        try:
            occupied = locked()
        except (OSError, ValueError):
            busy("无法检查会话占用状态。请确认对话目录可读，然后重新检查。")
            return
        if not matches:
            if occupied:
                busy("请先在原终端退出这条对话，然后重新检查。")
            elif can_open():
                replace = switch_from if switch_from in self.sessions and switch_from.ended else None
                self.add_session(path, account, chat_id, title, replace=replace)
                discard_stopped_source()
            return
        if len(matches) > 1:
            busy("多个会话正在打开这条对话。请先关闭多余的会话，然后重新检查。")
            return
        window, previous = matches[0]

        def handoff():
            if previous not in window.sessions or previous.ended:
                retry()
                return
            if previous.chat_id != chat_id:
                # The original process may have started another chat while its
                # confirmation dialog was open; leave that process alone.
                return
            if previous is switch_from:
                # Keep a recoverable row (also in a one-tab window) until the
                # destination opens. A timeout can be retried with this same ID.
                previous.conversation_id = chat_id
                previous.term.close()
                window.ended(previous, 0)
            else:
                window.remove_session(previous)
                if window is not self and not window.sessions:
                    window.finish()
            deadline = GLib.get_monotonic_time() + 5_000_000

            def check():
                if self.destroying or self.get_application() is None:
                    self.handoff_timer = None
                    return False
                try:
                    still_busy = locked()
                except OSError:
                    still_busy = True
                if still_busy and GLib.get_monotonic_time() < deadline:
                    return True
                self.handoff_timer = None
                if still_busy:
                    busy("对话仍被占用。请检查其他终端，退出原会话后再重新检查。")
                else:
                    retry()
                return False

            self.handoff_timer = GLib.timeout_add(100, check)

        known, live_id, idle = previous.term.handoff_state
        if previous is switch_from and known and live_id == chat_id and idle:
            handoff()
        else:
            self.confirm_close("换个账号继续这条对话？",
                               f"将关闭「{previous.account.name}」的当前终端，停止其中的任务，"
                               f"再用「{account.name}」继续。未发送的文字不会保存。",
                               handoff, "结束并继续")

    def open_directory(self):
        dialog = Gtk.FileDialog(title="选择工作目录")
        account = self.current.account
        if self.current:
            dialog.set_initial_folder(Gio.File.new_for_path(str(self.current.path)))
        def picked(obj, result):
            try:
                folder = obj.select_folder_finish(result)
            except GLib.Error:
                return
            if folder and folder.get_path():
                self.add_session(Path(folder.get_path()), account)
        dialog.select_folder(self, None, picked)

    def add_session(self, path, account, conversation_id=None, title="", *, replace=None):
        if replace is None:
            self.next_number += 1
        number = replace.number if replace is not None else self.next_number
        session = Session(path, number, account, conversation_id, title)
        # The alternate screen anchors the input field inside the desktop pane.
        args = ("--settings", '{"colorScheme":"light","altScreenMode":"always"}')
        if conversation_id:
            args += ("--conversation", conversation_id)
        session.term = AgyTerminal(path, args=args, account_id=account.id,
            on_quota=self.quota.native_changed,
            on_title=lambda _t, title: self.title_changed(session, title),
            on_exit=lambda _t, status: self.ended(session, status),
            on_error=lambda _t, err: self.ended(session, None, err))
        session.term.set_zoom_level(self.zoom)
        canvas = Gtk.Overlay(vexpand=True)
        canvas.set_child(session.term)
        session.welcome = Welcome(session.term)
        if conversation_id:
            session.welcome.dismiss()
        canvas.add_overlay(session.welcome)
        session.view.append(canvas)
        position = self.sessions.index(replace) if replace is not None else len(self.sessions)
        self.sessions.insert(position, session)
        self.stack.add_child(session.view)
        self.list.insert(session.row, position)
        self.list.select_row(session.row)
        GLib.idle_add(session.term.start)
        return session

    def selected(self, _listbox, row):
        if row is None:
            return
        self.current = next(s for s in self.sessions if s.row == row)
        self.selection_count += 1
        self.current.last_selected = self.selection_count
        self.stack.set_visible_child(self.current.view)
        self.quota.set_session(self.current)
        self.refresh_header()
        if self.split.get_collapsed():
            self.split.set_show_sidebar(False)
        self.current.term.focus()

    def title_changed(self, session, title):
        # The terminal's initial OSC title often repeats the process or directory.
        # Keep the row short; the CLI supplies a useful title once a chat begins.
        title = " ".join(title.split())[:150]
        if title and "@" not in title and title.lower() not in ("agy", "antigravity", "antigravity cli") and not title.startswith(("/", "~", "✳", "✻")):
            session.title = title
            session.row.set_tooltip_text(f"{title}\n{session.account.name}\n{shortpath(session.path)}")
            session.label.set_label(title)

    def refresh_header(self):
        session = self.current
        self.account_label.set_label(session.account.name)
        switch_label = f"切换账号（当前为{session.account.name}）"
        self.account_button.set_tooltip_text(switch_label)
        self.account_button.update_property([Gtk.AccessibleProperty.LABEL], [switch_label])
        self.heading.set_label(directory_name(session.path))
        self.crumb.set_label(shortpath(session.path))
        self.crumb.set_tooltip_text(str(session.path))
        self.status_label.set_label("已结束" if session.ended else "运行中")
        if session.ended:
            self.status_mark.add_css_class("stopped")
        else:
            self.status_mark.remove_css_class("stopped")
        self.set_title(f"{directory_name(session.path)} · Agy Workspace")

    def ended(self, session, status, error=None):
        session.ended = True
        session.welcome.dismiss()
        session.icon.set_from_icon_name("media-playback-stop-symbolic")
        if self.current == session:
            self.refresh_header()
        footer = rowbox(8)
        footer.add_css_class("end-bar")
        text = error or ("会话已结束" if status == 0 else f"会话已退出（{status}）")
        note = label(text)
        note.set_hexpand(True)
        note.set_tooltip_text(text)
        footer.append(note)
        restart = Gtk.Button(label="重新打开")
        restart.connect("clicked", lambda _: self.restart(session))
        footer.append(restart)
        session.view.append(footer)

    def restart(self, session):
        if self.handoff_timer is not None:
            return
        self.add_session(session.path, session.account, session.chat_id, session.title)
        self.remove_session(session)

    def paste(self):
        self.current.welcome.dismiss_if_visible()
        self.current.term.paste()

    def set_zoom(self, delta):
        self.zoom = max(-4, min(6, self.zoom + delta)) if delta else 0
        for session in self.sessions:
            session.term.set_zoom_level(self.zoom)

    def confirm_close(self, title, body, action, confirm_label="关闭", *, destructive=True):
        if self.close_dialog:
            return
        dialog = Adw.AlertDialog(heading=title, body=body)
        self.close_dialog = dialog
        dialog.add_response("cancel", "取消")
        dialog.add_response("close", confirm_label)
        dialog.set_default_response("cancel")
        dialog.set_close_response("cancel")
        if destructive:
            dialog.set_response_appearance("close", Adw.ResponseAppearance.DESTRUCTIVE)
        def answered(_dialog, response):
            self.close_dialog = None
            if response == "close":
                action()
        dialog.connect("response", answered)
        dialog.present(self)

    def close_current(self):
        if len(self.sessions) == 1:
            self.close()
        elif self.current:
            session = self.current
            if session.ended:
                self.remove_session(session)
            else:
                self.confirm_close("关闭这个会话？", "这个会话中运行的任务将随之退出。", lambda: self.remove_session(session))

    def remove_session(self, session):
        session.welcome.dismiss()
        session.term.close()
        self.sessions.remove(session)
        self.list.remove(session.row)
        self.stack.remove(session.view)
        if self.sessions and session is self.current:
            self.list.select_row(self.sessions[-1].row)

    def on_close_request(self, *_):
        if self.destroying or all(s.ended for s in self.sessions):
            return False
        self.confirm_close("关闭 Agy Workspace？", "窗口中仍在运行的会话将随之退出。", self.finish)
        return True

    def finish(self):
        self.destroying = True
        for session in self.sessions:
            session.term.close()
        self.close()


class Application(Adw.Application):
    def __init__(self, path):
        super().__init__(application_id="local.agy.Workspace", flags=Gio.ApplicationFlags.NON_UNIQUE)
        self.path = path

    def do_startup(self):
        Adw.Application.do_startup(self)
        Adw.StyleManager.get_default().set_color_scheme(Adw.ColorScheme.FORCE_LIGHT)
        Gtk.Window.set_default_icon_name("local.agy.Workspace")
        css = Gtk.CssProvider()
        css.load_from_path(str(ASSETS / "appearance.css"))
        Gtk.StyleContext.add_provider_for_display(Gdk.Display.get_default(), css, Gtk.STYLE_PROVIDER_PRIORITY_APPLICATION)

    def do_activate(self):
        window = self.get_active_window() or Workspace(self, self.path)
        window.present()
        if window.current:
            window.current.term.focus()


if __name__ == "__main__":
    if sys.argv[1:] in (["-h"], ["--help"]):
        print("用法：agy-ui [工作目录]")
        sys.exit(0)
    path = Path(sys.argv[1] if len(sys.argv) > 1 else os.getcwd()).expanduser().resolve()
    if len(sys.argv) > 2 or not path.is_dir():
        sys.exit("用法：agy-ui [工作目录]（需要一个已有的目录）")
    sys.exit(Application(path).run([sys.argv[0]]))
