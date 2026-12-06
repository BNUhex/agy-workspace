"""Clickable web links and local source locations in the workspace terminal."""
from dataclasses import dataclass
import os
from pathlib import Path
import re
import shutil
import socket
from urllib.parse import unquote, urlsplit

import gi
gi.require_version("Gtk", "4.0")
gi.require_version("Gdk", "4.0")
gi.require_version("Vte", "3.91")
from gi.repository import Gdk, Gio, GLib, Gtk, Vte


# PCRE2_MULTILINE is required for matches that VTE scans over a screen of text.
MULTILINE = 0x00000400
URI_PATTERN = r"""(?i)\b(?:https?|file)://[^\s<>"'`，。！？；、【】（）]+"""
POSITION = r"(?::([1-9][0-9]{0,8})(?::([1-9][0-9]{0,8}))?|#L([1-9][0-9]{0,8})(?:C([1-9][0-9]{0,8}))?(?:-L?[1-9][0-9]{0,8}(?:C[1-9][0-9]{0,8})?)?)"
POSITION_END = re.compile(POSITION + r"$", re.I)
# Quoting keeps spaces in source names; ordinary unquoted matches stop at prose punctuation.
QUOTED = r"""(?:"[^"\r\n]{1,512}"|'[^'\r\n]{1,512}'|`[^`\r\n]{1,512}`|<[^<>\r\n]{1,512}>)"""
CHARS = r"[\p{L}\p{M}\p{N}_@%+.,=~\-]"
QUOTED_PATTERN = rf"{QUOTED}(?:{POSITION})?"
FILE_PATTERN = (
    rf"(?:(?:~?/|\.{{1,2}}/){CHARS}+(?:/{CHARS}+)*/?|(?:{CHARS}+/)+(?:{CHARS}+)?"
    rf"|[\p{{L}}_\.]{CHARS}*\.[\p{{L}}][\p{{L}}\p{{N}}_]{{0,16}}"
    rf"|\.[\p{{L}}_]{CHARS}*|\b(?:Makefile|Dockerfile|README|LICENSE)\b)(?:{POSITION})?"
)
CONTROL = re.compile(r"[\x00-\x1f\x7f-\x9f]")
LOCAL_HOSTS = {"", "localhost", socket.gethostname().lower()}
QUOTES = {'"': '"', "'": "'", '`': '`', '<': '>'}


@dataclass(frozen=True)
class Link:
    uri: str
    path: Path | None = None
    line: int | None = None
    column: int | None = None


def unquote_path(value):
    if len(value) > 1 and QUOTES.get(value[0]) == value[-1]:
        return value[1:-1]
    return value


def clean_prose(value):
    value = value.rstrip(".,;!?，。；！？、")
    for opening, closing in (("(", ")"), ("[", "]"), ("{", "}")):
        while value.endswith(closing) and value.count(closing) > value.count(opening):
            value = value[:-1]
    return value


def local_link(value, cwd):
    def existing(name):
        path = Path(os.path.abspath(os.path.join(cwd, os.path.expanduser(name))))
        if path.is_file() or path.is_dir():
            return path
        return None

    literal = existing(unquote_path(value))
    if literal:
        return Link(literal.as_uri(), literal)
    pos = POSITION_END.search(value)
    if not pos:
        return None
    path = existing(unquote_path(value[:pos.start()]))
    if path is None or not path.is_file():
        return None
    line = int(pos[1] or pos[3])
    col = pos[2] or pos[4]
    return Link(path.as_uri(), path, line, int(col) if col else None)


def resolve_link(text, cwd, *, explicit=False):
    if not text or len(text) > 8192 or CONTROL.search(text):
        return None
    value = text if explicit else clean_prose(unquote_path(text))
    if not value.strip():
        return None
    try:
        if re.match(r"^(?:[A-Za-z][A-Za-z0-9+.-]*://|file:/)", value, re.I):
            parts = urlsplit(value)
            if parts.scheme in {"http", "https"} and parts.hostname and not any(c.isspace() for c in value):
                # Ask urllib to validate the optional network port as well.
                _ = parts.port
                return Link(value)
            if parts.scheme != "file" or parts.netloc.lower() not in LOCAL_HOSTS or parts.query:
                return None
            name = unquote(parts.path, errors="strict")
            if not name.startswith("/") or CONTROL.search(name):
                return None
            if parts.fragment:
                suffix = "#" + parts.fragment
                if POSITION_END.fullmatch(suffix):
                    return local_link(name + suffix, cwd)
            return local_link(name, cwd)
        target = local_link(value, cwd)
        if target or not explicit or "%" not in value:
            return target
        # Some OSC 8 producers encode relative filesystem targets as URI paths.
        # Prefer a literal filename containing percent signs whenever it exists.
        if re.search(r"%(?![0-9a-fA-F]{2})", value):
            return None
        decoded = unquote(value, errors="strict")
        return None if CONTROL.search(decoded) else local_link(decoded, cwd)
    except (OSError, ValueError, RuntimeError):
        return None


def working_directory(terminal):
    uri = terminal.ref_termprop_uri(Vte.TERMPROP_CURRENT_DIRECTORY_URI)
    if uri and uri.get_scheme() == "file" and (uri.get_host() or "").lower() in LOCAL_HOSTS:
        path = Gio.File.new_for_uri(uri.to_string()).get_path()
        if path:
            return path
    return terminal.cwd


def editor_command(link):
    mime, _ = Gio.content_type_guess(os.fspath(link.path), None)
    for kind in dict.fromkeys((mime, "text/plain")):
        app = Gio.AppInfo.get_default_for_type(kind, False)
        if not app:
            continue
        app_id = (app.get_id() or "").lower()
        executable = shutil.which(app.get_executable() or "")
        if not executable:
            continue
        if Path(executable).name in {"flatpak", "snap", "env", "sh", "bash"}:
            # Let GIO expand the desktop entry's complete launch command.
            return None
        location = f"{link.line}:{link.column or 1}"
        if app_id == "org.gnome.texteditor.desktop":
            return [executable, str(link.path), f"+{location}"]
        if app_id == "dev.zed.zed.desktop":
            return [executable, f"{link.path}:{location}"]
        if app_id in {"code.desktop", "code-insiders.desktop", "codium.desktop"}:
            return [executable, "--goto", f"{link.path}:{location}"]
    return None


def open_link(parent, link):
    def report(error):
        if parent:
            dialog = Gtk.AlertDialog(message="无法打开链接", detail=str(error))
            dialog.show(parent)

    if link.line:
        argv = editor_command(link)
        if argv:
            try:
                Gio.Subprocess.new(argv, Gio.SubprocessFlags.NONE)
                return
            except GLib.Error as exc:
                report(exc)
                return

    def finished(_source, result):
        try:
            Gio.AppInfo.launch_default_for_uri_finish(result)
        except GLib.Error as exc:
            report(exc)

    display = parent.get_display() if parent else Gdk.Display.get_default()
    context = display.get_app_launch_context() if display else None
    Gio.AppInfo.launch_default_for_uri_async(link.uri, context, None, finished)


class TerminalLinks:
    def __init__(self, terminal):
        self.terminal = terminal
        self.press = None
        self.last_open = None
        self.regexes = []
        for pattern in (URI_PATTERN, QUOTED_PATTERN, FILE_PATTERN):
            regex = Vte.Regex.new_for_match(pattern, -1, Vte.REGEX_FLAGS_DEFAULT | MULTILINE)
            self.regexes.append(regex)
            tag = terminal.match_add_regex(regex, 0)
            terminal.match_set_cursor_name(tag, "pointer")
        # VTE may claim its own selection gesture and suppress a second gesture's
        # release signal. Observe the actual button pair before VTE handles it,
        # and let both events through to preserve selection and terminal mouse mode.
        events = Gtk.EventControllerLegacy.new()
        events.set_propagation_phase(Gtk.PropagationPhase.CAPTURE)
        events.connect("event", self.pointer_event)
        terminal.add_controller(events)

    def link_at(self, x, y):
        uri = self.terminal.check_hyperlink_at(x, y)
        if uri:
            return resolve_link(uri, working_directory(self.terminal), explicit=True)
        text, tag = self.terminal.check_match_at(x, y)
        if tag < 0 or not text:
            return None
        cwd = working_directory(self.terminal)
        found = resolve_link(text, cwd)
        if found or text[0] not in QUOTES:
            return found
        # A quoted command can contain an ordinary path/URL inside it.
        for regex in (self.regexes[0], self.regexes[-1]):
            matches = self.terminal.check_regex_simple_at(x, y, [regex], 0) or ()
            for match in matches:
                found = resolve_link(match, cwd)
                if found:
                    return found
        return None

    def pointer_event(self, controller, _event):
        event = controller.get_current_event()
        kind = event.get_event_type()
        if kind == Gdk.EventType.MOTION_NOTIFY and self.press is None:
            return False
        if kind not in (Gdk.EventType.MOTION_NOTIFY, Gdk.EventType.BUTTON_PRESS, Gdk.EventType.BUTTON_RELEASE):
            return False
        if kind != Gdk.EventType.MOTION_NOTIFY and event.get_button() != Gdk.BUTTON_PRIMARY:
            return False
        native = self.terminal.get_native()
        if not native or event.get_surface() != native.get_surface():
            self.press = None
            return False
        valid, sx, sy = event.get_position()
        if not valid:
            self.press = None
            return False
        dx, dy = native.get_surface_transform()
        # The GDK surface includes client-side window shadows. Subtract the
        # native widget origin in that surface before translating to VTE.
        local = native.translate_coordinates(self.terminal, sx - dx, sy - dy)
        if not local:
            self.press = None
            return False
        x, y = local[-2:]
        if kind == Gdk.EventType.BUTTON_PRESS:
            self.press = None
            mods = event.get_modifier_state()
            if not mods & (Gdk.ModifierType.SHIFT_MASK | Gdk.ModifierType.ALT_MASK):
                link = self.link_at(x, y)
                if link:
                    self.press = (x, y, link)
        elif self.press:
            px, py, link = self.press
            if self.terminal.drag_check_threshold(int(px), int(py), int(x), int(y)):
                self.press = None
            elif kind == Gdk.EventType.BUTTON_RELEASE:
                self.press = None
                if self.link_at(x, y) == link:
                    now = event.get_time()
                    delay = self.terminal.get_settings().get_property("gtk-double-click-time")
                    if self.last_open and self.last_open[0] == link and (now - self.last_open[1]) % 2**32 <= delay:
                        return False
                    self.last_open = (link, now)
                    open_link(self.terminal.get_root(), link)
        return False
